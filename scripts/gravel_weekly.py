#!/usr/bin/env python3
"""Gravel Weekly: a sourced Substack draft built from race-database changes.

The race database already changes every week with sourced facts: 2027 dates
read off official sites, retirements, new organizer routes, new finish-time
simulators, results. This script diffs `race-data/` and `data/planner/`
between two days of git history, keeps only the changes that carry a source,
and writes a paste-ready draft. Anything without a source is listed for
review and never reaches the draft.

    python3 scripts/gravel_weekly.py draft               # next issue, window since the last one
    python3 scripts/gravel_weekly.py draft --since 2026-11-05 --until 2026-12-11
    python3 scripts/gravel_weekly.py html data/gravel-weekly/substack/issue-001.md
    python3 scripts/gravel_weekly.py check data/gravel-weekly/substack/issue-001.md   # every link, in parallel

`draft` prints Markdown (or writes it with --out). `html` turns an issue file
into a page to open, select all, copy and paste into the Substack editor.
Nothing here publishes: Matti says yes to an issue, then it is pasted.
"""
from __future__ import annotations

import argparse
import html as htmllib
import json
import re
import subprocess
import sys
from dataclasses import dataclass, field, asdict
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "wordpress"))
from endure_offer import endure_signup_url  # noqa: E402

ISSUE_DIR = ROOT / "data" / "gravel-weekly" / "substack"
SITE = "https://gravelgodcycling.com"
NAME = "Gravel Weekly"
CTA_TEXT = "Build your plan and try it out for 2 weeks free."
PLACEHOLDERS = ("HEADLINE", "DECK", "TAKE")

MONTHS = ["January", "February", "March", "April", "May", "June", "July",
          "August", "September", "October", "November", "December"]
_MONTH_NUM = {m: i for i, m in enumerate(MONTHS, 1)}
_DATE_RE = re.compile(r"^(\d{4}):\s+([A-Z][a-z]+)\s+(\d{1,2})(?:\s*[-–]\s*(?:[A-Z][a-z]+\s+)?(\d{1,2}))?")
_UNSURE_RE = re.compile(r"PATTERN|ESTIMATE|PROVISIONAL|TBD|TBA|tentative|expected|likely|approx", re.I)
_GONE_RE = re.compile(r"\b(DROPPED|RETIRED|DISCONTINUED|DEFUNCT|CANCELL?ED PERMANENTLY|NO LONGER HELD)\b", re.I)


# --------------------------------------------------------------------------- git

def _git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, check=True,
                          capture_output=True, text=True).stdout


def rev_at(day: date) -> str:
    """Last first-parent commit on HEAD before `day` starts (repo-local time)."""
    rev = _git("rev-list", "-1", "--first-parent", f"--before={day.isoformat()} 00:00", "HEAD").strip()
    if not rev:
        raise SystemExit(f"no commit before {day}")
    return rev


def read_tree(rev: str, prefix: str) -> dict[str, str]:
    """Every file under `prefix` at `rev`, read in one git process."""
    names = [n for n in _git("ls-tree", "-r", "--name-only", rev, "--", prefix).splitlines()
             if n.endswith(".json")]
    if not names:
        return {}
    batch = "".join(f"{rev}:{n}\n" for n in names)
    out = subprocess.run(["git", "cat-file", "--batch"], cwd=ROOT, input=batch.encode(),
                         capture_output=True, check=True).stdout
    files, pos = {}, 0
    for name in names:
        header_end = out.index(b"\n", pos)
        size = int(out[pos:header_end].split()[2])
        start = header_end + 1
        files[name] = out[start:start + size].decode("utf-8")
        pos = start + size + 1
    return files


def snapshot(rev: str) -> dict:
    races = {}
    for name, text in read_tree(rev, "race-data").items():
        if name.count("/") != 1:
            continue
        try:
            races[Path(name).stem] = json.loads(text).get("race") or {}
        except json.JSONDecodeError:
            continue
    planner = {}
    courses = {Path(n).stem: json.loads(t) for n, t in read_tree(rev, "data/planner/courses").items()}
    status_text = read_tree(rev, "data/planner").get("data/planner/status.json")
    status = json.loads(status_text).get("races", {}) if status_text else {}
    for slug, course in courses.items():
        planner[slug] = {"route": course.get("route") or {},
                         "target": course.get("target_edition") or {},
                         "status": (status.get(slug) or {}).get("status")}
    extracts = {}
    for name, text in read_tree(rev, "data/scrape-extracts").items():
        try:
            extracts[Path(name).stem] = json.loads(text)
        except json.JSONDecodeError:
            pass
    return {"rev": rev, "races": races, "planner": planner, "extracts": extracts}


def commits_by_file(since: date, until: date) -> dict[str, list[str]]:
    """Commits in the window per touched path, newest first, from one git call."""
    out = _git("log", "--first-parent", f"--since={since.isoformat()} 00:00",
               f"--before={(until + timedelta(days=1)).isoformat()} 00:00", "--name-only",
               "--format=@@%h %ad %s", "--date=short", "HEAD", "--", "race-data", "data/planner")
    found: dict[str, list[str]] = {}
    current = ""
    for line in out.splitlines():
        if line.startswith("@@"):
            current = line[2:]
        elif line.strip():
            found.setdefault(line.strip(), []).append(current)
    return found


# --------------------------------------------------------------------------- facts

@dataclass
class Item:
    kind: str            # gone | date | new_race | route | simulator | simulator_upgrade | results
    slug: str
    name: str
    tier: int
    score: int
    fact: str            # one plain sentence, true to the source; may name the race
    source: str          # URL the fact can be checked against
    source_label: str
    detail: dict = field(default_factory=dict)
    commits: list = field(default_factory=list)

    @property
    def page(self) -> str:
        return f"{SITE}/race/{self.slug}/"


def parse_date(text: str):
    """(date, multi_day) for a confirmed '2027: March 7' line, else None."""
    if not text or _UNSURE_RE.search(text) or _GONE_RE.search(text):
        return None
    m = _DATE_RE.match(text.strip())
    if not m or m.group(2) not in _MONTH_NUM:
        return None
    try:
        when = date(int(m.group(1)), _MONTH_NUM[m.group(2)], int(m.group(3)))
    except ValueError:
        return None
    return when, bool(m.group(4))


def _tier(race: dict) -> int:
    rating = race.get("gravel_god_rating") or {}
    for key in ("display_tier", "tier"):
        if isinstance(rating.get(key), int):
            return rating[key]
    return 4


def _score(race: dict) -> int:
    value = (race.get("gravel_god_rating") or {}).get("overall_score")
    return value if isinstance(value, int) else 0


def _name(race: dict, slug: str) -> str:
    return race.get("display_name") or race.get("name") or slug


def _new_citations(old: dict, new: dict) -> list[dict]:
    """Citations added in the window, or relabelled (a URL re-read for a new fact)."""
    seen = {(c.get("url"), c.get("label")) for c in (old.get("citations") or []) if isinstance(c, dict)}
    return [c for c in (new.get("citations") or [])
            if isinstance(c, dict) and c.get("url") and (c["url"], c.get("label")) not in seen]


_INLINE_SOURCE = re.compile(r"CONFIRMED\s*[\u2014-]+\s*([a-z0-9.-]+\.[a-z]{2,}(?:/[^\s;),]*)?)", re.I)


def _official(race: dict) -> str:
    site = ((race.get("logistics") or {}).get("official_site") or "").strip()
    return site if usable_source(site) else ""


BANNED_SOURCES = ("strava.com",)  # never Strava data, not even as a link


def usable_source(url) -> bool:
    return isinstance(url, str) and url.startswith("http") and not any(b in url for b in BANNED_SOURCES)


def _date_source(slug: str, old: dict, new: dict, when: date, extracts: dict):
    """A URL that states `when`, or None. Order: a citation added with the date,
    the edition record, then the official site the fact-refresh read."""
    added = [c for c in _new_citations(old, new) if usable_source(c["url"])]
    says_date = [c for c in added if re.search(r"\bdates?\b", c.get("label", ""), re.I)]
    says_year = [c for c in added if c.get("category") == "official"
                 and re.search(r"\b%d\b" % when.year, c.get("label", ""))]
    for c in says_date + says_year:
        return c["url"], c.get("label") or "source"
    for ed in new.get("editions") or []:
        if isinstance(ed, dict) and ed.get("date") == when.isoformat() and usable_source(ed.get("source")):
            return ed["source"], f"{when.year} edition"
    inline = _INLINE_SOURCE.search((new.get("vitals") or {}).get("date_specific") or "")
    if inline and usable_source("https://" + inline.group(1)):
        return "https://" + inline.group(1).rstrip("."), inline.group(1).split("/")[0]
    ext = extracts.get(slug) or {}
    if ext.get("next_edition_date") == when.isoformat() and ext.get("official_site_confirmed") and _official(new):
        return _official(new), "official site"
    return None


def _shift_phrase(old: date, new: date) -> str:
    if new.year != old.year + 1:
        return ""
    shift = (new - old).days - 364  # 52 weeks keeps the weekday
    weeks = round(shift / 7)
    if shift == 0:
        return f"same weekend as {old.year}"
    if abs(shift) < 7:
        return f"about the same weekend as {old.year}"
    unit = "week" if abs(weeks) == 1 else "weeks"
    return f"{abs(weeks)} {unit} {'earlier' if weeks < 0 else 'later'} than {old.year}"


def _fmt_day(d: date, multi: bool = False) -> str:
    text = f"{d.strftime('%a')} {MONTHS[d.month - 1][:3]} {d.day}"
    return text + (" (multi-day)" if multi else "")


def collect(since: date, until: date) -> tuple[list[Item], list[dict]]:
    """Sourced items and the unsourced changes held back for review."""
    old, new = snapshot(rev_at(since)), snapshot(rev_at(until + timedelta(days=1)))
    recent = {str(y) for y in (until.year, until.year - 1)}
    items: list[Item] = []
    held: list[dict] = []

    def item(kind, slug, race, fact, src, **detail):
        items.append(Item(kind, slug, _name(race, slug), _tier(race), _score(race), fact,
                          src[0], src[1], detail))

    for slug, race in sorted(new["races"].items()):
        before = old["races"].get(slug)
        vitals = race.get("vitals") or {}
        name = _name(race, slug)
        if before is None:
            site = _official(race)
            where = vitals.get("location") or ""
            if site:
                item("new_race", slug, race, f"new in the database" + (f" ({where})." if where else "."),
                     (site, "official site"),
                     location=where)
            else:
                held.append({"slug": slug, "kind": "new_race", "why": "no official site"})
            continue
        bvitals = before.get("vitals") or {}

        # Gone: retired / dropped for good.
        status_now = f"{race.get('status') or ''} {vitals.get('date_specific') or ''}"
        status_then = f"{before.get('status') or ''} {bvitals.get('date_specific') or ''}"
        if _GONE_RE.search(status_now) and not _GONE_RE.search(status_then):
            cites = [c for c in _new_citations(before, race)
                     if c.get("category") in ("media", "official", "news") and usable_source(c["url"])]
            line = (race.get("taking_a_break") or {}).get("line") or str(race.get("status") or "")
            if not any(y in line for y in recent):
                held.append({"slug": slug, "kind": "gone", "why": "old news: no recent year in the status line"})
            elif cites:
                item("gone", slug, race, line, (cites[0]["url"], cites[0].get("label") or "source"))
            else:
                held.append({"slug": slug, "kind": "gone", "why": "no citation added with the status change"})

        # Dates.
        now_date, then_date = parse_date(vitals.get("date_specific", "")), parse_date(bvitals.get("date_specific", ""))
        if now_date and (not then_date or now_date[0] != then_date[0]) and now_date[0] <= until:
            held.append({"slug": slug, "kind": "date", "why": "a past edition's date was corrected",
                         "new": vitals.get("date_specific")})
        elif now_date and (not then_date or now_date[0] != then_date[0]):
            when, multi = now_date
            src = _date_source(slug, before, race, when, new["extracts"])
            previous = then_date[0] if then_date else None
            if previous is None:
                for ed in sorted((e for e in race.get("editions") or [] if isinstance(e, dict) and e.get("date")),
                                 key=lambda e: e["date"], reverse=True):
                    try:
                        previous = date.fromisoformat(ed["date"])
                    except ValueError:
                        continue
                    if previous < when:
                        break
                    previous = None
            phrase = _shift_phrase(previous, when) if previous else ""
            fact = f"{when.year} is {_fmt_day(when, multi)}" + (f", {phrase}" if phrase else "") + "."
            if src:
                item("date", slug, race, fact, src, date=when.isoformat(), multi_day=multi,
                     previous=previous.isoformat() if previous else None, shift=phrase,
                     location=vitals.get("location") or "")
            else:
                held.append({"slug": slug, "kind": "date", "why": "no source states the new date",
                             "new": vitals.get("date_specific")})

        # Results.
        new_years = set(((race.get("results") or {}).get("years") or {}))
        old_years = set(((before.get("results") or {}).get("years") or {}))
        held_on = {str(e.get("year")): e.get("date") for e in race.get("editions") or []
                   if isinstance(e, dict) and e.get("date")}
        for year in sorted(y for y in new_years - old_years if y in recent):
            res = race["results"]["years"][year] or {}
            try:
                raced = date.fromisoformat(held_on.get(year) or "")
            except ValueError:
                raced = None
            if not raced or not (since - timedelta(days=45) <= raced <= until):
                continue  # a backfilled result, not this week's news
            winners = [w for w in (res.get("winner_male"), res.get("winner_female")) if w]
            if winners and usable_source(res.get("source")):
                item("results", slug, race, f"{year} won by {' and '.join(winners)}.",
                     (res["source"], "results"), year=year)
            elif winners:
                held.append({"slug": slug, "kind": "results", "why": "winners without a source", "year": year})

        # Route on the race page.
        cd, bcd = race.get("course_description") or {}, before.get("course_description") or {}
        if cd.get("ridewithgps_id") and cd.get("ridewithgps_id") != bcd.get("ridewithgps_id") \
                and usable_source(cd.get("map_url") or "https://ridewithgps.com/"):
            url = cd.get("map_url") or f"https://ridewithgps.com/routes/{cd['ridewithgps_id']}"
            miles = vitals.get("distance_mi")
            item("route", slug, race, f"new route on the race page" + (f", {miles:g} mi." if miles else "."),
                 (url, "route"), distance_mi=miles)

    # Finish-time simulators.
    for slug, course in sorted(new["planner"].items()):
        race = new["races"].get(slug)
        if not race or course.get("status") not in (None, "eligible"):
            continue
        if _GONE_RE.search(f"{race.get('status') or ''} {(race.get('vitals') or {}).get('date_specific') or ''}"):
            continue
        route = course.get("route") or {}
        src = route.get("source") or ""
        if not usable_source(src):
            held.append({"slug": slug, "kind": "simulator", "why": "course without a route source"})
            continue
        organizer = "ridewithgps.com" not in src
        km = round((route.get("distance_m") or 0) / 1000, 1)
        prior = old["planner"].get(slug)
        name = _name(race, slug)
        if prior is None or prior.get("status") not in (None, "eligible"):
            fact = (f"finish-time simulator on the {route.get('edition_year') or ''} "
                    f"{'organizer' if organizer else 'race'} course, {km:g} km.")
            item("simulator", slug, race, re.sub(r"\s+", " ", fact), (src, "course file"),
                 organizer=organizer, km=km, edition_year=route.get("edition_year"))
        elif organizer and "ridewithgps.com" in ((prior.get("route") or {}).get("source") or ""):
            item("simulator_upgrade", slug, race,
                 f"simulator now runs on the organizer's own {route.get('edition_year') or ''} file, {km:g} km.",
                 (src, "organizer course file"), organizer=True, km=km)

    touched = commits_by_file(since, until)
    for it in items:
        path = (f"data/planner/courses/{it.slug}.json" if it.kind.startswith("simulator")
                else f"race-data/{it.slug}.json")
        it.commits = touched.get(path, [])[:3]
    items.sort(key=lambda i: (i.tier, -i.score, i.name))
    return items, held


# --------------------------------------------------------------------------- render

SECTION_ORDER = [
    ("gone", "Gone"),
    ("date", "Dates locked"),
    ("results", "Results"),
    ("route", "Course news"),
    ("simulator_upgrade", "Course news"),
    ("simulator", "New finish-time simulators"),
    ("new_race", "New on the list"),
]
LIMITS = {"date": 12, "simulator": 8, "route": 6, "new_race": 6, "results": 6}


def _link(text: str, url: str) -> str:
    return f"[{text}]({url.replace(')', '%29')})"


def domain(url: str) -> str:
    host = re.sub(r"^https?://", "", url).split("/")[0].lower()
    return host[4:] if host.startswith("www.") else host


def bullet_text(it: Item) -> str:
    if it.name in it.fact:
        return it.fact.replace(it.name, _link(it.name, it.page), 1)
    return f"{_link(it.name, it.page)}: {it.fact}"


def render_markdown(items: list[Item], *, number: int, issued: date, since: date, until: date,
                    take: str = "") -> str:
    by_kind: dict[str, list[Item]] = {}
    for it in items:
        by_kind.setdefault(it.kind, []).append(it)
    cta = endure_signup_url(medium="newsletter", campaign="endure_plan", content=f"gravel_weekly_{number:03d}")
    lines = [
        "---",
        f"issue: {number}",
        f"date: {issued.isoformat()}",
        f"window: {since.isoformat()}..{until.isoformat()}",
        "status: draft",
        "substack_url:",
        "---",
        "",
        f"# {NAME} #{number}: {PLACEHOLDERS[0]}",
        "",
        f"{PLACEHOLDERS[1]} (one line: the subtitle and email preview).",
        "",
    ]
    written = set()
    for kind, title in SECTION_ORDER:
        group = by_kind.get(kind) or []
        if not group:
            continue
        if title not in written:
            lines += [f"## {title}", ""]
            written.add(title)
        limit = LIMITS.get(kind)
        shown = group[:limit] if limit else group
        if kind == "date":
            shown = sorted(shown, key=lambda i: i.detail["date"])
        for it in shown:
            lines.append(f"- {bullet_text(it)} ({_link(domain(it.source), it.source)})")
        if limit and len(group) > limit:
            more = len(group) - limit
            lines.append(f"- Plus {more} more in the {_link('race database', SITE + '/gravel-races/')}.")
        lines.append("")
    lines += [
        "## The take",
        "",
        take or f"{PLACEHOLDERS[2]}: one sharp paragraph, Matti's call.",
        "",
        "---",
        "",
        "Found the one? Run its finish-time simulator on the race page and see how long it'll take you. "
        f"Then {_link(CTA_TEXT, cta)}",
        "",
    ]
    return "\n".join(lines)


def parse_issue(text: str) -> tuple[dict, str]:
    meta, body = {}, text
    if text.startswith("---\n"):
        head, _, body = text[4:].partition("\n---\n")
        for line in head.splitlines():
            key, _, value = line.partition(":")
            meta[key.strip()] = value.strip()
    return meta, body.lstrip("\n")


_INLINE_LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")


def _inline(text: str) -> str:
    out, pos = [], 0
    for m in _INLINE_LINK.finditer(text):
        out.append(_emph(htmllib.escape(text[pos:m.start()])))
        out.append(f'<a href="{htmllib.escape(m.group(2), quote=True)}">{_emph(htmllib.escape(m.group(1)))}</a>')
        pos = m.end()
    out.append(_emph(htmllib.escape(text[pos:])))
    return "".join(out)


def _emph(text: str) -> str:
    text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
    return re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"<em>\1</em>", text)


def _blocks(body: str) -> list[str]:
    parts, in_list, para = [], False, []

    def flush():
        nonlocal para
        if para:
            parts.append(f"<p>{_inline(' '.join(para))}</p>")
            para = []

    for raw in body.splitlines():
        line = raw.rstrip()
        if line.startswith("- "):
            flush()
            if not in_list:
                parts.append("<ul>")
                in_list = True
            parts.append(f"<li>{_inline(line[2:])}</li>")
            continue
        if in_list:
            parts.append("</ul>")
            in_list = False
        if not line:
            flush()
        elif line.startswith("## "):
            flush()
            parts.append(f"<h2>{_inline(line[3:])}</h2>")
        elif line == "---":
            flush()
            parts.append("<hr>")
        else:
            para.append(line)
    flush()
    if in_list:
        parts.append("</ul>")
    return parts


def split_issue(issue_text: str) -> tuple[dict, str, str, str]:
    """(meta, title, subtitle, body): Substack takes the first two in their own fields."""
    meta, body = parse_issue(issue_text)
    lines = body.splitlines()
    title = lines[0][2:].strip() if lines and lines[0].startswith("# ") else ""
    rest = lines[1:] if title else lines
    while rest and not rest[0].strip():
        rest = rest[1:]
    subtitle = rest[0].strip() if rest and not rest[0].startswith(("#", "- ", "---")) else ""
    if subtitle:
        rest = rest[1:]
    return meta, title, subtitle, "\n".join(rest).strip("\n")


def render_html(issue_text: str) -> str:
    """A page with title, subtitle and body, each a click away from the clipboard."""
    _, title, subtitle, body = split_issue(issue_text)
    esc = htmllib.escape
    block = lambda key, inner: (f'<section><button data-copy="{key}">Copy {key}</button>'
                                f'<div id="{key}" class="{key}">{inner}</div></section>')
    return ("<!DOCTYPE html>\n<html lang=\"en\"><head><meta charset=\"utf-8\">"
            f"<title>{esc(title or NAME)}</title>"
            "<style>body{max-width:680px;margin:40px auto;padding:0 20px;font:18px/1.6 Georgia,serif;color:#1a1a1a}"
            "section{position:relative;margin:0 0 28px;padding-top:34px;border-top:1px solid #ddd}"
            "button{position:absolute;top:6px;right:0;font:13px system-ui,sans-serif;padding:4px 10px;cursor:pointer}"
            ".title{font-size:30px;font-weight:700;line-height:1.2}.subtitle{font-size:20px;color:#555}"
            "h2{font-size:20px;margin-top:28px}a{color:#8a5a2b}li{margin:6px 0}</style></head><body>\n"
            + block("title", esc(title)) + "\n" + block("subtitle", esc(subtitle)) + "\n"
            + block("body", "\n".join(_blocks(body))) +
            "\n<script>document.querySelectorAll('button[data-copy]').forEach(function(b){b.onclick=function(){"
            "var el=document.getElementById(b.dataset.copy),r=document.createRange();r.selectNodeContents(el);"
            "var s=getSelection();s.removeAllRanges();s.addRange(r);document.execCommand('copy');s.removeAllRanges();"
            "b.textContent='Copied';setTimeout(function(){b.textContent='Copy '+b.dataset.copy},1500)}})</script>"
            "\n</body></html>\n")


def problems(issue_text: str) -> list[str]:
    """Why an issue can't go to Substack yet; empty when it can."""
    meta, title, subtitle, body = split_issue(issue_text)
    found = [f"unsourced bullet: {line}" for line in unsourced_lines(body)]
    found += [f"placeholder left: {p}" for p in PLACEHOLDERS
              if re.search(r"\b%s\b" % p, f"{title}\n{subtitle}\n{body}")]
    if not title.startswith(f"{NAME} #"):
        found.append(f"title must start with '{NAME} #'")
    if not subtitle:
        found.append("no subtitle line under the title")
    if CTA_TEXT.lower() not in body.lower():
        found.append(f"missing the CTA: {CTA_TEXT}")
    if any(b in issue_text.lower() for b in BANNED_SOURCES):
        found.append("links Strava")
    if meta.get("status") not in ("draft", "approved", "published"):
        found.append("status must be draft, approved or published")
    if meta.get("status") == "published" and not meta.get("substack_url", "").startswith("https://"):
        found.append("published without its substack_url")
    return found


# --------------------------------------------------------------------------- issues

def issues() -> list[tuple[Path, dict]]:
    found = []
    for path in sorted(ISSUE_DIR.glob("issue-*.md")):
        meta, _ = parse_issue(path.read_text())
        found.append((path, meta))
    return found


def next_window(today: date) -> tuple[int, date]:
    """Issue number and window start: the day after the last issue's window."""
    existing = issues()
    if not existing:
        return 1, today - timedelta(days=6)
    path, meta = existing[-1]
    number = int(meta.get("issue") or 0) + 1
    end = (meta.get("window") or "").partition("..")[2]
    return number, date.fromisoformat(end) + timedelta(days=1) if end else today - timedelta(days=6)


def unsourced_lines(text: str) -> list[str]:
    """Bullets in an issue that carry no link: every fact needs one."""
    return [line for line in text.splitlines() if line.startswith("- ") and "](http" not in line]


def check_links(issue_text: str, workers: int = 16) -> list[tuple[str, str]]:
    """Fetch every link in an issue at once; (url, problem) for each that fails."""
    from concurrent.futures import ThreadPoolExecutor
    from urllib.request import Request, urlopen

    urls = sorted({m.group(2) for m in _INLINE_LINK.finditer(issue_text)})

    def fetch(url):
        try:
            with urlopen(Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=20) as resp:
                return url, "" if resp.status < 400 else f"HTTP {resp.status}"
        except Exception as exc:  # noqa: BLE001 - report, never raise
            return url, str(getattr(exc, "code", "") or exc)[:80]

    with ThreadPoolExecutor(workers) as pool:
        return [(u, why) for u, why in pool.map(fetch, urls) if why]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("draft", help="build the next issue's draft from race-database changes")
    d.add_argument("--since", type=date.fromisoformat)
    d.add_argument("--until", type=date.fromisoformat, default=date.today())
    d.add_argument("--number", type=int)
    d.add_argument("--out", type=Path, help="write the Markdown draft here")
    d.add_argument("--facts", type=Path, help="write every sourced item and held change as JSON")
    h = sub.add_parser("html", help="render an issue file as a page to paste into Substack")
    h.add_argument("issue", type=Path)
    h.add_argument("--out", type=Path)
    c = sub.add_parser("check", help="fetch every link in an issue in parallel; list the broken ones")
    c.add_argument("issue", type=Path)
    args = parser.parse_args(argv)

    if args.cmd == "check":
        broken = check_links(args.issue.read_text())
        for url, why in broken:
            print(f"{why}\t{url}" + ("\t(refuses scripts: open it by hand)" if why in ("401", "403", "429") else ""))
        return 1 if any(why not in ("401", "403", "429") for _, why in broken) else 0

    if args.cmd == "html":
        text = args.issue.read_text()
        blocking = problems(text)
        if blocking:
            print("\n".join(blocking), file=sys.stderr)
            return 1
        page = render_html(text)
        out = args.out or args.issue.with_suffix(".html")
        out.write_text(page)
        print(out)
        return 0

    number, since = next_window(args.until)
    since = args.since or since
    number = args.number or number
    if since > args.until:
        print(f"# nothing to draft: issue #{number} would start {since}, after {args.until}", file=sys.stderr)
        return 0
    items, held = collect(since, args.until)
    draft = render_markdown(items, number=number, issued=args.until, since=since, until=args.until)
    if args.facts:
        args.facts.write_text(json.dumps({"since": since.isoformat(), "until": args.until.isoformat(),
                                          "items": [asdict(i) | {"page": i.page} for i in items],
                                          "held": held}, indent=2, ensure_ascii=False) + "\n")
    if args.out:
        args.out.write_text(draft)
    else:
        print(draft)
    counts = {}
    for it in items:
        counts[it.kind] = counts.get(it.kind, 0) + 1
    print(f"# {len(items)} sourced items {counts}; {len(held)} held without a source", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

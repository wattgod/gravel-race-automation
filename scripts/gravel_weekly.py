#!/usr/bin/env python3
"""Gravel Weekly: a weekly Substack issue about gravel culture, every fact sourced.

    python3 scripts/gravel_weekly.py scan                # what gravel talked about in the past 7 days
    python3 scripts/gravel_weekly.py leads --since 2026-12-04 --until 2026-12-10
    python3 scripts/gravel_weekly.py draft               # race-database changes, for The Record
    python3 scripts/gravel_weekly.py verify data/gravel-weekly/substack/issue-001.md
    python3 scripts/gravel_weekly.py html data/gravel-weekly/substack/issue-001.md

`scan` reads YouTube, Reddit, X, Instagram, TikTok and the gravel press through
Monid's free endpoints (sources in data/gravel-weekly/monid.json) and saves the
captions of the top videos so quotes can link to their moment. `leads` searches
the web for race news the database doesn't have yet. `draft` diffs `race-data/`
and `data/planner/` between two days of git history and keeps only changes that
carry a source. `verify` reads every source page through Monid
(scripts/monid_cli.py), free first, and checks each date and distance against
the page it cites. `html` turns a verified issue into a page in the Gravel
Weekly look, to copy into the Substack editor. Nothing here publishes: Matti
says yes to an issue, then it is pasted.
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
sys.path.insert(0, str(ROOT / "scripts"))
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


def _departments(parts: list[str]) -> tuple[list[tuple[str, str]], list[str]]:
    """Wrap each '## ' department in its own section, so the page reads as an issue, not a list."""
    out, names, open_ = [], [], False
    for part in parts:
        if part.startswith("<h2>") or part == "<hr>":
            if open_:
                out.append("</section>")
                open_ = False
        if part.startswith("<h2>"):
            label = re.sub(r"<[^>]+>", "", part[4:-5])
            slug = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")
            names.append((slug, label))
            out.append(f'<section class="dept dept--{slug}" id="{slug}">')
            open_ = True
        out.append(part)
    if open_:
        out.append("</section>")
    return names, out


PAGE_CSS = """
body{margin:0;background:var(--gg-color-warm-paper);color:var(--gg-color-near-black);font-family:var(--gg-font-data)}
main{max-width:760px;margin:0 auto;padding:32px 20px 80px}
.mast{border:var(--gg-border-heavy);background:var(--gg-color-white)}
.mast-top{display:flex;justify-content:space-between;gap:12px;padding:6px 14px;border-bottom:var(--gg-border-standard);
 font-size:12px;font-weight:700;letter-spacing:.12em;text-transform:uppercase}
.mast h1{margin:0;padding:14px 14px 18px;font-size:clamp(3rem,13vw,6.4rem);font-weight:900;line-height:.8;
 letter-spacing:-.07em;text-transform:uppercase}
.mast h1 span{color:var(--gg-color-teal)}
nav.contents{margin-top:18px;border:var(--gg-border-heavy);background:var(--gg-color-near-black)}
nav.contents ol{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));margin:0;padding:0;list-style:none}
nav.contents a{display:flex;gap:8px;align-items:baseline;padding:10px 12px;color:var(--gg-color-warm-paper);
 text-decoration:none;font-size:12px;font-weight:700;letter-spacing:.08em;text-transform:uppercase}
nav.contents a b{color:var(--gg-color-gold);font-size:22px;font-weight:900}
nav.contents a:hover,nav.contents a:focus-visible{background:var(--gg-color-teal)}
.copy{margin-top:18px}
.copy>button{display:block;margin:0 0 6px auto;padding:4px 10px;border:var(--gg-border-standard);
 background:var(--gg-color-gold);color:var(--gg-color-white);font:700 11px var(--gg-font-data);letter-spacing:.1em;
 text-transform:uppercase;cursor:pointer}
.title{padding:22px;border:var(--gg-border-heavy);background:var(--gg-color-white);
 font-family:var(--gg-font-editorial);font-size:clamp(2rem,6vw,3.4rem);font-weight:700;line-height:1;letter-spacing:-.01em}
.subtitle{padding:18px 22px;border:var(--gg-border-heavy);background:var(--gg-color-white);
 font-family:var(--gg-font-editorial);font-size:20px;line-height:1.45;color:var(--gg-color-primary-brown)}
.body{font-family:var(--gg-font-editorial);font-size:18px;line-height:1.6}
.dept{margin-top:18px;padding:20px 22px;border:var(--gg-border-heavy);background:var(--gg-color-white)}
.dept h2{display:inline-block;margin:0 0 6px;padding:3px 8px;background:var(--gg-color-teal);color:var(--gg-color-white);
 font:900 12px var(--gg-font-data);letter-spacing:.14em;text-transform:uppercase}
.dept--the-current-thing{border-width:6px}
.dept--the-current-thing p:first-of-type{font-size:22px;line-height:1.4}
.dept--the-take{background:var(--gg-color-sand)}
.dept--the-take h2{background:var(--gg-color-near-black)}
.dept--the-take p{font-size:20px;font-weight:700;line-height:1.5}
.dept--the-record{font-size:16px}
.dept ul{margin:6px 0 0;padding-left:20px}.dept li{margin:8px 0}
.body hr{margin:30px 0 0;border:0;border-top:var(--gg-border-heavy)}
.body>p{margin:14px 0 0;padding:16px 22px;background:var(--gg-color-near-black);color:var(--gg-color-warm-paper)}
.body>p a{color:var(--gg-color-light-gold)}
a{color:var(--gg-color-dark-teal)}
"""


def render_html(issue_text: str) -> str:
    """The issue in the Gravel Weekly look, with title, subtitle and body each one click from the clipboard."""
    import sys as _sys
    _sys.path.insert(0, str(ROOT / "wordpress"))
    from brand_tokens import get_font_face_css, get_tokens_css

    meta, title, subtitle, body = split_issue(issue_text)
    esc = htmllib.escape
    names, parts = _departments(_blocks(body))
    issued = date.fromisoformat(str(meta.get("date"))) if meta.get("date") else None
    contents = "".join(f'<li><a href="#{slug}"><b>{i}</b>{esc(label)}</a></li>'
                       for i, (slug, label) in enumerate(names, 1))
    copy = lambda key, inner: (f'<div class="copy"><button data-copy="{key}">Copy {key}</button>'
                               f'<div id="{key}" class="{key}">{inner}</div></div>')
    return ("<!DOCTYPE html>\n<html lang=\"en\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            f"<title>{esc(title or NAME)}</title><style>{get_font_face_css(SITE + '/race/assets/fonts')}"
            f"{get_tokens_css()}{PAGE_CSS}</style></head><body><main>\n"
            f'<header class="mast"><div class="mast-top"><span>Issue #{int(meta.get("issue") or 0):03d}</span>'
            f'<span>{issued.strftime("%B %-d, %Y") if issued else ""}</span><span>By Gravel God</span></div>'
            '<h1>Gravel <span>Weekly</span></h1></header>\n'
            f'<nav class="contents" aria-label="In this issue"><ol>{contents}</ol></nav>\n'
            + copy("title", esc(title)) + "\n" + copy("subtitle", esc(subtitle)) + "\n"
            + copy("body", "\n".join(parts)) +
            "\n<script>document.querySelectorAll('button[data-copy]').forEach(function(b){b.onclick=function(){"
            "var el=document.getElementById(b.dataset.copy),r=document.createRange();r.selectNodeContents(el);"
            "var s=getSelection();s.removeAllRanges();s.addRange(r);document.execCommand('copy');s.removeAllRanges();"
            "b.textContent='Copied';setTimeout(function(){b.textContent='Copy '+b.dataset.copy},1500)}})</script>"
            "\n</main></body></html>\n")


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


# --------------------------------------------------------------------------- research (Monid)

MONID_CONFIG = ROOT / "data" / "gravel-weekly" / "monid.json"
RESEARCH_DIR = ISSUE_DIR / "research"
PAGE_CACHE = RESEARCH_DIR / ".pages"  # gitignored page text, so a re-check spends nothing

_MONTH_WORD = (r"(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?"
               r"|Sept?(?:ember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)")
_CLAIM_DATE = re.compile(r"\b" + _MONTH_WORD + r"\.?\s+(\d{1,2})(?:\s*[–-]\s*(\d{1,2}))?\b(?:,\s*(\d{4}))?")
_CLAIM_DIST = re.compile(r"(?<![\d.,])(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)\s*(km|miles|mi|feet|ft|m)\b")
_PAGE_NUM = re.compile(r"(?<![\d.,])(\d{1,3}(?:[.,]\d{3})+|\d+(?:[.,]\d+)?)\s*-?\s*"
                       r"(kilometers?|kilometres?|km|k|miles?|mi|meters?|metres?|m|feet|foot|ft)\b", re.I)
_UNIT = {"km": ("dist", 1.0), "k": ("dist", 1.0), "kilometer": ("dist", 1.0), "kilometers": ("dist", 1.0),
         "kilometre": ("dist", 1.0), "kilometres": ("dist", 1.0),
         "mi": ("dist", 1.609344), "mile": ("dist", 1.609344), "miles": ("dist", 1.609344),
         "m": ("climb", 1.0), "meter": ("climb", 1.0), "meters": ("climb", 1.0), "metre": ("climb", 1.0),
         "metres": ("climb", 1.0), "ft": ("climb", 0.3048), "foot": ("climb", 0.3048), "feet": ("climb", 0.3048)}


def _external(url: str) -> bool:
    return not url.startswith(SITE) and "endurelabs.app" not in url


def sources(issue_text: str) -> list[str]:
    """Every outside page the issue cites, in order."""
    _, _, _, body = split_issue(issue_text)
    return list(dict.fromkeys(u for _, u in _INLINE_LINK.findall(body) if _external(u)))


def claims(issue_text: str) -> list[dict]:
    """The dates and distances the issue states, each tied to the citation that follows it
    in its line (or the line's last outside link).

    Route-file links (.gpx) carry no text to check numbers against: those distances are
    measured from the file, so only the file itself has to load."""
    _, _, _, body = split_issue(issue_text)
    found = []
    for line in body.splitlines():
        prose, cites, last = [], [], 0
        for m in _INLINE_LINK.finditer(line):
            prose.append(line[last:m.start()] + m.group(1))
            last = m.end()
            if _external(m.group(2)):
                cites.append((sum(map(len, prose)), m.group(2)))
        prose = "".join(prose) + line[last:]
        if not cites:
            continue

        def source(at: int) -> str:
            return next((u for pos, u in cites if pos >= at), cites[-1][1])

        for m in _CLAIM_DATE.finditer(prose):
            month = next(i for i, name in enumerate(MONTHS, 1) if name[:3] == m.group(1)[:3])
            found.append({"url": source(m.end()), "claim": m.group(0), "kind": "date", "month": month,
                          "day": int(m.group(2))})
        for m in _CLAIM_DIST.finditer(prose):
            url = source(m.end())
            if not url.lower().split("?")[0].endswith(".gpx"):
                found.append({"url": url, "claim": m.group(0), "kind": "distance",
                              "value": float(m.group(1).replace(",", "")), "unit": m.group(2)})
    return found


def fact_key(c: dict) -> str:
    return f"{domain(c['url'])}: {c['claim']}"


def _month_re(month: int) -> str:
    full = MONTHS[month - 1].lower()
    names = sorted({full, full[:3]} | ({"sept"} if month == 9 else set()), key=len, reverse=True)
    return "(?:%s)\\.?" % "|".join(names)


def _snippet(text: str, start: int, end: int) -> str:
    return re.sub(r"\s+", " ", text[max(0, start - 50):end + 50]).strip()


def _page_number(raw: str) -> float:
    if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", raw):
        return float(re.sub(r"[.,]", "", raw))
    return float(raw.replace(",", "."))


def page_says(claim: dict, text: str) -> str:
    """The stretch of page text that states the claim, or "" when the page doesn't."""
    text = re.sub(r"[*_\\]", " ", text)  # Markdown emphasis and escapes: "_5-7 february_" reads as words
    if claim["kind"] == "date":
        m, d = claim["month"], claim["day"]
        mon, day = _month_re(m), rf"0?{d}(?:st|nd|rd|th)?"
        patterns = [rf"\b{mon}\s*,?\s*{day}\b",
                    rf"\b{day}\s*(?:[–-]\s*\d{{1,2}}(?:st|nd|rd|th)?\s*)?(?:of\s+)?[\s./-]*{mon}(?![a-z])",
                    rf"\b0?{d}[./]0?{m}[./](?:20)?\d\d\b", rf"\b20\d\d-0?{m}-0?{d}\b",
                    rf"\b0?{m}/0?{d}/(?:20)?\d\d\b"]
        for pattern in patterns:
            hit = re.search(pattern, text, re.I)
            if hit:
                return _snippet(text, hit.start(), hit.end())
        return ""
    family, scale = _UNIT[claim["unit"]]
    want = claim["value"] * scale
    for hit in _PAGE_NUM.finditer(text):
        unit = _UNIT.get(hit.group(2).lower())
        if unit and unit[0] == family:
            got = _page_number(hit.group(1)) * unit[1]
            if abs(got - want) <= max(0.6 * scale, 0.015 * want):
                return _snippet(text, hit.start(), hit.end())
    return ""


def research_path(issue: Path) -> Path:
    return RESEARCH_DIR / f"{issue.stem}.json"


def load_research(issue: Path) -> dict:
    path = research_path(issue)
    return json.loads(path.read_text()) if path.exists() else {"pages": {}, "facts": {}}


def unverified(issue_text: str, research: dict) -> list[str]:
    """Sources that never loaded and facts no source page confirmed; empty when every fact checks out."""
    found = [f"source didn't load: {u}" for u in sources(issue_text)
             if not (research["pages"].get(u) or {}).get("ok")]
    found += [f"not on its source page: {fact_key(c)}" for c in claims(issue_text)
              if not (research["facts"].get(fact_key(c)) or {}).get("ok")]
    return found


def _cache_file(url: str) -> Path:
    import hashlib
    return PAGE_CACHE / (hashlib.sha256(url.encode()).hexdigest()[:20] + ".txt")


def fetch_pages(urls: list[str], budget, endpoint: dict, workers: int = 16) -> dict[str, str]:
    """Page text for each URL through Monid, in parallel; "" plus the error for a page that fails."""
    from concurrent.futures import ThreadPoolExecutor
    from monid_cli import MonidError, all_text, http_status

    def one(url):
        try:
            output = budget.request(endpoint, {"url": url})
        except MonidError as exc:
            return url, "", str(exc)
        inner = output.get("data", output) if isinstance(output, dict) else output
        if isinstance(inner, dict) and "results" in inner and "errors" in inner:  # a batch reader
            text = "\n".join(str(r.get("text") or "") for r in inner["results"] if isinstance(r, dict))
            if not text.strip():
                return url, "", f"the page didn't load: {str(inner['errors'])[:150]}"
            return url, text, ""
        code, text = http_status(output), all_text(output)
        if code >= 400:
            return url, "", f"the page answered HTTP {code}"
        return url, text, "" if text.strip() else "the page came back empty"

    PAGE_CACHE.mkdir(parents=True, exist_ok=True)
    errors = {}
    with ThreadPoolExecutor(workers) as pool:
        for url, text, error in pool.map(one, urls):
            if error:
                errors[url] = error
            else:
                _cache_file(url).write_text(text)
    return errors


def verify(issue: Path, *, max_cost: float | None, refresh: bool, seen: list[str]) -> tuple[dict, list[str]]:
    from monid_cli import Budget, load_endpoints

    text = issue.read_text()
    research = load_research(issue)
    today = date.today().isoformat()
    keys = {fact_key(c) for c in claims(text)}
    for key in seen:
        if key not in keys:
            raise SystemExit(f"--seen {key!r} isn't a fact in {issue.name}; use the 'domain: claim' verify prints")
        research["facts"][key] = {"ok": True, "by": "hand", "checked": today, "seen": "opened by hand"}

    todo = [u for u in sources(text) if refresh or not _cache_file(u).exists()]
    spent = 0.0
    if todo:
        cfg = load_endpoints(MONID_CONFIG)
        budget = Budget(cfg["verify_max_usd"] if max_cost is None else max_cost)
        estimate = budget.estimate(cfg["page"], len(todo))
        if cfg.get("page_free"):  # most pages read free; the cap stops paid retries one by one
            print(f"# reading {len(todo)} pages through Monid: free first, then the paid reader "
                  f"(${float(cfg['page']['price_usd']):.3f} a page) for any it can't load, "
                  f"capped at ${budget.max_usd:.3f}", file=sys.stderr)
        elif estimate > budget.max_usd:
            raise SystemExit(f"reading {len(todo)} pages costs up to ${estimate:.3f}, over the "
                             f"${budget.max_usd:.3f} cap: pass --max-cost")
        else:
            print(f"# reading {len(todo)} pages through Monid, up to ${estimate:.3f}", file=sys.stderr)
        failed = fetch_pages(todo, budget, cfg["page_free"]) if cfg.get("page_free") else {u: "" for u in todo}
        if failed:  # what the free reader couldn't load goes to the paid one, which gets past bot walls
            failed = fetch_pages(list(failed), budget, cfg["page"])
        for url, error in failed.items():
            research["pages"][url] = {"ok": False, "error": error[:200], "checked": today}
        spent = budget.spent
    for url in sources(text):
        if _cache_file(url).exists():
            research["pages"][url] = {"ok": True, "chars": len(_cache_file(url).read_text()), "checked": today}
    for c in claims(text):
        key = fact_key(c)
        if (research["facts"].get(key) or {}).get("by") == "hand":
            continue
        page = _cache_file(c["url"]).read_text() if _cache_file(c["url"]).exists() else ""
        quote = page_says(c, page)
        research["facts"][key] = {"ok": bool(quote), "by": "monid", "checked": today, "seen": quote}
    research["pages"] = {u: research["pages"][u] for u in sources(text) if u in research["pages"]}
    research["facts"] = {k: v for k, v in research["facts"].items() if k in keys}
    research["spent_usd"] = round(research.get("spent_usd", 0) + spent, 4)
    research_path(issue).parent.mkdir(parents=True, exist_ok=True)
    research_path(issue).write_text(json.dumps(research, indent=2, ensure_ascii=False) + "\n")
    return research, unverified(text, research)


def race_names() -> dict[str, str]:
    """Race name -> slug for every race on disk, longest names first, for matching search hits."""
    names = {}
    for path in (ROOT / "race-data").glob("*.json"):
        try:
            name = (json.loads(path.read_text()).get("race") or {}).get("name") or ""
        except json.JSONDecodeError:
            continue
        if len(name) >= 6:
            names[name] = path.stem
    return dict(sorted(names.items(), key=lambda kv: -len(kv[0])))


def _hit_date(raw: str):
    raw = raw.strip()
    m = re.match(r"(\d{4}-\d{2}-\d{2})", raw)
    if m:
        return date.fromisoformat(m.group(1))
    for fmt in ("%b %d, %Y", "%B %d, %Y", "%d %b %Y", "%d %B %Y"):
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    return None  # "3 days ago" and the like: keep the hit, undated


def leads(since: date, until: date, *, max_cost: float | None) -> tuple[list[dict], float]:
    """Race news from Monid web searches that falls in the window: what the database hasn't caught yet."""
    from concurrent.futures import ThreadPoolExecutor
    from monid_cli import Budget, MonidError, load_endpoints, result_rows

    cfg = load_endpoints(MONID_CONFIG)
    budget = Budget(cfg["leads_max_usd"] if max_cost is None else max_cost)
    queries = cfg["lead_queries"]
    estimate = budget.estimate(cfg["search"], len(queries))
    if estimate > budget.max_usd:
        raise SystemExit(f"{len(queries)} searches cost up to ${estimate:.2f}, over the "
                         f"${budget.max_usd:.2f} cap: pass --max-cost")
    print(f"# {len(queries)} web searches through Monid, up to ${estimate:.2f}", file=sys.stderr)

    def one(query):
        try:
            return result_rows(budget.request(cfg["search"], _window(since, until) | {"query": query}))
        except MonidError as exc:
            print(f"# search failed: {query}: {exc}", file=sys.stderr)
            return []

    names, seen, found = race_names(), set(), []
    with ThreadPoolExecutor(8) as pool:
        for rows in pool.map(one, queries):
            for row in rows:
                url = row["url"]
                if url in seen or url.startswith(SITE) or not usable_source(url):
                    continue
                seen.add(url)
                when = _hit_date(row["date"]) if row["date"] else None
                if when and not since <= when <= until:
                    continue
                blob = f"{row['title']} {row['snippet']}"
                slug = next((s for n, s in names.items()
                             if re.search(r"(?<!\w)%s(?!\w)" % re.escape(n), blob, re.I)), "")
                found.append(row | {"race": slug, "date": when.isoformat() if when else ""})
    found.sort(key=lambda r: r["date"], reverse=True)  # newest first, undated last
    found.sort(key=lambda r: not r["race"])  # races we cover first
    return found, budget.spent


def _window(since: date, until: date) -> dict:
    """Template values for a date window; day_after is for searches whose upper bound is exclusive."""
    return {"since": since.isoformat(), "until": until.isoformat(),
            "day_after": (until + timedelta(days=1)).isoformat()}


PLATFORM = {"youtube_channel": "YouTube", "youtube_search": "YouTube", "reddit_sub": "Reddit",
            "reddit_search": "Reddit", "x_search": "X", "instagram": "Instagram", "tiktok_search": "TikTok",
            "news_search": "Press"}


def _who(rec: dict) -> str:
    for key in ("channel", "author", "publisher", "subreddit", "site_name"):
        value = rec.get(key)
        if isinstance(value, dict):
            value = value.get("name") or value.get("displayName") or value.get("handle")
        if value:
            return str(value)
    return ""


def _count(value) -> int:
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


def _video_id(url: str) -> str:
    m = re.search(r"(?:v=|youtu\.be/|shorts/)([\w-]{11})", url)
    return m.group(1) if m else ""


def _transcript_text(out) -> str:
    """Timed caption lines, '[m:ss] text', so a quote can link to its moment."""
    segments = out.get("segments") if isinstance(out, dict) else None
    if not segments:
        return str((out or {}).get("text") or "") if isinstance(out, dict) else ""
    return "\n".join(f"[{int(s.get('startMs', 0)) // 60000}:{int(s.get('startMs', 0)) // 1000 % 60:02d}] "
                     f"{' '.join(str(s.get('text') or '').split())}" for s in segments)


def scan(since: date, until: date, *, max_cost: float | None, transcripts: int | None = None) -> dict:
    """What gravel people posted, watched and argued about in the window, from the sources in
    monid.json's culture block. Engagement only orders the list; it is never the story."""
    from concurrent.futures import ThreadPoolExecutor
    from monid_cli import Budget, MonidError, records

    cfg = json.loads(MONID_CONFIG.read_text()).get("culture") or {}
    endpoints, sources = cfg.get("endpoints") or {}, cfg.get("sources") or []
    if not sources:
        raise SystemExit(f"no culture sources in {MONID_CONFIG}")
    budget = Budget(cfg.get("max_usd", 0) if max_cost is None else max_cost)
    want = cfg.get("transcripts", 3) if transcripts is None else transcripts
    estimate = 0.0
    for src in sources:
        estimate += float(endpoints[src["kind"]]["price_usd"])
    if want:
        estimate += float(endpoints["youtube_transcript"]["price_usd"]) * want
    if estimate > budget.max_usd + 1e-9:
        raise SystemExit(f"{len(sources)} sources cost up to ${estimate:.4f}, over the ${budget.max_usd:.2f} "
                         "cap: pass --max-cost")
    print(f"# {len(sources)} culture sources through Monid, up to ${estimate:.2f}", file=sys.stderr)
    values = _window(since, until)

    def one(src):
        try:
            return src, records(budget.request(endpoints[src["kind"]], values | {"target": src["target"]})), ""
        except MonidError as exc:
            return src, [], f"{exc.code}: {exc.message}"[:200]

    rows, coverage, seen = [], [], set()
    with ThreadPoolExecutor(len(sources)) as pool:  # one wave: the slow social reads take ~15 s each
        for src, recs, error in pool.map(one, sources):
            match = re.compile(src["match"], re.I) if src.get("match") else None
            kept = 0
            for rec in recs:
                url = str(rec.get("url") or rec.get("link"))
                text = " ".join(str(rec.get("text") or rec.get("snippet") or "").split())
                title = " ".join(str(rec.get("title") or text).split())[:200]
                when = _hit_date(str(rec.get("postedAt") or rec.get("date") or rec.get("published_at") or ""))
                if (url in seen or url.startswith(SITE) or not usable_source(url)
                        or (when and not since <= when <= until)
                        or (match and not match.search(f"{title} {text}"))):
                    continue
                seen.add(url)
                kept += 1
                rows.append({"platform": PLATFORM[src["kind"]], "source": src["label"], "who": _who(rec),
                             "title": title, "text": text[:500], "url": url,
                             "date": when.isoformat() if when else "", "views": _count(rec.get("views")),
                             "likes": _count(rec.get("likes")), "comments": _count(rec.get("comments")),
                             "transcript": "", "_captions": bool(src.get("transcripts"))})
            coverage.append({"source": src["label"], "kind": src["kind"], "kept": kept, "error": error})
    rows.sort(key=lambda r: (r["comments"], r["likes"], r["views"]), reverse=True)

    picks = [r for r in rows if r["platform"] == "YouTube" and r["_captions"] and _video_id(r["url"])][:want]

    def caption(row):
        try:
            out = budget.request(endpoints["youtube_transcript"], values | {"target": row["url"]})
        except MonidError as exc:
            print(f"# no transcript for {row['url']}: {exc}", file=sys.stderr)
            return
        text = _transcript_text(out)
        if text:
            folder = RESEARCH_DIR / ".transcripts"  # gitignored: captions are the channel's, never published
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f"{_video_id(row['url'])}.txt"
            path.write_text(f"{row['title']}\n{row['url']}\n\n{text}\n")
            row["transcript"] = str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else str(path)

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(caption, picks))
    for row in rows:
        row.pop("_captions")
    return {**values, "spent_usd": round(budget.spent, 4), "rows": rows, "coverage": coverage}


def scan_markdown(result: dict, per_platform: int = 10) -> str:
    ok = sum(not c["error"] for c in result["coverage"])
    lines = [f"Culture scan, {result['since']} to {result['until']}: {len(result['rows'])} posts from {ok} of "
             f"{len(result['coverage'])} sources (${result['spent_usd']:.2f}). Each one needs its own link "
             "before it goes in an issue."]
    for platform in dict.fromkeys(PLATFORM.values()):
        rows = [r for r in result["rows"] if r["platform"] == platform][:per_platform]
        if not rows:
            continue
        lines += ["", f"## {platform}"]
        for r in rows:
            bits = [r["who"] or r["source"]]
            if r["date"]:
                bits.append(r["date"])
            bits += [f"{r[k]:,} {k}" for k in ("views", "likes", "comments") if r[k]]
            if r["transcript"]:
                bits.append(f"transcript `{r['transcript']}`")
            title = r["title"].replace("[", "(").replace("]", ")")
            lines.append(f"- [{title}]({r['url']}) · " + " · ".join(bits))
    failed = [c for c in result["coverage"] if c["error"]]
    if failed:
        lines += ["", "## Sources that failed"] + [f"- {c['source']}: {c['error']}" for c in failed]
    return "\n".join(lines) + "\n"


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
    v = sub.add_parser("verify", help="read every source page through Monid and check each date and distance")
    v.add_argument("issue", type=Path)
    v.add_argument("--max-cost", type=float, help="spend cap in USD (default: verify_max_usd in monid.json)")
    v.add_argument("--refresh", action="store_true", help="read pages again even if they were read before")
    v.add_argument("--seen", action="append", default=[], metavar="'DOMAIN: CLAIM'",
                   help="you opened the page and it says so; use the line verify printed")
    v.add_argument("--report", type=Path, help="also write the result as Markdown here")
    ld = sub.add_parser("leads", help="search the web through Monid for race news in the window")
    ld.add_argument("--since", type=date.fromisoformat)
    ld.add_argument("--until", type=date.fromisoformat, default=date.today())
    ld.add_argument("--max-cost", type=float, help="spend cap in USD (default: leads_max_usd in monid.json)")
    ld.add_argument("--out", type=Path, help="write the leads as JSON here")
    sc = sub.add_parser("scan", help="what gravel people posted and argued about in the window: "
                                     "YouTube, Reddit, X, Instagram, TikTok and the gravel press")
    sc.add_argument("--since", type=date.fromisoformat)
    sc.add_argument("--until", type=date.fromisoformat, default=date.today())
    sc.add_argument("--max-cost", type=float, help="spend cap in USD (default: culture.max_usd in monid.json)")
    sc.add_argument("--transcripts", type=int, help="captions to save for the top videos (default in monid.json)")
    sc.add_argument("--out", type=Path, help="write the scan as JSON here")
    args = parser.parse_args(argv)

    if args.cmd in ("verify", "leads", "scan"):
        from monid_cli import MonidError
        try:
            return {"verify": _verify, "leads": _leads, "scan": _scan}[args.cmd](args)
        except MonidError as exc:
            print(exc, file=sys.stderr)
            return 2

    if args.cmd == "html":
        text = args.issue.read_text()
        blocking = problems(text) + unverified(text, load_research(args.issue))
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


def _verify(args) -> int:
    research, missing = verify(args.issue, max_cost=args.max_cost, refresh=args.refresh, seen=args.seen)
    facts = research["facts"]
    lines = [f"Monid confirmed {sum(f['ok'] for f in facts.values())} of {len(facts)} facts on "
             f"{sum(p.get('ok', False) for p in research['pages'].values())} source pages "
             f"(${research['spent_usd']:.2f} spent on this issue)."]
    lines += [f"- {m}" for m in missing]
    report = "\n".join(lines)
    print(report)
    if args.report:
        args.report.write_text(report + "\n")
    return 1 if missing else 0


def _leads(args) -> int:
    number, since = next_window(args.until)
    since = args.since or since
    found, spent = leads(since, args.until, max_cost=args.max_cost)
    print(f"{len(found)} web leads, {since} to {args.until} (${spent:.2f}). Each needs its own source "
          "before it goes in an issue.")
    for row in found:
        tag = f" `{row['race']}`" if row["race"] else ""
        when = f" {row['date']}" if row["date"] else ""
        print(f"- [{row['title']}]({row['url']}){when}{tag}")
    if args.out:
        args.out.write_text(json.dumps({"since": since.isoformat(), "until": args.until.isoformat(),
                                        "spent_usd": spent, "leads": found}, indent=2, ensure_ascii=False) + "\n")
    return 0


def _scan(args) -> int:
    since = args.since or args.until - timedelta(days=6)
    result = scan(since, args.until, max_cost=args.max_cost, transcripts=args.transcripts)
    print(scan_markdown(result), end="")
    if args.out:
        args.out.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

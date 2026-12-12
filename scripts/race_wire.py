#!/usr/bin/env python3
"""Race wire: the homepage news ticker, built only from sourced race-database changes.

    python3 scripts/race_wire.py --out web/race-wire.json
    python3 scripts/race_wire.py --check web/race-wire.json
    python3 scripts/race_wire.py --brand roadielabs --repo ../road-race-automation --out wire.json
    python3 scripts/race_wire.py --brand xcskilabs --repo ../endure-brand-sites --out wire.json

One script for every brand's database (BRANDS: where its race files live, its rating,
its line templates). An item is one change that landed on main in the last WINDOW_DAYS days:

- a race's next date set (`vitals.date_specific`), with a page that states the date;
- a race retired, with the news or official page added alongside the change;
- results in (`results.years`), with the results page;
- a new race in the database with a rating, with its official site;
- registration opening or closing (`vitals.registration`), with the registration
  or official page;
- a published Gravel Weekly issue (`data/gravel-weekly/substack/issue-NNN.md`, Gravel God only).

Every item carries `record`: the commit, file, field and value it came from,
so `--check` (and tests/test_race_wire.py) can read the value back out of git.
No sourced change, no item: a quiet month makes a short wire, never a padded one.
Site changes (new simulators, routes on race pages, data corrections) are not
news and never become items. endure-brand-sites renders each brand's file on its
homepage (data/<brand>/race-wire.json); its daily profile sync regenerates them.
"""
from __future__ import annotations

import argparse
import html as htmllib
import json
import re
import subprocess
import sys
import unicodedata
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WINDOW_DAYS = 60
MAX_ITEMS = 20
# Per kind, so a fact-refresh week of 40 dates can't crowd out results and retirements.
KIND_CAPS = {"gone": 3, "results": 5, "gravel_weekly": 3, "new_race": 4, "date": 8, "registration": 4}
KIND_ORDER = list(KIND_CAPS)
ISSUE_DIR = "data/gravel-weekly/substack"
SUBSTACK = "https://gravelgodcycling.substack.com/"

MONTHS = ["January", "February", "March", "April", "May", "June", "July",
          "August", "September", "October", "November", "December"]
_MONTH_NUM = {m: i for i, m in enumerate(MONTHS, 1)}
_DATE_RE = re.compile(r"^(\d{4}):\s+([A-Z][a-z]+)\s+(\d{1,2})(?:\s*[-–]\s*(?:[A-Z][a-z]+\s+)?(\d{1,2}))?")
_UNSURE_RE = re.compile(r"PATTERN|ESTIMATE|PROVISIONAL|TBD|TBA|tentative|expected|likely|approx", re.I)
_GONE_RE = re.compile(r"\b(DROPPED|RETIRED|DISCONTINUED|DEFUNCT|CANCELL?ED PERMANENTLY|NO LONGER HELD)\b", re.I)
_INLINE_SOURCE = re.compile(r"CONFIRMED\s*[—-]+\s*([a-z0-9.-]+\.[a-z]{2,}(?:/[^\s;),]*)?)", re.I)
_REG_RE = re.compile(
    r"(?:\b(early|general|priority|lottery)\s+)?(?:\bregistration\s+)?\b(opens|closes)\s+(?:on\s+)?"
    r"(%s)\s+(\d{1,2}),?\s+(\d{4})" % "|".join(MONTHS), re.I)
_REG_SOURCE_RE = re.compile(r"regist|entry|entries|sign.?up|bikereg|runsignup|movemint|ticket", re.I)


@dataclass(frozen=True)
class Brand:
    key: str
    database: str        # the repo the race files are edited in, for the wire's "source"
    race_dir: str        # race files, one JSON per slug, relative to that repo
    rating_key: str
    voice: dict          # line templates in the brand's own words; every value comes from the record
    weekly: bool = False     # Gravel Weekly issues
    rated_lines: bool = True  # "Newly rated" lines; off where the site computes the score at build time


BRANDS = {
    "gravelgod": Brand("gravelgod", "wattgod/gravel-race-automation", "race-data", "gravel_god_rating", {
        "date": "{year} date set: {day}", "dates": "{year} dates set: starts {day}",
        "gone": "Retired.", "last": "Last held {month} {year}.",
        "new_race": "Newly rated: {score}/100, Tier {tier}.",
        "registration": "{who} {opens} {day}, {year}.", "reg_noun": "registration",
        "results": "{year} winners: {names}.",
    }, weekly=True),
    "roadielabs": Brand("roadielabs", "wattgod/road-race-automation", "race-data", "fondo_rating", {
        "date": "{year} edition: {day}", "dates": "{year} edition: starts {day}",
        "gone": "Retired.", "last": "Last ridden {month} {year}.",
        "new_race": "Newly rated: {score}/100, Tier {tier}.",
        "registration": "{who} {opens} {day}, {year}.", "reg_noun": "registration",
        "results": "{year} winners: {names}.",
    }),
    # XC Ski Labs' race files live in the site repo itself; its score is computed from the
    # criteria when the site builds, so a stored overall_score is not the number shown.
    "xcskilabs": Brand("xcskilabs", "wattgod/endure-brand-sites", "data/xcskilabs/races", "nordic_lab_rating", {
        "date": "{year} race day: {day}", "dates": "{year} races start {day}",
        "gone": "Retired.", "last": "Last raced {month} {year}.",
        "new_race": "Newly rated: {score}/100, Tier {tier}.",
        "registration": "{who} {open} {day}, {year}.", "reg_noun": "entries",
        "results": "{year} winners: {names}.",
    }, rated_lines=False),
}
GRAVEL = BRANDS["gravelgod"]
RACE_DIR = GRAVEL.race_dir
# A commit that adds this many race files at once is an import, not a batch of new races.
BULK_ADD = 10

# Never a source, never a link: no Strava data on the site, and no "Check X website" stubs.
BANNED_SOURCES = ("strava.com",)
# The ticker names races and people, never another training or data company.
COMPETITORS = ("TrainingPeaks", "TrainerRoad", "Strava", "WHOOP", "Garmin Connect", "Intervals.icu",
               "WKO", "FasCat", "Zwift", "Wahoo", "Today's Plan", "Final Surge", "Fuelin", "TrainHeroic")

# The filler the wire carried before (the round-2 homepage mock, Dec 11 2026): site
# changelog lines dressed up with jokes. tests/test_race_wire.py keeps every one out.
OLD_FILLER = (
    "165 of 302 dates confirmed. Start negotiating the PTO.",
    "The 2026 UEC Gravel Championships course is in the simulator. 86 mi, 7,185 ft of Ardennes.",
    "Simulator swaps the 62.6 mi course for the organizer's 2026 long course. 66 mi, 9,022 ft.",
    "Now built from the organizer's GPX, not a stranger's upload. 10,400 ft.",
    "The organizer's 2026 route is in the simulator. 63 mi out of Cambridge, NY.",
    "2027 date confirmed: Saturday, Feb 27. Iowa, in February. Pack the good gloves.",
    "We had it as a 65-mile race. It's 1,420 km, self-supported. Fixed.",
    "Listed at 3,500 ft of climbing. The organizer says 6,400. We went with the organizer.",
    "Climbing goes from 7,500 to 10,000 ft. Budget your matches.",
    "2026 course: 95.9 km, a 31 km loop ridden twice, 75% dirt. Longer than the running one.",
    "Organizer route is in: 101.8 mi, 6,400 ft. 2.2 mi longer than we had it.",
    "Stays, labelled gravel. 25 road races moved to Roadie Labs.",
    "Every edition since 2006 on one page. Even 2020, the one COVID cancelled.",
    "Life Time pulled the plug. 10,000 ft of climbing, retired.",
    "Opens the Traka World Series, Feb 5–7, 2027. 222 km over two stages.",
)
# What filler looks like: the site talking about itself, or a joke tacked on.
FILLER_PATTERNS = (
    r"simulator", r"\bgpx\b", r"\bon one page\b", r"\bin the database\b", r"\brace page\b",
    r"\bwe\b", r"\bour\b", r"\bus\b", r"\bfixed\b", r"\bPTO\b", r"\bpack the\b",
    r"\bbudget your\b", r"\bmatches\b", r"\bstranger", r"\blegend", r"\bdreams?\b", r"!",
)


# --------------------------------------------------------------------------- git

def _git(repo: Path, *args: str, check: bool = True) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=check, capture_output=True, text=True).stdout


def _blobs(repo: Path, specs: list[str]) -> dict[str, str | None]:
    """`rev:path` -> text (None when missing), read in one git process."""
    if not specs:
        return {}
    out = subprocess.run(["git", "cat-file", "--batch"], cwd=repo, input="".join(s + "\n" for s in specs).encode(),
                         capture_output=True, check=True).stdout
    found, pos = {}, 0
    for spec in specs:
        end = out.index(b"\n", pos)
        header = out[pos:end].split()
        if header[-1] == b"missing" or len(header) < 3:
            found[spec], pos = None, end + 1
            continue
        size = int(header[2])
        found[spec] = out[end + 1:end + 1 + size].decode("utf-8", "replace")
        pos = end + 1 + size + 1
    return found


def landed(repo: Path, since: date, until: date,
           race_dir: str = RACE_DIR) -> list[tuple[str, date, list[tuple[str, str]]]]:
    """First-parent commits on HEAD in the window, oldest first: (sha, day, [(status, path)])."""
    out = _git(repo, "log", "--first-parent", "--reverse", "-M", "--name-status", "--format=@@%H %cs",
               f"--since={since.isoformat()} 00:00", f"--until={until.isoformat()} 23:59:59",
               "HEAD", "--", race_dir)
    commits: list[tuple[str, date, list[tuple[str, str]]]] = []
    for line in out.splitlines():
        if line.startswith("@@"):
            sha, day = line[2:].split()
            commits.append((sha, date.fromisoformat(day), []))
        elif line.strip() and commits:
            parts = line.split("\t")
            path = parts[-1]
            if path.startswith(race_dir + "/") and "/" not in path[len(race_dir) + 1:] \
                    and path.endswith(".json") and not Path(path).name.startswith("_"):
                commits[-1][2].append((parts[0][0], path))
    return commits


def _has_parent(repo: Path, sha: str) -> bool:
    """False at a shallow clone's boundary, where every file would look new."""
    return subprocess.run(["git", "cat-file", "-e", f"{sha}^1"], cwd=repo, capture_output=True).returncode == 0


# --------------------------------------------------------------------------- facts

@dataclass
class Item:
    kind: str
    date: str            # the day the change landed on main (the issue date for Gravel Weekly)
    slug: str
    name: str
    text: str            # one plain line; the name is shown beside it
    href: str
    source_url: str      # a page that states the fact
    record: dict         # {"file", "commit", "field", "value"}
    tier: int = 4
    score: int = 0
    detail: dict = field(default_factory=dict)

    @property
    def id(self) -> str:
        return f"{self.kind}:{self.slug}"


def usable_source(url) -> bool:
    return (isinstance(url, str) and url.startswith("https://") and "." in url.split("/")[2]
            and not any(b in url.lower() for b in BANNED_SOURCES))


def parse_date(text: str):
    """(date, multi_day) for a confirmed '2027: March 7' line, else None."""
    if not text or _UNSURE_RE.search(text) or _GONE_RE.search(text):
        return None
    m = _DATE_RE.match(text.strip())
    if not m or m.group(2) not in _MONTH_NUM:
        return None
    try:
        return date(int(m.group(1)), _MONTH_NUM[m.group(2)], int(m.group(3))), bool(m.group(4))
    except ValueError:
        return None


def parse_registration(text: str):
    """(qualifier, 'opens'|'closes', date) for 'registration closes April 18, 2027', else None."""
    m = _REG_RE.search(text or "")
    if not m:
        return None
    try:
        when = date(int(m.group(5)), _MONTH_NUM[m.group(3).capitalize()], int(m.group(4)))
    except (ValueError, KeyError):
        return None
    return (m.group(1) or "").lower(), m.group(2).lower(), when


def _tier(race: dict, brand: Brand = GRAVEL) -> int:
    rating = race.get(brand.rating_key) or {}
    for key in ("tier", "display_tier"):  # the race page shows `tier`
        if isinstance(rating.get(key), int):
            return rating[key]
    return 4


def _score(race: dict, brand: Brand = GRAVEL) -> int:
    value = (race.get(brand.rating_key) or {}).get("overall_score")
    return value if isinstance(value, int) else 0


def _name(race: dict, slug: str) -> str:
    return race.get("display_name") or race.get("name") or slug


def _official(race: dict) -> str:
    vitals = race.get("vitals") or {}
    for site in ((race.get("logistics") or {}).get("official_site"), vitals.get("website"),
                 vitals.get("official_website_url"), race.get("official_site")):
        if isinstance(site, str) and usable_source(site.strip()):
            return site.strip()
    return ""


def _cited(race: dict) -> list:
    return race.get("citations") or race.get("sources") or []  # XC Ski Labs calls them sources


def _citations(race: dict) -> list[dict]:
    return [c for c in _cited(race) if isinstance(c, dict) and usable_source(c.get("url"))]


def _new_citations(old: dict, new: dict) -> list[dict]:
    seen = {(c.get("url"), c.get("label")) for c in _cited(old) if isinstance(c, dict)}
    return [c for c in _citations(new) if (c["url"], c.get("label")) not in seen]


def _host(url: str) -> str:
    host = url.split("/")[2].lower() if url.count("/") >= 2 else ""
    return host[4:] if host.startswith("www.") else host


def _bare(url: str) -> bool:
    return url.split("/", 3)[3:] in ([], [""])


def _sharpen(url: str | None, race: dict, year: int) -> str | None:
    """A bare third-party domain ('CONFIRMED — usacycling.org') is not a page that states
    the date: use the race's cited page on that site for that year, or the race's own
    official site on that host, or nothing."""
    if not url or not _bare(url):
        return url
    same = [c["url"] for c in _citations(race) if _host(c["url"]) == _host(url) and not _bare(c["url"])
            and str(year) in f"{c.get('label', '')} {c['url']}"]
    if same:
        return same[0]
    official = _official(race)
    return official if official and _host(official) == _host(url) else None


def _date_source(old: dict, new: dict, when: date, new_edition: bool) -> str | None:
    """A page that states `when`: a citation added with the date, the edition record, a
    'CONFIRMED — domain' note on the date itself, or, for a new edition's date that nothing
    marks as estimated, the official site the date was read from."""
    added = _new_citations(old, new)
    for c in added:
        if re.search(r"\bdates?\b", c.get("label", ""), re.I):
            return c["url"]
    for c in added:
        if c.get("category") == "official" and re.search(r"\b%d\b" % when.year, c.get("label", "")):
            return c["url"]
    for ed in new.get("editions") or []:
        if isinstance(ed, dict) and ed.get("date") == when.isoformat() and usable_source(ed.get("source")):
            return ed["source"]
    inline = _INLINE_SOURCE.search((new.get("vitals") or {}).get("date_specific") or "")
    if inline and usable_source("https://" + inline.group(1).rstrip(".")):
        return "https://" + inline.group(1).rstrip(".")
    # Re-checked with the date: the page the check read (Roadie Labs' weekly date re-check).
    elig, was = new.get("eligibility") or {}, old.get("eligibility") or {}
    if isinstance(elig, dict) and isinstance(was, dict) and usable_source(elig.get("source")) \
            and (elig.get("verified"), elig.get("source")) != (was.get("verified"), was.get("source")):
        return elig["source"]
    vitals = new.get("vitals") or {}
    unsure = _UNSURE_RE.search(" ".join(str(vitals.get(k) or "") for k in ("date", "date_specific", "course_status")))
    if new_edition and not unsure:
        return _official(new) or None
    return None


def _monday(d: date) -> date:
    return d - timedelta(days=d.weekday())


def _shift_phrase(old: date, new: date) -> str:
    """Compare race weekends: last year's date moved 52 weeks on keeps its weekday."""
    if new.year != old.year + 1:
        return ""
    weeks = (_monday(new) - _monday(old + timedelta(days=364))).days // 7
    if weeks == 0:
        return f"same weekend as {old.year}"
    if abs(weeks) > 4:
        return ""  # a move of months is more often an edition record to check than news to print
    return f"{abs(weeks)} week{'s' if abs(weeks) != 1 else ''} {'earlier' if weeks < 0 else 'later'} than {old.year}"


def fmt_day(d: date) -> str:
    return f"{d.strftime('%a')} {MONTHS[d.month - 1][:3]} {d.day}"


def _editions(race: dict) -> list[tuple[date, dict]]:
    """Editions that were held, by date (a cancelled or not-held year never ran)."""
    out = []
    for ed in race.get("editions") or []:
        if not isinstance(ed, dict) or str(ed.get("status") or "").lower().replace(" ", "_") in (
                "cancelled", "canceled", "not_held"):
            continue
        try:
            out.append((date.fromisoformat(str(ed.get("date"))), ed))
        except (ValueError, AttributeError):
            continue
    return sorted(out, key=lambda e: e[0])


def race_items(slug: str, old: dict | None, new: dict, sha: str, day: date, path: str,
               brand: Brand = GRAVEL) -> list[Item]:
    """The news in one race file's change at one commit."""
    items: list[Item] = []
    name, tier, score = _name(new, slug), _tier(new, brand), _score(new, brand)
    vitals = new.get("vitals") or {}
    voice = brand.voice

    def add(kind, text, source, fld, value, **detail):
        items.append(Item(kind, day.isoformat(), slug, name, text, f"/race/{slug}/", source,
                          {"file": path, "commit": sha, "field": fld, "value": value}, tier, score, detail))

    if old is None:
        site = _official(new)
        if brand.rated_lines and score > 0 and site and \
                not _GONE_RE.search(f"{new.get('status') or ''} {vitals.get('date_specific') or ''}"):
            add("new_race", voice["new_race"].format(score=score, tier=tier), site,
                f"{brand.rating_key}.overall_score", score)
        return items

    bvitals = old.get("vitals") or {}
    status_now = f"{new.get('status') or ''} {vitals.get('date_specific') or ''}"
    status_then = f"{old.get('status') or ''} {bvitals.get('date_specific') or ''}"

    # Retired. Only with the news or official page that came in with the change.
    if _GONE_RE.search(status_now) and not _GONE_RE.search(status_then):
        cites = sorted((c for c in _new_citations(old, new) if c.get("category") in ("media", "news", "official")),
                       key=lambda c: c.get("category") == "official")  # the news story before the organizer's site
        held = [d for d, _ in _editions(new) if d <= day]
        # A race that last ran years ago is a database cleanup, not news (Trans Iowa ended in 2018).
        years = [int(y) for y in re.findall(r"\b(?:19|20)\d{2}\b", vitals.get("date_specific") or "")]
        last_year = held[-1].year if held else max(years, default=None)
        if cites and (last_year is None or last_year >= day.year - 1):
            last = (" " + voice["last"].format(month=MONTHS[held[-1].month - 1], year=held[-1].year)) if held else ""
            add("gone", voice["gone"] + last, cites[0]["url"], "vitals.date_specific", vitals.get("date_specific"))
        return items

    # The next date set.
    now, then = parse_date(vitals.get("date_specific", "")), parse_date(bvitals.get("date_specific", ""))
    old_text = page_text(f"{bvitals.get('date_specific') or ''} {bvitals.get('date') or ''}")
    if now and now[0] > day and (not then or then[0] != now[0]) and not states_date(old_text, now[0]):
        when, multi = now
        # The official site backs a date only for a year past every held edition and the old value.
        years = [d.year for d, _ in _editions(new) if d < when] + ([then[0].year] if then else [])
        new_edition = bool(years) and when.year > max(years)
        src = _sharpen(_date_source(old, new, when, new_edition=new_edition), new, when.year)
        if src:
            prior = [d for d, _ in _editions(new) if d.year < when.year]
            phrase = _shift_phrase(prior[-1], when) if prior and not multi else ""
            line = voice["dates" if multi else "date"].format(year=when.year, day=fmt_day(when))
            add("date", line + (f", {phrase}" if phrase else "") + ".",
                src, "vitals.date_specific", vitals.get("date_specific"), date=when.isoformat())

    # Results, dated by the race day; build() keeps only races held inside the window.
    held_on = {str(d.year): d for d, _ in _editions(new)}
    new_years = ((new.get("results") or {}).get("years") or {})
    old_years = ((old.get("results") or {}).get("years") or {})
    for year in sorted(set(new_years) - set(old_years)):
        res = new_years.get(year) or {}
        raced = held_on.get(year)
        winners = [w for w in (res.get("winner_male"), res.get("winner_female")) if isinstance(w, str) and w.strip()]
        if raced and raced <= day and winners and usable_source(res.get("source")):
            add("results", voice["results"].format(year=year, names=" and ".join(winners)), res["source"],
                f"results.years.{year}", res, year=year, raced=raced.isoformat(), winners=winners)
            items[-1].date = raced.isoformat()

    # Registration opening or closing, while the deadline is still ahead.
    reg_now, reg_then = vitals.get("registration") or "", bvitals.get("registration") or ""
    parsed = parse_registration(reg_now)
    if parsed and reg_now != reg_then and parsed != parse_registration(reg_then) and parsed[2] > day:
        qual, verb, when = parsed
        src = next((c["url"] for c in _citations(new) if _REG_SOURCE_RE.search(f"{c.get('label', '')} {c['url']}")),
                   None) or _official(new)
        if src:
            who = f"{qual} {voice['reg_noun']}" if qual else voice["reg_noun"]
            line = voice["registration"].format(who=who[0].upper() + who[1:], opens=verb, open=verb[:-1],
                                                day=fmt_day(when), year=when.year)
            add("registration", line, src, "vitals.registration", reg_now, date=when.isoformat())
    return items


def _frontmatter(text: str) -> dict:
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    if not m:
        return {}
    meta = {}
    for line in m.group(1).splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip()
    return meta


def weekly_items(repo: Path, since: date, until: date) -> list[Item]:
    """Published Gravel Weekly issues: the headline, linked to the issue on Substack."""
    items = []
    for path in sorted((repo / ISSUE_DIR).glob("issue-*.md")):
        text = path.read_text(encoding="utf-8")
        meta = _frontmatter(text)
        url = meta.get("substack_url", "")
        if meta.get("status") != "published" or not url.startswith(SUBSTACK):
            continue
        try:
            day = date.fromisoformat(meta.get("date", ""))
        except ValueError:
            continue
        head = re.search(r"^# (.+)$", text, re.M)
        if not head or not (since <= day <= until):
            continue
        rel = path.relative_to(repo).as_posix()
        sha = _git(repo, "log", "-1", "--format=%H", "HEAD", "--", rel).strip()
        if not sha:
            continue
        headline = re.sub(r"^Gravel Weekly #\d+:\s*", "", head.group(1)).strip()
        items.append(Item("gravel_weekly", day.isoformat(), f"issue-{meta.get('issue', '')}",
                          f"Gravel Weekly #{meta.get('issue', '')}", headline, url, url,
                          {"file": rel, "commit": sha, "field": "status", "value": "published"}, 0, 100))
    return items


def _load(text: str | None) -> dict | None:
    if text is None:
        return None
    try:
        return json.loads(text).get("race") or {}
    except (json.JSONDecodeError, AttributeError):
        return None


def still_true(it: Item, current: dict | None, brand: Brand = GRAVEL) -> bool:
    """A later change can overturn an item (a date moved again, a race came back): drop it then."""
    if it.kind == "gravel_weekly":
        return True
    if current is None:
        return False
    gone = bool(_GONE_RE.search(f"{current.get('status') or ''} {(current.get('vitals') or {}).get('date_specific') or ''}"))
    if it.kind == "gone":
        return gone
    if gone:
        return False
    if it.kind == "date":
        now = parse_date((current.get("vitals") or {}).get("date_specific", ""))
        return bool(now) and now[0].isoformat() == it.detail.get("date")
    if it.kind == "registration":
        parsed = parse_registration((current.get("vitals") or {}).get("registration") or "")
        return bool(parsed) and parsed[2].isoformat() == it.detail.get("date")
    if it.kind == "results":  # a corrected winner retires the old line
        return _dig(current, it.record["field"]) == it.record["value"]
    if it.kind == "new_race":  # so does a re-score
        return _score(current, brand) == it.score and _tier(current, brand) == it.tier
    return True


def build(repo: Path = ROOT, today: date | None = None, days: int = WINDOW_DAYS,
          verify: bool = True, fetch=None, brand: Brand = GRAVEL, site_races: Path | None = None) -> list[Item]:
    today = today or date.today()
    fetch = fetch or fetch_text
    since = today - timedelta(days=days)
    commits = [c for c in landed(repo, since, today, brand.race_dir) if c[2] and _has_parent(repo, c[0])]
    specs = []
    for sha, _, changes in commits:
        for status, path in changes:
            if status != "D":
                specs += [f"{sha}^1:{path}", f"{sha}:{path}"]
    blobs = _blobs(repo, specs)
    found: dict[str, Item] = {}
    for sha, day, changes in commits:
        bulk = sum(status == "A" for status, _ in changes) >= BULK_ADD
        for status, path in changes:
            if status in ("D", "R"):
                continue  # a removal or a rename is housekeeping, not news
            if status == "A" and bulk:
                continue  # a database import: its races are not new to anyone
            new = _load(blobs.get(f"{sha}:{path}"))
            if new is None:
                continue
            old = _load(blobs.get(f"{sha}^1:{path}"))
            if old is None and status != "A":
                continue  # unreadable before: not a real addition
            for it in race_items(Path(path).stem, old, new, sha, day, path, brand):
                found[it.id] = it  # a later change of the same kind replaces an earlier one
    if brand.weekly:
        for it in weekly_items(repo, since, today):
            found[it.id] = it

    current: dict[str, dict | None] = {}
    for slug in {it.slug for it in found.values() if it.kind != "gravel_weekly"}:
        p = repo / brand.race_dir / f"{slug}.json"
        current[slug] = _load(p.read_text(encoding="utf-8")) if p.exists() else None
    kept = [it for it in found.values()
            if still_true(it, current.get(it.slug), brand) and not problems(asdict_item(it), brand=brand)
            and (site_races is None or it.kind == "gravel_weekly" or (site_races / f"{it.slug}.json").exists())
            and date.fromisoformat(it.date) >= since  # results older than the window are not news
            and not (it.kind in ("date", "registration") and date.fromisoformat(it.detail["date"]) < today)]

    def rank(i: Item) -> tuple:
        # Recent first, but a Tier 1 race from two weeks ago beats a Tier 4 race from yesterday.
        return ((today - date.fromisoformat(i.date)).days + 10 * (i.tier - 1), -i.score)

    chosen: list[Item] = []
    for kind, cap in KIND_CAPS.items():  # one line per race: results and retirements claim it first
        taken = {i.slug for i in chosen}
        pool = [i for i in sorted((i for i in kept if i.kind == kind), key=rank) if i.slug not in taken]
        picked: list[Item] = []
        while pool and len(picked) < cap:
            batch, pool = pool[:cap * 2], pool[cap * 2:]
            picked += (verified(batch, fetch) if verify else batch)[:cap - len(picked)]
        chosen += picked
    chosen.sort(key=lambda i: (i.date, -KIND_ORDER.index(i.kind), -i.score), reverse=True)
    return chosen[:MAX_ITEMS]


# --------------------------------------------------------------------------- source pages

# Month names as race sites write them (en, es, fr, it, de, nl, pt).
_MONTH_WORDS = [
    ("january", "jan", "enero", "janvier", "gennaio", "januar", "januari", "janeiro"),
    ("february", "feb", "febrero", "fevrier", "febbraio", "februar", "februari", "fevereiro"),
    ("march", "mar", "marzo", "mars", "marz", "maart", "marco"),
    ("april", "apr", "abril", "avril", "aprile"),
    ("may", "mayo", "mai", "maggio", "mei", "maio"),
    ("june", "jun", "junio", "juin", "giugno", "juni", "junho"),
    ("july", "jul", "julio", "juillet", "luglio", "juli", "julho"),
    ("august", "aug", "agosto", "aout", "augustus"),
    ("september", "sep", "sept", "septiembre", "settembre", "setembro"),
    ("october", "oct", "octubre", "octobre", "ottobre", "oktober", "outubro"),
    ("november", "nov", "noviembre", "novembre", "novembro"),
    ("december", "dec", "diciembre", "decembre", "dicembre", "dezember", "dezembro"),
]


def _plain(text: str) -> str:
    text = unicodedata.normalize("NFKD", htmllib.unescape(text))
    return re.sub(r"\s+", " ", "".join(c for c in text if not unicodedata.combining(c))).lower()


def page_text(raw_html: str) -> str:
    raw_html = re.sub(r"(?is)<script(?![^>]*ld\+json)[^>]*>.*?</script>|<style[^>]*>.*?</style>", " ", raw_html)
    return _plain(re.sub(r"<[^>]+>", " ", raw_html))


def states_date(text: str, d: date) -> bool:
    """The page names day `d`: 'May 28', '28th May', '28 de mayo', '28.05.2027', '2027-05-28', '5/28/27'."""
    months = "|".join(_MONTH_WORDS[d.month - 1])
    day, mm, yy = d.day, d.month, d.year % 100
    named = [rf"\b(?:{months})\.?\s+0?{day}(?:st|nd|rd|th)?\b",
             rf"\b0?{day}(?:st|nd|rd|th|er|º)?\.?\s+(?:de\s+|of\s+)?(?:{months})\b"]
    numeric = [rf"\b0?{day}[./-]0?{mm}[./-](?:20)?{yy}\b", rf"\b{d.year}-{mm:02d}-{day:02d}\b",
               rf"\b0?{mm}/0?{day}/(?:20)?{yy}\b"]
    if any(re.search(p, text) for p in numeric):
        return True
    for p in named:  # a month and day count only with the year close by, not last year's date
        for m in re.finditer(p, text):
            if str(d.year) in text[max(0, m.start() - 80):m.end() + 80]:
                return True
    return False


def states(item: Item, text: str) -> bool:
    """Does the source page say what the item says?"""
    text = _plain(text)
    if item.kind in ("date", "registration"):
        return states_date(text, date.fromisoformat(item.detail["date"]))
    if item.kind == "results":
        return all(_plain(n).split()[-1] in text for n in item.detail.get("winners") or [""])
    if item.kind == "gone":
        return bool(_RETIRED_RE.search(text))
    if item.kind == "new_race":
        words = [w for w in re.findall(r"[a-z0-9]{3,}", _plain(item.name.split(" by ")[0])) if w != "the"]
        return bool(words) and words[0] in text
    return True  # a Gravel Weekly issue is its own source


_RETIRED_RE = re.compile(
    r"\b(?:retir(?:e|ed|es|ing|ement)\b|final (?:edition|race|running|year|one)\b|"
    r"last (?:edition|race|running|ever)\b|cancell?ed (?:permanently|for good)\b|"
    r"permanently cancell?ed\b|no longer (?:be )?(?:held|run|take place)\b|discontinued\b|"
    r"will not return\b|(?:has|have) ended\b|farewell\b)")

_PAGES: dict[str, str | None] = {}


def fetch_text(url: str) -> str | None:
    if not usable_source(url):  # https only: never file://, ftp:// or a Strava page
        return None
    if url not in _PAGES:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; race-wire)"})
            # The scheme is checked above, so a data-derived URL can't open a local file.
            with urllib.request.urlopen(req, timeout=20) as resp:  # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected
                _PAGES[url] = page_text(resp.read(3_000_000).decode("utf-8", "replace"))
        except Exception:  # a page that won't load can't back an item
            _PAGES[url] = None
    return _PAGES[url]


def verified(items: list[Item], fetch) -> list[Item]:
    """Only the items whose source page loads and states the fact."""
    with ThreadPoolExecutor(8) as ex:
        texts = list(ex.map(lambda i: fetch(i.source_url) if i.kind != "gravel_weekly" else "", items))
    return [i for i, t in zip(items, texts) if t is not None and states(i, t)]


# --------------------------------------------------------------------------- checks

def asdict_item(it: Item) -> dict:
    d = asdict(it)
    d["id"] = it.id
    if it.kind in ("date", "registration"):
        d["until"] = it.detail["date"]  # the race day or deadline: the site drops the line after it
    for k in ("tier", "score", "detail"):
        d.pop(k, None)
    return d


def _dig(obj, dotted: str):
    for part in dotted.split("."):
        if not isinstance(obj, dict) or part not in obj:
            return KeyError
        obj = obj[part]
    return obj


def problems(item: dict, repo: Path | None = None, brand: Brand = GRAVEL) -> list[str]:
    """Why an item can't go on the wire; empty when it can."""
    out = []
    for key in ("id", "kind", "date", "name", "text", "href", "source_url", "record"):
        if not item.get(key):
            out.append(f"missing {key}")
    if out:
        return out
    if item["kind"] not in KIND_CAPS or (item["kind"] == "gravel_weekly" and not brand.weekly) \
            or (item["kind"] == "new_race" and not brand.rated_lines):
        out.append(f"unknown kind {item['kind']} for {brand.key}")
    if not usable_source(item["source_url"]):
        out.append(f"source is not a usable https page: {item['source_url']}")
    rec = item["record"]
    if not all(rec.get(k) for k in ("file", "commit", "field")) or "value" not in rec:
        out.append("record needs file, commit, field and value")
        return out
    text = item["text"]
    blob = f"{item['name']} {text}"
    for comp in COMPETITORS:
        if comp.lower() in blob.lower():
            out.append(f"names a competitor: {comp}")
    if any(f.lower() in text.lower() for f in OLD_FILLER):
        out.append(f"old filler: {text}")
    if item["kind"] != "gravel_weekly":
        for pat in FILLER_PATTERNS:
            if re.search(pat, text, re.I):
                out.append(f"reads like filler ({pat}): {text}")
        if item["href"] != f"/race/{item.get('slug')}/" or not rec["file"].startswith(brand.race_dir + "/"):
            out.append(f"a race item must link its race page and come from {brand.race_dir}/")
    elif not item["href"].startswith(SUBSTACK):
        out.append("a Gravel Weekly item must link the issue on Substack")
    try:
        sys.path.insert(0, str(ROOT / "wordpress"))
        from slop_rules import check_text
        for v in check_text(text):
            out.append(f"slop: {v['phrase']}")
    except ImportError:
        pass
    if repo is not None:
        out += record_problems(item, repo)
    return out


def record_problems(item: dict, repo: Path) -> list[str]:
    """Read the record's value back out of git at its commit."""
    rec = item["record"]
    text = _blobs(repo, [f"{rec['commit']}:{rec['file']}"]).get(f"{rec['commit']}:{rec['file']}")
    if text is None:
        return [f"no {rec['file']} at {rec['commit'][:10]}"]
    if rec["file"].endswith(".md"):
        got = _frontmatter(text).get(rec["field"])
    else:
        try:
            got = _dig(json.loads(text).get("race") or {}, rec["field"])
        except json.JSONDecodeError:
            return [f"{rec['file']} at {rec['commit'][:10]} does not parse"]
    if got != rec["value"]:
        return [f"{rec['file']} at {rec['commit'][:10]}: {rec['field']} is {got!r}, not {rec['value']!r}"]
    return []


def to_json(items: list[Item], days: int = WINDOW_DAYS, brand: Brand = GRAVEL) -> str:
    payload = {"brand": brand.key, "window_days": days, "source": brand.database,
               "items": [asdict_item(i) for i in items]}
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--brand", choices=sorted(BRANDS), default=GRAVEL.key)
    ap.add_argument("--repo", type=Path, default=ROOT, help="the brand's database checkout, with history")
    ap.add_argument("--today", type=date.fromisoformat, default=None)
    ap.add_argument("--days", type=int, default=WINDOW_DAYS)
    ap.add_argument("--out", type=Path, help="write the wire here (default: print)")
    ap.add_argument("--check", type=Path, help="check every item in this wire file against its record")
    ap.add_argument("--no-verify", action="store_true", help="skip reading each source page (offline)")
    ap.add_argument("--site-races", type=Path, help="the site's race files: a race the site doesn't publish gets no line")
    args = ap.parse_args(argv)
    repo, brand = args.repo.resolve(), BRANDS[args.brand]

    if args.check:
        wire = json.loads(args.check.read_text(encoding="utf-8"))
        bad = [f"{i.get('id')}: {p}" for i in wire.get("items", []) for p in problems(i, repo, brand)]
        print("\n".join(bad) or f"{len(wire.get('items', []))} items, every one traced to its record")
        return 1 if bad else 0

    items = build(repo, args.today, args.days, verify=not args.no_verify, brand=brand, site_races=args.site_races)
    good = []
    for it in items:  # an item that fails its record is dropped, never shown
        bad = problems(asdict_item(it), repo, brand)
        print("\n".join(f"dropped {it.id}: {p}" for p in bad), file=sys.stderr) if bad else good.append(it)
    items = good
    text = to_json(items, args.days, brand)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
    else:
        print(text, end="")
    counts: dict[str, int] = {}
    for it in items:
        counts[it.kind] = counts.get(it.kind, 0) + 1
    print(f"# {len(items)} items {counts}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""List every race fact in the 2027 guide drafts that has no source record.

The guides live in docs/drafts/guides-2027/<brand>/*.md. A race fact (date,
lottery or registration window, price, field cap, distance, rating) is written
as

    <span data-race="SLUG" data-field="FIELD" data-evidence="EVIDENCE">what the reader sees</span>

SLUG is the race's record, FIELD a dotted path inside its `race` object
(vitals.date_specific, vitals.registration, ...), and EVIDENCE the exact piece
of that field the sentence rests on. GitHub and the article shell show only
the text inside the span.

A fact is reported as unsourced when:
  * the record or field does not exist, or EVIDENCE is not in the field;
  * the visible text carries a number, month, weekday or currency that
    EVIDENCE does not;
  * a number, month or currency sits outside any span (bare years excepted,
    and the <time> element that repeats the front matter's `checked` date);
  * a table cell holds anything but sourced spans or "not in the database";
  * a race link points at a slug with no record, or a [n] marker or the
    Sources list is out of step with the spans (run --stamp).

Records: gravel is read straight from race-data/ in this repo. Road and XC
live in their own repos, so the fields the guides cite are copied to
docs/drafts/guides-2027/sources/<brand>.json with the commit they came from.

Usage:
    python3 scripts/check_guide_sources.py             # list unsourced facts; exit 1 if any
    python3 scripts/check_guide_sources.py --stamp     # rewrite [n] markers and Sources lists
    python3 scripts/check_guide_sources.py --snapshot  # recopy road/XC fields from origin/main
    python3 scripts/check_guide_sources.py --upstream  # also report drift from origin/main

--snapshot and --upstream read the sibling checkouts (ROAD_REPO, XC_REPO, by
default ~/road-race-automation and ~/xc-ski-labs) with `git show origin/main:`,
so a dirty or stale working tree there does not matter.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
GUIDE_DIR = REPO / "docs" / "drafts" / "guides-2027"
SOURCE_DIR = GUIDE_DIR / "sources"

BRANDS = {
    "gravel": {
        "site": "https://gravelgodcycling.com",
        "repo": "wattgod/gravel-race-automation",
        "checkout": None,
    },
    "road": {
        "site": "https://roadielabs.com",
        "repo": "wattgod/road-race-automation",
        "checkout": Path(os.environ.get("ROAD_REPO", Path.home() / "road-race-automation")),
    },
    "xc": {
        "site": "https://xcskilabs.com",
        "repo": "wattgod/xc-ski-labs",
        "checkout": Path(os.environ.get("XC_REPO", Path.home() / "xc-ski-labs")),
    },
}

SPAN_RE = re.compile(r'<span data-race="([^"]+)" data-field="([^"]+)" data-evidence="([^"]*)">(.*?)</span>')
TIME_RE = re.compile(r'<time datetime="([^"]+)">[^<]*</time>')
RACE_LINK_RE = re.compile(r"\[([^\]]+)\]\((https://[a-z.]+/race/([a-z0-9-]+)/)\)")
ANY_LINK_RE = re.compile(r"\[([^\]]*)\]\([^)]*\)")
MARKER_RE = re.compile(r" ?\[\d+\](?!\()")
NUMBER_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")
SOURCES_START = "<!-- sources:start -->"
SOURCES_END = "<!-- sources:end -->"

MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August",
          "September", "October", "November", "December")
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
CURRENCIES = ("$", "€", "£", "EUR", "GBP", "AUD", "CAD", "USD")
BARE_YEARS = {"2026", "2027", "2028"}
CALENDAR_RE = re.compile(r"\b(" + "|".join(MONTHS + WEEKDAYS) + r")\b")
CURRENCY_RE = re.compile(r"[$€£]|\b(?:EUR|GBP|AUD|CAD|USD)\b")
NO_RECORD_CELL_RE = re.compile(r"not in the database", re.I)
CELL_FILLER_RE = re.compile(r"^[\s,;.·/()—–-]*$")


def _numbers(text: str) -> set[str]:
    return {n.replace(",", "").rstrip(".") for n in NUMBER_RE.findall(text)}


def _field_text(value) -> str | None:
    if value is None:
        return None
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def _dig(race: dict, path: str):
    node = race
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


class Records:
    """One brand's race records, by slug: {field path: text} plus the name."""

    def __init__(self, brand: str):
        self.brand = brand
        self.snapshot = None
        if brand != "gravel":
            path = SOURCE_DIR / f"{brand}.json"
            self.snapshot = json.loads(path.read_text()) if path.exists() else {"records": {}}

    def _race(self, slug: str) -> dict | None:
        path = REPO / "race-data" / f"{slug}.json"
        if not path.exists():
            return None
        return json.loads(path.read_text()).get("race")

    def exists(self, slug: str) -> bool:
        if self.snapshot is None:
            return self._race(slug) is not None
        return slug in self.snapshot["records"]

    def field(self, slug: str, path: str) -> str | None:
        if self.snapshot is None:
            race = self._race(slug)
            return _field_text(_dig(race, path)) if race else None
        return self.snapshot["records"].get(slug, {}).get(path)

    def name(self, slug: str) -> str:
        return self.field(slug, "display_name") or self.field(slug, "name") or slug

    def where(self, slug: str) -> str:
        if self.snapshot is None:
            return f"race-data/{slug}.json"
        commit = (self.snapshot.get("commit") or "")[:8]
        return f"{BRANDS[self.brand]['repo']} race-data/{slug}.json @ {commit}"


def _front_matter(text: str) -> tuple[dict, int]:
    """(fields, number of lines the front matter takes)."""
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        return {}, 0
    meta = {}
    for i, line in enumerate(lines[1:], 1):
        if line.strip() == "---":
            return meta, i + 1
        key, _, value = line.partition(":")
        meta[key.strip()] = value.strip().strip('"')
    return {}, 0


def _body_lines(text: str):
    """(line number, line) for every line outside front matter and Sources."""
    _, skip = _front_matter(text)
    in_sources = False
    for number, line in enumerate(text.split("\n"), 1):
        if number <= skip:
            continue
        if SOURCES_START in line:
            in_sources = True
        if not in_sources:
            yield number, line
        if SOURCES_END in line:
            in_sources = False


def _evidence_in(evidence: str, value: str) -> bool:
    """EVIDENCE is in the field and does not cut a number in half."""
    start = value.find(evidence)
    while start != -1:
        end = start + len(evidence)
        before = value[start - 1] if start else ""
        after = value[end] if end < len(value) else ""
        cut_front = evidence[:1].isdigit() and before.isdigit()
        cut_back = evidence[-1:].isdigit() and after.isdigit()
        if not cut_front and not cut_back:
            return True
        start = value.find(evidence, start + 1)
    return False


def check_span(records: Records, slug: str, path: str, evidence: str, shown: str) -> list[str]:
    if not records.exists(slug):
        return [f"no record for '{slug}'"]
    value = records.field(slug, path)
    if value is None:
        return [f"{slug} has no field '{path}'"]
    if not evidence or not _evidence_in(evidence, value):
        return [f"{slug} {path} does not contain '{evidence}'"]
    problems = []
    missing = _numbers(shown) - _numbers(evidence)
    if missing:
        problems.append(f"number {sorted(missing)} not in the cited evidence '{evidence}'")
    for word in CALENDAR_RE.findall(shown):
        if word.lower() not in evidence.lower():
            problems.append(f"'{word}' not in the cited evidence '{evidence}'")
    for sign in CURRENCY_RE.findall(shown):
        if sign not in evidence:
            problems.append(f"currency '{sign}' not in the cited evidence '{evidence}'")
    return problems


def _strip_sourced(line: str, records: Records, problems: list[str], checked: str = "") -> str:
    """Remove everything that is allowed to carry a number: spans, link
    targets, race names inside race links, [n] markers, list numbering."""
    line = SPAN_RE.sub(" ", line)
    line = TIME_RE.sub(lambda m: " " if m.group(1) == checked else m.group(0), line)

    def race_link(match):
        text, _url, slug = match.groups()
        if not records.exists(slug):
            problems.append(f"race link to '{slug}', which has no record")
            return " "
        known = _numbers(records.name(slug) + " " + slug.replace("-", " ")
                         + " " + (records.field(slug, "name") or ""))
        extra = _numbers(text) - known
        if extra:
            problems.append(f"number {sorted(extra)} in the link text '{text}' is not part of the race's name")
        return " " + NUMBER_RE.sub("", text) + " "

    line = RACE_LINK_RE.sub(race_link, line)
    line = ANY_LINK_RE.sub(lambda m: " " + m.group(1) + " ", line)
    line = MARKER_RE.sub(" ", line)
    return re.sub(r"^\s*\d+\.\s", "", line)


def _table_rows(text: str):
    """(line number, cells) for table body rows; header and rule lines skipped."""
    lines = list(_body_lines(text))
    for i, (number, line) in enumerate(lines):
        if not line.lstrip().startswith("|"):
            continue
        if re.fullmatch(r"[\s|:-]+", line):
            continue
        nxt = lines[i + 1][1] if i + 1 < len(lines) else ""
        if nxt.lstrip().startswith("|") and re.fullmatch(r"[\s|:-]+", nxt):
            continue  # header
        yield number, [c.strip() for c in line.strip().strip("|").split("|")]


def check_guide(path: Path) -> tuple[list[str], int]:
    """(unsourced facts, number of sourced facts) for one guide."""
    text = path.read_text()
    meta, _ = _front_matter(text)
    brand = meta.get("brand")
    rel = path.relative_to(REPO) if path.is_relative_to(REPO) else path.name
    if brand not in BRANDS:
        return [f"{rel}: front matter needs brand: gravel | road | xc"], 0
    records = Records(brand)
    out, facts = [], 0

    for number, line in _body_lines(text):
        for slug, field, evidence, shown in SPAN_RE.findall(line):
            facts += 1
            for problem in check_span(records, slug, field, evidence, shown):
                out.append(f"{rel}:{number}: '{shown}': {problem}")
        problems: list[str] = []
        bare = _strip_sourced(line, records, problems, meta.get("checked", ""))
        for number_text in NUMBER_RE.findall(bare):
            if number_text.replace(",", "").rstrip(".") not in BARE_YEARS:
                problems.append(f"number '{number_text}' has no source span")
        for word in CALENDAR_RE.findall(bare):
            problems.append(f"'{word}' has no source span")
        for sign in CURRENCY_RE.findall(bare):
            problems.append(f"currency '{sign}' has no source span")
        out.extend(f"{rel}:{number}: {p}" for p in problems)

    for number, cells in _table_rows(text):
        slugs = {m[0] for cell in cells for m in SPAN_RE.findall(cell)}
        slugs |= {m[2] for m in RACE_LINK_RE.findall(cells[0])}
        if len(slugs) > 1:
            out.append(f"{rel}:{number}: table row cites more than one race: {sorted(slugs)}")
        for cell in cells[1:]:
            rest = MARKER_RE.sub("", SPAN_RE.sub("", cell))
            if not CELL_FILLER_RE.match(rest) and not NO_RECORD_CELL_RE.search(rest):
                out.append(f"{rel}:{number}: table cell text '{rest.strip()}' has no source span")

    if stamp(text, records) != text:
        out.append(f"{rel}: [n] markers or Sources list out of date; run --stamp")
    return out, facts


def stamp(text: str, records: Records) -> str:
    """Number the cited races in order of first use, put [n] after each run of
    facts from one race (once per table row), and rewrite the Sources list."""
    head, sep, _tail = text.partition(SOURCES_START)
    body = head if sep else text.rstrip("\n") + "\n\n"
    order: list[str] = []
    meta_lines = _front_matter(body)[1]
    lines = body.split("\n")
    for i, line in enumerate(lines):
        if i < meta_lines:
            continue
        line = MARKER_RE.sub("", line)
        spans = list(SPAN_RE.finditer(line))
        row_slugs = [m.group(3) for m in RACE_LINK_RE.finditer(line)] if line.lstrip().startswith("|") else []
        for slug in row_slugs + [m.group(1) for m in spans]:
            if slug not in order:
                order.append(slug)
        if line.lstrip().startswith("|"):
            link = RACE_LINK_RE.search(line)
            slug = link.group(3) if link else (spans[0].group(1) if spans else None)
            if slug:
                at = link.end() if link else spans[0].end()
                line = f"{line[:at]} [{order.index(slug) + 1}]{line[at:]}"
        else:
            for j in range(len(spans) - 1, -1, -1):
                slug = spans[j].group(1)
                if j + 1 < len(spans) and spans[j + 1].group(1) == slug:
                    continue  # the run's marker sits after its last span
                at = spans[j].end()
                line = f"{line[:at]} [{order.index(slug) + 1}]{line[at:]}"
        lines[i] = line
    site = BRANDS[records.brand]["site"]
    sources = [SOURCES_START, "## Sources", ""]
    sources += [f"{n}. [{records.name(slug)}]({site}/race/{slug}/), record `{records.where(slug)}`"
                for n, slug in enumerate(order, 1)]
    sources += ["", SOURCES_END, ""]
    return "\n".join(lines).rstrip("\n") + "\n\n" + "\n".join(sources)


def guides() -> list[Path]:
    return sorted(p for p in GUIDE_DIR.glob("*/*.md") if p.parent.name in BRANDS)


def _cited(brand: str) -> dict[str, set[str]]:
    cited: dict[str, set[str]] = {}
    for path in guides():
        text = path.read_text()
        if _front_matter(text)[0].get("brand") != brand:
            continue
        for _n, line in _body_lines(text):
            for slug, field, _e, _s in SPAN_RE.findall(line):
                cited.setdefault(slug, set()).add(field)
            for _t, _u, slug in RACE_LINK_RE.findall(line):
                cited.setdefault(slug, set())
    return cited


def _upstream(brand: str) -> tuple[str, dict]:
    """(origin/main commit, {slug: {field: text}}) for the cited fields."""
    checkout = BRANDS[brand]["checkout"]

    def git(*args):
        return subprocess.run(["git", "-C", str(checkout), *args], check=True,
                              capture_output=True, text=True).stdout

    commit = git("rev-parse", "origin/main").strip()
    records = {}
    for slug, fields in sorted(_cited(brand).items()):
        try:
            race = json.loads(git("show", f"origin/main:race-data/{slug}.json")).get("race") or {}
        except subprocess.CalledProcessError:
            continue
        row = {}
        for path in sorted(fields | {"name", "display_name"}):
            value = _field_text(_dig(race, path))
            if value is not None:
                row[path] = value
        records[slug] = row
    return commit, records


def snapshot() -> None:
    SOURCE_DIR.mkdir(parents=True, exist_ok=True)
    for brand in ("road", "xc"):
        commit, records = _upstream(brand)
        out = {"repo": BRANDS[brand]["repo"], "ref": "origin/main", "commit": commit, "records": records}
        (SOURCE_DIR / f"{brand}.json").write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n")
        print(f"{brand}: {len(records)} records copied from {BRANDS[brand]['repo']} @ {commit[:8]}")


def drift() -> list[str]:
    out = []
    for brand in ("road", "xc"):
        saved = Records(brand).snapshot
        commit, records = _upstream(brand)
        for slug, row in saved["records"].items():
            for path, value in row.items():
                now = records.get(slug, {}).get(path)
                if now != value:
                    out.append(f"{brand} {slug} {path}: copy says '{value}', "
                               f"{BRANDS[brand]['repo']} @ {commit[:8]} says '{now}'")
    return out


def run_check() -> tuple[list[str], int, int]:
    problems, facts, files = [], 0, 0
    for path in guides():
        found, count = check_guide(path)
        problems += found
        facts += count
        files += 1
    return problems, facts, files


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--stamp", action="store_true", help="rewrite [n] markers and Sources lists")
    ap.add_argument("--snapshot", action="store_true", help="recopy cited road/XC fields from origin/main")
    ap.add_argument("--upstream", action="store_true", help="also report drift between the copy and origin/main")
    args = ap.parse_args()

    if args.snapshot:
        snapshot()
    if args.stamp:
        for path in guides():
            brand = _front_matter(path.read_text())[0].get("brand")
            if brand in BRANDS:
                path.write_text(stamp(path.read_text(), Records(brand)))
    problems, facts, files = run_check()
    if args.upstream:
        problems += drift()
    for line in problems:
        print(line)
    print(f"{len(problems)} unsourced facts; {facts} sourced facts in {files} guides")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())

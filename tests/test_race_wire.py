"""The homepage race wire carries only sourced race news, never filler.

scripts/race_wire.py builds the ticker from race-data changes on main. These
tests fail when an item has no source record, when its record doesn't hold the
value it claims, or when a line reads like the filler the wire carried before.
"""
import json
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import race_wire as rw  # noqa: E402

TODAY = date(2026, 12, 11)


# --------------------------------------------------------------------------- a small repo

def _git(repo, *args, when="2026-12-01T12:00:00"):
    env = {"GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when, "GIT_AUTHOR_NAME": "t",
           "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
           "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "HOME": str(repo)}
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True, env=env).stdout


def _race(slug, **over):
    race = {
        "name": slug.replace("-", " ").title(), "slug": slug,
        "vitals": {"date_specific": "2026: May 2", "location": "Somewhere",
                   "registration": "2027 registration details not yet published"},
        "gravel_god_rating": {"overall_score": 70, "tier": 2},
        "logistics": {"official_site": f"https://{slug}.example.org/"},
        "editions": [{"year": 2026, "date": "2026-05-02", "source": f"https://{slug}.example.org/2026"}],
        "citations": [],
    }
    for key, value in over.items():
        race[key] = value
    return race


def _write(repo, slug, race):
    (repo / "race-data").mkdir(exist_ok=True)
    (repo / "race-data" / f"{slug}.json").write_text(json.dumps({"race": race}, indent=2))


def _commit(repo, msg, when):
    _git(repo, "add", "-A", when=when)
    _git(repo, "commit", "-q", "-m", msg, when=when)


@pytest.fixture(scope="module")
def repo(tmp_path_factory):
    r = tmp_path_factory.mktemp("db")
    _git(r, "init", "-q", "-b", "main")
    _write(r, "dated", _race("dated"))
    _write(r, "unsourced", _race("unsourced", logistics={}))
    _write(r, "done", _race("done", editions=[{"year": 2025, "date": "2025-07-12"}]))
    _write(r, "sim", _race("sim"))
    _commit(r, "seed", "2026-09-01T12:00:00")

    # A 2027 date read from the official site.
    _write(r, "dated", _race("dated", vitals={"date_specific": "2027: May 1", "location": "Somewhere",
                                              "registration": "Registration closes April 18, 2027."}))
    # A date with nothing to back it: the official site is gone and nobody cited the date.
    _write(r, "unsourced", _race("unsourced", logistics={}, vitals={"date_specific": "2027: June 5"}))
    # Retired, with the news story added alongside.
    _write(r, "done", _race("done", editions=[{"year": 2025, "date": "2025-07-12"}],
                            vitals={"date_specific": "Status: RETIRED by the organizer"},
                            citations=[{"url": "https://news.example.org/done-retired", "label": "Retired",
                                        "category": "media"}]))
    # A site change, not news: a new route on the page.
    _write(r, "sim", _race("sim", course_description={"ridewithgps_id": 123}))
    _commit(r, "data: dates and a retirement", "2026-11-20T12:00:00")

    # A new race with a rating.
    _write(r, "fresh", _race("fresh", gravel_god_rating={"overall_score": 64, "tier": 2}))
    _commit(r, "data: add fresh", "2026-12-04T12:00:00")
    return r


# --------------------------------------------------------------------------- building

def test_only_sourced_news_becomes_an_item(repo):
    items = rw.build(repo, TODAY, verify=False)
    got = {(i.kind, i.slug) for i in items}
    assert got == {("date", "dated"), ("gone", "done"), ("new_race", "fresh")}
    by = {i.slug: i for i in items}
    assert by["dated"].text == "2027 date set: Sat May 1, same weekend as 2026."
    assert by["dated"].source_url == "https://dated.example.org/"
    assert by["done"].text == "Retired. Last held July 2025."
    assert by["done"].source_url == "https://news.example.org/done-retired"
    assert by["fresh"].text == "Newly rated: 64/100, Tier 2."


def test_every_item_traces_to_its_record(repo):
    items = rw.build(repo, TODAY, verify=False)
    assert items
    for it in items:
        assert rw.problems(rw.asdict_item(it), repo) == [], it


def test_a_quiet_window_gives_an_empty_wire_not_padding(repo):
    assert rw.build(repo, date(2027, 6, 1), verify=False) == []


def test_newest_first(repo):
    dates = [i.date for i in rw.build(repo, TODAY, verify=False)]
    assert dates == sorted(dates, reverse=True)


def test_a_page_that_does_not_state_the_fact_drops_the_item(repo):
    pages = {"https://dated.example.org/": "registration opens soon",
             "https://news.example.org/done-retired": "the organizer retired the race after its final edition",
             "https://fresh.example.org/": "fresh gravel, 2027"}
    items = rw.build(repo, TODAY, verify=True, fetch=lambda url: pages.get(url))
    assert {i.slug for i in items} == {"done", "fresh"}
    pages["https://dated.example.org/"] = "Saturday, 1st May 2027"
    assert "dated" in {i.slug for i in rw.build(repo, TODAY, verify=True, fetch=lambda url: pages.get(url))}


def test_a_page_that_will_not_load_drops_the_item(repo):
    assert rw.build(repo, TODAY, verify=True, fetch=lambda url: None) == []


# --------------------------------------------------------------------------- checks

_GOOD = {}


def _good(repo):
    if repo not in _GOOD:
        _GOOD[repo] = rw.asdict_item(next(i for i in rw.build(repo, TODAY, verify=False) if i.kind == "date"))
    return dict(_GOOD[repo])


def test_an_item_without_a_source_record_fails(repo):
    item = _good(repo)
    assert any("record" in p for p in rw.problems({**item, "record": {}}, repo))
    assert any("record" in p for p in rw.problems({k: v for k, v in item.items() if k != "record"}, repo))
    assert any("source" in p for p in rw.problems({**item, "source_url": ""}, repo))


def test_a_record_that_does_not_hold_the_value_fails(repo):
    item = _good(repo)
    wrong = {**item, "record": {**item["record"], "value": "2027: July 4"}}
    assert any("not '2027: July 4'" in p for p in rw.problems(wrong, repo))
    ghost = {**item, "record": {**item["record"], "commit": "0" * 40}}
    assert any("no race-data/dated.json" in p for p in rw.problems(ghost, repo))


@pytest.mark.parametrize("line", rw.OLD_FILLER)
def test_the_old_filler_fails(repo, line):
    assert any("filler" in p for p in rw.problems({**_good(repo), "text": line}))


@pytest.mark.parametrize("line", [
    "Course is in the simulator. 86 mi.",
    "Now built from the organizer's GPX.",
    "We had it wrong. Fixed.",
    "Iowa in February. Pack the good gloves.",
    "Where legends are made and dreams die in the dust.",
    "The Super Bowl of gravel!",
])
def test_lines_that_read_like_filler_fail(repo, line):
    assert rw.problems({**_good(repo), "text": line})


def test_strava_is_never_a_source(repo):
    item = {**_good(repo), "source_url": "https://www.strava.com/segments/123"}
    assert any("source" in p for p in rw.problems(item))


def test_no_competitor_names(repo):
    item = {**_good(repo), "text": "2027 date set on TrainingPeaks."}
    assert any("competitor" in p for p in rw.problems(item))


@pytest.mark.parametrize("text,day", [
    ("ISTRA LAND 28th MAY – 06th JUNE 2027", date(2027, 5, 28)),
    ("For 2027 the event date is Saturday, February 27.", date(2027, 2, 27)),
    ("sábado 15 de mayo de 2027", date(2027, 5, 15)),
    ("startDate 2027-06-05", date(2027, 6, 5)),
    ("le 11.09.2027", date(2027, 9, 11)),
])
def test_states_date_reads_how_race_sites_write_dates(text, day):
    assert rw.states_date(rw.page_text(text), day)


def test_states_date_does_not_match_a_nearby_day():
    assert not rw.states_date(rw.page_text("May 15, 2027"), date(2027, 5, 1))


# --------------------------------------------------------------------------- the real database

def _deep_history() -> bool:
    shallow = subprocess.run(["git", "rev-parse", "--is-shallow-repository"], cwd=ROOT,
                             capture_output=True, text=True).stdout.strip()
    return shallow == "false"


@pytest.mark.skipif(not _deep_history(), reason="needs this repo's git history (CI checks out one commit)")
def test_the_real_wire_traces_every_item_and_repeats_no_tagline():
    items = rw.build(ROOT, TODAY, verify=False)
    assert items, "60 days of race-data changes produced no news at all"
    taglines = set()
    for path in (ROOT / "race-data").glob("*.json"):
        race = json.loads(path.read_text()).get("race") or {}
        for line in (race.get("tagline"), (race.get("final_verdict") or {}).get("one_liner")):
            if isinstance(line, str) and line.strip():
                taglines.add(line.strip().lower())
    for it in items:
        assert rw.problems(rw.asdict_item(it), ROOT) == [], it
        assert it.text.lower() not in taglines, f"{it.slug}: a race tagline is not news"
        assert not it.text.lower().startswith(("finish-time", "new route"))
    assert len(items) <= rw.MAX_ITEMS
    assert len({i.slug for i in items}) == len(items), "one line per race"


def test_a_published_gravel_weekly_issue_is_on_the_wire_and_a_draft_is_not(tmp_path):
    r = tmp_path / "gw"
    r.mkdir()
    _git(r, "init", "-q", "-b", "main")
    issues = r / "data" / "gravel-weekly" / "substack"
    issues.mkdir(parents=True)
    _write(r, "dated", _race("dated"))
    head = "---\nissue: {n}\ndate: 2026-12-{d}\nstatus: {s}\nsubstack_url: {u}\n---\n\n# Gravel Weekly #{n}: {h}\n\nBody.\n"
    (issues / "issue-001.md").write_text(head.format(
        n=1, d="04", s="published", u="https://gravelgodcycling.substack.com/p/gravel-weekly-1", h="A real headline"))
    (issues / "issue-002.md").write_text(head.format(n=2, d="11", s="draft", u="", h="Not out yet"))
    _commit(r, "issues", "2026-12-05T12:00:00")
    items = rw.build(r, TODAY, verify=False)
    assert [(i.kind, i.name, i.text, i.href) for i in items] == [
        ("gravel_weekly", "Gravel Weekly #1", "A real headline", "https://gravelgodcycling.substack.com/p/gravel-weekly-1")]
    assert rw.problems(rw.asdict_item(items[0]), r) == []


def test_fetch_refuses_anything_but_https():
    for url in ("file:///etc/passwd", "ftp://example.org/x", "http://example.org/", "https://www.strava.com/a"):
        assert rw.fetch_text(url) is None

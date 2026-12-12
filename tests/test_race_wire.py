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


# --------------------------------------------------------------------------- review follow-ups

DAY = date(2026, 11, 20)


def _items(old, new, day=DAY):
    return rw.race_items("r", old, new, "a" * 40, day, "race-data/r.json")


@pytest.mark.parametrize("old,new,phrase", [
    (date(2026, 6, 13), date(2027, 6, 12), "same weekend as 2026"),   # Sat -> Sat
    (date(2026, 6, 13), date(2027, 6, 13), "same weekend as 2026"),   # Sat -> Sun
    (date(2026, 6, 14), date(2027, 6, 19), "1 week later than 2026"),  # Sun -> next Sat
    (date(2026, 6, 13), date(2027, 6, 6), "1 week earlier than 2026"),  # Sat -> Sun before
    (date(2026, 5, 30), date(2027, 6, 5), "1 week later than 2026"),
    (date(2026, 9, 5), date(2027, 4, 17), ""),                          # months: check the record, don't print
])
def test_shift_phrase_compares_race_weekends(old, new, phrase):
    assert rw._shift_phrase(old, new) == phrase


def test_results_for_a_recent_edition_become_an_item():
    old = _race("r", editions=[{"year": 2026, "date": "2026-11-01"}])
    res = {"winner_male": "A Rider", "winner_female": "B Rider", "source": "https://results.example.org/2026"}
    new = _race("r", editions=old["editions"], results={"years": {"2026": res}})
    (it,) = _items(old, new)
    assert (it.kind, it.text, it.date, it.source_url) == (
        "results", "2026 winners: A Rider and B Rider.", "2026-11-01", "https://results.example.org/2026")


def test_a_corrected_winner_retires_the_old_results_line():
    old = _race("r", editions=[{"year": 2026, "date": "2026-11-01"}])
    res = {"winner_male": "A Rider", "winner_female": "B Rider", "source": "https://results.example.org/2026"}
    (it,) = _items(old, _race("r", editions=old["editions"], results={"years": {"2026": res}}))
    fixed = _race("r", editions=old["editions"], results={"years": {"2026": {**res, "winner_male": "C Rider"}}})
    assert rw.still_true(it, fixed) is False
    assert rw.still_true(it, _race("r", editions=old["editions"], results={"years": {"2026": res}})) is True


def test_a_rescored_new_race_retires_its_line():
    (it,) = _items(None, _race("r", gravel_god_rating={"overall_score": 64, "tier": 2}))
    assert rw.still_true(it, _race("r", gravel_god_rating={"overall_score": 64, "tier": 2})) is True
    assert rw.still_true(it, _race("r", gravel_god_rating={"overall_score": 58, "tier": 3})) is False


def test_registration_opening_becomes_an_item():
    old = _race("r", logistics={})
    new = _race("r", logistics={}, vitals={**old["vitals"], "registration": "Early registration opens January 12, 2027 on BikeReg"},
                citations=[{"url": "https://www.bikereg.com/r", "label": "Registration"}])
    (it,) = _items(old, new)
    assert (it.kind, it.text, it.source_url) == ("registration", "Early registration opens Tue Jan 12, 2027.",
                                                 "https://www.bikereg.com/r")


def test_a_reformatted_date_is_not_news():
    old = _race("r", vitals={"date_specific": "Saturday, May 1, 2027", "date": "May 1, 2027"})
    new = _race("r", vitals={"date_specific": "2027: May 1"})
    assert _items(old, new) == []


def test_a_date_with_no_earlier_edition_needs_more_than_the_official_site():
    old = _race("r", editions=[], vitals={"date_specific": "TBD"})
    new = _race("r", editions=[], vitals={"date_specific": "2027: May 1"})
    assert _items(old, new) == []


def test_a_cancelled_edition_is_never_last_held():
    eds = [{"year": 2025, "date": "2025-07-12"}, {"year": 2026, "date": "2026-07-11", "status": "cancelled"}]
    old = _race("r", editions=eds)
    new = _race("r", editions=eds, vitals={"date_specific": "Status: RETIRED"},
                citations=[{"url": "https://news.example.org/r", "label": "Retired", "category": "media"}])
    (it,) = _items(old, new)
    assert it.text == "Retired. Last held July 2025."


def test_retirement_news_beats_the_organizer_site():
    old = _race("r")
    new = _race("r", vitals={"date_specific": "Status: RETIRED"}, citations=[
        {"url": "https://r.example.org/home", "label": "Official", "category": "official"},
        {"url": "https://news.example.org/r-retired", "label": "Retired", "category": "media"}])
    assert _items(old, new)[0].source_url == "https://news.example.org/r-retired"


@pytest.mark.parametrize("page,ok", [
    ("the organizer retired the race", True),
    ("2025 was the final edition", True),
    ("it has been cancelled permanently", True),
    ("recommended tire pressure for the finalists", False),
    ("the race was not cancelled and has not ended", False),
])
def test_retirement_needs_a_real_retirement_phrase(page, ok):
    it = rw.Item("gone", "2026-11-06", "r", "R", "Retired.", "/race/r/", "https://x.example.org/",
                 {"file": "race-data/r.json", "commit": "a" * 40, "field": "f", "value": "v"})
    assert rw.states(it, page) is ok


def test_a_month_and_day_need_the_year_close_by():
    assert not rw.states_date(rw.page_text("Registration opens May 1. The race is June 12, 2026."), date(2027, 5, 1))
    assert rw.states_date(rw.page_text("Saturday, May 1, 2027"), date(2027, 5, 1))


def test_a_race_day_that_has_passed_leaves_the_wire(repo):
    assert "dated" not in {i.slug for i in rw.build(repo, date(2027, 5, 2), days=200, verify=False)}


def test_a_shallow_clone_does_not_turn_its_oldest_commit_into_new_races(repo, tmp_path):
    clone = tmp_path / "shallow"
    subprocess.run(["git", "clone", "-q", "--depth", "2", f"file://{repo}", str(clone)], check=True, capture_output=True)
    items = rw.build(clone, TODAY, days=400, verify=False)
    assert ("new_race", "dated") not in {(i.kind, i.slug) for i in items}
    assert {(i.kind, i.slug) for i in items} <= {(i.kind, i.slug) for i in rw.build(repo, TODAY, days=400, verify=False)}


# --------------------------------------------------------------------------- every brand

ROAD, SKI = rw.BRANDS["roadielabs"], rw.BRANDS["xcskilabs"]


def _road(slug, **over):
    race = {"name": slug.title(), "slug": slug,
            "vitals": {"date_specific": "2026: May 3", "registration": "Online"},
            "fondo_rating": {"overall_score": 64, "tier": 2},
            "logistics": {"official_site": f"https://{slug}.example.org/"},
            "eligibility": {"status": "active", "verified": "2026-11-01", "source": f"https://{slug}.example.org/"},
            "citations": []}
    race.update(over)
    return race


def _ski(slug, **over):
    race = {"name": slug.title(), "slug": slug,
            "vitals": {"date_specific": "2026: February 21", "website": f"https://{slug}.example.org"},
            "nordic_lab_rating": {"overall_score": 58, "tier": 3}}
    race.update(over)
    return race


def _write_in(repo, folder, slug, race):
    (repo / folder).mkdir(parents=True, exist_ok=True)
    (repo / folder / f"{slug}.json").write_text(json.dumps({"race": race}, indent=2))


def test_a_road_date_comes_from_the_page_the_date_check_read():
    old = _road("fondo")
    new = _road("fondo", vitals={**old["vitals"], "date_specific": "2027: May 2 (Sunday)"},
                eligibility={**old["eligibility"], "verified": "2026-12-04",
                             "source": "https://fondo.example.org/2027-edition"})
    (it,) = rw.race_items("fondo", old, new, "a" * 40, DAY, "race-data/fondo.json", ROAD)
    assert (it.text, it.source_url, it.href) == (
        "2027 edition: Sun May 2.", "https://fondo.example.org/2027-edition", "/race/fondo/")
    assert rw.problems(rw.asdict_item(it), brand=ROAD) == []


def test_a_new_road_race_names_its_own_rating():
    (it,) = rw.race_items("fondo", None, _road("fondo"), "a" * 40, DAY, "race-data/fondo.json", ROAD)
    assert (it.kind, it.text, it.record["field"]) == ("new_race", "Newly rated: 64/100, Tier 2.",
                                                      "fondo_rating.overall_score")


def test_ski_reads_its_races_from_the_site_repo_and_never_prints_a_stored_score(tmp_path):
    r = tmp_path / "site"
    r.mkdir()
    _git(r, "init", "-q", "-b", "main")
    folder = "data/xcskilabs/races"
    _write_in(r, folder, "loppet", _ski("loppet"))
    _write_in(r, "race-data", "not-ski", _race("not-ski"))  # another brand's files in the same repo
    _commit(r, "seed", "2026-09-01T12:00:00")
    _write_in(r, folder, "loppet", _ski("loppet", vitals={"date_specific": "2027: February 20",
                                                          "website": "https://loppet.example.org"}))
    _write_in(r, folder, "newcomer", _ski("newcomer"))  # a new race: ski scores are computed at build time
    _write_in(r, "race-data", "not-ski", _race("not-ski", vitals={"date_specific": "2027: May 1"}))
    _commit(r, "data: 2027 dates", "2026-12-04T12:00:00")
    items = rw.build(r, TODAY, verify=False, brand=SKI)
    assert [(i.kind, i.slug, i.text, i.source_url, i.record["file"]) for i in items] == [
        ("date", "loppet", "2027 race day: Sat Feb 20.", "https://loppet.example.org",
         "data/xcskilabs/races/loppet.json")]
    assert rw.problems(rw.asdict_item(items[0]), r, SKI) == []
    assert rw.problems(rw.asdict_item(items[0]), r, rw.GRAVEL), "a ski record is not a gravel item"


def test_an_import_commit_is_not_a_batch_of_new_races(tmp_path):
    r = tmp_path / "imp"
    r.mkdir()
    _git(r, "init", "-q", "-b", "main")
    _write(r, "dated", _race("dated"))
    _commit(r, "seed", "2026-09-01T12:00:00")
    for n in range(rw.BULK_ADD):
        _write(r, f"imported-{n}", _race(f"imported-{n}"))
    _commit(r, "import the database", "2026-11-30T12:00:00")
    _write(r, "fresh", _race("fresh"))
    _commit(r, "data: add fresh", "2026-12-04T12:00:00")
    assert [(i.kind, i.slug) for i in rw.build(r, TODAY, verify=False)] == [("new_race", "fresh")]


@pytest.mark.parametrize("brand", sorted(rw.BRANDS))
def test_every_brand_voice_passes_the_filler_and_slop_checks(brand):
    b = rw.BRANDS[brand]
    v = b.voice
    lines = [v["date"].format(year=2027, day="Sat Feb 20") + ", same weekend as 2026.",
             v["dates"].format(year=2027, day="Fri Mar 5") + ".",
             v["gone"] + " " + v["last"].format(month="July", year=2025),
             v["new_race"].format(score=64, tier=2),
             v["registration"].format(who="Early " + v["reg_noun"], opens="opens", open="open",
                                      day="Tue Jan 12", year=2027),
             v["results"].format(year=2026, names="A Rider and B Rider")]
    for line in lines:
        item = {"id": "date:r", "kind": "date", "date": "2026-12-04", "slug": "r", "name": "R", "text": line,
                "href": "/race/r/", "source_url": "https://r.example.org/",
                "record": {"file": f"{b.race_dir}/r.json", "commit": "a" * 40, "field": "f", "value": "v"}}
        assert rw.problems(item, brand=b) == [], line


def test_ski_entries_open_and_gravel_registration_opens():
    reg = "Early registration opens January 12, 2027"
    site = {"website": "https://l.example.org/entries"}
    old, new = _ski("l", vitals={**site, "registration": "TBA"}), _ski("l", vitals={**site, "registration": reg})
    (ski,) = rw.race_items("l", old, new, "a" * 40, DAY, "data/xcskilabs/races/l.json", SKI)
    assert ski.text == "Early entries open Tue Jan 12, 2027."
    gold, gnew = _race("g", logistics={}), _race("g", logistics={}, vitals={"registration": reg},
                                                 citations=[{"url": "https://reg.example.org/g", "label": "Registration"}])
    assert _items(gold, gnew)[0].text == "Early registration opens Tue Jan 12, 2027."


def test_the_wire_file_names_its_brand_and_database():
    payload = json.loads(rw.to_json([], brand=SKI))
    assert (payload["brand"], payload["source"], payload["items"]) == ("xcskilabs", "wattgod/endure-brand-sites", [])


# --------------------------------------------------------------------------- review follow-ups (brands)

def test_a_bare_retirement_is_not_old_filler():
    old = _road("fondo")
    new = _road("fondo", vitals={**old["vitals"], "date_specific": "Status: DROPPED by the organizer"},
                citations=[{"url": "https://news.example.org/fondo-ends", "label": "Ends", "category": "news"}])
    (it,) = rw.race_items("fondo", old, new, "a" * 40, DAY, "race-data/fondo.json", ROAD)
    assert it.text == "Retired."
    assert rw.problems(rw.asdict_item(it), brand=ROAD) == []


def test_an_inline_confirmed_source_beats_an_old_eligibility_page():
    old = _race("r", eligibility={"verified": "2026-01-01", "source": "https://www.bikereg.com/72398"})
    new = _race("r", vitals={**old["vitals"], "date_specific": "2027: May 1 (CONFIRMED — r.example.org/2027)"},
                eligibility={"verified": "2026-12-04", "source": "https://www.bikereg.com/72398"})
    (it,) = _items(old, new)
    assert it.source_url == "https://r.example.org/2027"


def test_a_race_the_site_does_not_publish_gets_no_line(repo, tmp_path):
    site = tmp_path / "races"
    site.mkdir()
    (site / "fresh.json").write_text("{}")
    assert {i.slug for i in rw.build(repo, TODAY, verify=False, site_races=site)} == {"fresh"}


def test_a_dated_line_carries_its_race_day_so_the_site_can_drop_it_after():
    old = _race("r")
    new = _race("r", vitals={**old["vitals"], "date_specific": "2027: May 1"})
    (it,) = _items(old, new)
    assert rw.asdict_item(it)["until"] == "2027-05-01"
    assert "until" not in rw.asdict_item(_items(None, _race("n"))[0])


def test_the_tier_is_the_one_the_race_page_shows():
    assert rw._tier(_race("r", gravel_god_rating={"overall_score": 70, "tier": 2, "display_tier": 1})) == 2


def test_a_race_that_ended_years_ago_is_not_news():
    cite = [{"url": "https://news.example.org/r", "label": "Ended", "category": "media"}]
    old = _race("r", editions=[])
    stale = _race("r", editions=[], citations=cite,
                  vitals={"date_specific": "Status: DROPPED — ended after v14 (2018); no further editions"})
    assert _items(old, stale) == []
    fresh = _race("r", editions=[], citations=cite, vitals={"date_specific": "Status: DROPPED — final edition 2025"})
    assert [i.text for i in _items(old, fresh)] == ["Retired."]

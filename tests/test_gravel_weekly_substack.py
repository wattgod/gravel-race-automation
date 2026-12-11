"""Gravel Weekly on Substack: sourced drafts from race-database history."""
import json
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import gravel_weekly as gw  # noqa: E402
from no_ai_slop import audit_no_ai_slop  # noqa: E402

ISSUES = sorted((ROOT / "data" / "gravel-weekly" / "substack").glob("issue-*.md"))


# --------------------------------------------------------------------------- a tiny race database

def race(slug, *, date_specific, tier=2, score=70, citations=(), status=None, official="https://example.org/",
         editions=(), results=None, rwgps=None):
    body = {"name": slug.replace("-", " ").title(), "slug": slug,
            "vitals": {"date_specific": date_specific, "location": "Somewhere, Kansas", "distance_mi": 100},
            "gravel_god_rating": {"display_tier": tier, "overall_score": score},
            "logistics": {"official_site": official},
            "citations": list(citations), "editions": list(editions)}
    if status:
        body["status"] = status
    if results:
        body["results"] = {"years": results}
    if rwgps:
        body["course_description"] = {"ridewithgps_id": rwgps, "map_url": f"https://ridewithgps.com/routes/{rwgps}"}
    return {"race": body}


@pytest.fixture
def repo(tmp_path, monkeypatch):
    def git(*args, when=None):
        env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.org",
                   GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.org")
        if when:
            env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = f"{when}T12:00:00"
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True, env=env)

    def write(path, data):
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(data))

    def commit(when, files):
        for path, data in files.items():
            if data is None:
                (tmp_path / path).unlink()
            else:
                write(path, data)
        git("add", "-A")
        git("commit", "-m", f"data {when}", when=when)

    git("init", "-q", "-b", "main")
    monkeypatch.setattr(gw, "ROOT", tmp_path)
    return commit


def build_history(commit):
    commit("2026-11-01", {
        "race-data/dated.json": race("dated", date_specific="2026: May 30"),
        "race-data/unsourced.json": race("unsourced", date_specific="2026: June 6", official=""),
        "race-data/stravaed.json": race("stravaed", date_specific="2026: June 13", official=""),
        "race-data/doomed.json": race("doomed", date_specific="2026: July 11", tier=1, score=90),
        "race-data/ancient.json": race("ancient", date_specific="2026: April 4"),
        "race-data/guess.json": race("guess", date_specific="2026: May 2"),
        "race-data/inline.json": race("inline", date_specific="2026: March 28"),
        "race-data/raced.json": race("raced", date_specific="2026: October 17",
                                     editions=[{"year": 2026, "date": "2026-10-17"}]),
        "data/planner/status.json": {"races": {}},
    })
    commit("2026-11-10", {
        "race-data/dated.json": race("dated", date_specific="2027: June 5", citations=[
            {"url": "https://unboundgravel.example/", "category": "official", "label": "Official site: 2027 date"}]),
        "race-data/unsourced.json": race("unsourced", date_specific="2027: June 12", official=""),
        "race-data/stravaed.json": race("stravaed", date_specific="2027: June 19", official="", citations=[
            {"url": "https://www.strava.com/routes/1", "category": "route", "label": "Strava: 2027 date"}]),
        "race-data/doomed.json": race("doomed", date_specific="Status: DROPPED", tier=1, score=90,
                                      status="DROPPED - retired November 5, 2026", citations=[
            {"url": "https://news.example/doomed-retired", "category": "media", "label": "News: retired"}]),
        "race-data/ancient.json": race("ancient", date_specific="Status: DROPPED",
                                       status="DROPPED - ended with v14 in April 2018", citations=[
            {"url": "https://blog.example/", "category": "media", "label": "Blog"}]),
        "race-data/guess.json": race("guess", date_specific="2027: May 1 (ESTIMATE from pattern)"),
        "race-data/inline.json": race("inline", date_specific="2027: March 7 (Sunday, CONFIRMED — inline.example)"),
        "race-data/raced.json": race("raced", date_specific="2026: October 17",
                                     editions=[{"year": 2026, "date": "2026-10-17"}],
                                     results={"2026": {"winner_male": "A Rider", "winner_female": "B Rider",
                                                       "source": "https://results.example/2026"},
                                              "2019": {"winner_male": "Old", "source": "https://results.example/2019"}}),
        "race-data/fresh.json": race("fresh", date_specific="2027: April 10", official="https://fresh.example/"),
        "data/planner/courses/dated.json": {"route": {"source": "https://organizer.example/2026.gpx",
                                                      "edition_year": 2026, "distance_m": 106218}},
        "data/planner/courses/doomed.json": {"route": {"source": "https://ridewithgps.com/routes/9",
                                                       "edition_year": 2025, "distance_m": 112000}},
        "data/planner/status.json": {"races": {"dated": {"status": "eligible"}, "doomed": {"status": "eligible"}}},
    })


def by_slug(items):
    return {(i.slug, i.kind): i for i in items}


# --------------------------------------------------------------------------- facts

def test_every_item_carries_a_usable_source_and_unsourced_changes_are_held(repo):
    build_history(repo)
    items, held = gw.collect(date(2026, 11, 5), date(2026, 11, 30))
    found = by_slug(items)

    assert found[("dated", "date")].fact == "2027 is Sat Jun 5, 1 week later than 2026."
    assert found[("dated", "date")].source == "https://unboundgravel.example/"
    assert found[("inline", "date")].source == "https://inline.example"
    assert found[("inline", "date")].detail["shift"] == "3 weeks earlier than 2026"
    assert found[("doomed", "gone")].source == "https://news.example/doomed-retired"
    assert found[("fresh", "new_race")].source == "https://fresh.example/"
    assert found[("dated", "simulator")].detail["organizer"] is True
    assert all(i.source.startswith("https://") for i in items)

    held_slugs = {(h["slug"], h["kind"]) for h in held}
    assert ("unsourced", "date") in held_slugs
    assert ("stravaed", "date") in held_slugs, "a Strava link never counts as a source"
    assert ("ancient", "gone") in held_slugs, "a race that ended in 2018 is not this week's news"
    assert not any(i.slug == "guess" for i in items), "estimated dates are not confirmed dates"


def test_results_count_only_for_a_recent_race_and_retired_races_get_no_simulator(repo):
    build_history(repo)
    items, _ = gw.collect(date(2026, 11, 5), date(2026, 11, 30))
    results = [i for i in items if i.kind == "results"]
    assert [(i.slug, i.detail["year"]) for i in results] == [("raced", "2026")]
    assert results[0].fact == "2026 won by A Rider and B Rider."
    assert ("doomed", "simulator") not in by_slug(items)


def test_window_is_inclusive_of_both_ends(repo):
    build_history(repo)
    items, _ = gw.collect(date(2026, 11, 10), date(2026, 11, 10))
    assert ("dated", "date") in by_slug(items)
    items, _ = gw.collect(date(2026, 11, 11), date(2026, 11, 30))
    assert items == []


def test_draft_lists_a_source_for_every_bullet_and_ends_on_the_cta(repo):
    build_history(repo)
    items, _ = gw.collect(date(2026, 11, 5), date(2026, 11, 30))
    draft = gw.render_markdown(items, number=2, issued=date(2026, 11, 30),
                               since=date(2026, 11, 5), until=date(2026, 11, 30))
    assert gw.unsourced_lines(draft) == []
    assert "strava" not in draft.lower()
    assert draft.rstrip().endswith(")")
    assert gw.CTA_TEXT in draft
    assert "utm_content=gravel_weekly_002" in draft
    blocking = gw.problems(draft)
    assert any("placeholder" in p for p in blocking), "a fresh draft is not ready until Matti writes the take"


# --------------------------------------------------------------------------- pieces

@pytest.mark.parametrize("text,expected", [
    ("2027: March 7", (date(2027, 3, 7), False)),
    ("2027: June 25-27 (CONFIRMED — sbtgrvl.com)", (date(2027, 6, 25), True)),
    ("2027: May 1 (ESTIMATE)", None),
    ("2027: August 26-27 (PROVISIONAL)", None),
    ("Status: DROPPED — retired", None),
    ("Late March annually", None),
])
def test_parse_date(text, expected):
    assert gw.parse_date(text) == expected


@pytest.mark.parametrize("old,new,phrase", [
    (date(2026, 5, 30), date(2027, 5, 29), "same weekend as 2026"),
    (date(2026, 5, 30), date(2027, 6, 5), "1 week later than 2026"),
    (date(2026, 3, 28), date(2027, 3, 7), "3 weeks earlier than 2026"),
    (date(2026, 5, 30), date(2027, 6, 1), "about the same weekend as 2026"),
    (date(2025, 5, 30), date(2027, 6, 1), ""),
])
def test_shift_phrase(old, new, phrase):
    assert gw._shift_phrase(old, new) == phrase


def test_next_issue_starts_the_day_after_the_last_window(tmp_path, monkeypatch):
    monkeypatch.setattr(gw, "ISSUE_DIR", tmp_path)
    assert gw.next_window(date(2026, 12, 17)) == (1, date(2026, 12, 11))
    (tmp_path / "issue-001.md").write_text("---\nissue: 1\nwindow: 2026-11-05..2026-12-11\nstatus: published\n---\n")
    assert gw.next_window(date(2026, 12, 17)) == (2, date(2026, 12, 12))


def test_html_splits_title_subtitle_and_body_and_keeps_links():
    text = ("---\nissue: 9\nstatus: draft\n---\n\n# Gravel Weekly #9: Mud\n\nIt rained.\n\n## Gone\n\n"
            "- [A Race](https://gravelgodcycling.com/race/a/) ended. ([news.example](https://news.example/a))\n\n"
            f"Then [{gw.CTA_TEXT}](https://endurelabs.app/sign-up)\n")
    meta, title, subtitle, body = gw.split_issue(text)
    assert (meta["issue"], title, subtitle) == ("9", "Gravel Weekly #9: Mud", "It rained.")
    page = gw.render_html(text)
    assert '<div id="title" class="title">Gravel Weekly #9: Mud</div>' in page
    assert '<a href="https://news.example/a">news.example</a>' in page
    assert page.count("data-copy=") == 3
    assert gw.problems(text) == []


# --------------------------------------------------------------------------- the issues themselves

@pytest.mark.parametrize("path", ISSUES, ids=[p.name for p in ISSUES])
def test_saved_issue_is_ready_for_substack(path):
    text = path.read_text()
    assert gw.problems(text) == []
    meta, title, subtitle, body = gw.split_issue(text)
    assert path.name == f"issue-{int(meta['issue']):03d}.md"
    assert title.startswith(f"Gravel Weekly #{int(meta['issue'])}:")
    since, _, until = meta["window"].partition("..")
    assert date.fromisoformat(since) <= date.fromisoformat(until)
    assert f"utm_content=gravel_weekly_{int(meta['issue']):03d}" in body


@pytest.mark.parametrize("path", ISSUES, ids=[p.name for p in ISSUES])
def test_saved_issue_prose_passes_the_slop_audit(path):
    _, title, subtitle, body = gw.split_issue(path.read_text())
    prose = gw._INLINE_LINK.sub(lambda m: m.group(1), body)
    audit = audit_no_ai_slop({"title": title, "subtitle": subtitle, "body": prose})
    assert audit["verdict"] == "pass", audit["findings"]


def test_windows_do_not_overlap_or_leave_gaps():
    windows = []
    for path in ISSUES:
        meta, *_ = gw.split_issue(path.read_text())
        since, _, until = meta["window"].partition("..")
        windows.append((date.fromisoformat(since), date.fromisoformat(until)))
    for (_, end), (start, _) in zip(windows, windows[1:]):
        assert (start - end).days == 1


def test_weekly_workflow_drafts_but_cannot_publish():
    workflow = (ROOT / ".github" / "workflows" / "gravel-weekly-substack-draft.yml").read_text()
    assert 'cron: "0 15 * * 4"' in workflow
    assert "fetch-depth: 0" in workflow, "the draft is a diff of git history"
    assert "scripts/gravel_weekly.py draft" in workflow
    assert "contents: write" not in workflow
    for forbidden in ("git push", "git commit", "send_gravel_weekly", "push_wordpress", "substack.com"):
        assert forbidden not in workflow

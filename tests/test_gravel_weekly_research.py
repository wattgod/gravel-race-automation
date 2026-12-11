"""Gravel Weekly research through Monid: every fact checked against its source page."""
import json
import stat
import sys
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import gravel_weekly as gw  # noqa: E402
import monid_cli  # noqa: E402

FAKE = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
log = os.environ["FAKE_MONID_LOG"]
with open(log, "a") as f:
    f.write(json.dumps(args) + "\n")
reply = json.load(open(os.environ["FAKE_MONID_REPLY"]))
if args[0] != "run":
    print(json.dumps(reply.get(args[0], {})))
    sys.exit(0)
endpoint = args[args.index("-e") + 1]
body = json.loads(args[args.index("-i") + 1])
if "error" in reply:
    print(json.dumps({"error": reply["error"]}))
    sys.exit(1)
if endpoint == "/page":
    text = reply["pages"].get(body["url"])
    out = {"status": "COMPLETED", "runId": "r", "cost": {"value": reply.get("charge", 0.01)},
           "output": {"markdown": text or ""}}
    if text is None:
        out = {"status": "FAILED", "reason": "404", "cost": {"value": 0}}
else:
    out = {"status": reply.get("status", "COMPLETED"), "runId": "s", "cost": {"value": reply.get("charge", 0.01)},
           "output": {"results": reply["search"].get(body["query"], [])}}
print(json.dumps(out))
'''


@pytest.fixture
def monid(tmp_path, monkeypatch):
    """A fake monid CLI on MONID_BIN; returns (set_reply, calls)."""
    binary = tmp_path / "monid"
    binary.write_text(FAKE)
    binary.chmod(binary.stat().st_mode | stat.S_IEXEC)
    log, reply = tmp_path / "calls.log", tmp_path / "reply.json"
    monkeypatch.setenv("MONID_BIN", str(binary))
    monkeypatch.setenv("FAKE_MONID_LOG", str(log))
    monkeypatch.setenv("FAKE_MONID_REPLY", str(reply))
    reply.write_text("{}")

    def set_reply(**data):
        reply.write_text(json.dumps(data))

    def calls():
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    return set_reply, calls


@pytest.fixture
def desk(tmp_path, monkeypatch):
    """Issue, research and config paths in a temp dir; returns a writer for one issue."""
    monkeypatch.setattr(gw, "ISSUE_DIR", tmp_path / "substack")
    monkeypatch.setattr(gw, "RESEARCH_DIR", tmp_path / "substack" / "research")
    monkeypatch.setattr(gw, "PAGE_CACHE", tmp_path / "substack" / "research" / ".pages")
    config = tmp_path / "monid.json"
    config.write_text(json.dumps({
        "page": {"provider": "fake", "endpoint": "/page", "body": {"url": "{url}"}, "price_usd": 0.01},
        "search": {"provider": "fake", "endpoint": "/search", "body": {"query": "{query}"}, "price_usd": 0.01},
        "verify_max_usd": 1.0, "leads_max_usd": 1.0, "lead_queries": ["gravel race cancelled"]}))
    monkeypatch.setattr(gw, "MONID_CONFIG", config)

    def write(body: str) -> Path:
        path = tmp_path / "substack" / "issue-009.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("---\nissue: 9\ndate: 2026-12-18\nwindow: 2026-12-12..2026-12-18\nstatus: draft\n"
                        "substack_url:\n---\n\n# Gravel Weekly #9: Test\n\nA line.\n\n" + body)
        return path

    return write


def one_claim(fact: str) -> dict:
    found = gw.claims(f"# T\n\nsub\n\n- Race: {fact}. ([x.org](https://x.org/))\n")
    assert len(found) == 1, found
    return found[0]


@pytest.mark.parametrize("fact,page", [
    ("Sat Feb 27", "For 2027 the event date is Saturday, February 27."),
    ("Sun Feb 28", "Sunday 28th February, 2027"),
    ("Sun Mar 7", "7 MAR 2027 Domingo"),
    ("Sep 5", "GRANADA / ALMERIA, SPAIN 05.SEP.2027"),
    ("Feb 5–7", "SANTA VALL (Spain) 5-7 february 2027"),
    ("Jun 25–27", "STEAMBOAT SPRINGS, CO June 25-27, 2027"),
    ("Oct 16", "100M \\| 50M **OCT 16, 2027** [LEARN MORE]"),
    ("Feb 5–7", "[SANTA VALL (Spain)\\\n    \\\n    _5-7 february 2027_](https://www.santavall.com/)"),
    ("Sep 11", "THE RIVER (Belgium)\\\n    _11 september_](https://therivergravel.com/)"),
    ("Sep 17–18", "Montana: September 17 - 18, 2027"),
    ("Aug 28", "race day 2027-08-28"),
    ("800 km", "THE WILDEST GRAVEL CHALLENGE 800km +16.000m"),
    ("16,000 m of climbing", "800km +16.000m across"),
    ("99 km", "Distance 99.1 km"),
    ("99 km", "61.6 mi, 4,500 ft"),
    ("87 miles", "from the 29-mile Ascent to the 87-mile Summit"),
    ("nearly 11,000 ft of climbing", "packs nearly 11,000 feet of climbing"),
    ("130 km", "on a 130km (80.5-mile) alpine route"),
    ("3,800 m", "adding up to 3,800 metres (12,400 feet) of climbing"),
])
def test_page_says_reads_dates_and_distances_the_ways_sites_write_them(fact, page):
    assert gw.page_says(one_claim(fact), page)


@pytest.mark.parametrize("fact,page", [
    ("May 1", "Saturday, May 10, 2027"),
    ("Feb 27", "Sunday, February 28, 2027"),
    ("106 km", "the 97km gravel"),
    ("16,000 m", "16,000 ft of climbing"),
])
def test_page_says_nothing_when_the_page_states_something_else(fact, page):
    assert gw.page_says(one_claim(fact), page) == ""


def test_each_fact_ties_to_the_citation_after_it_and_urls_are_not_read_as_facts():
    text = ("# T\n\nsub\n\n"
            "- [Race](https://gravelgodcycling.com/race/r/) retired on Nov 5 ([news](https://news.example/a)). "
            "Last held July 12, 2025 ([results](https://results.example/b)).\n"
            "- [Otway](https://gravelgodcycling.com/race/o/): Feb 28. ([site](https://o.example/97km-gravel/))\n"
            "- [Houffa](https://gravelgodcycling.com/race/h/): 143 km. ([GPX](https://h.example/route.gpx))\n"
            "- 118 races locked a date since Nov 5 in the [database](https://gravelgodcycling.com/gravel-races/).\n")
    found = {c["claim"]: c["url"] for c in gw.claims(text)}
    assert found == {"Nov 5": "https://news.example/a", "July 12, 2025": "https://results.example/b",
                     "Feb 28": "https://o.example/97km-gravel/"}
    assert gw.sources(text) == ["https://news.example/a", "https://results.example/b",
                                "https://o.example/97km-gravel/", "https://h.example/route.gpx"]


def test_verify_reads_each_source_once_and_records_what_it_saw(monid, desk):
    set_reply, calls = monid
    issue = desk("- [A](https://gravelgodcycling.com/race/a/): Sat Feb 27, 100 km. ([a.org](https://a.org/))\n"
                 "- [B](https://gravelgodcycling.com/race/b/): Jun 5. ([b.org](https://b.org/))\n")
    set_reply(pages={"https://a.org/": "Saturday, February 27, 2027. 100km of gravel.",
                     "https://b.org/": "Future dates: June 6, 2027"})

    research, missing = gw.verify(issue, max_cost=None, refresh=False, seen=[])
    assert len(calls()) == 2
    assert research["facts"]["a.org: Feb 27"]["seen"].startswith("Saturday, February 27")
    assert missing == ["not on its source page: b.org: Jun 5"]
    assert research["spent_usd"] == 0.02

    _, missing = gw.verify(issue, max_cost=None, refresh=False, seen=["b.org: Jun 5"])
    assert len(calls()) == 2, "pages already read are not paid for twice"
    assert missing == []
    assert gw.load_research(issue)["facts"]["b.org: Jun 5"]["by"] == "hand"
    assert gw.unverified(issue.read_text(), gw.load_research(issue)) == []


def test_a_source_that_fails_to_load_blocks_the_issue(monid, desk):
    set_reply, _ = monid
    issue = desk("- [A](https://gravelgodcycling.com/race/a/): Sat Feb 27. ([a.org](https://a.org/gone))\n")
    set_reply(pages={})
    _, missing = gw.verify(issue, max_cost=None, refresh=False, seen=[])
    assert "source didn't load: https://a.org/gone" in missing
    assert "not on its source page: a.org: Feb 27" in missing


def test_a_page_that_answers_404_counts_as_not_loaded(monid, desk, monkeypatch):
    set_reply, _ = monid
    issue = desk("- [A](https://gravelgodcycling.com/race/a/): Feb 27. ([a.org](https://a.org/))\n")
    set_reply(pages={"https://a.org/": "Not found. Try February 27."})
    monkeypatch.setattr(monid_cli, "all_text", lambda output: "Not found. Try February 27.")
    monkeypatch.setattr(monid_cli, "http_status", lambda output: 404)
    _, missing = gw.verify(issue, max_cost=None, refresh=False, seen=[])
    assert "source didn't load: https://a.org/" in missing
    assert gw.load_research(issue)["pages"]["https://a.org/"]["error"] == "the page answered HTTP 404"


def test_charge_reads_monids_micro_dollar_billing():
    run = {"status": "COMPLETED", "billing": {"reportedCost": {"currency": "USD", "value": 1000, "unit": "MICRO_DOLLAR"}}}
    assert monid_cli.charged_usd(run, 0.5) == 0.001
    assert monid_cli.charged_usd({"cost": {"value": 0.2}}, 0.5) == 0.2
    assert monid_cli.charged_usd({"status": "COMPLETED"}, 0.5) == 0.5


def test_http_status_and_search_dates_come_out_of_nested_output():
    assert monid_cli.http_status({"data": {"markdown": "x", "metadata": {"statusCode": 403}}}) == 403
    assert monid_cli.http_status({"markdown": "x"}) == 0
    rows = monid_cli.result_rows({"results": [{"title": "T", "url": "https://n.example/a",
                                               "snippet": "s", "published_at": "2026-12-03T10:00:00Z"}]})
    assert rows == [{"url": "https://n.example/a", "title": "T", "snippet": "s", "date": "2026-12-03T10:00:00Z"}]
    assert gw._hit_date(rows[0]["date"]) == date(2026, 12, 3)


def test_verify_wont_start_when_the_pages_cost_more_than_the_cap(monid, desk):
    set_reply, calls = monid
    issue = desk("- [A](https://gravelgodcycling.com/race/a/): Feb 27. ([a.org](https://a.org/))\n"
                 "- [B](https://gravelgodcycling.com/race/b/): Jun 5. ([b.org](https://b.org/))\n")
    set_reply(pages={})
    with pytest.raises(SystemExit, match="over the \\$0.01 cap"):
        gw.verify(issue, max_cost=0.01, refresh=False, seen=[])
    assert calls() == []


def test_seen_must_name_a_fact_in_the_issue(monid, desk):
    issue = desk("- [A](https://gravelgodcycling.com/race/a/): Feb 27. ([a.org](https://a.org/))\n")
    with pytest.raises(SystemExit, match="isn't a fact"):
        gw.verify(issue, max_cost=None, refresh=False, seen=["a.org: Feb 28"])


def test_budget_settles_to_what_monid_charged_and_stops_at_the_cap(monid):
    set_reply, calls = monid
    set_reply(search={"q": []}, charge=0.4)
    budget = monid_cli.Budget(1.0)
    endpoint = {"provider": "fake", "endpoint": "/search", "price_usd": 0.3}
    budget.run(endpoint, {"query": "q"})
    budget.run(endpoint, {"query": "q"})
    assert budget.spent == pytest.approx(0.8)
    with pytest.raises(monid_cli.MonidError) as err:
        budget.run(endpoint, {"query": "q"})
    assert err.value.code == "OVER_BUDGET"
    assert len(calls()) == 2


def test_monid_errors_and_blocked_runs_surface_by_code(monid):
    set_reply, _ = monid
    endpoint = {"provider": "fake", "endpoint": "/search", "price_usd": 0.1}
    set_reply(error={"code": "AUTH_FAILED", "message": "No active API key."})
    with pytest.raises(monid_cli.MonidError) as err:
        monid_cli.Budget(1).run(endpoint, {"query": "q"})
    assert err.value.code == "AUTH_FAILED"
    set_reply(search={}, status="BLOCKED")
    with pytest.raises(monid_cli.MonidError) as err:
        monid_cli.Budget(1).run(endpoint, {"query": "q"})
    assert err.value.code == "BLOCKED"


def test_missing_cli_and_unset_endpoints_say_what_to_do(monkeypatch, tmp_path):
    monkeypatch.setenv("MONID_BIN", str(tmp_path / "no-such-monid"))
    with pytest.raises(monid_cli.MonidError, match="npm install -g @monid-ai/cli@"):
        monid_cli.call("balance")
    cfg = tmp_path / "monid.json"
    cfg.write_text(json.dumps({"search": {"provider": "", "price_usd": None}, "page": {}}))
    with pytest.raises(monid_cli.MonidError, match="no Monid search endpoint"):
        monid_cli.load_endpoints(cfg)


def test_leads_keep_window_news_tag_our_races_and_drop_strava(monid, desk, monkeypatch):
    set_reply, _ = monid
    monkeypatch.setattr(gw, "race_names", lambda: {"Unbound Gravel": "unbound-200", "NED Gravel": "ned-gravel"})
    set_reply(search={"gravel race cancelled": [
        {"url": "https://news.example/unbound", "title": "Unbound Gravel moves its date", "date": "2026-12-14"},
        {"url": "https://news.example/old", "title": "Unbound Gravel 2025 recap", "date": "2026-10-01"},
        {"url": "https://www.strava.com/clubs/x", "title": "Club ride", "date": "2026-12-14"},
        {"url": "https://gravelgodcycling.com/race/x/", "title": "Our page", "date": "2026-12-14"},
        {"url": "https://news.example/new-race", "title": "A new race in Ohio", "date": "2 days ago"},
        {"url": "https://news.example/uci", "title": "The UCI announced gravel dates", "date": "2026-12-13"},
    ]})
    found, spent = gw.leads(date(2026, 12, 12), date(2026, 12, 18), max_cost=None)
    assert [(r["url"], r["race"]) for r in found] == [("https://news.example/unbound", "unbound-200"),
                                                    ("https://news.example/uci", ""),
                                                    ("https://news.example/new-race", "")]
    assert spent == 0.01


@pytest.mark.parametrize("path", sorted((ROOT / "data" / "gravel-weekly" / "substack").glob("issue-*.md")),
                         ids=lambda p: p.name)
def test_an_approved_issue_has_every_fact_confirmed(path):
    meta, *_ = gw.split_issue(path.read_text())
    if meta.get("status") in ("approved", "published"):
        assert gw.unverified(path.read_text(), gw.load_research(path)) == []


def test_monid_config_is_complete():
    cfg = json.loads((ROOT / "data" / "gravel-weekly" / "monid.json").read_text())
    assert set(cfg) >= {"page", "search", "verify_max_usd", "leads_max_usd", "lead_queries"}
    assert monid_cli.CLI_VERSION in cfg["cli"]
    for name in ("page", "search"):
        assert "{url}" in json.dumps(cfg[name]["body"]) or "{query}" in json.dumps(cfg[name]["body"])


def test_weekly_workflow_researches_with_the_pinned_cli_and_never_prints_the_key():
    workflow = (ROOT / ".github" / "workflows" / "gravel-weekly-substack-draft.yml").read_text()
    assert f"npm install -g @monid-ai/cli@{monid_cli.CLI_VERSION}" in workflow
    assert "secrets.MONID_API_KEY" in workflow
    assert "scripts/gravel_weekly.py verify" in workflow and "scripts/gravel_weekly.py leads" in workflow
    for leak in ("echo $MONID_API_KEY", 'echo "$MONID_API_KEY', "set -x"):
        assert leak not in workflow

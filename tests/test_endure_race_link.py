"""Secondary "train in Endure" link on race pages (spec G-A)."""
import json
import sys
from datetime import date
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "wordpress"))

import endure_offer as offer  # noqa: E402
from generate_neo_brutalist import generate_page, normalize_race_data  # noqa: E402

TODAY = date(2026, 11, 1)


def _race(slug):
    return json.loads((ROOT / "race-data" / f"{slug}.json").read_text())["race"]


def test_link_carries_exactly_the_params_endure_reads():
    url = urlparse(offer.endure_plan_url(_race("unbound-200"), TODAY))
    assert (url.scheme, url.netloc, url.path) == ("https", "endurelabs.app", "/sign-up")
    q = {k: v[0] for k, v in parse_qs(url.query).items()}
    assert q == {
        "race": "unbound-200",
        "race_name": _race("unbound-200")["name"],
        "race_date": "2027-06-05",
        "distance_mi": "200",
        "elevation_ft": "11000",
        "discipline": "gravel",
        "utm_source": "gravel-god",
        "utm_medium": "race-page",
        "utm_campaign": "endure_plan",
    }


def test_every_listed_race_builds_a_valid_link_and_is_in_the_2_year_window():
    assert 10 <= len(offer.ENDURE_PLAN_RACES) <= 20
    for slug in offer.ENDURE_PLAN_RACES:
        url = offer.endure_plan_url(_race(slug), TODAY)
        assert url, slug
        when = date.fromisoformat(parse_qs(urlparse(url).query)["race_date"][0])
        assert TODAY < when <= date(2028, 10, 31), slug


def test_no_link_for_unlisted_races_unsure_dates_or_past_dates():
    # Dynamic rollout: active races beyond the original 15-race allowlist now get links.
    assert offer.endure_plan_url(_race("leadville-100"), TODAY)
    assert offer.endure_plan_url(_race("bighorn-gravel"), TODAY)
    assert offer.is_endure_primary(_race("bighorn-gravel"), TODAY)
    r = _race("unbound-200")
    for text in ["2027: TBD", "2027: June 5 (PATTERN ESTIMATE)", "2027: June 5-7", "June 5", "2027: Feb 30", "2026: June 5"]:
        r2 = {**r, "vitals": {**r["vitals"], "date_specific": text}}
        assert offer.endure_plan_url(r2, TODAY) is None, text
    assert offer.endure_plan_url(r, date(2027, 6, 5)) is None  # race day itself
    for key in ("distance_mi", "elevation_ft"):
        r3 = {**r, "vitals": {**r["vitals"], key: None}}
        assert offer.endure_plan_url(r3, TODAY) is None, key
    # Suppressed races never get a race-specific Endure handoff link.
    assert offer.endure_plan_url({**r, "taking_a_break": {"label": "Paused"}}, TODAY) is None
    assert offer.endure_plan_url({**r, "vitals": {**r["vitals"], "course_status": "source_blocked"}}, TODAY) is None
    assert offer.endure_plan_url({**r, "race_plan_eligible": False}, TODAY) is None


def test_beta_race_page_uses_primary_endure_cta_with_one_plan_ask():
    """Course Dossier (mock 6, #675): eligible race pages carry one primary Endure
    CTA and no retired secondary cross-sell link."""
    for slug in ("the-gralloch", "mid-south", "low-gap-grasshopper", "huffmaster-grasshopper", "bighorn-gravel"):
        html = generate_page(normalize_race_data({"race": _race(slug)}), [])
        assert 'data-cta="approved_endure_plan"' in html, slug
        assert f"race={slug}" in html, slug
        assert offer.ENDURE_RACE_CTA in html, slug
        assert 'data-cta="endure_plan"' not in html, slug
        assert "Or train in Endure" not in html, slug


def test_page_without_listing_has_no_endure_link():
    # Active race without a confirmed future date now routes to generic Endure Labs signup ($24/mo).
    undated = _race("leadville-100")
    undated = {**undated, "vitals": {**undated["vitals"], "date_specific": "2027: TBD"}}
    html = generate_page(normalize_race_data({"race": undated}), [])
    assert 'data-cta="approved_endure_plan"' in html
    assert 'data-cta="approved_custom_plan"' not in html
    assert "https://endurelabs.app/sign-up?" in html
    assert "$49.99" not in html


def test_listed_races_still_get_a_link_from_normalized_page_data():
    for slug in offer.ENDURE_PLAN_RACES:
        rd = normalize_race_data({"race": _race(slug)})
        assert offer.endure_plan_url(rd, TODAY), slug


def test_unbound_100_primary_link_carries_the_confirmed_race():
    race = _race("unbound-100")
    query = parse_qs(urlparse(offer.endure_plan_url(race, TODAY)).query)
    assert query["race"] == ["unbound-100"]
    assert query["race_date"] == ["2027-06-05"]
    assert query["distance_mi"] == ["103"]
    assert query["elevation_ft"] == ["4373"]
    html = generate_page(normalize_race_data({"race": race}), [])
    assert "race=unbound-100" in html
    assert offer.ENDURE_RACE_CTA in html

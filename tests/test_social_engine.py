"""Tests for scripts/social_engine.py (multi-brand social engine)."""

from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path

import pytest
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import social_engine as se  # noqa: E402


BANNED_COMPETITORS = (
    "TrainingPeaks",
    "TrainerRoad",
    "Strava",
    "WHOOP",
    "Whoop",
    "Garmin Connect",
    "Intervals.icu",
    "WKO",
    "FasCat",
)


def test_all_four_brands_configured():
    assert set(se.BRANDS.keys()) == {"gravel", "road", "xcski", "endure"}
    assert se.BRANDS["gravel"]["criteria_count"] == 14
    assert se.BRANDS["road"]["criteria_count"] == 15
    assert se.BRANDS["xcski"]["criteria_count"] == 14
    assert se.BRANDS["xcski"]["units"] == "metric"
    assert se.BRANDS["endure"]["site"] == "https://endurelabs.app"


def test_bundled_ttf_fonts_load():
    assert (se.FONT_DIR / "SourceSerif4-Variable.ttf").exists()
    assert (se.FONT_DIR / "SometypeMono-Bold.ttf").exists()
    serif = se._font(False, 48)
    mono = se._font(True, 32)
    assert isinstance(serif, se.ImageFont.FreeTypeFont)
    assert isinstance(mono, se.ImageFont.FreeTypeFont)


def test_platform_specific_utms_and_annual_interval():
    u_x = se.utm_url("https://gravelgodcycling.com/race/unbound-200/", "x", "db_countdown")
    u_sub = se.utm_url("https://gravelgodcycling.com/race/unbound-200/", "substack_notes", "db_countdown")
    assert "utm_source=x" in u_x
    assert "utm_medium=organic" in u_x
    assert "utm_campaign=db_countdown" in u_x
    assert "utm_source=substack_notes" in u_sub

    links = se.funnel_links("gravel", "unbound-200", "db_countdown")
    assert "interval=year" in links["endure_annual"]
    assert "endurelabs.app/second-opinion" in links["second_opinion"]
    assert "/race/unbound-200/prep-kit/" in links["prep_kit"]
    assert "/coaching/" in links["coaching"]


def test_gravel_race_card_and_riders_say_render(tmp_path: Path):
    race = se.load_race("unbound-200", "gravel", today=date(2026, 12, 2))
    assert race is not None
    assert race["score"] is not None

    card = se.render_card(race, "gravel", "score", out_dir=tmp_path)
    assert card.exists()
    with Image.open(card) as im:
        assert im.size == (se.W, se.H)

    rs_card = se.render_riders_say_card(race, "gravel", out_dir=tmp_path)
    assert rs_card is not None and rs_card.exists()
    with Image.open(rs_card) as im:
        assert im.size == (se.W, se.H)

    texts = se.post_text(race, "gravel", "riders_say")
    assert "utm_source=x" in texts["x"]
    assert "utm_source=substack_notes" in texts["substack_note"]
    assert "Unbound" in texts["instagram_caption"]


def test_rankings_carousel_generates_two_slides(tmp_path: Path):
    slides, picks = se.render_rankings_carousel("gravel", mode="bottom", limit=5, out_dir=tmp_path)
    assert len(slides) == 2
    assert len(picks) == 5
    scores = [p["score"] for p in picks]
    assert scores == sorted(scores)
    for s in slides:
        with Image.open(s) as im:
            assert im.size == (se.W, se.H)

    texts = se.rankings_post_text("gravel", "bottom", picks)
    assert "utm_source=x" in texts["x"]
    assert "Swipe" in texts["instagram_caption"]


def test_endure_cards_charter_compliant_no_competitors(tmp_path: Path):
    for variant in ("stack", "audit", "coaches"):
        card = se.render_endure_card(variant, out_dir=tmp_path)
        assert card.exists()
        with Image.open(card) as im:
            assert im.size == (se.W, se.H)

        texts = se.endure_post_text(variant)
        blob = " ".join(texts.values())
        for comp in BANNED_COMPETITORS:
            assert comp.lower() not in blob.lower(), f"Found banned competitor {comp} in endure {variant} copy"

    stack_copy = " ".join(se.endure_post_text("stack").values())
    assert "$199/yr" in stack_copy
    assert "$16.58/mo" in stack_copy
    assert "interval=year" in se.endure_post_text("stack")["x"]
    assert "second-opinion" in se.endure_post_text("audit")["x"]
    coaches_copy = " ".join(se.endure_post_text("coaches").values())
    assert "$0 coach platform fee" in coaches_copy
    assert "40 athletes in the time of 10" in coaches_copy


def test_receipt_card_refuses_without_explicit_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.delenv("GG_RECEIPTS_PATH", raising=False)
    card, meta = se.render_receipt_card("r-001", out_dir=tmp_path)
    assert card is None
    assert meta is None


def test_receipt_card_renders_from_explicit_ledger(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    ledger_path = tmp_path / "receipts.json"
    ledger_path.write_text(json.dumps({
        "schema": "gg-receipts-v2",
        "coached_count": 34,
        "coached_count_as_of": "2026-12-02",
        "coached_since": "2023-10",
        "receipts": [
            {
                "id": "r-001",
                "identity_tier": "first_last_initial",
                "display_name": "Alex T.",
                "age_group": "40-44",
                "ability": "competitive_amateur",
                "tags": ["masters"],
                "hours_per_week": 8,
                "product": "coaching",
                "coached_since": "2024-02",
                "results": [],
                "quote": "Strongest legs I have had in ten years.",
                "quote_approved_at": "2026-12-02",
                "render_approved_at": "2026-12-02",
                "health_wording_reviewed_at": None,
                "material_connection": {"kind": "none", "display": ""},
                "channels": ["gravelgod"],
                "consent_id": "consent-test-1",
                "consent_expires": "2029-12-02",
                "withdrawn_at": None,
                "source_ref": "test:1",
                "story": None,
            }
        ],
    }))
    monkeypatch.setenv("GG_RECEIPTS_PATH", str(ledger_path))
    monkeypatch.setenv("GG_BUILD", "production")
    card, meta = se.render_receipt_card("r-001", out_dir=tmp_path)
    assert card is not None and card.exists()
    assert meta == {
        "id": "r-001",
        "public_name": "Alex T.",
        "quote": "Strongest legs I have had in ten years.",
    }
    with Image.open(card) as im:
        assert im.size == (se.W, se.H)


def test_daily_pack_covers_all_available_companies(tmp_path: Path):
    queue = se.build_daily_pack(today=date(2026, 12, 2), out_dir=tmp_path)
    assert len(queue) >= 3
    brands_present = {item["brand"] for item in queue}
    assert "endure" in brands_present
    assert "gravel" in brands_present
    for item in queue:
        assert "company" in item
        assert "funnel_links" in item
        assert "x" in item["text"] and "instagram_caption" in item["text"]


def test_social_publish_isolation_approval_and_idempotency(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    import social_publish as sp

    # Clear all 4 company credentials
    for brand in ("endure", "gravel", "road", "xcski"):
        for plat in ("x", "instagram"):
            for var in sp.required_env_vars(brand, plat):
                monkeypatch.delenv(var, raising=False)

    matrix = sp.credentials_matrix()
    assert set(matrix.keys()) == {"endure", "gravel", "road", "xcski"}
    assert matrix["endure"]["company"] == "endurelabs.app"
    assert not matrix["endure"]["x"]["ready"]
    assert "ENDURE_X_API_KEY" in matrix["endure"]["x"]["missing"]

    qpath = tmp_path / "2026-12-02.json"
    qpath.write_text(json.dumps([
        {
            "kind": "endure_stack",
            "brand": "endure",
            "slug": "stack",
            "card": "data/social-cards/2026-12-02-endure-stack.png",
            "text": {"x": "Test X", "instagram_caption": "Test IG"},
            "auto_publish": True,
        },
        {
            "kind": "score",
            "brand": "gravel",
            "slug": "unbound-200",
            "card": "data/social-cards/2026-12-02-gravel-unbound-200-riders-say.png",
            "text": {"x": "Opinion take", "instagram_caption": "Opinion IG"},
            "auto_publish": False,
        },
    ]))
    log_path = tmp_path / "published-log.jsonl"

    # Dry-run: item 0 missing creds, item 1 held for approval
    res = sp.process_queue(qpath, platforms=("x",), live=False, log_path=log_path)
    assert res[0]["status"] == "dry_run_missing_credentials"
    assert res[1]["status"] == "held_for_approval"

    # Approve item 1 -> now eligible
    sp.approve_item(qpath, 1)
    res2 = sp.process_queue(qpath, platforms=("x",), live=False, log_path=log_path)
    assert res2[1]["status"] == "dry_run_missing_credentials"

    # Simulate already published -> idempotency skips it
    sp.append_publish_log({"post_key": res[0]["post_key"], "status": "published"}, log_path=log_path)
    res3 = sp.process_queue(qpath, platforms=("x",), live=False, log_path=log_path)
    assert res3[0]["status"] == "already_published"

    # OAuth1 header builds cleanly without network
    hdr = sp._oauth1_header("POST", "https://api.x.com/2/tweets", "k", "s", "t", "ts")
    assert hdr.startswith("OAuth ")
    assert "oauth_signature=" in hdr


def test_social_digest_renders_all_four_companies(tmp_path: Path):
    import social_digest as sd

    items = [
        {"brand": "endure", "kind": "endure_stack", "slug": "stack", "card": "data/social-cards/a.png", "text": {"x": "Endure X", "instagram_caption": "Endure IG", "substack_note": "Endure Sub"}, "funnel_links": {"pricing": "https://endurelabs.app/pricing"}, "auto_publish": True},
        {"brand": "gravel", "kind": "countdown", "slug": "unbound-200", "race": "Unbound 200", "card": "data/social-cards/b.png", "text": {"x": "GG X", "instagram_caption": "GG IG", "substack_note": "GG Sub"}, "funnel_links": {"profile": "https://gravelgodcycling.com/race/unbound-200/"}, "auto_publish": True},
        {"brand": "road", "kind": "score", "slug": "gran-fondo-florida", "race": "Gran Fondo Florida", "card": "data/social-cards/c.png", "text": {"x": "RL X", "instagram_caption": "RL IG", "substack_note": "RL Sub"}, "funnel_links": {}, "auto_publish": True},
        {"brand": "xcski", "kind": "rankings_carousel", "slug": "rankings-top", "cards": ["data/social-cards/d1.png", "data/social-cards/d2.png"], "text": {"x": "XC X", "instagram_caption": "XC IG", "substack_note": "XC Sub"}, "funnel_links": {}, "auto_publish": False},
    ]
    subject, body = sd.render_digest_html("2026-12-02", items)
    assert "4/4 companies" in subject
    for label in ("ENDURE LABS", "GRAVEL GOD CYCLING", "ROADIE LABS", "XC SKI LABS"):
        assert label in body
    assert "NEEDS APPROVAL" in body
    assert "Card Slide 2" in body


def test_daily_intel_social_summary_and_kill_gate():
    import daily_intel as di

    s = di.summarize_social_sessions(
        {"x": 45, "t.co": 15, "l.instagram.com": 30, "substack_notes": 20, "google": 800},
        total_sessions_28d=1000,
    )
    assert s["sessions_28d"] == 110
    assert s["by_source"]["x"] == 60
    assert s["by_source"]["instagram"] == 30
    assert s["by_source"]["substack_notes"] == 20
    assert s["share_pct"] == 11.0
    assert s["kill_gate_met"] is True

    low = di.summarize_social_sessions({"x": 5}, total_sessions_28d=1000)
    assert low["share_pct"] == 0.5
    assert low["kill_gate_met"] is False


def test_pain_point_bank_all_four_companies_zero_competitors(tmp_path: Path):
    items = se.load_pain_points()
    assert len(items) == 34
    brands = {i["brand"] for i in items}
    assert brands == {"endure", "gravel", "road", "xcski"}
    tiers = {i["tier"] for i in items}
    assert tiers == {"big", "med", "small"}

    # Zero competitor names across all 34 entries and their rendered copy
    for item in items:
        texts = se.pain_point_post_text(item)
        blob = " ".join([item["title"], item["others"], item["ours"], item["hook"], *texts.values()])
        for comp in BANNED_COMPETITORS:
            assert comp.lower() not in blob.lower(), f"Found banned competitor {comp} in {item['id']}"

    # Render one card per company and verify 1080x1350 dimensions
    for brand in ("endure", "gravel", "road", "xcski"):
        sample = se.load_pain_points(brand=brand)[0]
        card = se.render_pain_point_card(sample, out_dir=tmp_path)
        assert card.exists()
        with Image.open(card) as im:
            assert im.size == (se.W, se.H)


def test_quip_bank_approved_across_all_three_race_brands():
    assert se.approved_quip("unbound-200", "gravel") is not None
    assert se.approved_quip("taiwan-kom-challenge", "road") is not None
    assert se.approved_quip("birkebeinerrennet", "xcski") is not None
    assert se.approved_quip("american-birkebeiner", "xcski") is not None

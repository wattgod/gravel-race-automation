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
    for variant in ("stack", "audit"):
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


def test_daily_pack_uses_repo_relative_paths(tmp_path: Path):
    queue = se.build_daily_pack(today=date(2026, 12, 2), out_dir=tmp_path)
    assert len(queue) >= 3
    kinds = {item["kind"] for item in queue}
    assert "endure_stack" in kinds
    assert "riders_say" in kinds
    assert "rankings_carousel" in kinds
    for item in queue:
        assert "funnel_links" in item
        assert "x" in item["text"] and "instagram_caption" in item["text"]

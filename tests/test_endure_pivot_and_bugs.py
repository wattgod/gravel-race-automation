"""Regression tests for the 2026-12-01 Endure Labs $24/mo pivot and GRA site bug fixes."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "wordpress"))

import generate_neo_brutalist as gnb  # noqa: E402


def test_entry_cost_has_no_fallback_to_rating_explanations():
    """No Fallbacks: entry_cost must be None when registration text has no price."""
    raw = {
        "race": {
            "name": "No Price Gravel",
            "slug": "no-price-gravel",
            "vitals": {
                "distance_mi": 100,
                "elevation_ft": 5000,
                "location": "Nowhere, CO",
                "registration": "Open on BikeReg.",
            },
            "gravel_god_rating": {"overall_score": 60, "tier": 2},
            "biased_opinion_ratings": {
                "value": {"score": 3, "explanation": "Expect to spend $800 on flights and hotel."},
                "expenses": {"score": 2, "explanation": "Travel totals $1,200 easily."},
            },
        }
    }
    rd = gnb.normalize_race_data(raw)
    assert rd["vitals"]["entry_cost"] is None


def test_entry_cost_parses_price_from_registration_when_present():
    raw = {
        "race": {
            "name": "Priced Gravel",
            "slug": "priced-gravel",
            "vitals": {
                "distance_mi": 100,
                "elevation_ft": 5000,
                "location": "Emporia, KS",
                "registration": "Lottery entry $245 via BikeReg.",
            },
            "gravel_god_rating": {"overall_score": 80, "tier": 1},
            "biased_opinion_ratings": {},
        }
    }
    rd = gnb.normalize_race_data(raw)
    assert rd["vitals"]["entry_cost"] == "$245"


def test_non_plan_eligible_race_page_has_no_dead_racer_reviews_anchor():
    """Non-plan-eligible pages (like d2r2) omit #racer-reviews, so hero must not link to it."""
    rd = gnb.load_race_data(ROOT / "race-data" / "d2r2.json")
    assert rd.get("race_plan_eligible") is False
    html = gnb.generate_page(rd, [])
    assert 'id="racer-reviews"' not in html
    assert 'href="#racer-reviews"' not in html


def test_barry_roubaix_hastings_typo_fixed():
    text = (ROOT / "race-data" / "barry-roubaix.json").read_text(encoding="utf-8")
    assert "Michigan--1000+" not in text
    assert "Hastings, Michigan — 1,000+" in text


def test_flagged_profiles_updated_to_verified_facts():
    chile = json.loads((ROOT / "race-data" / "gravel-chile.json").read_text(encoding="utf-8"))["race"]
    assert "Postponed" in chile["vitals"]["date_specific"]

    pyr = json.loads((ROOT / "race-data" / "pyrenees-catalanes-gravel-tour.json").read_text(encoding="utf-8"))["race"]
    assert pyr["vitals"]["elevation_m"] == 2033
    assert pyr["vitals"]["elevation_ft"] == 6670
    assert pyr["vitals"]["date_specific"].startswith("2027: July 17")

    marathon_text = (ROOT / "race-data" / "gravel-of-marathon.json").read_text(encoding="utf-8")
    assert "unproven first-edition" not in marathon_text.lower()
    assert "no results history yet" not in marathon_text.lower()

    og_text = (ROOT / "race-data" / "og-classique.json").read_text(encoding="utf-8")
    assert "no organizer-confirmed 2027 date is published" not in og_text.lower()
    assert "buying travel around an unconfirmed date" not in og_text.lower()

    coll = json.loads((ROOT / "race-data" / "collegiate-gravel-nationals.json").read_text(encoding="utf-8"))["race"]
    assert coll["vitals"]["date_specific"].startswith("2027: March 5-6")

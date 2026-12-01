"""Regression tests for Phase 2A — Endure-Primary Conversion & GA4 Attribution Overhaul."""
from __future__ import annotations

import copy
import importlib.util
import json
import re
import subprocess
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "wordpress"))

import brand_tokens  # noqa: E402
import cookie_consent  # noqa: E402
import endure_offer  # noqa: E402
import generate_calendar  # noqa: E402
import generate_homepage  # noqa: E402
import generate_neo_brutalist as gnb  # noqa: E402
import generate_power_rankings  # noqa: E402
import generate_prep_kit  # noqa: E402
import generate_state_hubs  # noqa: E402
import generate_tier_hubs  # noqa: E402
import generate_tire_guide  # noqa: E402

TODAY = date(2026, 11, 30)


def _load_race(slug: str) -> dict:
    return json.loads((ROOT / "race-data" / f"{slug}.json").read_text(encoding="utf-8"))["race"]


def _load_daily_report_module():
    path = ROOT / "scripts" / "daily-marketing-report.py"
    spec = importlib.util.spec_from_file_location("daily_marketing_report_p2", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


# ── 1. Dynamic Endure-Primary Rollout ─────────────────────────


class TestDynamicEndureEligibility:
    @pytest.mark.parametrize("slug", ["unbound-200", "bighorn-gravel", "gravel-worlds", "big-sugar", "leadville-100"])
    def test_confirmed_upcoming_active_races_get_dynamic_endure_url(self, slug):
        race = _load_race(slug)
        url = endure_offer.endure_plan_url(race, TODAY)
        assert url, f"Expected Endure URL for active upcoming race {slug}"
        assert endure_offer.is_endure_primary(race, TODAY)
        parsed = urlparse(url)
        assert (parsed.scheme, parsed.netloc, parsed.path) == ("https", "endurelabs.app", "/sign-up")
        q = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        assert q["race"] == slug
        assert q["utm_source"] == "gravel-god"
        assert q["utm_medium"] == "race-page"
        assert q["utm_campaign"] == "endure_plan"
        assert date.fromisoformat(q["race_date"]) > TODAY
        assert float(q["distance_mi"]) > 0
        assert float(q["elevation_ft"]) > 0
        assert q["discipline"] in ("gravel", "mtb", "bikepacking", "road")

    def test_non_allowlist_races_exceed_legacy_15_cap(self):
        assert len(endure_offer.ENDURE_PRIMARY_RACES) == 15
        eligible = []
        for path in sorted((ROOT / "race-data").glob("*.json")):
            race = json.loads(path.read_text(encoding="utf-8")).get("race", {})
            if endure_offer.is_endure_primary(race, TODAY):
                eligible.append(race.get("slug") or path.stem)
        assert len(eligible) > len(endure_offer.ENDURE_PRIMARY_RACES)
        assert "bighorn-gravel" in eligible
        assert "gravel-worlds" in eligible

    def test_excludes_past_cancelled_source_blocked_and_ineligible_races(self):
        base = _load_race("bighorn-gravel")
        assert endure_offer.endure_plan_url(base, TODAY)

        past = copy.deepcopy(base)
        past["vitals"]["date_specific"] = "2026: June 20"
        assert endure_offer.endure_plan_url(past, TODAY) is None
        assert not endure_offer.is_endure_primary(past, TODAY)

        cancelled = copy.deepcopy(base)
        cancelled["taking_a_break"] = {"label": "2027 CANCELLED", "line": "Cancelled."}
        assert endure_offer.endure_plan_url(cancelled, TODAY) is None

        blocked = copy.deepcopy(base)
        blocked["vitals"]["course_status"] = "source_blocked"
        assert endure_offer.endure_plan_url(blocked, TODAY) is None

        ineligible = copy.deepcopy(base)
        ineligible["race_plan_eligible"] = False
        assert endure_offer.endure_plan_url(ineligible, TODAY) is None

    def test_eligible_race_page_emits_endure_primary_and_sticky_bar(self):
        rd = gnb.load_race_data(ROOT / "race-data" / "bighorn-gravel.json")
        html = gnb.generate_page(rd, [])
        assert 'data-cta="approved_endure_plan"' in html
        assert 'data-ga="endure_plan_click"' in html
        assert 'data-ga-discipline="gravel"' in html
        assert 'data-ab="endure_cta_btn"' in html
        assert 'data-ab="race_sticky_cta"' in html
        assert "utm_campaign=endure_plan" in html
        assert "utm_campaign=race_profile" not in html
        assert "Start free 14-day trial" in html
        assert 'id="gg-sticky-cta"' in html
        assert "utm_medium=sticky-bar" in html
        assert 'data-ga-surface="sticky-bar"' in html
        assert "a[data-endure-plan]" not in html

    def test_non_gravel_race_page_emits_true_discipline_in_ga_attrs(self):
        # Find an eligible non-gravel race dynamically (e.g., mtb or bikepacking)
        for path in sorted((ROOT / "race-data").glob("*.json")):
            raw = json.loads(path.read_text(encoding="utf-8")).get("race", {})
            disc = str(raw.get("discipline") or (raw.get("gravel_god_rating") or {}).get("discipline") or "gravel").lower()
            if disc != "gravel" and endure_offer.is_endure_primary(raw, TODAY):
                rd = gnb.load_race_data(path)
                html = gnb.generate_page(rd, [])
                assert f'data-ga-discipline="{rd["discipline"]}"' in html
                return
        pytest.skip("No eligible non-gravel race found in race-data/")

    def test_suppressed_race_page_emits_generic_endure_fallback_and_no_sticky_bar(self):
        rd = gnb.load_race_data(ROOT / "race-data" / "bighorn-gravel.json")
        rd["taking_a_break"] = {"label": "Taking a break", "line": "Paused for 2027."}
        html = gnb.generate_page(rd, [])
        assert 'id="gg-sticky-cta"' not in html
        assert 'data-cta="approved_endure_plan"' not in html
        assert 'data-cta="approved_custom_plan"' not in html
        assert 'data-cta="endure_fallback"' in html
        assert "Training for another gravel race?" in html
        assert "Build a custom adaptive plan in Endure" in html
        assert "utm_medium=race-page-fallback" in html
        assert 'data-ga="endure_plan_click"' in html
        assert 'data-ga-discipline="gravel"' in html

    def test_suppressed_race_parity_across_all_race_profiles(self):
        """generate_neo_brutalist suppression must match endure_offer._is_suppressed() across all 327 races."""
        suppressed_slugs = []
        for path in sorted((ROOT / "race-data").glob("*.json")):
            raw = json.loads(path.read_text(encoding="utf-8")).get("race", {})
            rd = gnb.load_race_data(path)
            raw_sup = endure_offer._is_suppressed(raw)
            rd_sup = endure_offer._is_suppressed(rd) or not rd.get("race_plan_eligible", True)
            assert raw_sup == rd_sup, f"Suppression mismatch for {path.stem}: raw={raw_sup} vs rd={rd_sup}"
            if raw_sup:
                suppressed_slugs.append(path.stem)
        assert "unravel-gravel-va" in suppressed_slugs
        assert len(suppressed_slugs) == 55

        # Specifically verify unravel-gravel-va (eligibility.status == "unknown") renders fallback
        rd_unravel = gnb.load_race_data(ROOT / "race-data" / "unravel-gravel-va.json")
        html = gnb.generate_page(rd_unravel, [])
        assert 'data-cta="endure_fallback"' in html
        assert "utm_medium=race-page-fallback" in html
        assert 'data-cta="approved_custom_plan"' not in html
        assert 'data-cta="approved_coaching"' not in html
        assert 'data-cta="approved_endure_plan"' not in html
        assert 'id="gg-sticky-cta"' not in html
        assert "/products/training-plans/?race=" not in html

    @pytest.mark.parametrize("slug", ["belgian-waffle-ride-kansas", "unravel-gravel-va"])
    def test_suppressed_tire_guide_uses_fallback_without_race_copy_or_ab(self, slug):
        raw = json.loads((ROOT / "race-data" / f"{slug}.json").read_text(encoding="utf-8"))
        rd = gnb.normalize_race_data(raw)
        rd["slug"] = slug
        tire_db = generate_tire_guide.load_tire_database()
        html = generate_tire_guide.generate_tire_guide_page(rd, raw["race"], {}, tire_db)
        assert "Training for another gravel race?" in html
        assert "Build an adaptive training plan in Endure." in html
        assert f"Training for {rd['name']}?" not in html
        assert f"utm_content={slug}" not in html
        assert f"race={slug}" not in html
        assert "utm_medium=tire-guide" in html
        assert "utm_campaign=endure_plan" in html
        assert 'data-ga="endure_plan_click"' in html
        assert 'data-ga-surface="tire-guide"' in html
        assert f'data-ga-race="{slug}"' in html
        assert 'data-ab="endure_cta_btn"' not in html


# ── 2. Monetized Non-Race Organic Landing Surfaces ────────────


class TestOrganicHubMonetization:
    SAMPLE_RACES = [
        {
            "slug": "unbound-200",
            "name": "Unbound Gravel 200",
            "location": "Emporia, KS",
            "region": "Midwest",
            "tier": 1,
            "overall_score": 96,
            "distance_mi": 200,
            "elevation_ft": 11000,
            "month": "June",
            "discipline": "gravel",
            "tagline": "The iconic Flint Hills 200.",
            "status": "active",
            "scores": {"technicality": 3, "length": 5},
        },
        {
            "slug": "bighorn-gravel",
            "name": "Bighorn Gravel",
            "location": "Gypsum, CO",
            "region": "West",
            "tier": 2,
            "overall_score": 82,
            "distance_mi": 85,
            "elevation_ft": 10000,
            "month": "June",
            "discipline": "gravel",
            "tagline": "High-altitude Colorado grinder.",
            "status": "active",
            "scores": {"technicality": 3, "length": 3},
        },
        {
            "slug": "barry-roubaix",
            "name": "Barry-Roubaix",
            "location": "Hastings, MI",
            "region": "Midwest",
            "tier": 2,
            "overall_score": 84,
            "distance_mi": 100,
            "elevation_ft": 7000,
            "month": "April",
            "discipline": "gravel",
            "tagline": "Michigan spring classic.",
            "status": "active",
            "scores": {"technicality": 2, "length": 3},
        },
    ]

    def test_tier_hub_has_endure_cta_and_mega_footer(self):
        html = generate_tier_hubs.build_hub_page(1, self.SAMPLE_RACES[:1], self.SAMPLE_RACES)
        assert "https://endurelabs.app/sign-up?" in html
        assert "utm_medium=tier-hub" in html
        assert "utm_campaign=endure_plan" in html
        assert 'data-ga="endure_plan_click"' in html
        assert 'data-ga-surface="tier-hub"' in html
        assert 'data-ga-discipline="gravel"' in html
        assert 'data-ab="endure_cta_btn"' in html
        assert "gg-ab-tests" in html
        assert 'class="gg-mega-footer"' in html
        assert 'class="endure-trial-offer"' in html
        assert "utm_medium=site-footer" in html
        assert "utm_campaign=endure_trial" not in html

    def test_calendar_has_endure_cta_and_native_capture(self):
        html = generate_calendar.build_calendar_page(self.SAMPLE_RACES, 2027)
        assert "https://endurelabs.app/sign-up?" in html
        assert "utm_medium=calendar" in html
        assert "utm_campaign=endure_plan" in html
        assert 'data-ga="endure_plan_click"' in html
        assert 'data-ga-surface="calendar"' in html
        assert 'data-ga-discipline="gravel"' in html
        assert 'data-ab="endure_cta_btn"' in html
        assert "gg-ab-tests" in html
        assert 'id="gg-cal-email-form"' in html
        assert "fueling-lead-intake.gravelgodcoaching.workers.dev" in html
        assert 'name="website"' in html
        assert 'class="gg-mega-footer"' in html

    def test_power_rankings_has_endure_cta_and_native_capture(self):
        html = generate_power_rankings.build_power_rankings_page(self.SAMPLE_RACES)
        assert "https://endurelabs.app/sign-up?" in html
        assert "utm_medium=power-rankings" in html
        assert "utm_campaign=endure_plan" in html
        assert 'data-ga="endure_plan_click"' in html
        assert 'data-ga-surface="power-rankings"' in html
        assert 'data-ga-discipline="gravel"' in html
        assert 'data-ab="endure_cta_btn"' in html
        assert "gg-ab-tests" in html
        assert "{get_consent_banner_html()}" not in html
        assert 'id="gg-consent-banner"' in html
        assert "__ggGaDelegated" in html
        assert 'id="gg-pr-email-form"' in html
        assert "fueling-lead-intake.gravelgodcoaching.workers.dev" in html
        assert 'name="website"' in html
        assert 'class="gg-mega-footer"' in html

    def test_tire_guide_has_contextual_endure_cta(self):
        raw = json.loads((ROOT / "race-data" / "unbound-200.json").read_text(encoding="utf-8"))
        rd = gnb.normalize_race_data(raw)
        rd["slug"] = "unbound-200"
        tire_db = generate_tire_guide.load_tire_database()
        html = generate_tire_guide.generate_tire_guide_page(rd, raw["race"], {}, tire_db)
        assert f"Training for {rd['name']}?" in html
        assert "https://endurelabs.app/sign-up?" in html
        assert "utm_medium=tire-guide" in html
        assert "utm_campaign=endure_plan" in html
        assert 'data-ga="endure_plan_click"' in html
        assert 'data-ga-surface="tire-guide"' in html
        assert 'data-ga-race="unbound-200"' in html
        assert 'data-ga-discipline="gravel"' in html
        assert 'data-ab="endure_cta_btn"' in html
        assert "gg-ab-tests" in html

    def test_state_hub_has_top_and_bottom_endure_ctas(self):
        html = generate_state_hubs.build_state_page("Colorado", self.SAMPLE_RACES, len(self.SAMPLE_RACES))
        assert 'class="gg-state-endure-strip"' in html
        assert html.count("utm_medium=state-hub") >= 2
        assert html.count('data-ga="endure_plan_click"') >= 2
        assert html.count('data-ga-discipline="gravel"') >= 2
        assert 'data-ab="endure_cta_btn"' in html
        assert "gg-ab-tests" in html
        assert "https://endurelabs.app/sign-up?" in html
        assert "utm_content=colorado-top" in html
        assert "utm_content=colorado-bottom" in html

    def test_prep_kit_has_endure_ctas_and_no_questionnaire_primary_cta(self):
        filepath = ROOT / "race-data" / "unbound-200.json"
        rd = gnb.load_race_data(filepath)
        raw = generate_prep_kit.load_raw_training_data(filepath)
        guide_sections = generate_prep_kit.load_guide_sections()
        html = generate_prep_kit.generate_prep_kit_page(rd, raw, guide_sections)
        assert "https://endurelabs.app/sign-up?" in html
        assert "utm_medium=prep-kit" in html
        assert "utm_campaign=endure_plan" in html
        assert 'data-ga="endure_plan_click"' in html
        assert 'data-ga-surface="prep-kit"' in html
        assert 'data-ga-race="unbound-200"' in html
        assert 'data-ga-discipline="gravel"' in html
        assert "/questionnaire/?race=unbound-200" not in html


# ── 3. GA4 Delegated Listener & A/B Anti-Flicker Fix ──────────


class TestGa4DelegationAndAbAntiFlicker:
    def test_consent_banner_embeds_delegated_data_ga_listener(self):
        banner = cookie_consent.get_consent_banner_html()
        assert "__ggGaDelegated" in banner
        assert "closest('[data-ga]')" in banner
        assert "brand:'gravel-god'" in banner
        assert "el.dataset.gaSurface" in banner
        assert "el.dataset.gaRace" in banner
        assert "el.dataset.gaDiscipline" in banner
        assert "el.dataset.discipline" in banner
        assert "link_url:" in banner
        assert "gtag('event',evt" in banner

    def test_homepage_listener_skips_delegated_endure_plan_clicks(self):
        js = generate_homepage.build_homepage_js()
        assert "event_name === 'endure_plan_click'" in js
        assert "el.hasAttribute('data-ga-surface')" in js

    def test_gg_ab_php_guards_dom_access_on_dom_content_loaded(self):
        php_src = (ROOT / "wordpress" / "mu-plugins" / "gg-ab.php").read_text(encoding="utf-8")
        assert 'document.readyState==="loading"' in php_src
        assert "DOMContentLoaded" in php_src
        py_js = brand_tokens.get_ab_bootstrap_js()
        assert 'document.readyState==="loading"' in py_js
        assert "DOMContentLoaded" in py_js
        result = subprocess.run(
            ["node", "-e", f"new Function({json.dumps(py_js)})"],
            capture_output=True, text=True, timeout=10,
        )
        assert result.returncode == 0, result.stderr


# ── 4. Daily Marketing Report Fixes ───────────────────────────


class TestDailyMarketingReportFixes:
    def test_count_output_pages_falls_back_to_sitemap_when_output_absent(self, tmp_path, monkeypatch):
        mod = _load_daily_report_module()
        # Point PROJECT_ROOT at a temp directory with NO wordpress/output/, only web/sitemap.xml
        (tmp_path / "web").mkdir(parents=True)
        (tmp_path / "web" / "sitemap.xml").write_text(
            (ROOT / "web" / "sitemap.xml").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        monkeypatch.setattr(mod, "PROJECT_ROOT", tmp_path)
        counts = mod.count_output_pages()
        assert counts["tier_hubs"] >= 4
        assert counts["series_hubs"] >= 1
        assert counts["calendar"] >= 1
        assert counts["training_plans"] > 0

    def test_build_report_surfaces_ga4_subquery_errors_visibly(self, monkeypatch):
        mod = _load_daily_report_module()
        monkeypatch.setattr(
            mod,
            "fetch_ga4_data",
            lambda: {
                "traffic_error": "403 User does not have sufficient permissions",
                "events_error": "Quota exceeded",
            },
        )
        monkeypatch.setattr(mod, "fetch_gsc_data", lambda: None)
        monkeypatch.setattr(mod, "fetch_substack_rss", lambda: [{"error": "offline"}])
        report = mod.build_report(SimpleNamespace(output=None, json=False))
        section = report.split("## 2. Traffic & Analytics")[1].split("## 3. Search Performance")[0]
        assert "GA4 Traffic error" in section
        assert "403 User does not have sufficient permissions" in section
        assert "GA4 Conversion Events error" in section
        assert "Quota exceeded" in section

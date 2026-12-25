"""Training-plan SEO pages — northstar Phase 2 commercial-intent play.

Guards: query-targeted head, FAQ schema validity, data-derived numbers,
the anti-shill structure (free guide first, personalization CTA), and
graceful skips when race-pack data is missing.
"""

import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "wordpress"))

from generate_training_plan_pages import (
    generate_page, load_pack, est_hours, fueling_numbers, build_faq,
    load_sku_link,
)

RACE_DATA = Path(__file__).resolve().parent.parent / "race-data"


@pytest.fixture(scope="module")
def rd():
    d = json.loads((RACE_DATA / "unbound-200.json").read_text())
    race = d.get("race", d)
    race.setdefault("slug", "unbound-200")
    return race


@pytest.fixture(scope="module")
def pack():
    return load_pack("unbound-200")


@pytest.fixture(scope="module")
def html(rd, pack):
    return generate_page(rd, pack)


class TestSeoHead:
    def test_title_targets_query(self, html):
        m = re.search(r"<title>(.*?)</title>", html)
        assert "Training Plan" in m.group(1)
        assert "Unbound" in m.group(1)

    def test_canonical(self, html):
        assert 'rel="canonical" href="https://gravelgodcycling.com/race/unbound-200/training-plan/"' in html

    def test_faq_schema_valid_json(self, html):
        m = re.search(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)
        data = json.loads(m.group(1))
        types = {d["@type"] for d in data}
        assert "FAQPage" in types
        faq = next(d for d in data if d["@type"] == "FAQPage")
        assert len(faq["mainEntity"]) >= 4

    def test_indexable(self, html):
        assert "noindex" not in html


class TestDerivedNumbers:
    def test_est_hours_reasonable(self, rd):
        h = est_hours(rd)
        assert 10 < h < 20  # 200mi gravel race, mid-pack

    def test_fueling_scales_with_hours(self):
        f = fueling_numbers(10)
        assert f["carbs_low"] == 600
        assert f["carbs_high"] == 900

    def test_zero_distance_no_fueling_claims(self):
        assert fueling_numbers(0) == {}
        assert est_hours({"vitals": {}}) == 0

    def test_faq_answers_are_race_specific(self, rd, pack):
        _, qa = build_faq(rd, pack)
        joined = " ".join(q + a for q, a in qa)
        assert "Unbound" in joined


class TestAntiShillStructure:
    def test_free_content_before_cta(self, html):
        assert html.find('id="demands"') < html.find('id="get-plan"')
        assert html.find('id="fueling"') < html.find('id="get-plan"')

    def test_prefilled_questionnaire_cta(self, html):
        assert "https://endurelabs.app/sign-up?" in html
        assert "race=unbound-200" in html
        assert "$49.99" not in html

    def test_links_to_free_prep_kit(self, html):
        assert "/race/unbound-200/prep-kit/" in html

    def test_links_back_to_review(self, html):
        assert 'href="/race/unbound-200/"' in html


class TestCustomPlanPreview:
    def test_collects_requested_constraints(self, html):
        assert 'data-role="hours"' in html
        assert "Preferred training days" in html
        assert 'data-role="experience"' in html

    def test_has_one_touch_defaults_and_calendar_shell(self, html):
        assert html.count('data-preset="') == 3
        assert 'data-preset="committed-8"' in html
        assert html.count('class="tp-sim-day"') == 7
        assert "INSIDE ENDURE LABS" in html
        assert "INSIDE TRAININGPEAKS" not in html
        assert "<span>TRAININGPEAKS</span>" not in html

    def test_plan_modules_keep_gravel_grit_included(self, html):
        assert 'data-role="modules-toggle"' in html
        assert 'data-plan-addon="gravel_grit"' in html
        assert "Gravel Grit" in html
        assert "It stays included—not an extra charge." in html
        assert "plan_modules_open" in html

    def test_tags_search_arrivals_for_the_endure_funnel(self, html):
        assert "gg_search_arrival" in html
        assert "utm_campaign',c+'_search'" in html
        assert "document.referrer" in html

    def test_hands_preferences_to_questionnaire(self, html):
        assert 'data-cta="tpp_preview_build"' in html
        assert "url.searchParams.set('hours'" in html
        assert "url.searchParams.set('days'" in html
        assert "url.searchParams.set('experience'" in html

    def test_uses_versioned_engine_contract_and_race_demands(self, html):
        assert "training-plan-preview-request/v2" in html
        assert "training-plan-preview/v2" in html
        assert "TRAINING LOAD BY WEEK" in html
        assert "data-role=\"goal\"" in html
        assert "data-role=\"control\"" in html
        assert "sample_week_number" in html
        assert "/api/training-plan-preview" in html
        assert '"durability":10' in html
        assert "response.engine_version" in html
        assert "response.voice_version" in html

    def test_renders_native_workout_projection_without_innerhtml(self, html):
        assert "session.structure" in html
        assert "structure.polyline" in html
        assert "session.purpose" in html
        assert "session.fueling_guidance" in html
        assert "session.coach_note" in html
        assert "strengthGraph(session.strength" in html
        assert "STRUCTURED STRENGTH" in html
        assert 'data-role="strength-exercises"' in html
        assert "exercise.sets+' × '+exercise.reps" in html
        assert "step.label||step.type" in html
        assert "week.weekly_self_review" in html
        assert "week.comment_protocol" in html
        assert ".innerHTML" not in html

    def test_debounces_manual_changes_and_aborts_stale_request(self, html):
        assert "setTimeout(load,immediate?0:350)" in html
        assert "new AbortController()" in html
        assert "Stale preview contract" in html

    def test_tracks_interaction_without_auto_firing(self, html):
        assert "plan_preview_update" in html
        assert "if(touched&&typeof gtag==='function')" in html


class TestSafety:
    def test_no_inline_handlers(self, html):
        assert "onclick=" not in html
        assert "onsubmit=" not in html

    def test_date_degradation(self, rd, pack):
        import copy
        r = copy.deepcopy(rd)
        r["vitals"]["date_specific"] = ""
        h = generate_page(r, pack)
        assert 'data-race-date="' not in h  # attribute absent (JS source still mentions the name)
        assert "$24/MO" in h  # generic Endure Labs price copy survives
        assert "$49.99" not in h

    def test_no_pack_returns_skip(self):
        assert load_pack("no-such-slug-xyz") == {}

    def test_plan_slug_alias_uses_exact_race_suite(self):
        sku = load_sku_link("the-majestics-gravel")
        assert sku["mode"] == "race"
        assert [plan["planId"] for plan in sku["links"]] == [
            659126, 659127, 659130, 659131, 659128, 659129, 659132,
        ]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))



def test_key_workouts_respect_distance_limits():
    """The guide shows only workouts the race page would also show."""
    import json
    from pathlib import Path
    import generate_training_plan_pages as tpp
    from generate_neo_brutalist import _workout_eligible

    pack = json.loads(
        (Path(__file__).resolve().parent.parent / "web" / "race-packs"
         / "bohemian-border-bash.json").read_text(encoding="utf-8"))
    assert pack["distance_mi"] > 300
    html = tpp.build_workouts({"slug": pack["slug"], "name": pack["race_name"]}, pack)
    shown = [w for tc in pack["top_categories"] for w in tc["workouts"]
             if f"<h4>{w}</h4>" in html]
    assert len(shown) == 3
    for w in shown:
        assert _workout_eligible(w, pack["distance_mi"], pack["demands"]), w
    assert "Surge and Settle" not in html
    assert "Breakaway Simulation" not in html

"""Tests for the season review page generator."""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "wordpress"))

from generate_season_review import (  # noqa: E402
    FORMSUBMIT_URL,
    build_season_review_js,
    build_walkthrough_js,
    generate_season_review_page,
)
from season_review_variants import VARIANTS  # noqa: E402
import pytest  # noqa: E402

ALL = sorted(VARIANTS)
# The exit survey (/coaching/exit/) and the race debrief (/race-debrief/)
# share the renderer but are not goal forms: no optional modules, no goal, no
# obstacle. tests/test_exit_survey.py, tests/test_race_debrief_survey.py.
GOAL_FORMS = [slug for slug in ALL if slug not in ("exit", "race_debrief")]


def page(slug: str = "standard") -> str:
    return generate_season_review_page(slug)


def core_form(slug: str = "standard") -> str:
    html = page(slug)
    start = html.index('<form id="season-form"')
    end = html.find('<div class="gg-sr-part">', start)
    return html[start:end if end != -1 else html.index("</form>", start)]


def test_has_ga4_and_header_js():
    html = page()
    assert "gtag" in html
    assert "gg-site-header" in html or "hamburger" in html.lower()


def test_noindex():
    assert 'name="robots" content="noindex, nofollow"' in page()


def test_honeypot_present():
    assert 'name="website" class="gg-apply-honeypot"' in page()


def test_submits_to_formsubmit_ajax_with_timeout():
    js = build_season_review_js(VARIANTS["standard"])
    assert FORMSUBMIT_URL.startswith("https://formsubmit.co/ajax/")
    assert FORMSUBMIT_URL in js
    assert "AbortController" in js


@pytest.mark.parametrize("slug", ALL)
def test_no_placeholders_left(slug):
    assert not re.search(r"__[A-Z_]+__", build_season_review_js(VARIANTS[slug]))


def test_no_innerhtml_in_js():
    assert "innerHTML" not in build_season_review_js(VARIANTS["standard"])


@pytest.mark.parametrize("slug", GOAL_FORMS)
def test_every_variant_is_mvp_plus_optional_depth(slug):
    html = page(slug)
    deep = html[html.index('<div class="gg-sr-part">'):html.index("</form>")]
    assert deep.count('<details class="gg-sr-deeper"') >= 3
    assert "<details open" not in deep and " required" not in deep
    assert html.count('class="gg-apply-submit-btn gg-sr-submit"') == 2


@pytest.mark.parametrize("slug", ALL)
def test_section_numbers_never_repeat(slug):
    nums = re.findall(r'gg-apply-section-title">(\d+)\. ', page(slug))
    assert len(nums) == len(set(nums)), nums


@pytest.mark.parametrize("slug", GOAL_FORMS)
def test_every_variant_asks_obstacle_and_goal(slug):
    core = core_form(slug)
    assert 'name="outcome_goal"' in core
    assert 'name="inner_obstacle"' in core or 'name="obstacle_combo"' in core


def test_no_inline_handlers():
    assert not re.search(r"\son(click|submit|change|input)=", page())


def test_core_is_seven_sections():
    core = core_form()
    for n in range(1, 8):
        assert f'gg-apply-section-title">{n}. ' in core
    assert 'gg-apply-section-title">8. ' not in core


def test_core_stays_short():
    # MVP review: sol's cut targets ~15 minutes. Guard against creep.
    # why_2..why_5 stay hidden until the athlete answers the why before them
    names = set(re.findall(r'name="([a-z_0-9]+)"', core_form())) - {"website"}
    names = {n for n in names if not re.fullmatch(r"why_[2-5]", n)}
    assert len(names) <= 23, sorted(names)


def test_deep_modules_are_optional_and_collapsed():
    html = page()
    deep = html[html.index('<div class="gg-sr-part">'):html.index("</form>")]
    assert deep.count('<details class="gg-sr-deeper"') >= 6
    assert "<details open" not in deep
    assert " required" not in deep


def test_ideal_future_write_is_fifteen_minutes_when_chosen():
    assert 'data-minutes="15" data-target="ideal_season"' in page()


@pytest.mark.parametrize("slug", ALL)
def test_no_training_metrics_asked(slug):
    # Matti: FTP and similar numbers come from data, not the athlete.
    html = page(slug).lower()
    form = html[html.index('<form id="season-form"'):html.index("</form>")]
    for term in ('name="ftp', 'w/kg', 'name="weight', 'plan_completion'):
        assert term not in form


def test_goal_carries_if_then_plan():
    core = core_form()
    assert 'name="inner_obstacle"' in core and 'name="obstacle_plan"' in core


def test_privacy_footer_discloses_form_relay():
    html = page()
    assert "FormSubmit" in html and "/privacy/" in html


@pytest.mark.parametrize("slug", ["standard", "claude", "matti"])
def test_goal_has_five_whys_and_why_not_yet_in_core(slug):
    core = core_form(slug)
    for n in ("outcome_why", "why_2", "why_3", "why_4", "why_5", "not_yet"):
        assert f'name="{n}"' in core


class TestAthleteVariant:
    """The version Matti sends to people he already coaches. Its questions are
    Endure's limiter interrogation (endure-loop-2026 §3), so the answers file
    into the athlete's record instead of needing to be retyped.
    """

    def test_asks_all_seven_probes(self):
        core = core_form("athlete")
        for field in ("limiter", "limiter_evidence", "vices", "skill_gaps",
                      "week_breakers", "drop_order", "pre_race_48h", "admission"):
            assert f'name="{field}"' in core, field

    def test_limiter_is_typed(self):
        # a string alone would overload Endure's limiters[]; the kind is what
        # lets it become a race_limiters row or a leaf goal
        core = core_form("athlete")
        for kind in ("fitness", "skill", "positioning", "durability", "body", "life"):
            assert f'value="{kind}"' in core

    def test_carries_a_hidden_athlete_tag(self):
        assert '<input type="hidden" id="athlete" name="athlete">' in page("athlete")

    def test_export_keeps_the_probes_verbatim(self):
        js = build_season_review_js(VARIANTS["athlete"])
        assert "interrogation" in js and "limiter_evidence" in js
        assert "asked_at" in js and "version: 1" in js

    def test_still_short_enough_to_finish(self):
        # "athlete" is the hidden tag from the link, not a question
        # habit_2 is an optional one-liner (Matti, Sep 23: one or two daily habits)
        names = set(re.findall(r'name="([a-z_0-9]+)"', core_form("athlete"))) - {"website", "athlete", "habit_2"}
        names = {n for n in names if not re.fullmatch(r"why_[2-5]", n)}
        assert len(names) <= 36, sorted(names)


class TestOneVoice:
    """The lead form, the athlete form and the original are one questionnaire
    in three lengths. They share their section blocks so the tone can't drift.
    """

    @pytest.mark.parametrize("slug", ["matti", "goal_2027", "athlete"])
    def test_same_opening(self, slug):
        assert "So. 2026." in page(slug)

    @pytest.mark.parametrize("slug", ["matti", "goal_2027", "athlete"])
    def test_shared_sections_are_word_for_word(self, slug):
        core = core_form(slug)
        for line in ("The Highlight Reel", "The Blooper Reel",
                     "Your Biggest Obstacle Is You", "What Would a Fast Cyclist Do?",
                     "Not the Strava version", "Not the weather. Not work. You."):
            assert line in core, (slug, line)

    def test_lead_form_asks_no_coaching_questions(self):
        core = core_form("goal_2027")
        for field in ("hours_next", "constraints", "next_season_plan", "coach_notes"):
            assert f'name="{field}"' not in core, field

    def test_lead_form_asks_what_would_help_most(self):
        # Matti, Oct 30 2026: one optional tap so his reply pitches the right
        # thing. Mission Control's alert labels these values (its own test
        # checks the two stay in step).
        core = core_form("goal_2027")
        values = re.findall(r'name="help_most" value="([a-z_]+)"([^>]*)>', core)
        assert [v for v, _ in values] == ["plan", "coaching", "tips"]
        assert not any("required" in attrs for _, attrs in values)
        for label in ("A plan", "Coaching", "Just tips"):
            assert f">{label}</div>" in core, label

    def test_help_question_is_lead_form_only(self):
        for slug in ALL:
            if slug != "goal_2027":
                assert 'name="help_most"' not in page(slug), slug

    def test_lead_form_stays_a_fifteen_minute_job(self):
        names = set(re.findall(r'name="([a-z_0-9]+)"', core_form("goal_2027"))) - {"website"}
        names = {n for n in names if not re.fullmatch(r"why_[2-5]", n)}
        # 25 typed answers plus the one optional "what would help most" tap.
        assert len(names) <= 26, sorted(names)


class TestGoalsPage:
    """/goals/ — the public lead page: questionnaire, then the poster, then
    the offer beneath it (never in front of it).
    """

    def test_lives_at_its_own_url_and_is_findable(self):
        from generate_season_review import page_path, output_name
        assert page_path("goal_2027") == "/goals/"
        assert output_name("goal_2027") == "goals.html"
        assert 'content="index, follow"' in page("goal_2027")

    def test_every_other_variant_stays_hidden(self):
        for slug in ALL:
            if slug != "goal_2027":
                assert 'content="noindex, nofollow"' in page(slug), slug

    def test_results_come_before_the_offer(self):
        html = page("goal_2027")
        assert html.index('id="poster-canvas"') < html.index("data-offer-variant")

    def test_results_start_hidden(self):
        html = page("goal_2027")
        section = html[html.index('<section id="results"'):html.index("</section>")]
        assert 'hidden' in html[html.index('<section id="results"'):html.index('class="gg-sr-results-head"')]
        assert section.count("data-offer-variant") == 3
        assert section.count("<div class=\"gg-sr-offer\"") == 3

    def test_three_offer_variants_to_test(self):
        js = build_season_review_js(VARIANTS["goal_2027"])
        assert "goal_offer_view" in js and "offer_variant" in js

    def test_lead_page_does_not_use_the_email_backstop(self):
        # every backstop copy is another stranger's answers in Matti's inbox
        js = build_season_review_js(VARIANTS["goal_2027"])
        assert 'TRANSPORT = "worker"' in js

    def test_the_athlete_form_is_worker_only(self):
        # FormSubmit stopped delivering (2026-09-29); a 200 from it without a
        # delivery would let the page claim success when the worker failed
        assert 'TRANSPORT = "worker"' in build_season_review_js(VARIANTS["athlete"])
        assert "formsubmit" not in generate_season_review_page("athlete").lower()
        assert "formsubmit" not in generate_season_review_page("goal_2027").lower()

    def test_the_athlete_footer_is_not_the_goal_page_footer(self):
        # the stranger footer (poster, check-in) is the goal page's alone
        assert "make your poster" in generate_season_review_page("goal_2027")
        assert "make your poster" not in generate_season_review_page("athlete")

    def test_the_funnel_is_measurable(self):
        js = build_season_review_js(VARIANTS["goal_2027"])
        for event in ("goal_start", "goal_section", "goal_submit", "goal_results_view",
                      "goal_poster_download", "goal_offer_view", "goal_offer_click"):
            assert event in js, event

    def test_the_offer_terms_follow_matti_s_walkthrough(self):
        terms = VARIANTS["goal_2027"]["offer"]["terms"]
        assert "14-day free trial" in terms
        assert "$24/mo" in terms
        assert "refund" not in terms.lower()

    def test_goal_section_carries_number_and_is_scroll_triggered(self):
        # Fired on a real scroll into view (IntersectionObserver), never a
        # timer — CLAUDE.md's "never fire GA events on auto-play/timers".
        js = build_season_review_js(VARIANTS["goal_2027"])
        assert 'ga4("goal_section", { variant: VARIANT, number: Number(n) })' in js
        section_fn = js[js.index("function watchGoalSections"):js.index("watchGoalSections();")]
        assert "IntersectionObserver" in section_fn
        assert "setInterval" not in section_fn and "setTimeout" not in section_fn

    def test_goal_section_numbers_rendered_in_html_and_unique(self):
        html = page("goal_2027")
        nums = re.findall(r'data-section-n="(\d+)"', html)
        assert nums, "no numbered sections found"
        assert len(nums) == len(set(nums)), nums

    def test_goal_section_does_not_fire_for_whatever_is_visible_on_load(self):
        # sol review: IntersectionObserver reports each target's CURRENT
        # state the instant observe() is called, so wiring it up
        # immediately on load fired goal_section for section 1 (already on
        # screen) before the visitor had done anything. watchGoalSections()
        # must not be invoked at top level — only from a first real
        # interaction.
        js = build_season_review_js(VARIANTS["goal_2027"])
        # the old bug: called bare, right before restore() ran on page load
        assert "watchGoalSections();\n  restore();" not in js
        # the fix: the only call is inside the deferred wrapper
        assert "goalSectionsStarted = true;\n    watchGoalSections();" in js

    def test_goal_section_is_deferred_to_a_genuine_pointer_key_or_wheel_event(self):
        # sol review, round 2: a bare "scroll" listener can't tell a real
        # scroll from restore()'s own programmatic scrollIntoView. None of
        # pointerdown/keydown/wheel/touchstart ever fire from a
        # programmatic scroll, only from something a person actually did.
        js = build_season_review_js(VARIANTS["goal_2027"])
        assert '["pointerdown", "keydown", "wheel", "touchstart"].forEach(function(evt) {' in js
        assert 'window.addEventListener(evt, startWatchingGoalSectionsOnce, { once: true, passive: true });' in js
        assert 'window.addEventListener("scroll", startWatchingGoalSectionsOnce' not in js
        assert 'form.addEventListener("input", startWatchingGoalSectionsOnce' not in js

    def test_goal_section_ignores_restores_own_programmatic_scroll(self):
        # Belt and suspenders alongside the event-type switch above:
        # restoringDraft is true for the "Picked up where you left off"
        # message's smooth-scroll window, and startWatchingGoalSectionsOnce
        # refuses to start while it's set.
        js = build_season_review_js(VARIANTS["goal_2027"])
        assert "if (goalSectionsStarted || restoringDraft) { return; }" in js
        restore_fn = js[js.index("function restore() {"):js.index("/* ── The email:")]
        assert "restoringDraft = true;" in restore_fn
        assert "restoringDraft = false;" in restore_fn

    def test_goal_offer_click_carries_variant_and_plan_type(self):
        # Two CTAs now share this block (race + season, data-plan-type on
        # each) — the click handler must read each cta's own plan type,
        # not hardcode "race" for both.
        js = build_season_review_js(VARIANTS["goal_2027"])
        assert 'ga4("goal_offer_click", { variant: VARIANT, offer_variant: key, plan_type: planType })' in js
        assert 'var planType = cta.getAttribute("data-plan-type") || "race";' in js

    def test_goal_offer_click_is_wired_to_a_click_listener_not_a_timer(self):
        js = build_season_review_js(VARIANTS["goal_2027"])
        start = js.index("cta.addEventListener")
        end = js.index("goal_offer_declined")
        assert "setInterval" not in js[start:end] and "setTimeout" not in js[start:end]

    def test_offer_cta_carries_variant_and_race_into_the_plan_form_link(self):
        # The offer's CTA link starts as the static "?src=goals" (D9's
        # cta_href, web/training-plans-form.js's own entry-surface value
        # space); the offer variant and, when present, the race that sent
        # the visitor here must ride along without touching that src=.
        js = build_season_review_js(VARIANTS["goal_2027"])
        assert "ctaUrl.searchParams.set(\"offer_variant\", key)" in js
        assert "ctaUrl.searchParams.set(\"race\", RACE_SLUG)" in js
        assert 'ctaUrl.searchParams.set("src"' not in js

    def test_offer_cta_also_carries_the_original_entry_src(self):
        # sol review: the home/race surface that originally sent this
        # visitor to /goals/ (ENTRY_SRC) was captured but never carried
        # onward — it must ride into the plan-form link as its own param,
        # not overwrite src=goals.
        js = build_season_review_js(VARIANTS["goal_2027"])
        assert 'ctaUrl.searchParams.set("entry_src", ENTRY_SRC)' in js

    def test_entry_src_and_race_slug_are_validated_before_use(self):
        js = build_season_review_js(VARIANTS["goal_2027"])
        assert '/^[a-z_]{1,24}$/.test(v)' in js       # ENTRY_SRC
        assert '/^[a-z0-9-]{1,80}$/.test(v)' in js    # RACE_SLUG

    def test_goal_hero_click_fires_upstream_not_on_this_page(self):
        # goal_hero_click fires on the page that links to /goals/ — the
        # homepage poster wall (generate_homepage.py, data-ga="goal_hero_click")
        # and the race-page goal strip (generate_neo_brutalist.py
        # build_goal_card) — not on /goals/ itself. This page's job is only
        # to read the ?src=/?race= those two surfaces link with.
        js = build_season_review_js(VARIANTS["goal_2027"])
        assert 'ga4("goal_hero_click"' not in js
        assert "params.src = ENTRY_SRC" in js

    def test_worker_payload_carries_entry_attribution(self):
        js = build_season_review_js(VARIANTS["goal_2027"])
        assert "race_slug: RACE_SLUG" in js
        assert "entry_src: ENTRY_SRC" in js
        assert "goal_type: GOAL_TYPE" in js

    def test_goal_type_is_validated_to_the_fixed_set(self):
        js = build_season_review_js(VARIANTS["goal_2027"])
        assert '/^(finish|beat_time|race_it|same|bigger)$/.test(v)' in js

    def test_outcome_goal_is_prefilled_only_when_empty(self):
        js = build_season_review_js(VARIANTS["goal_2027"])
        assert 'if (goalField && !goalField.value.trim()) {' in js
        assert 'document.getElementById("outcome_goal")' in js

    def test_prefill_templates_mirror_the_race_card(self):
        # goals-2027-funnel-spec.md: this page's prefill templates must not
        # drift from generate_neo_brutalist.py's GOAL_CARD_COPY["goal_lines"]
        # (the strings actually shown on the race-page goal card).
        from generate_neo_brutalist import GOAL_CARD_COPY

        js = build_season_review_js(VARIANTS["goal_2027"])
        for line in GOAL_CARD_COPY["goal_lines"].values():
            assert f'"{line}"' in js, f"prefill template drifted from the race card: {line!r}"

    def test_poster_token_fetch_chain_returns_the_json_parse_promise(self):
        """sol review (BLOCKER #2): the worker fetch's .then(function(r){...})
        must RETURN r.json().then(...), not fire it off unawaited — otherwise
        workerOk resolves before POSTER_TOKEN is set, Promise.all races ahead
        of it, and showResults() can build the Season CTA before the token
        arrives (i.e. with no ?t= almost every time)."""
        js = build_season_review_js(VARIANTS["goal_2027"])
        start = js.index("workerOk = fetch(")
        end = js.index("}).catch(function() { return false; });", start)
        block = js[start:end]
        assert "return r.json().then(function(body)" in block
        assert "POSTER_TOKEN = body.poster_token" in block
        assert "return r.ok;" in block

    def test_season_cta_only_gets_the_token_param_not_the_race_cta(self):
        js = build_season_review_js(VARIANTS["goal_2027"])
        assert 'if (planType === "season" && POSTER_TOKEN)' in js
        assert 'ctaUrl.searchParams.set("t", POSTER_TOKEN)' in js

    def test_only_the_custom_plan_is_offered(self):
        plans = VARIANTS["goal_2027"]["offer"]["plans"]
        assert [p["key"] for p in plans] == ["race"]
        (race,) = plans
        assert "$24/mo" in race["price"]
        assert "$49.99" not in race["price"]
        assert "paid once" not in race["price"]
        assert race["cta_href"].startswith("https://endurelabs.app/sign-up?")

    def test_offer_html_renders_only_the_plan_cta(self):
        html = page("goal_2027")
        assert 'data-plan-type="race"' in html
        assert 'data-plan-type="season"' not in html
        assert "/season-plan/" not in html.split("<script", 1)[0]
        assert html.count('class="gg-sr-offer-plan"') == 3  # 3 offer variants x 1 plan

    def test_offer_cta_has_endure_ga_attributes(self):
        html = page("goal_2027")
        res_start = html.index('<section id="results"')
        results_html = html[res_start:html.index("</section>", res_start)]
        anchors = re.findall(r'<a\b[^>]*data-offer-cta[^>]*>', results_html)
        assert len(anchors) == 3
        for anchor in anchors:
            assert 'data-ga="endure_plan_click"' in anchor
            assert 'data-ga-surface="goals"' in anchor
            assert 'data-ga-discipline="gravel"' in anchor

    def test_offer_cta_preserves_external_origin_in_js_and_delegates_once(self):
        import json
        import shutil
        import subprocess
        from urllib.parse import parse_qs, urlsplit
        from cookie_consent import get_consent_banner_html

        if not shutil.which("node"):
            pytest.skip("node not installed")

        html = page("goal_2027")
        res_start = html.index('<section id="results"')
        results_html = html[res_start:html.index("</section>", res_start)]
        first_anchor = re.search(r'<a\b[^>]*data-offer-cta[^>]*>', results_html).group(0)
        initial_href = re.search(r'href="([^"]+)"', first_anchor).group(1)

        sr_js = build_season_review_js(VARIANTS["goal_2027"])
        assert "ctaUrl.origin === window.location.origin" in sr_js
        assert "ctaUrl.toString()" in sr_js
        sr_inner = re.search(r"<script>(.*)</script>", sr_js, re.S).group(1)
        sr_inner = sr_inner.replace(
            "function showResults(d) {",
            "window.__testShowResults = showResults; function showResults(d) {",
            1,
        )

        consent_html = get_consent_banner_html()
        consent_inner = re.search(r"<script>(.*)</script>", consent_html, re.S).group(1)

        harness = f"""
const vm = require("vm");
function runScenario(initialHref, hasGa) {{
  const events = [];
  function makeEl(attrs) {{
    const attrMap = Object.assign({{}}, attrs || {{}});
    const listeners = {{}};
    const el = {{
      hidden: false,
      style: {{}},
      textContent: "",
      classList: {{ add() {{}}, remove() {{}}, toggle() {{}} }},
      get href() {{ return attrMap.href || ""; }},
      set href(v) {{ attrMap.href = String(v); }},
      getAttribute(k) {{ return Object.prototype.hasOwnProperty.call(attrMap, k) ? attrMap[k] : null; }},
      setAttribute(k, v) {{ attrMap[k] = String(v); }},
      hasAttribute(k) {{ return Object.prototype.hasOwnProperty.call(attrMap, k); }},
      addEventListener(type, fn) {{ (listeners[type] = listeners[type] || []).push(fn); }},
      closest(sel) {{ return sel === "[data-ga]" && hasGa && el.hasAttribute("data-ga") ? el : null; }},
      querySelector() {{ return null; }},
      querySelectorAll() {{ return []; }},
      scrollIntoView() {{}},
      get dataset() {{
        const ds = {{}};
        for (const [k, v] of Object.entries(attrMap)) {{
          if (k.startsWith("data-")) {{
            const camel = k.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase());
            ds[camel] = v;
          }}
        }}
        return ds;
      }},
      _listeners: listeners,
    }};
    return el;
  }}

  const ctaAttrs = {{ href: initialHref, "data-offer-cta": "", "data-plan-type": "race" }};
  if (hasGa) {{
    ctaAttrs["data-ga"] = "endure_plan_click";
    ctaAttrs["data-ga-surface"] = "goals";
    ctaAttrs["data-ga-discipline"] = "gravel";
  }}
  const cta = makeEl(ctaAttrs);
  const pick = makeEl({{ "data-offer-variant": "A" }});
  pick.querySelectorAll = (sel) => (sel === "[data-offer-cta]" ? [cta] : []);

  const results = makeEl({{ id: "results" }});
  results.querySelector = (sel) => (sel === '[data-offer-variant="A"]' ? pick : null);
  const form = makeEl({{ id: "season-form" }});
  const link = makeEl({{ id: "poster-download" }});
  const pFill = makeEl({{ id: "progress-fill" }});
  const pText = makeEl({{ id: "progress-text" }});
  const docListeners = {{}};

  const doc = {{
    cookie: "gg_consent=accepted",
    getElementById(id) {{
      return ({{ results, "season-form": form, "poster-download": link, "progress-fill": pFill, "progress-text": pText }})[id] || null;
    }},
    querySelectorAll(sel) {{ return sel === "[data-offer-variant]" ? [pick] : []; }},
    addEventListener(type, fn) {{ (docListeners[type] = docListeners[type] || []).push(fn); }},
  }};
  const win = {{
    location: {{ href: "https://gravelgodcycling.com/goals/?src=race&race=unbound-200", origin: "https://gravelgodcycling.com", pathname: "/goals/", search: "?src=race&race=unbound-200" }},
    addEventListener() {{}},
  }};
  const sandbox = {{
    window: win,
    document: doc,
    URL,
    URLSearchParams,
    localStorage: {{ getItem() {{ return null; }}, setItem() {{}}, removeItem() {{}} }},
    setTimeout: () => 0,
    clearTimeout: () => {{}},
    Math,
    RegExp,
    Promise,
    JSON,
    Object,
    Array,
    String,
    Number,
    Boolean,
    Error,
    gtag: (cmd, name, params) => events.push({{ cmd, name, params }}),
  }};
  sandbox.window.gtag = sandbox.gtag;
  vm.createContext(sandbox);
  vm.runInContext({json.dumps(consent_inner)}, sandbox);
  vm.runInContext({json.dumps(sr_inner)}, sandbox);
  sandbox.window.__testShowResults({{}});
  for (const fn of (cta._listeners.click || [])) {{ fn({{ target: cta }}); }}
  for (const fn of (docListeners.click || [])) {{ fn({{ target: cta }}); }}
  return {{
    href: cta.href,
    gaRace: cta.getAttribute("data-ga-race"),
    events,
  }};
}}
const ext = runScenario({json.dumps(initial_href)}, true);
const same = runScenario("/products/training-plans/?src=goals", false);
console.log(JSON.stringify({{ ext, same }}));
"""
        proc = subprocess.run(["node", "-e", harness], capture_output=True, text=True, timeout=15)
        assert proc.returncode == 0, proc.stderr
        out = json.loads(proc.stdout)

        ext = out["ext"]
        parsed = urlsplit(ext["href"])
        assert (parsed.scheme, parsed.netloc, parsed.path) == ("https", "endurelabs.app", "/sign-up")
        qs = parse_qs(parsed.query)
        assert qs["race"] == ["unbound-200"]
        assert qs["entry_src"] == ["race"]
        assert qs["utm_source"] == ["gravel-god"]
        assert qs["utm_medium"] == ["goals"]
        assert qs["utm_campaign"] == ["endure_plan"]
        assert qs["offer_variant"] == ["A"]
        assert ext["gaRace"] == "unbound-200"

        endure_events = [e for e in ext["events"] if e["name"] == "endure_plan_click"]
        offer_events = [e for e in ext["events"] if e["name"] == "goal_offer_click"]
        assert len(endure_events) == 1
        assert endure_events[0]["params"] == {
            "brand": "gravel-god",
            "surface": "goals",
            "race_slug": "unbound-200",
            "discipline": "gravel",
            "link_url": ext["href"],
        }
        assert len(offer_events) == 1

        same = out["same"]
        assert same["href"].startswith("/products/training-plans/?src=goals&")
        assert "offer_variant=A" in same["href"]
        assert "race=unbound-200" in same["href"]
        assert "entry_src=race" in same["href"]


class TestWalkthroughMode:
    """D19: a voice-recorded walkthrough. Turned on with ?walkthrough=1 and
    otherwise inert — the IIFE bails on its first line, before it touches
    the DOM, the mic, or anything else. Nothing it does ever leaves the
    browser (see scripts/walkthrough.py for what happens to the files after).
    """

    @pytest.mark.parametrize("slug", ALL)
    def test_present_but_gated_behind_the_flag_on_every_variant(self, slug):
        js = build_walkthrough_js(VARIANTS[slug])
        assert 'get("walkthrough") !== "1"' in js
        # the guard (with its "return") must come before any DOM/mic code —
        # nothing runs unless the flag is set
        guard_pos = js.index('get("walkthrough")')
        assert "return; }" in js[guard_pos:guard_pos + 60]
        for later_code in ("new MediaRecorder(", "document.createElement", "getUserMedia("):
            assert js.index(later_code) > guard_pos

    @pytest.mark.parametrize("slug", ALL)
    def test_no_placeholders_left(self, slug):
        assert not re.search(r"__[A-Z_]+__", build_walkthrough_js(VARIANTS[slug]))

    def test_records_with_mediarecorder(self):
        js = build_walkthrough_js(VARIANTS["goal_2027"])
        assert "new MediaRecorder(" in js
        assert "getUserMedia({ audio: true })" in js

    def test_downloads_one_bundle_and_uploads_nothing(self):
        # Chrome blocks a second automatic download; the first real
        # walkthrough lost its timeline that way. One file carries both.
        js = build_walkthrough_js(VARIANTS["goal_2027"])
        assert '"walkthrough-" + PAGE + "-" + stamp()' in js
        assert js.count('download(name + ".walk.json"') == 2  # with and without audio
        assert 'download(name + ".webm"' not in js
        # nothing is ever POSTed or fetched from this script
        assert "fetch(" not in js and "XMLHttpRequest" not in js and "sendBeacon" not in js

    def test_timeline_logs_section_and_field_events(self):
        js = build_walkthrough_js(VARIANTS["goal_2027"])
        for kind in ('"section"', '"focus"', '"input"', '"click"'):
            assert kind in js

    def test_no_inline_handlers(self):
        assert not re.search(r"\son(click|submit|change|input)=", build_walkthrough_js(VARIANTS["goal_2027"]))

    def test_no_innerhtml(self):
        assert "innerHTML" not in build_walkthrough_js(VARIANTS["goal_2027"])

    def test_appears_on_the_goals_page_and_the_athlete_review(self):
        for slug in ("goal_2027", "athlete"):
            assert "gg-walkthrough-btn" in page(slug)

    def test_flag_off_is_inert_end_to_end(self):
        # the guard sits before every code path that could touch the page —
        # creating the button, requesting the mic, attaching listeners
        js = build_walkthrough_js(VARIANTS["goal_2027"])
        guard_pos = js.index('get("walkthrough")')
        assert js.index("gg-walkthrough-btn") > guard_pos
        assert js.index("addEventListener") > guard_pos


def test_walkthrough_bundle_unpacks_to_audio_and_timeline(tmp_path):
    import base64, json as _json
    sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))
    import walkthrough
    bundle = tmp_path / "walkthrough-goal_2027-20260923-131712.walk.json"
    bundle.write_text(_json.dumps({"timeline": {"page": "goal_2027", "events": []},
                                   "audio": {"mime": "audio/webm", "base64": base64.b64encode(b"RIFF").decode()}}))
    audio = walkthrough.unpack_bundle(bundle)
    assert audio.name == "walkthrough-goal_2027-20260923-131712.webm"
    assert audio.read_bytes() == b"RIFF"
    assert _json.loads(audio.with_suffix(".json").read_text())["page"] == "goal_2027"


def test_whisper_repeats_are_dropped():
    sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))
    import walkthrough
    segs = [{"start": i, "end": i + 1, "text": "What's this?"} for i in range(20)]
    segs.append({"start": 21, "end": 22, "text": "The main body is too complicated."})
    assert [s["text"] for s in walkthrough._dedupe(segs)] == ["What's this?", "The main body is too complicated."]

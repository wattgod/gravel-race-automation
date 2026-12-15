"""Course Dossier race page (mock 6, issue #675): plan-week math, the race
date the plan counts to, and the new first screen and section cards."""

import copy
import json
import re
import sys
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "wordpress"))

import course_dossier as cd  # noqa: E402
import generate_neo_brutalist as gnb  # noqa: E402

ON = date(2026, 11, 17)


# ── Plan-week math ─────────────────────────────────────────────

@pytest.mark.parametrize("n, base, build, spec, taper", [
    (0, 0, 0, 0, 0),
    (1, 0, 0, 0, 1),
    (2, 0, 0, 0, 2),
    (3, 0, 0, 1, 2),
    (10, 0, 0, 8, 2),
    (12, 0, 2, 8, 2),
    (18, 0, 8, 8, 2),
    (29, 11, 8, 8, 2),
])
def test_plan_phases(n, base, build, spec, taper):
    assert cd.plan_phases(n) == {"base": base, "build": build, "specific": spec, "taper": taper}


@pytest.mark.parametrize("n", range(1, 61))
def test_plan_phases_cover_every_week(n):
    ph = cd.plan_phases(n)
    assert sum(ph.values()) == n
    assert ph["taper"] == min(2, n)
    assert ph["specific"] == min(8, n - ph["taper"])
    assert ph["build"] == min(8, n - ph["taper"] - ph["specific"])


def test_weeks_to_counts_whole_weeks():
    # Unbound 200, Sat Jun 5, 2027: 200 days from Nov 17, 2026 -> 29 weeks.
    assert cd.weeks_to(date(2027, 6, 5), ON) == 29
    assert cd.weeks_to(date(2026, 11, 24), ON) == 1
    assert cd.weeks_to(date(2026, 11, 25), ON) == 2
    assert cd.weeks_to(ON, ON) == 0
    assert cd.weeks_to(date(2026, 1, 1), ON) == 0


@pytest.mark.parametrize("n", [1, 4, 5, 9, 29, 33])
def test_plan_weeks_blocks_and_dress_rehearsal(n):
    blocks = cd.plan_weeks(n)
    assert [w["week"] for b in blocks for w in b] == list(range(1, n + 1))
    assert all(len(b) == 4 for b in blocks[:-1])
    assert len(blocks[-1]) == (n % 4 or 4)
    dress = [w["week"] for b in blocks for w in b if w["dress"]]
    assert dress == ([n - 3] if n > 4 else [])
    phases = [w["phase"] for b in blocks for w in b]
    assert phases[-min(2, n):] == ["taper"] * min(2, n)
    # Phases run in order: base, build, race-specific, taper.
    order = {"base": 0, "build": 1, "specific": 2, "taper": 3}
    assert [order[p] for p in phases] == sorted(order[p] for p in phases)


def test_page_script_uses_the_same_math():
    js = cd.get_js()
    for formula in ("Math.min(2, n)", "Math.min(8, n - taper)", "Math.min(8, n - taper - spec)",
                    "n > 4 ? n - 3 : 0", "(w - 1) % 4 === 0", "Math.ceil(Math.round((race - today) / 864e5) / 7)"):
        assert formula in js
    assert "innerHTML" not in js


# ── The date the plan counts to ────────────────────────────────

def _rd(date_specific, editions=(), **extra):
    rd = {"vitals": {"date_specific": date_specific, "course_status": ""},
          "editions": list(editions)}
    rd.update(extra)
    return rd


def test_plan_target_confirmed_date():
    t = cd.plan_target(_rd("2027: June 5 (Saturday, CONFIRMED)"), ON)
    assert t == {"date": date(2027, 6, 5), "kind": "confirmed"}
    assert cd.plan_note(t) == "Counted from today to Sat, Jun 5, 2027."


def test_plan_target_unannounced_uses_last_years_slot_and_says_so():
    t = cd.plan_target(_rd("2026: March 28"), ON)
    assert t["kind"] == "last_year"
    assert t["last"] == date(2026, 3, 28)
    assert t["date"] == date(2027, 3, 27)  # 4th Saturday of March, again
    note = cd.plan_note(t)
    assert "isn't announced" in note and "last year's slot" in note and "Mar 28, 2026" in note


def test_plan_target_estimated_date_is_not_treated_as_confirmed():
    rd = _rd("2027: May 29 (estimated)", editions=[{"year": 2026, "date": "2026-05-30"}])
    t = cd.plan_target(rd, ON)
    assert t["kind"] == "last_year" and t["last"] == date(2026, 5, 30)


def test_plan_target_none_without_any_date_or_when_not_running():
    assert cd.plan_target(_rd(""), ON) is None
    assert cd.plan_target(_rd("2026: March 28", taking_a_break={"label": "Taking a break"}), ON) is None


def test_plan_strip_without_a_runway_is_empty():
    assert cd.build_plan_strip({"date": ON, "kind": "confirmed"}, ON) == ""


# ── Stored course data is used only for the listed route ───────

def _unbound():
    path = ROOT / "race-data" / "unbound-200.json"
    return gnb.normalize_race_data(json.loads(path.read_text()))


def test_elevation_and_map_only_for_the_route_the_race_lists():
    rd = _unbound()
    assert cd.load_elevation(rd) and cd.load_geometry(rd)
    other = copy.deepcopy(rd)
    other["course"]["ridewithgps_id"] = "1"
    assert cd.load_elevation(other) is None and cd.load_geometry(other) is None
    none = copy.deepcopy(rd)
    none["course"]["ridewithgps_id"] = None
    assert cd.load_elevation(none) is None and cd.load_geometry(none) is None


def test_elevation_cache_is_real_route_data():
    for path in sorted((ROOT / "data" / "route-elevation").glob("*.json")):
        rec = json.loads(path.read_text())
        assert rec["source_url"].startswith("https://ridewithgps.com/routes/"), path.name
        assert len(rec["distance_km"]) == len(rec["elevation_m"]) >= 2, path.name
        assert rec["distance_km"] == sorted(rec["distance_km"]), path.name
        assert rec["low_m"] <= min(rec["elevation_m"]) and max(rec["elevation_m"]) <= rec["high_m"], path.name


# ── The page ───────────────────────────────────────────────────

@pytest.fixture(scope="module")
def race_index():
    return json.loads((ROOT / "web" / "race-index.json").read_text())


def _body(html):
    """The page markup, without the inlined stylesheet and scripts."""
    body = html[html.index("<body>"):html.index('id="gg-back-to-top"')]
    return body


@pytest.fixture(scope="module")
def unbound_html(race_index):
    return _body(gnb.generate_page(_unbound(), race_index))


def test_first_screen_order(unbound_html):
    html = unbound_html
    order = ['class="gg-cd-hero', 'class="gg-cd-fold', 'gg-cd-why', 'gg-cd-coursecard',
             'gg-cd-yours', 'class="gg-cd-route"', 'id="deep-dive"']
    positions = [html.index(m) for m in order]
    assert positions == sorted(positions)
    assert html.count('data-page-format="course-dossier"') == 1


def test_hero_has_elevation_profile_and_score(unbound_html):
    hero = unbound_html[unbound_html.index('class="gg-cd-hero'):unbound_html.index('class="gg-cd-fold')]
    assert 'gg-cd-prof--hero' in hero and "ridewithgps.com/routes/46551378" in hero
    assert ">96</b>" in hero and "RATED BY MATTI ROWE" in hero
    m = re.search(r"#(\d+) OF (\d+)", hero)
    assert m and int(m.group(1)) >= 1 and int(m.group(2)) > 100


def test_route_bar_links_only_sections_on_the_page(unbound_html):
    bar = unbound_html[unbound_html.index('class="gg-cd-route"'):unbound_html.index('id="deep-dive"')]
    stops = re.findall(r'data-cd-stop="([^"]+)"', bar)
    assert stops[:2] == ["ratings", "course"]
    for anchor in stops:
        assert f'id="{anchor}"' in unbound_html
    assert 'href="#plan"' in bar and 'id="plan"' in unbound_html


def test_section_cards_present(unbound_html):
    for anchor in ("ratings", "course", "race-day", "should", "logistics", "history",
                   "from-the-field", "finish-time", "citations"):
        assert f'id="{anchor}"' in unbound_html, anchor


def test_rating_citations_resolve(unbound_html):
    ratings = unbound_html[unbound_html.index('id="ratings"'):unbound_html.index('id="course"')]
    refs = set(re.findall(r'href="#gg-citation-(\d+)"', ratings))
    assert refs
    for n in refs:
        assert f'id="gg-citation-{n}"' in unbound_html


def test_custom_plan_offer_shows_only_the_rate(race_index):
    # All active races (including undated ones) now route to Endure Labs ($24/mo, 14-day free trial).
    rd = gnb.load_race_data(ROOT / "race-data" / "leadville-100.json")
    rd["vitals"]["date_specific"] = "2027: TBD"
    html = _body(gnb.generate_page(rd, race_index))
    yours = html[html.index('gg-cd-yours'):html.index('class="gg-cd-route"')]
    assert "$24/month" in yours
    assert "Train for this race in Endure" in yours and 'data-cta="approved_endure_plan"' in yours
    for banned in ("$49.99", "every 4 weeks", "payments", " in all", "total of"):
        assert banned not in yours.lower(), banned


def test_unbound_plan_offer_uses_endure(unbound_html):
    yours = unbound_html[unbound_html.index('gg-cd-yours'):unbound_html.index('class="gg-cd-route"')]
    assert "Train for this race in Endure" in yours
    assert 'data-cta="approved_endure_plan"' in yours
    assert cd.PRICE_RATE not in yours
    assert "data-cd-weeks" in yours and "data-cd-estimator" in yours


def test_page_keeps_schema_and_unique_ids(race_index):
    full = gnb.generate_page(_unbound(), race_index)
    assert full.count('<script type="application/ld+json">') >= 2
    assert '<link rel="canonical" href="https://gravelgodcycling.com/race/unbound-200/">' in full
    ids = re.findall(r'\bid="([^"]+)"', full)
    assert len(ids) == len(set(ids)), sorted({i for i in ids if ids.count(i) > 1})


def test_race_without_route_data_hides_the_drawings(race_index):
    rd = _unbound()
    rd["course"]["ridewithgps_id"] = None
    html = _body(gnb.generate_page(rd, race_index))
    assert "gg-cd-prof" not in html and '<svg class="gg-cd-map' not in html
    assert "gg-cd-hero--flat" in html


def test_suppressed_marketing_drops_every_plan_ask(race_index):
    rd = _unbound()
    rd["taking_a_break"] = {"label": "Taking a break", "line": "No 2027 edition."}
    html = _body(gnb.generate_page(rd, race_index))
    assert "Start my plan" not in html and "route_bar_plan" not in html
    assert "Train for this race in Endure" not in html
    assert 'data-measure-section="custom-plan"' not in html
    assert "four weeks" not in html


def test_no_innerhtml_in_module():
    src = (ROOT / "wordpress" / "course_dossier.py").read_text()
    assert "innerHTML" not in src


def test_race_day_temperatures_cite_the_weather_archive(unbound_html):
    day = unbound_html[unbound_html.index('id="race-day"'):unbound_html.index('id="should"')]
    n = re.search(r'href="#gg-citation-(\d+)"', day).group(1)
    assert f'id="gg-citation-{n}"' in unbound_html
    item = unbound_html[unbound_html.index(f'id="gg-citation-{n}"'):]
    assert "open-meteo.com" in item[:400]
    assert "Open-Meteo" not in day


# ── Review fixes ───────────────────────────────────────────────

def test_race_day_does_not_claim_the_date_is_unannounced():
    t = cd.plan_target(_rd("2026: November 17 (Tuesday, CONFIRMED)"), ON)
    assert t == {"date": ON, "kind": "confirmed"}
    card = cd.build_yours_card({"name": "Test Race"}, planner_route=None, plan_href="/plan", coaching_href=None,
                               target=t, on=ON)
    assert "race day" in card and "isn" not in card


def test_course_mark_labels_near_the_finish_sit_left_of_the_line():
    rd = _unbound()
    elev = cd.load_elevation(rd)
    total = elev["distance_km"][-1] / 1.609344
    html = cd.elevation_figure(elev, [{"mile": round(total - 0.5, 1)}, {"mile": 10}], variant="course")
    end = re.findall(r'<span class="gg-cd-prof-ml([^"]*)"', html)
    assert end == ["", " gg-cd-prof-ml--end"]
    close = cd.elevation_figure(elev, [{"mile": 100}, {"mile": 101}], variant="course")
    assert close.count('class="gg-cd-prof-mark"') == 2 and close.count("gg-cd-prof-ml") == 1
    assert ".gg-cd-prof-marks span.gg-cd-prof-ml--end{transform:translateX(-100%)" in cd.get_css()


def test_estimator_converts_pounds_when_the_planner_reads_kilograms():
    js = cd.get_js()
    assert "data-units][aria-pressed=\"true\"]" in js and "0.45359237" in js


def test_citation_links_open_the_collapsed_sources_on_phones(race_index):
    full = gnb.generate_page(_unbound(), race_index)
    assert ".gg-cd-track a, .gg-cd-cite')" in full


def test_elevation_claims_cite_the_route_the_race_already_lists(unbound_html):
    rd = _unbound()
    n = next(i for i, c in enumerate(rd["citations"], 1) if "routes/46551378" in c["url"])
    hero = unbound_html[unbound_html.index('class="gg-cd-hero'):unbound_html.index('class="gg-cd-fold')]
    card = unbound_html[unbound_html.index('gg-cd-coursecard'):unbound_html.index('gg-cd-yours')]
    course = unbound_html[unbound_html.index('id="course"'):]
    marker = f'href="#gg-citation-{n}">[{n}]</a>'
    assert marker in hero and marker in course[:course.index("</figcaption>") + 20]
    assert "high point" + marker.replace('href=', '<a class="gg-cd-cite" href=', 1) in card


def test_uncited_route_gets_its_own_numbered_source(race_index):
    rd = _unbound()
    rd["citations"] = [c for c in rd["citations"] if "ridewithgps" not in c["url"]]
    html = _body(gnb.generate_page(rd, race_index))
    n, item = cd.route_citation(rd, cd.load_elevation(rd), 99)
    assert item and n == 99
    numbers = [int(x) for x in re.findall(r'id="gg-citation-(\d+)"', html)]
    assert numbers == list(range(1, len(numbers) + 1))
    route_n = next(k for k in numbers if "ridewithgps.com/routes/46551378"
                   in html[html.index(f'id="gg-citation-{k}"'):][:400])
    assert f'href="#gg-citation-{route_n}">[{route_n}]</a>' in html


def test_dossier_css_uses_brand_tokens_not_colour_literals():
    css = cd.get_css()
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(|hsla?\(", css)
    assert "backdrop-filter" not in css


# ── GG×Glyph marks (#680) ───────────────────────────────────────

def _rule(css: str, selector: str) -> str:
    i = css.index(selector + "{")
    return css[i:css.index("}", i)]


def test_cobalt_is_a_brand_token():
    from brand_tokens import COLORS, get_tokens_css
    assert COLORS["cobalt"] == "#3c6599"
    assert "--gg-color-cobalt: #3c6599;" in get_tokens_css()


def test_route_bar_marks_state_with_dots():
    css = cd.get_css()
    ahead = _rule(css, ".gg-cd-track a i")
    assert "border-radius:50%" in ahead and "inset 0 0 0 2.5px var(--cd-ink3)" in ahead
    assert "background:var(--cd-ink)" in _rule(css, ".gg-cd-track a.gg-cd-past i")
    now = _rule(css, ".gg-cd-rider-dot")
    assert "background:var(--cd-now)" in now and "0 0 0 5.5px var(--cd-now)" in now


@pytest.mark.parametrize("selector", [".gg-cd-buy", ".gg-cd-cta", ".gg-cd-ghost"])
def test_real_buttons_are_chamfered(selector):
    rule = _rule(cd.get_css(), selector)
    assert "clip-path:var(--cd-chamfer)" in rule
    assert "border-radius:8px" not in rule


def test_cobalt_only_marks_current_and_focus():
    css = cd.get_css()
    uses = [m.start() for m in re.finditer(r"var\(--cd-now\)", css)]
    rules = {css[css.rfind("}", 0, u) + 1:css.index("{", css.rfind("}", 0, u) + 1)].strip() for u in uses}
    assert rules == {".gg-cd-rider-dot",
                     ".gg-cd-ghost:focus-visible,.gg-cd-buy:focus-visible,.gg-cd-cta:focus-visible"}


def test_own_label_drops_a_leading_the():
    import course_dossier
    assert course_dossier._own("The Mid South") == "Mid South"
    assert course_dossier._own("Unbound Gravel 200") == "Unbound Gravel 200"
    assert course_dossier._own("Theodore Ride") == "Theodore Ride"

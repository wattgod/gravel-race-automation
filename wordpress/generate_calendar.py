#!/usr/bin/env python3
"""
Generate a standalone race calendar page for SEO.

Creates /race/calendar/{season}/index.html for the season riders are planning
(season.season_year()) plus an archive page for every earlier season since
FIRST_CALENDAR_YEAR. On the season page each race sits in the month of its
next edition: the stored date when the profile has one, otherwise the date
projected from the last edition (season.estimate_next), marked "Est.". Only
when nothing can be projected does it sit in the month it last ran, marked
"{season} date TBA". /race/calendar/ itself is a
302 to the season page (scripts/push_wordpress.py REDIRECT_BLOCK).
Targets queries like "gravel race calendar 2026", "gravel racing schedule",
"gravel events this month".

Features:
  - Month-by-month sections with race cards
  - Filter by tier and region (JavaScript client-side)
  - Monthly race count summary
  - JSON-LD (CollectionPage + BreadcrumbList + Event schema per race)
  - Substack CTA for calendar updates

Usage:
    python wordpress/generate_calendar.py
"""

import argparse
import html as html_mod
import json
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
sys.path.append(str(Path(__file__).parent.parent / "scripts"))
from race_facts import is_ranked, may_estimate  # noqa: E402
from season import PAST, estimate_next, parse_edition, season_year  # noqa: E402
from brand_tokens import COLORS, get_ab_head_snippet, get_favicon_head_snippet, get_font_face_css, get_ga4_head_snippet, get_tokens_css, SITE_BASE_URL
from endure_offer import ENDURE_TRIAL_NOTE, endure_signup_url
from shared_header import get_site_header_css, get_site_header_html, get_site_header_js
from shared_footer import get_mega_footer_css, get_mega_footer_html
from cookie_consent import get_consent_banner_html

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SEASON_YEAR = season_year()  # rider-facing season; rolls over in September
# First season with a calendar page; every season from here to SEASON_YEAR - 1
# is regenerated as an archive (those URLs rank, so they stay live).
FIRST_CALENDAR_YEAR = 2026

TIER_NAMES = {1: "Elite", 2: "Contender", 3: "Solid", 4: "Roster"}
TIER_COLORS = {
    1: COLORS["primary_brown"],
    2: COLORS["secondary_brown"],
    3: COLORS["warm_brown"],
    4: "#5e6868",
}

MONTHS = [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
]

REGIONS = ["West", "Midwest", "South", "Northeast", "Europe", "North America", "Oceania", "Africa", "Asia", "South America"]


def esc(text) -> str:
    return html_mod.escape(str(text)) if text else ""


def load_editions(slugs) -> tuple[dict, frozenset]:
    """(slug -> race.vitals.date_specific, slugs never to estimate) from race-data/.

    Missing files are skipped. The second item lists races that
    ``race_facts.may_estimate`` rules out (not running, source blocked).
    """
    editions, fixed = {}, set()
    for slug in slugs:
        path = PROJECT_ROOT / "race-data" / f"{slug}.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        race = data.get("race", data)
        editions[slug] = (race.get("vitals") or {}).get("date_specific")
        if not may_estimate(race):
            fixed.add(slug)
    return editions, frozenset(fixed)


def place_race(race: dict, year: int, date_specific, season: int = None, *,
               project: bool = True, on=None):
    """Where a race sits on the ``year`` calendar.

    Returns (month name or "TBD", kind, label, day) or None when the race's
    next edition is after ``year``. kind is "confirmed", "estimated" (stored
    as an estimate, or projected from a past edition when ``project``),
    "tba" (season page, nothing to project: placed in the month it last ran)
    or "archived" (earlier season).
    """
    season = SEASON_YEAR if season is None else season
    ed = parse_edition(date_specific)
    fallback = race.get("month") if race.get("month") in MONTHS else "TBD"
    if (year >= season and project and is_ranked(race)
            and ed.state(on) == PAST):
        est = estimate_next(ed, on)
        if est and est.year == year:
            ed = est
    if ed.year == year and ed.month:
        month = MONTHS[ed.month - 1]
        when = f"{month[:3]} {ed.day}" if ed.day else month[:3]
        if year < season:
            return month, "archived", when if ed.day else "", ed.day or 99
        if ed.estimated:
            return month, "estimated", f"Est. {when}", ed.day or 99
        return month, "confirmed", when if ed.day else f"{when} · day TBA", ed.day or 99
    if year < season:
        return fallback, "archived", "", 99
    if ed.year and ed.year > year:
        return None
    month = MONTHS[ed.month - 1] if ed.month else fallback
    return month, "tba", f"{year} date TBA", 99


def build_calendar_page(races: list, year: int = None, editions: dict = None,
                        fixed: frozenset = frozenset()) -> str:
    """Generate the calendar page for ``year`` (default: the current season).

    ``fixed``: slugs whose past edition is never projected (``load_editions``).
    """
    year = SEASON_YEAR if year is None else year
    archive = year < SEASON_YEAR
    editions = editions or {}
    # A calendar lists races that are happening; not-running races are out.
    by_month = defaultdict(list)
    placed = []
    for r in races:
        if not is_ranked(r):
            continue
        spot = place_race(r, year, editions.get(r.get("slug")),
                          project=r.get("slug") not in fixed)
        if spot is None:
            continue
        month, kind, label, day = spot
        entry = dict(r, _kind=kind, _label=label, _day=day)
        by_month[month].append(entry)
        placed.append(entry)
    races = placed

    # Dated races first (by day), then by score
    for month in by_month:
        by_month[month].sort(key=lambda x: (x["_day"], -x.get("overall_score", 0)))

    # Extract unique regions for filter
    regions = sorted(set(r.get("region", "") for r in races if r.get("region")))

    # Month summary bar
    summary_items = []
    for m in MONTHS:
        count = len(by_month.get(m, []))
        summary_items.append(f'<a href="#month-{m.lower()}" class="gg-cal-summary-item">'
                             f'<span class="gg-cal-summary-month">{m[:3]}</span>'
                             f'<span class="gg-cal-summary-count">{count}</span></a>')
    summary_bar = "\n    ".join(summary_items)

    # Month sections
    month_sections = []
    for m in MONTHS:
        month_races = by_month.get(m, [])
        if not month_races:
            month_sections.append(
                f'<section id="month-{m.lower()}" class="gg-cal-month" data-month="{m}">'
                f'<h2>{m} <span class="gg-cal-month-count">0 races</span></h2>'
                f'<p class="gg-cal-empty">No races in {m}.</p></section>'
            )
            continue

        cards = []
        for r in month_races:
            score = r.get("overall_score", 0)
            tier = r.get("tier", 3)
            tier_color = TIER_COLORS.get(tier, COLORS["warm_brown"])
            region = r.get("region", "")

            stat_parts = []
            dist = r.get("distance_mi")
            elev = r.get("elevation_ft")
            if dist:
                stat_parts.append(f"{dist} mi")
            if elev:
                try:
                    stat_parts.append(f"{int(elev):,} ft")
                except (ValueError, TypeError):
                    pass
            stats = " · ".join(stat_parts)

            date_html = (
                f'<div class="gg-cal-card-date gg-cal-card-date--{r["_kind"]}">{esc(r["_label"])}</div>' if r["_label"] else "")
            cards.append(
                f'<a href="/race/{esc(r["slug"])}/" class="gg-cal-card" '
                f'data-tier="{tier}" data-region="{esc(region)}" data-date="{r["_kind"]}">'
                f'<div class="gg-cal-card-score" style="color:{tier_color}">{score}</div>'
                f'<div class="gg-cal-card-body">'
                f'<div class="gg-cal-card-tier" style="border-color:{tier_color}">T{tier}</div>'
                f'{date_html}'
                f'<div class="gg-cal-card-name">{esc(r["name"])}</div>'
                f'<div class="gg-cal-card-location">{esc(r.get("location",""))}</div>'
                f'<div class="gg-cal-card-stats">{esc(stats)}</div>'
                f'</div></a>'
            )

        cards_html = "\n      ".join(cards)
        month_sections.append(
            f'<section id="month-{m.lower()}" class="gg-cal-month" data-month="{m}">'
            f'<h2>{m} <span class="gg-cal-month-count">{len(month_races)} '
            f'{"race" if len(month_races) == 1 else "races"}</span></h2>'
            f'<div class="gg-cal-grid">{cards_html}</div></section>'
        )

    months_html = "\n\n  ".join(month_sections)

    # TBD races
    tbd_races = by_month.get("TBD", [])
    tbd_section = ""
    if tbd_races:
        tbd_cards = []
        for r in tbd_races:
            score = r.get("overall_score", 0)
            tier = r.get("tier", 3)
            tier_color = TIER_COLORS.get(tier, COLORS["warm_brown"])
            tbd_cards.append(
                f'<a href="/race/{esc(r["slug"])}/" class="gg-cal-card" data-tier="{tier}">'
                f'<div class="gg-cal-card-score" style="color:{tier_color}">{score}</div>'
                f'<div class="gg-cal-card-body">'
                f'<div class="gg-cal-card-name">{esc(r["name"])}</div>'
                f'<div class="gg-cal-card-location">{esc(r.get("location",""))}</div>'
                f'</div></a>'
            )
        tbd_section = (
            f'<section class="gg-cal-month"><h2>Date TBD '
            f'<span class="gg-cal-month-count">{len(tbd_races)} races</span></h2>'
            f'<div class="gg-cal-grid">{"".join(tbd_cards)}</div></section>'
        )

    canonical = f"{SITE_BASE_URL}/race/calendar/{year}/"
    endure_url = endure_signup_url(medium="calendar", campaign="endure_plan", content=f"calendar-{year}")
    if archive:
        hero_sub = (f'{len(races)} events &middot; '
                    f'<a href="/race/calendar/{SEASON_YEAR}/">{SEASON_YEAR} calendar &rarr;</a>')
    else:
        confirmed = sum(1 for r in races if r["_kind"] == "confirmed")
        hero_sub = f"{len(races)} events worldwide &middot; {confirmed} dates confirmed"
    other_years = "".join(
        f' &middot;\n    <a href="/race/calendar/{y}/">{y} calendar</a>'
        for y in range(FIRST_CALENDAR_YEAR, SEASON_YEAR + 1) if y != year
    )
    title = f"Gravel Race Calendar {year} — All {len(races)} Events | Gravel God"
    description = (
        f"Complete {year} gravel race calendar with {len(races)} events worldwide. "
        f"Filter by tier and region. Find your next race."
    )

    font_face = get_font_face_css()
    tokens = get_tokens_css()

    # Tier filter buttons
    tier_buttons = '<button class="gg-cal-filter-btn active" data-tier="all">All</button>'
    for t in [1, 2, 3, 4]:
        count = sum(1 for r in races if r.get("tier") == t)
        tier_buttons += f'<button class="gg-cal-filter-btn" data-tier="{t}">T{t} ({count})</button>'

    # Region filter
    region_options = '<option value="all">All Regions</option>'
    for reg in regions:
        count = sum(1 for r in races if r.get("region") == reg)
        region_options += f'<option value="{esc(reg)}">{esc(reg)} ({count})</option>'

    breadcrumb_jsonld = json.dumps({
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": "Home", "item": f"{SITE_BASE_URL}/"},
            {"@type": "ListItem", "position": 2, "name": "Gravel Races", "item": f"{SITE_BASE_URL}/gravel-races/"},
            {"@type": "ListItem", "position": 3, "name": f"Calendar {year}", "item": canonical},
        ],
    }, ensure_ascii=False, indent=2)

    return f'''<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{esc(title)}</title>
  <meta name="description" content="{esc(description)}">
  <meta name="robots" content="index, follow">
  <link rel="canonical" href="{esc(canonical)}">
  {get_favicon_head_snippet()}
  <meta property="og:title" content="{esc(title)}">
  <meta property="og:description" content="{esc(description)}">
  <meta property="og:type" content="website">
  <meta property="og:url" content="{esc(canonical)}">
  <script type="application/ld+json">
  {breadcrumb_jsonld}
  </script>
  <style>
{font_face}
{tokens}

body {{ margin: 0; background: var(--gg-color-warm-paper); }}
*, *::before, *::after {{ border-radius: 0 !important; box-shadow: none !important; }}

.gg-cal-page {{
  max-width: 1200px;
  margin: 0 auto;
  padding: 0 24px;
  font-family: var(--gg-font-data);
  color: var(--gg-color-dark-brown);
}}

{get_site_header_css()}

.gg-cal-breadcrumb {{ font-size: 11px; color: var(--gg-color-secondary-brown); padding: 12px 0; letter-spacing: 0.5px; }}
.gg-cal-breadcrumb a {{ color: var(--gg-color-secondary-brown); text-decoration: none; }}

.gg-cal-hero {{
  background: var(--gg-color-dark-brown);
  color: var(--gg-color-warm-paper);
  padding: 48px 32px;
  margin: 0 -24px;
  text-align: center;
}}
.gg-cal-hero h1 {{ font-family: var(--gg-font-editorial); font-size: 36px; font-weight: 700; margin: 0 0 8px; }}
.gg-cal-hero-sub {{ font-size: 13px; color: var(--gg-color-tan); letter-spacing: 1px; }}

/* Summary bar */
.gg-cal-summary {{
  display: flex;
  border-bottom: 2px solid var(--gg-color-dark-brown);
  overflow-x: auto;
}}
.gg-cal-summary-item {{
  flex: 1;
  text-align: center;
  padding: 10px 4px;
  text-decoration: none;
  color: var(--gg-color-dark-brown);
  border-right: 1px solid var(--gg-color-sand);
  min-width: 50px;
}}
.gg-cal-summary-item:last-child {{ border-right: none; }}
.gg-cal-summary-item:hover {{ background: var(--gg-color-sand); }}
.gg-cal-summary-month {{ display: block; font-size: 10px; font-weight: 700; letter-spacing: 1px; text-transform: uppercase; }}
.gg-cal-summary-count {{ display: block; font-family: var(--gg-font-editorial); font-size: 20px; font-weight: 700; margin-top: 2px; }}

/* Filters */
.gg-cal-filters {{
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 16px 0;
  border-bottom: 2px solid var(--gg-color-sand);
  flex-wrap: wrap;
}}
.gg-cal-filter-label {{ font-size: 10px; font-weight: 700; letter-spacing: 2px; text-transform: uppercase; color: var(--gg-color-secondary-brown); }}
.gg-cal-filter-btn {{
  padding: 4px 10px;
  font-size: 11px;
  font-weight: 700;
  border: 2px solid var(--gg-color-dark-brown);
  background: transparent;
  color: var(--gg-color-dark-brown);
  cursor: pointer;
  font-family: var(--gg-font-data);
}}
.gg-cal-filter-btn.active {{ background: var(--gg-color-dark-brown); color: var(--gg-color-warm-paper); }}
.gg-cal-filter-btn:hover:not(.active) {{ background: var(--gg-color-sand); }}
.gg-cal-filter-select {{
  padding: 4px 8px;
  font-size: 11px;
  border: 2px solid var(--gg-color-dark-brown);
  background: transparent;
  font-family: var(--gg-font-data);
  color: var(--gg-color-dark-brown);
}}

/* Month sections */
.gg-cal-month {{ margin: 32px 0; }}
.gg-cal-month h2 {{
  font-family: var(--gg-font-editorial);
  font-size: 24px;
  font-weight: 700;
  margin: 0 0 16px;
  padding-bottom: 8px;
  border-bottom: 2px solid var(--gg-color-dark-brown);
}}
.gg-cal-month-count {{ font-size: 13px; color: var(--gg-color-secondary-brown); font-weight: 400; }}
.gg-cal-empty {{ font-size: 13px; color: var(--gg-color-secondary-brown); font-style: italic; }}

/* Cards */
.gg-cal-grid {{ display: flex; flex-direction: column; gap: 0; }}
.gg-cal-card {{
  display: flex;
  align-items: stretch;
  border-bottom: 1px solid var(--gg-color-sand);
  text-decoration: none;
  color: inherit;
  transition: background 0.15s;
  padding: 0;
}}
.gg-cal-card:hover {{ background: var(--gg-color-sand); }}
.gg-cal-card-score {{
  display: flex;
  align-items: center;
  justify-content: center;
  min-width: 48px;
  font-family: var(--gg-font-editorial);
  font-size: 18px;
  font-weight: 700;
  padding: 8px;
}}
.gg-cal-card-body {{ flex: 1; padding: 8px 12px; }}
.gg-cal-card-tier {{
  display: inline-block;
  font-size: 9px;
  font-weight: 700;
  letter-spacing: 1px;
  padding: 0 4px;
  border: 1px solid;
  margin-right: 6px;
}}
.gg-cal-card-name {{ font-family: var(--gg-font-editorial); font-size: 14px; font-weight: 700; display: inline; }}
.gg-cal-card-location {{ font-size: 10px; color: var(--gg-color-secondary-brown); text-transform: uppercase; letter-spacing: 0.5px; margin-top: 2px; }}
.gg-cal-card-date {{ font-size: 10px; font-weight: 700; letter-spacing: 1px; text-transform: uppercase; color: var(--gg-color-teal); margin-bottom: 2px; }}
.gg-cal-card-date--estimated, .gg-cal-card-date--tba {{ color: var(--gg-color-secondary-brown); }}
.gg-cal-hero-sub a {{ color: var(--gg-color-warm-paper); }}
.gg-cal-card-stats {{ font-size: 10px; color: var(--gg-color-secondary-brown); }}
.gg-cal-card[data-hidden="true"] {{ display: none; }}

/* CTA */
.gg-cal-cta {{
  background: var(--gg-color-dark-brown);
  color: var(--gg-color-warm-paper);
  padding: 36px 32px;
  margin: 32px -24px;
  border-top: 3px solid var(--gg-color-teal);
  border-bottom: 3px solid var(--gg-color-teal);
  text-align: center;
}}
.gg-cal-cta-kicker {{
  display: inline-block;
  font-size: 10px;
  font-weight: 700;
  letter-spacing: 2px;
  text-transform: uppercase;
  color: var(--gg-color-light-teal);
  margin-bottom: 8px;
}}
.gg-cal-cta h2 {{ font-family: var(--gg-font-editorial); font-size: 24px; color: var(--gg-color-warm-paper); margin: 0 0 12px; border: none; }}
.gg-cal-cta p {{ font-family: var(--gg-font-editorial); font-size: 15px; line-height: 1.6; color: var(--gg-color-tan); max-width: 560px; margin: 0 auto 18px; }}
.gg-cal-cta-btn {{
  display: inline-block;
  padding: 12px 28px;
  font-family: var(--gg-font-data);
  font-size: 12px;
  font-weight: 700;
  letter-spacing: 2px;
  text-transform: uppercase;
  text-decoration: none;
  border: 2px solid var(--gg-color-teal);
  background: var(--gg-color-teal);
  color: var(--gg-color-white);
  transition: background-color 0.2s, color 0.2s, border-color 0.2s;
}}
.gg-cal-cta-btn:hover {{ background: var(--gg-color-warm-paper); color: var(--gg-color-dark-brown); border-color: var(--gg-color-warm-paper); }}
.gg-cal-cta-terms {{ font-family: var(--gg-font-data); font-size: 11px; color: var(--gg-color-tan); margin: 12px auto 0 !important; }}
.gg-cal-capture {{
  margin-top: 24px;
  padding-top: 20px;
  border-top: 1px solid var(--gg-color-primary-brown);
}}
.gg-cal-capture-label {{
  font-family: var(--gg-font-data);
  font-size: 11px;
  letter-spacing: 1px;
  text-transform: uppercase;
  color: var(--gg-color-tan);
  margin: 0 auto 10px !important;
}}
.gg-cal-capture-form {{
  display: flex;
  gap: 8px;
  max-width: 420px;
  margin: 0 auto;
}}
.gg-cal-capture-input {{
  flex: 1;
  padding: 10px 12px;
  border: 2px solid var(--gg-color-tan);
  background: var(--gg-color-warm-paper);
  color: var(--gg-color-dark-brown);
  font-family: var(--gg-font-data);
  font-size: 13px;
}}
.gg-cal-capture-submit {{
  padding: 10px 18px;
  border: 2px solid var(--gg-color-gold);
  background: var(--gg-color-gold);
  color: var(--gg-color-white);
  font-family: var(--gg-font-data);
  font-size: 11px;
  font-weight: 700;
  letter-spacing: 1.5px;
  text-transform: uppercase;
  cursor: pointer;
}}
.gg-cal-capture-submit:hover {{ background: var(--gg-color-light-gold); border-color: var(--gg-color-light-gold); color: var(--gg-color-dark-brown); }}
.gg-cal-capture-msg {{ font-family: var(--gg-font-data); font-size: 12px; color: var(--gg-color-light-teal); margin: 10px auto 0 !important; }}

{get_mega_footer_css()}

.gg-cal-footer {{
  padding: 24px 0;
  margin-top: 32px;
  border-top: 4px double var(--gg-color-dark-brown);
  text-align: center;
  font-size: 11px;
  color: var(--gg-color-secondary-brown);
  letter-spacing: 1px;
  text-transform: uppercase;
}}
.gg-cal-footer a {{ color: var(--gg-color-secondary-brown); text-decoration: none; }}

@media (max-width: 768px) {{
  .gg-cal-hero {{ padding: 32px 20px; }}
  .gg-cal-hero h1 {{ font-size: 28px; }}
}}
@media (max-width: 480px) {{
  .gg-cal-page {{ padding: 0 12px; }}
  .gg-cal-hero {{ padding: 24px 12px; margin: 0 -12px; }}
  .gg-cal-hero h1 {{ font-size: 22px; }}
  .gg-cal-cta {{ margin: 32px -12px; padding: 24px 16px; }}
}}
  </style>
  {get_ga4_head_snippet()}
  {get_ab_head_snippet()}
</head>
<body>

<div class="gg-cal-page">

  {get_site_header_html(active="races")}

  <div class="gg-cal-breadcrumb">
    <a href="/">Home</a> &rsaquo; <a href="/gravel-races/">Gravel Races</a> &rsaquo; Calendar {year}
  </div>

  <section class="gg-cal-hero">
    <h1>{year} Gravel Race Calendar</h1>
    <div class="gg-cal-hero-sub">{hero_sub}</div>
  </section>

  <div class="gg-cal-summary">
    {summary_bar}
  </div>

  <div class="gg-cal-filters">
    <span class="gg-cal-filter-label">Tier:</span>
    {tier_buttons}
    <span class="gg-cal-filter-label" style="margin-left:12px">Region:</span>
    <select class="gg-cal-filter-select" id="gg-cal-region-filter">
      {region_options}
    </select>
  </div>

  {months_html}

  {tbd_section}

  <section class="gg-cal-cta">
    <span class="gg-cal-cta-kicker">ENDURE RACE PLANNER</span>
    <h2>Picked Your {year} Target Race?</h2>
    <p>Build an adaptive gravel training plan in Endure calibrated to your race date, distance, and weekly hours.</p>
    <a href="{esc(endure_url)}" class="gg-cal-cta-btn" data-ga="endure_plan_click" data-ga-surface="calendar" data-ga-discipline="gravel" data-ab="endure_cta_btn">Start Free 14-Day Trial</a>
    <p class="gg-cal-cta-terms">{esc(ENDURE_TRIAL_NOTE)}. Cancel anytime.</p>
    <div class="gg-cal-capture">
      <p class="gg-cal-capture-label">Or get {year} date changes &amp; registration alerts by email:</p>
      <form id="gg-cal-email-form" class="gg-cal-capture-form">
        <input type="email" name="email" class="gg-cal-capture-input" placeholder="you@example.com" required aria-label="Email address">
        <input type="text" name="website" style="display:none" tabindex="-1" autocomplete="off">
        <button type="submit" class="gg-cal-capture-submit">Get Alerts</button>
      </form>
    </div>
  </section>

  <footer class="gg-cal-footer">
    <a href="/">Gravel God</a> &middot; {len(races)} races &middot;
    <a href="/gravel-races/">Search All</a> &middot;
    <a href="/race/methodology/">Methodology</a>{other_years}
  </footer>

</div>

{get_mega_footer_html()}

<script>
{get_site_header_js()}
(function() {{
  var tierBtns = document.querySelectorAll('.gg-cal-filter-btn');
  var regionSel = document.getElementById('gg-cal-region-filter');
  var cards = document.querySelectorAll('.gg-cal-card');
  var activeTier = 'all';
  var activeRegion = 'all';

  function applyFilters() {{
    cards.forEach(function(card) {{
      var tierMatch = activeTier === 'all' || card.getAttribute('data-tier') === activeTier;
      var regionMatch = activeRegion === 'all' || card.getAttribute('data-region') === activeRegion;
      card.setAttribute('data-hidden', !(tierMatch && regionMatch));
    }});
    // Update month counts
    document.querySelectorAll('.gg-cal-month').forEach(function(section) {{
      var visible = section.querySelectorAll('.gg-cal-card:not([data-hidden="true"])').length;
      var countEl = section.querySelector('.gg-cal-month-count');
      if (countEl) countEl.textContent = visible + (visible === 1 ? ' race' : ' races');
    }});
  }}

  tierBtns.forEach(function(btn) {{
    btn.addEventListener('click', function() {{
      tierBtns.forEach(function(b) {{ b.classList.remove('active'); }});
      btn.classList.add('active');
      activeTier = btn.getAttribute('data-tier');
      applyFilters();
    }});
  }});

  if (regionSel) {{
    regionSel.addEventListener('change', function() {{
      activeRegion = regionSel.value;
      applyFilters();
    }});
  }}

  var calForm = document.getElementById('gg-cal-email-form');
  if (calForm) {{
    calForm.addEventListener('submit', function(e) {{
      e.preventDefault();
      var email = calForm.email.value.trim();
      if (!email || !/^[^\\s@]+@[^\\s@]+\\.[^\\s@]+$/.test(email)) return;
      if (calForm.website && calForm.website.value) return;
      var btn = calForm.querySelector('button[type="submit"]');
      if (btn) btn.disabled = true;
      fetch('https://fueling-lead-intake.gravelgodcoaching.workers.dev', {{
        method: 'POST',
        headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify({{ email: email, source: 'calendar', website: calForm.website.value }})
      }}).then(function(r) {{
        if (!r.ok) throw new Error('bad status');
        if (typeof gtag === 'function') gtag('event', 'email_capture', {{ source: 'calendar' }});
        while (calForm.firstChild) calForm.removeChild(calForm.firstChild);
        var msg = document.createElement('p');
        msg.className = 'gg-cal-capture-msg';
        msg.textContent = 'You are on the list for calendar alerts.';
        calForm.appendChild(msg);
      }}).catch(function() {{
        if (btn) btn.disabled = false;
      }});
    }});
  }}
}})();
</script>

{get_consent_banner_html()}
</body>
</html>'''


def main():
    parser = argparse.ArgumentParser(description="Generate race calendar page")
    parser.add_argument("--output-dir", default=None)
    args = parser.parse_args()

    output_dir = Path(args.output_dir) if args.output_dir else PROJECT_ROOT / "wordpress" / "output"

    index_path = PROJECT_ROOT / "web" / "race-index.json"
    if not index_path.exists():
        print("ERROR: web/race-index.json not found.", file=sys.stderr)
        sys.exit(1)

    with open(index_path, "r", encoding="utf-8") as f:
        all_races = json.load(f)
    print(f"Loaded {len(all_races)} races")

    editions, fixed = load_editions(r.get("slug") for r in all_races)
    for year in range(FIRST_CALENDAR_YEAR, SEASON_YEAR + 1):
        page_dir = output_dir / "calendar" / str(year)
        page_dir.mkdir(parents=True, exist_ok=True)
        page_html = build_calendar_page(all_races, year, editions, fixed)
        (page_dir / "index.html").write_text(page_html, encoding="utf-8")
        label = "season" if year == SEASON_YEAR else "archive"
        print(f"Generated calendar/{year}/index.html ({label})")


if __name__ == "__main__":
    main()

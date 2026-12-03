#!/usr/bin/env python3
"""
Generate neo-brutalist landing page HTML for gravel race profiles.

Reads race data from race-data/*.json (new format) or data/*-data.json (old format),
produces self-contained HTML pages with:
  - Interactive accordion ratings (14 base dimensions, Course + Editorial,
    plus the cultural_impact bonus dimension shown on the methodology page)
  - Sticky bottom CTA bar
  - Contextual mid-page CTA strips
  - Scroll fade-in animations
  - SportsEvent + FAQ JSON-LD structured data
  - Questionnaire-first training section

Usage:
    python generate_neo_brutalist.py unbound-200
    python generate_neo_brutalist.py unbound-200 --data-dir ../race-data
    python generate_neo_brutalist.py --all --data-dir ../race-data
    python generate_neo_brutalist.py --all --output-dir ./output
"""

import argparse
import functools
import hashlib
import html
import json
import logging
import math
import re
from urllib.parse import unquote, urlparse
import shutil
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Optional

from brand_tokens import (
    BRAND_FONTS_DIR,
    COLORS,
    FONT_FILES,
    RACER_RATING_THRESHOLD,
    get_favicon_head_snippet,
    get_font_face_css,
    get_preload_hints,
    get_tokens_css,
    get_ab_head_snippet,
    get_ga4_head_snippet,
)
from cookie_consent import get_consent_banner_html
from shared_footer import get_mega_footer_css, get_mega_footer_html
from shared_header import get_site_header_css, get_site_header_html, get_site_header_js
from pricing import plan_quote_js
import plan_offer
from endure_offer import (
    ENDURE_CTA_PRICE,
    ENDURE_PLAN_COPY,
    ENDURE_PRICE_SHORT,
    ENDURE_PRIMARY_RACES,
    ENDURE_RACE_CTA,
    ENDURE_TERMS_SHORT,
    ENDURE_TRIAL_NOTE,
    _is_suppressed,
    endure_plan_url,
    endure_signup_url,
)
from page_dates import race_updated_date
from fact_consistency import check_race
from race_calculator import build_race_calculator, get_race_calculator_css, race_calculator_context
from race_planner import (build_race_planner, planner_citation_items, planner_config,
                          planner_head_tags, planner_script_tag, write_planner_assets,
                          build_finish_outlook, outlook_head_tags, write_finish_outlook_embed)
from season import UPCOMING, _status_label, edition_display, edition_state, edition_year, parse_edition, public_date
from season import today as season_today
from generate_race_recap import has_results, newest_results_year
from pickem import game_for_race
import official_route
import course_dossier

sys.path.append(str(Path(__file__).resolve().parent.parent / "scripts"))
from race_facts import edition_event_status, may_estimate, organizer_type  # noqa: E402
from race_editions import STATUSES as EDITION_STATUSES, ordinal, rows as edition_rows  # noqa: E402

# ── Constants ──────────────────────────────────────────────────

COURSE_DIMS = ['logistics', 'length', 'technicality', 'elevation', 'climate', 'altitude', 'adventure']
OPINION_DIMS = ['prestige', 'race_quality', 'experience', 'community', 'field_depth', 'value', 'expenses']
ALL_DIMS = COURSE_DIMS + OPINION_DIMS

DISCIPLINE_LABELS = {
    "gravel": "GRAVEL",
    "mtb": "MTB",
    "bikepacking": "BIKEPACKING",
    "road": "ROAD",
}

DISCIPLINE_SPORTS = {
    "gravel": "Gravel Cycling",
    "mtb": "Mountain Biking",
    "bikepacking": "Bikepacking",
    "road": "Road Cycling",
}

# Calendar-invite noun: "Road race", "MTB event"...
DISCIPLINE_NOUNS = {
    "gravel": "Gravel",
    "mtb": "MTB",
    "bikepacking": "Bikepacking",
    "road": "Road",
}

DIM_LABELS = {
    'logistics': 'Logistics',
    'length': 'Length',
    'technicality': 'Technicality',
    'elevation': 'Elevation',
    'climate': 'Climate',
    'altitude': 'Altitude',
    'adventure': 'Adventure',
    'prestige': 'Prestige',
    'race_quality': 'Race Quality',
    'experience': 'Experience',
    'community': 'Community',
    'field_depth': 'Field Depth',
    'value': 'Value',
    'expenses': 'Expenses',
}

# Rating prose is editorial, but the factual evidence underneath it is not.
# These terms choose the most relevant numbered source from each profile's
# existing bibliography when a legacy explanation has no explicit marker.
RATING_CITATION_TERMS = {
    'course': {'course', 'route', 'map', 'distance', 'climb', 'elevation', 'terrain'},
    'editorial': {'history', 'results', 'registration', 'rider', 'review', 'community'},
    'logistics': {'logistics', 'travel', 'parking', 'lodging', 'airport', 'start', 'registration', 'guide'},
    'length': {'distance', 'course', 'route', 'miles', 'kilometers', 'km'},
    'technicality': {'technical', 'terrain', 'surface', 'gravel', 'singletrack', 'route', 'course'},
    'elevation': {'elevation', 'climb', 'climbing', 'feet', 'meters', 'profile', 'route'},
    'climate': {'weather', 'climate', 'temperature', 'heat', 'rain', 'wind', 'snow'},
    'altitude': {'altitude', 'elevation', 'mountain', 'summit', 'course', 'route'},
    'adventure': {'route', 'course', 'terrain', 'bikepacking', 'unsupported', 'rider', 'report'},
    'prestige': {'history', 'results', 'winners', 'champions', 'series', 'uci', 'founded'},
    'race_quality': {'organizer', 'rules', 'guide', 'results', 'operations', 'course'},
    'experience': {'rider', 'review', 'report', 'recap', 'course', 'event'},
    'community': {'community', 'rider', 'review', 'report', 'festival', 'volunteer'},
    'field_depth': {'results', 'field', 'start list', 'winners', 'elite', 'champions'},
    'value': {'registration', 'entry', 'price', 'fee', 'cost', 'included'},
    'expenses': {'registration', 'entry', 'price', 'fee', 'cost', 'travel', 'lodging'},
}

_CITATION_STOPWORDS = {
    'about', 'after', 'again', 'against', 'also', 'because', 'before', 'between',
    'course', 'does', 'event', 'from', 'have', 'into', 'more', 'most', 'only',
    'race', 'riders', 'that', 'their', 'there', 'these', 'this', 'through',
    'under', 'very', 'what', 'when', 'where', 'which', 'while', 'with', 'without',
}

# FAQ question templates per dimension
FAQ_TEMPLATES = {
    'climate': 'What is the climate like at {name}?',
    'logistics': 'How are the logistics for {name}?',
    'technicality': 'How technical is {name}?',
    'elevation': 'How much climbing is there at {name}?',
    'adventure': 'How adventurous is {name}?',
    'prestige': 'How prestigious is {name}?',
    'race_quality': 'What is the race quality like at {name}?',
    'experience': 'What is the race experience like at {name}?',
    'community': 'What is the community like at {name}?',
    'field_depth': 'How competitive is the field at {name}?',
    'value': 'Is {name} good value for money?',
    'expenses': 'How expensive is {name}?',
    'length': 'How long is {name}?',
    'altitude': 'What is the altitude at {name}?',
}

# Priority dimensions for FAQ schema (pick top 5 per race)
FAQ_PRIORITY = ['climate', 'logistics', 'adventure', 'prestige', 'technicality',
                'experience', 'race_quality', 'elevation', 'community', 'value']

# Month name → number mapping (shared by JSON-LD and training countdown).
# Abbreviations are listed FIRST and full names LAST on purpose: several
# call sites build a reversed {number: name} dict for display
# (`{v: k.capitalize() for k, v in MONTH_NUMBERS.items()}`), and a dict
# comprehension keeps the last key seen for each value — so this order is
# what makes "08" reverse to "August", not "Aug". sol review: the goal
# card's date parsing was failing real confirmed dates like "2026: Aug
# 19-23" (Gravel Worlds) and "2026: Apr 17-19" (MAAP Beechworth) because
# parse_event_dates() only recognized full month names.
MONTH_NUMBERS = {
    "jan": "01", "feb": "02", "mar": "03", "apr": "04", "jun": "06",
    "jul": "07", "aug": "08", "sep": "09", "sept": "09", "oct": "10",
    "nov": "11", "dec": "12",
    "january": "01", "february": "02", "march": "03", "april": "04",
    "may": "05", "june": "06", "july": "07", "august": "08",
    "september": "09", "october": "10", "november": "11", "december": "12",
}

logger = logging.getLogger(__name__)
RACE_INTEL_PATH = Path(__file__).resolve().parent.parent / "web" / "race-intel.json"


def parse_event_dates(date_str: str) -> tuple[str | None, str | None]:
    """Parse a race date string into (startDate, endDate) ISO strings.

    Handles:
      - Single day: "2026: June 15" → ("2026-06-15", "2026-06-15")
      - Same-month range: "2026: August 19-23" → ("2026-08-19", "2026-08-23")
      - Cross-month range: "2026: June 30 - July 2" → ("2026-06-30", "2026-07-02")
      - Day-of-week prefixes: "Friday, June 12th" → stripped
      - Ordinal suffixes: "7th", "1st", "22nd" → stripped

    Returns (None, None) for TBD, empty, or unparseable strings.
    """
    if not date_str:
        logger.debug("Empty date string — skipping")
        return None, None

    def valid_iso(year: str, month: str, day: str) -> str | None:
        """Return a real ISO date, never a plausible-looking invalid one."""
        try:
            return date(int(year), int(month), int(day)).isoformat()
        except (TypeError, ValueError):
            return None

    # Strip day-of-week and ordinal suffixes
    clean = re.sub(
        r'(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday),?\s*',
        '', date_str)
    clean = re.sub(r'(\d+)(?:st|nd|rd|th)\b', r'\1', clean)

    # Try cross-month first: "2026: June 30 - July 2"
    cross = re.search(
        r'(\d{4}).*?(\w+)\s+(\d+)\s*-\s*(\w+)\s+(\d+)', clean)
    if cross:
        year = cross.group(1)
        start_month = MONTH_NUMBERS.get(cross.group(2).lower())
        start_day = cross.group(3)
        end_month = MONTH_NUMBERS.get(cross.group(4).lower())
        end_day = cross.group(5)
        if start_month and end_month:
            start = valid_iso(year, start_month, start_day)
            end = valid_iso(year, end_month, end_day)
            if start and end:
                return start, end

    # Fall back to same-month: "2026: June 15" or "2026: August 19-23"
    same = re.search(r'(\d{4}).*?(\w+)\s+(\d+)(?:\s*-\s*(\d+))?', clean)
    if same:
        year = same.group(1)
        month = MONTH_NUMBERS.get(same.group(2).lower())
        if month:
            start_day = same.group(3)
            end_day = same.group(4)
            start = valid_iso(year, month, start_day)
            end = valid_iso(year, month, end_day) if end_day else start
            if start and end:
                return start, end

    # Common profile form: "July 5, 2026" (optionally with notes/time).
    month_first = re.search(r'\b([A-Za-z]+)\s+(\d{1,2}),\s*(\d{4})\b', clean)
    if month_first:
        month_name, day, year = month_first.groups()
        month = MONTH_NUMBERS.get(month_name.lower())
        if month is None:
            try:
                month = datetime.strptime(month_name[:3], '%b').strftime('%m')
            except ValueError:
                month = None
        if month:
            parsed = valid_iso(year, month, day)
            if parsed:
                return parsed, parsed

    # If the string contains a year but we still couldn't parse it, warn
    if re.search(r'\d{4}', date_str):
        logger.warning("Date contains year but failed to parse: %s", date_str)
    else:
        logger.debug("Unparseable date: %s", date_str)
    return None, None


# US state names and abbreviations for country detection in JSON-LD
US_STATES = {
    'Alabama', 'Alaska', 'Arizona', 'Arkansas', 'California', 'Colorado',
    'Connecticut', 'Delaware', 'Florida', 'Georgia', 'Hawaii', 'Idaho',
    'Illinois', 'Indiana', 'Iowa', 'Kansas', 'Kentucky', 'Louisiana',
    'Maine', 'Maryland', 'Massachusetts', 'Michigan', 'Minnesota',
    'Mississippi', 'Missouri', 'Montana', 'Nebraska', 'Nevada',
    'New Hampshire', 'New Jersey', 'New Mexico', 'New York',
    'North Carolina', 'North Dakota', 'Ohio', 'Oklahoma', 'Oregon',
    'Pennsylvania', 'Rhode Island', 'South Carolina', 'South Dakota',
    'Tennessee', 'Texas', 'Utah', 'Vermont', 'Virginia', 'Washington',
    'West Virginia', 'Wisconsin', 'Wyoming',
    'AL', 'AK', 'AZ', 'AR', 'CA', 'CO', 'CT', 'DE', 'FL', 'GA',
    'HI', 'ID', 'IL', 'IN', 'IA', 'KS', 'KY', 'LA', 'ME', 'MD',
    'MA', 'MI', 'MN', 'MS', 'MO', 'MT', 'NE', 'NV', 'NH', 'NJ',
    'NM', 'NY', 'NC', 'ND', 'OH', 'OK', 'OR', 'PA', 'RI', 'SC',
    'SD', 'TN', 'TX', 'UT', 'VT', 'VA', 'WA', 'WV', 'WI', 'WY',
}

# Country name → ISO 3166-1 alpha-2 code
COUNTRY_CODES = {
    'Canada': 'CA', 'UK': 'GB', 'England': 'GB', 'Scotland': 'GB', 'Wales': 'GB',
    'Australia': 'AU', 'Queensland': 'AU', 'Victoria': 'AU',
    'South Australia': 'AU', 'New South Wales': 'AU', 'Western Australia': 'AU',
    'Italy': 'IT', 'Germany': 'DE', 'France': 'FR', 'Belgium': 'BE',
    'Belgian Ardennes': 'BE', 'Spain': 'ES', 'Switzerland': 'CH',
    'New Zealand': 'NZ', 'Colombia': 'CO', 'Chile': 'CL', 'Brazil': 'BR',
    'Argentina': 'AR', 'Sweden': 'SE', 'Austria': 'AT', 'Greece': 'GR',
    'Poland': 'PL', 'Finland': 'FI', 'Netherlands': 'NL', 'Norway': 'NO',
    'Portugal': 'PT', 'Romania': 'RO', 'South Africa': 'ZA', 'Kenya': 'KE',
    'Thailand': 'TH', 'Japan': 'JP', 'Rwanda': 'RW',
    'British Columbia': 'CA', 'Ontario': 'CA',
    'Southern Iceland': 'IS', 'Iceland': 'IS',
    'Morocco': 'MA', 'Monaco': 'MC', 'Luxembourg': 'LU',
    'Czech Republic': 'CZ', 'Slovenia': 'SI', 'Croatia': 'HR',
    'Kenya': 'KE', 'Slovakia': 'SK', 'Denmark': 'DK',
    'UAE': 'AE', 'Dubai': 'AE', 'Israel': 'IL',
}


def detect_country(location: str) -> str:
    """Detect ISO country code from location string. Returns 'US' as default."""
    if not location or location == '--':
        return 'US'
    parts = [p.strip() for p in location.split(',')]
    # Check last part first (most specific), then second-to-last
    for part in reversed(parts):
        # Strip parentheticals: "Georgia (North Georgia mountains)" → "Georgia"
        clean = re.sub(r'\s*\(.*\)', '', part).strip()
        if clean in COUNTRY_CODES:
            return COUNTRY_CODES[clean]
        if clean in US_STATES:
            return 'US'
    return 'US'


SITE_BASE_URL = "https://gravelgodcycling.com"
COACHING_URL = f"{SITE_BASE_URL}/coaching/apply/"
# The one-page questionnaire: the plan billed every 4 weeks is sold only from
# it (the checkout server refuses the retired two-step flow for this product).
TRAINING_PLANS_URL = f"{SITE_BASE_URL}/questionnaire/"
SUBSTACK_URL = "https://gravelgodcycling.substack.com"
SUBSTACK_EMBED = "https://gravelgodcycling.substack.com/embed"
CURRENT_YEAR = str(datetime.now().year)

# SITE-SYNC S2 — race-page "Train for this race" plan ladder block.
# Flip to False to disable the block globally without touching call sites
# (build_plan_ladder / generate_page still run, they just short-circuit).
PLAN_LADDER_ENABLED = True

# db/plans.json lives in the sibling gravel-god-training-plans repo, keyed
# by race_slug. Resolved relative to this file so it works regardless of cwd.
PLANS_DB_PATH = Path(__file__).resolve().parent.parent.parent / 'gravel-god-training-plans' / 'db' / 'plans.json'

# Display order for the plan ladder — full plan first, emergency/short plan
# last. Unknown tiers sort after all known ones instead of erroring.
PLAN_TIER_ORDER = {
    'Finisher': 0,
    'Time-Crunched': 1,
    'Compete': 2,
    'Masters 50+': 3,
    'Save My Race': 4,
}

SEO_TITLE_MAX_CHARS = 60
SEO_DESCRIPTION_MAX_CHARS = 155


def _fill_seo_placeholders(text: str, rd: dict) -> str:
    """Resolve ``{year}`` and ``{score}`` in a per-race SEO override.

    ``{year}`` is the next edition's year, as in the default title; when it
    is unknown the token and the space before it are dropped
    ("Salida 76 {year}: Course" -> "Salida 76: Course"). ``{score}`` is the
    current overall score. Overrides use these instead of literal years and
    scores, which go stale (tests/test_seo_overrides.py).
    """
    if "{year}" in text:
        year = edition_year(rd.get('vitals', {}).get('date_specific'),
                            project=may_estimate(rd))
        text = (text.replace("{year}", str(year)) if year
                else re.sub(r"\s*\{year\}", "", text))
    if "{score}" in text:
        text = text.replace("{score}", str(rd.get('overall_score', '')))
    return text


def _validated_seo_override(rd: dict, field: str, max_chars: int) -> str:
    """Return a per-race SEO override, enforcing the search-snippet charter."""
    raw_value = rd.get("seo", {}).get(field, "")
    value = "" if raw_value is None else str(raw_value).strip()
    value = _fill_seo_placeholders(value, rd) if value else value
    if value and len(value) > max_chars:
        raise ValueError(
            f"{rd.get('slug', 'unknown')}: seo.{field} is {len(value)} chars "
            f"(maximum {max_chars})"
        )
    return value


def _location_tail(location: str) -> str:
    """Last comma-separated part of ``location`` outside any parentheses."""
    parts, depth, current = [], 0, ''
    for ch in str(location or ''):
        depth += (ch == '(') - (ch == ')' and depth > 0)
        if ch == ',' and depth == 0:
            parts.append(current)
            current = ''
        else:
            current += ch
    parts.append(current)
    return parts[-1].strip()


def build_seo_title(rd: dict) -> str:
    """Build an SEO-optimized <title> tag.

    Target format: "{Race Name} Review {Year} | {Location} | Gravel God"
    Falls back to shorter forms if title exceeds ~60 chars.
    """
    override = _validated_seo_override(rd, "title", SEO_TITLE_MAX_CHARS)
    if override:
        return override

    name = rd['name']
    location = rd['vitals'].get('location', '') or ''
    # The next edition's year (stored or estimated); never a past year.
    year = edition_year(rd['vitals'].get('date_specific'), project=may_estimate(rd))
    review = f"{name} Review {year}" if year else f"{name} Review"
    # Just state/country from "Emporia, Kansas"; commas inside parentheses
    # ("Global (HQ: Girona, Spain)") do not split.
    loc_short = _location_tail(location)

    # Try full format first
    full = f"{review} | {loc_short} | Gravel God"
    if loc_short and len(full) <= SEO_TITLE_MAX_CHARS:
        return full

    # Drop location if too long
    medium = f"{review} | Gravel God"
    if len(medium) <= SEO_TITLE_MAX_CHARS:
        return medium

    # Minimal
    suffix = " | Gravel God"
    available = SEO_TITLE_MAX_CHARS - len(suffix)
    short_name = name if len(name) <= available else name[:available].rsplit(" ", 1)[0]
    return f"{short_name}{suffix}"


def build_seo_description(rd: dict) -> str:
    """Build an SEO-optimized meta description (120-155 chars target).

    Combines tagline + score/tier + call-to-action suffix.
    """
    override = _validated_seo_override(
        rd, "description", SEO_DESCRIPTION_MAX_CHARS
    )
    if override:
        return override

    tagline = rd.get('tagline', '').rstrip('.')
    score = rd.get('overall_score', 0)
    tier = rd.get('tier', 4)
    tier_label = {1: 'Elite', 2: 'Contender', 3: 'Solid', 4: 'Roster'}.get(tier, f'Tier {tier}')
    location = rd.get('vitals', {}).get('location', '')
    if location == '--':
        location = ''
    # Build suffix with optional location for local SEO
    if location and len(location) <= 30:
        suffix = f" Rated {score}/100 ({tier_label}) in {location}. Course maps, ratings & full breakdown."
    else:
        suffix = f" Rated {score}/100 ({tier_label}). Course maps, ratings & full breakdown."

    if not tagline:
        # Without a tagline the suffix alone repeats across races with the
        # same score and tier, so lead with the race name to keep it unique.
        tagline = f"{rd['name']} race review"
    desc = f"{tagline}.{suffix}"
    if len(desc) <= SEO_DESCRIPTION_MAX_CHARS:
        return desc

    # Truncate tagline — prefer breaking at sentence boundary
    max_tagline = SEO_DESCRIPTION_MAX_CHARS - len(suffix) - 1  # 1 for "."
    if max_tagline > 30:
        # Try to break at last complete sentence (period followed by space)
        candidate = tagline[:max_tagline]
        clause_break = max(
            candidate.rfind(mark) for mark in ('. ', '; ', ', ', ' — ')
        )
        if clause_break > 30:
            truncated = candidate[:clause_break].rstrip('.,;:—-')
        else:
            truncated = candidate.rsplit(' ', 1)[0].rstrip('.,;:—-')
        # A complete clause can legitimately end in a short word ("no", "a",
        # "the").  Word-boundary truncation cannot; avoid metadata such as
        # "has no. Rated ..." by dropping the dangling word.
        if clause_break <= 30 and truncated:
            words = truncated.split()
            dangling = {
                'a', 'across', 'an', 'and', 'at', 'but', 'by', 'for', 'from',
                'has', 'in', 'into', 'no', 'of', 'on', 'or', 'the', 'through',
                'to', 'with',
            }
            while len(words) > 1 and words[-1].lower() in dangling:
                words.pop()
            truncated = ' '.join(words).rstrip('.,;:—-')
        return f"{truncated}.{suffix}"

    # Fallback: just tagline + score
    return f"{tagline}. Rated {score}/100 ({tier_label}) by Gravel God."


# ── Phase 1: Data Adapter ─────────────────────────────────────

def _merge_youtube_quotes(youtube_data: dict) -> list:
    """Merge curated quotes with rider_intel additional_quotes, capped at 4 total.

    Priority: existing curated quotes first, then additional_quotes from rider_intel.
    """
    curated = [
        q for q in youtube_data.get('quotes', [])
        if q.get('curated')
    ]
    additional = youtube_data.get('rider_intel', {}).get('additional_quotes', [])

    # Start with existing curated quotes
    merged = list(curated)

    # Fill remaining slots with additional quotes (up to 4 total)
    for q in additional:
        if len(merged) >= 4:
            break
        # Avoid duplicate text
        existing_texts = {m.get('text', '').strip().lower() for m in merged}
        if q.get('text', '').strip().lower() not in existing_texts:
            merged.append(q)

    return merged[:4]


def _normalize_surface_breakdown(raw: Any) -> dict:
    """Normalize historical flat and route-keyed surface composition shapes.

    Newer profiles use ``{"100 mi": {"gravel": 90}}`` while many legacy
    road/gran-fondo profiles use ``{"paved": 100, "gravel": 0}``. Invalid
    scalar values mean no chart data and must not break full-catalog renders.
    """
    if not isinstance(raw, dict) or not raw:
        return {}

    if all(not isinstance(value, dict) for value in raw.values()):
        return {'Course': raw}

    return {
        str(label): surfaces
        for label, surfaces in raw.items()
        if isinstance(surfaces, dict) and surfaces
    }


def _rating_bumper(text: str, *, min_chars: int = 48, max_chars: int = 220) -> str:
    """Return a compact, complete-sentence verdict from existing profile copy."""
    clean = re.sub(r'\s+', ' ', str(text or '')).strip()
    if not clean:
        return ''
    if clean.startswith('['):
        return ''

    sentences = re.split(r'(?<=[.!?])\s+', clean)
    chosen = []
    for sentence in sentences:
        candidate = ' '.join(chosen + [sentence]).strip()
        if chosen and len(candidate) > max_chars:
            break
        chosen.append(sentence)
        if len(candidate) >= min_chars:
            break
    bumper = ' '.join(chosen).strip()
    if len(bumper) <= max_chars:
        return bumper
    candidate = bumper[:max_chars + 1]
    clause_break = max(candidate.rfind(mark) for mark in ('; ', ' — ', ', '))
    if clause_break >= min_chars:
        return candidate[:clause_break].rstrip(' ,;:—-') + '.'
    word_break = candidate.rfind(' ')
    return candidate[:word_break].rstrip(' ,;:—-') + '…'


def _editorialize_rating_explanation(text: str, citation_count: int | None = None) -> str:
    """Remove research-process scaffolding while preserving facts, quotes, and citations.

    Numbered inline markers connect factual claims to the dedicated Sources &
    Citations section. Rating cards should sound like the publication's
    judgment, not a research handoff.
    """
    clean = re.sub(r'\s+', ' ', str(text or '')).strip()
    if not clean:
        return ''

    # Keep only markers that resolve to a source on this profile. With no
    # citation context (for example, unit tests), preserve every marker.
    if citation_count is not None:
        clean = re.sub(
            r'\[(\d+)\]',
            lambda match: match.group(0)
            if 1 <= int(match.group(1)) <= citation_count else '',
            clean,
        )

    clean = re.sub(
        r'\bthe\s+(?:event|official|race)\s+(?:page|site)\s+calls?\s+the\s+'
        r'(course|route|event)\s+([^,.;]+)',
        lambda match: f"The {match.group(1)} is {match.group(2)}",
        clean,
        flags=re.IGNORECASE,
    )

    # Keep the quoted words; remove the clunky narration of how we found them.
    clean = re.sub(
        r'\bAs\s+[^,:]{1,100}\s+(?:puts it|notes?|reports?|describes?|captures?)[,:]\s*',
        '',
        clean,
        flags=re.IGNORECASE,
    )
    clean = re.sub(
        r"\b[A-Z][^.!?]{0,80}?[’']s\s+(?:assessment|description|account|take|verdict)\s+"
        r'(?:rings true|is apt|is accurate):\s*',
        '',
        clean,
    )
    clean = re.sub(
        r'\baccording to\s+[^,.;:]{1,80}(?=[,.;:])',
        '',
        clean,
        flags=re.IGNORECASE,
    )

    # Source-led sentences are a recurring enrichment artifact: "X notes...",
    # "X describes...", "the event page calls...". Remove the throat-clearing
    # and leave the sourced fact or quotation to do the work.
    source_subject = (
        r'(?:[A-Z][\w@.\-’\']*(?:\s+(?:at|from|of|the|&|[A-Z][\w@.\-’\']*)){0,6}'
        r'|[a-z][A-Za-z0-9_\-]{2,}'
        r'|[Tt]he\s+(?:event|official|race|organizer|municipal|local)\s+(?:page|site|report|reporting)'
        r'|[Tt]he\s+organizer(?:-linked)?\s+(?:route|page|site)'
        r'|[Tt]he\s+organizers?)'
    )
    sentence_boundary = r'(^|(?<=[.!?])\s+|(?<=[.!?]["”\'])\s+)'
    reporting_verb = (
        r'(?i:notes?|noted|reports?|reported|says?|said|observes?|observed|recalls?|recalled|'
        r'writes?|wrote|explains?|explained|emphasizes?|emphasized|acknowledges?|acknowledged|'
        r'argues?|argued)'
    )
    clean = re.sub(
        rf'{sentence_boundary}{source_subject}\s+{reporting_verb}\s+(?:that\s+|how\s+|it:?\s+)?',
        r'\1',
        clean,
    )
    clean = re.sub(
        rf'{sentence_boundary}{source_subject}\s+(?i:describes?|described)\s+'
        r'(?=(?:the|a|an)\b|["“\'])',
        r'\1',
        clean,
    )
    clean = re.sub(
        rf'{sentence_boundary}{source_subject}\s+(?i:calls?|called|captures?|captured)\s+'
        r'(?:it:?\s+|(?=["“\']))',
        r'\1',
        clean,
    )

    clean = re.sub(r'\s+([,.;:!?])', r'\1', clean)
    clean = re.sub(r'\s{2,}', ' ', clean).strip(' ,;')
    clean = re.sub(
        r'(^|[.!?](?:["”\'])?\s+)([a-z])',
        lambda match: match.group(1) + match.group(2).upper(),
        clean,
    )

    # Mechanical removals can expose a lowercase first word.
    if clean and clean[0].islower():
        clean = clean[0].upper() + clean[1:]
    return clean


def _citation_search_tokens(text: str) -> set[str]:
    """Return useful matching tokens without treating generic race prose as evidence."""
    return {
        token for token in re.findall(r"[a-z0-9]+", str(text or '').lower())
        if len(token) >= 4 and token not in _CITATION_STOPWORDS
    }


def _rating_citation_refs(
    race: dict,
    dimension: str,
    explanation: str,
    explicit_refs: Any = None,
) -> list[int]:
    """Resolve a rating claim to valid, numbered sources already on the profile.

    New data can provide ``citation_refs`` explicitly. Legacy profiles fall back
    to a deterministic label/title/snippet match, with dimension-specific source
    terms and official sources as the final backstop. This never creates a source
    or a number that is absent from the page bibliography.
    """
    citations = race.get('citations', [])
    if not isinstance(citations, list) or not citations:
        return []
    citation_count = len(citations)

    def valid_refs(values: Any) -> list[int]:
        if not isinstance(values, (list, tuple)):
            return []
        refs = []
        for value in values:
            try:
                ref = int(value)
            except (TypeError, ValueError):
                continue
            if 1 <= ref <= citation_count and ref not in refs:
                refs.append(ref)
        return refs

    explicit = valid_refs(explicit_refs)
    if explicit:
        return explicit

    inline = valid_refs(re.findall(r'\[(\d+)\]', explanation or ''))
    if inline:
        return inline

    dimension_terms = RATING_CITATION_TERMS.get(dimension, {dimension.replace('_', ' ')})
    query_tokens = _citation_search_tokens(explanation)
    quoted_phrases = [
        match.strip().lower()
        for match in re.findall(r'["“]([^"”]{8,})["”]', explanation or '')
    ]
    preferred_categories = {
        'logistics': {'official', 'registration', 'reference'},
        'length': {'official', 'route'},
        'technicality': {'official', 'route', 'community'},
        'elevation': {'official', 'route'},
        'climate': {'official', 'weather', 'reference'},
        'altitude': {'official', 'route', 'reference'},
        'adventure': {'community', 'media', 'route'},
        'prestige': {'official', 'results', 'media'},
        'race_quality': {'official', 'results', 'reference'},
        'experience': {'community', 'media', 'video'},
        'community': {'community', 'media', 'video'},
        'field_depth': {'results', 'official', 'media'},
        'value': {'registration', 'official', 'reference'},
        'expenses': {'registration', 'official', 'reference'},
    }.get(dimension, {'official', 'reference'})

    ranked = []
    for index, citation in enumerate(citations, start=1):
        if not isinstance(citation, dict):
            continue
        # Station climate normals back the climate rating and nothing else. A
        # stray shared word ("data", "mean") must not attach them to field
        # depth or logistics.
        if str(citation.get('category', '')).lower() == 'weather' and dimension != 'climate':
            continue
        source_text = ' '.join(str(citation.get(key, '')) for key in (
            'label', 'title', 'snippet', 'url', 'category'
        )).lower()
        source_tokens = _citation_search_tokens(source_text)
        overlap = len(query_tokens & source_tokens)
        term_hits = sum(1 for term in dimension_terms if term in source_text)
        quote_hit = any(phrase in source_text for phrase in quoted_phrases)
        category = str(citation.get('category', '')).lower()
        category_bonus = 3 if category in preferred_categories else 0
        official_bonus = 1 if category == 'official' else 0
        ranked.append((
            40 * int(quote_hit) + 4 * overlap + 3 * term_hits + category_bonus + official_bonus,
            -index,
            index,
        ))

    if not ranked:
        return []
    ranked.sort(reverse=True)
    return [ranked[0][2]]


def _append_rating_citations(text: str, refs: list[int]) -> str:
    """Append compact numbered markers unless the prose already carries them."""
    clean = str(text or '').strip()
    if not clean or re.search(r'\[\d+\]', clean):
        return clean
    return clean + ''.join(f'[{ref}]' for ref in refs)


def _rating_score_judgment(label: str, score: Any) -> str:
    """Turn the stored score into direct editorial copy without brand narration."""
    numeric = _parse_score(score)
    if numeric >= 4.5:
        verdict = "sits at the top of the scale"
    elif numeric >= 3.5:
        verdict = "lands high on the scale"
    elif numeric >= 2.5:
        verdict = "lands in the middle of the scale"
    elif numeric >= 1.5:
        verdict = "lands low on the scale"
    elif numeric > 0:
        verdict = "sits at the bottom of the scale"
    else:
        verdict = "is unrated"
    return f"{label} {verdict}."


def _rating_group_fallback(total: int, group_id: str) -> str:
    """Write a verdict-first bumper when a legacy profile has no usable summary."""
    if group_id == 'course':
        if total >= 31:
            return "The course is a full-spectrum problem."
        if total >= 26:
            return "A demanding course leaves little room for lazy preparation."
        if total >= 21:
            return "The course is hard enough to punish weak execution."
        if total >= 16:
            return "The course is manageable with ordinary endurance preparation."
        return "The course keeps the physical bill relatively low."

    if total >= 31:
        return "This race earns its reputation and the trip."
    if total >= 26:
        return "A strong event justifies a serious calendar slot."
    if total >= 21:
        return "The event is solid, with a few obvious compromises."
    if total >= 16:
        return "The event works best for riders already nearby."
    return "Treat this as a local option."


def _fallback_rating_explanation(race: dict, dimension: str, score: Any) -> str:
    """Give source-thin profiles restrained score copy plus one stored fact."""
    label = DIM_LABELS.get(dimension, dimension.replace('_', ' ').title())
    vitals = race.get('vitals', {})
    terrain = race.get('terrain', {})
    climate = race.get('climate', {})
    course = race.get('course_description', {})
    history = race.get('history', {})

    def fact(value: Any) -> str:
        if not isinstance(value, (str, int, float)):
            return ''
        clean = re.sub(r'\s+', ' ', str(value)).strip(' .')
        if clean.lower() in {'', 'unknown', 'tbd', 'n/a', 'none'}:
            return ''
        return clean

    context = ''
    if dimension == 'logistics':
        if value := fact(vitals.get('location_badge') or vitals.get('location')):
            context = f" The race is based in {value}."
    elif dimension == 'length':
        if value := fact(vitals.get('distance_mi')):
            suffix = '' if re.search(r'\b(?:mi|mile)', value, re.IGNORECASE) else ' miles'
            context = f" The primary distance is {value}{suffix}."
    elif dimension == 'technicality':
        if value := fact(terrain.get('primary') or terrain.get('surface')):
            context = f" The primary terrain is {value}."
    elif dimension == 'elevation':
        if value := fact(vitals.get('elevation_ft')):
            suffix = '' if re.search(r'\b(?:ft|feet|foot)', value, re.IGNORECASE) else ' feet'
            context = f" The course carries {value}{suffix} of climbing."
    elif dimension == 'climate':
        if value := fact(climate.get('primary') or climate.get('description')):
            context = f" Climate note: {value}."
    elif dimension == 'altitude':
        if value := fact(vitals.get('altitude_ft') or vitals.get('max_altitude_ft')):
            suffix = '' if re.search(r'\b(?:ft|feet|foot)', value, re.IGNORECASE) else ' feet'
            context = f" Altitude reaches {value}{suffix}."
    elif dimension == 'adventure':
        if value := fact(course.get('character') or terrain.get('primary')):
            context = f" Course character: {value}."
    elif dimension == 'prestige':
        if value := fact(history.get('founded')):
            context = f" The event dates to {value}."
    elif dimension in {'community', 'field_depth'}:
        if value := fact(vitals.get('field_size')):
            context = f" The field is listed at {value}."
    elif dimension in {'value', 'expenses'}:
        if value := fact(vitals.get('registration') or vitals.get('entry_fee')):
            context = f" Registration note: {value}."
    elif dimension == 'experience':
        if value := fact(race.get('tagline')):
            context = f" {_rating_bumper(value, min_chars=1, max_chars=150)}"

    return f"{_rating_score_judgment(label, score)}{context}"


def normalize_race_data(data: dict) -> dict:
    """Normalize race data from new-format JSON into a consistent shape
    with all fields the generator expects. Computes derived fields if missing."""
    race = data.get('race', data)
    slug = race.get('slug', '(unknown)')
    citation_count = len(race.get('citations', []))

    rating = race.get('gravel_god_rating', {})
    bor = race.get('biased_opinion_ratings', {})
    bo_raw = race.get('biased_opinion', {})
    bo = {'summary': bo_raw} if isinstance(bo_raw, str) else bo_raw
    vitals = race.get('vitals', {})
    course = race.get('course_description', {})
    terrain = race.get('terrain', {})
    history = race.get('history', {})
    logistics = race.get('logistics', {})
    final_verdict = race.get('final_verdict', {})
    eligibility = race.get('eligibility', {})
    youtube_data = race.get('youtube_data') or {}
    research_metadata = race.get('research_metadata') or {}

    # Warn about missing sections that produce degraded output
    if not vitals:
        logger.warning("[%s] Missing 'vitals' section — page will show placeholder data", slug)
    if not rating:
        logger.warning("[%s] Missing 'gravel_god_rating' — score will be 0, tier will be T4", slug)
    if not bor:
        logger.warning("[%s] Missing 'biased_opinion_ratings' — accordion scores will all be 0", slug)
    if not course:
        logger.warning("[%s] Missing 'course_description' — course section will be empty", slug)

    # Compute course_profile total if missing
    course_profile = sum(rating.get(d, 0) for d in COURSE_DIMS)
    opinion_total = sum(rating.get(d, 0) for d in OPINION_DIMS)

    # Build display explanations from biased_opinion_ratings. The source data
    # retains its full research provenance; the public page gets editorial copy.
    explanations = {}
    for dim in ALL_DIMS:
        entry = bor.get(dim, {})
        score = entry.get('score', rating.get(dim, 0))
        explanation = _editorialize_rating_explanation(
            entry.get('explanation', ''), citation_count
        )
        if not explanation:
            explanation = _editorialize_rating_explanation(
                _fallback_rating_explanation(race, dim, score), citation_count
            )
        refs = _rating_citation_refs(
            race, dim, explanation, entry.get('citation_refs')
        )
        explanations[dim] = {
            'score': score,
            'explanation': _append_rating_citations(explanation, refs),
            'citation_refs': refs,
        }

    explicit_summaries = race.get('rating_summaries', {})
    course_summary = next((
        summary for source in (
            explicit_summaries.get('course'),
            course.get('character'),
            course.get('summary'),
            course.get('overview'),
            race.get('tagline', ''),
        ) if (summary := _rating_bumper(
            _editorialize_rating_explanation(source, citation_count), max_chars=214
        ))
    ), '')
    editorial_summary = next((
        summary for source in (
            explicit_summaries.get('editorial'),
            final_verdict.get('one_liner'),
            bo.get('bottom_line'),
            bo.get('summary'),
            race.get('tagline', ''),
        ) if (summary := _rating_bumper(
            _editorialize_rating_explanation(source, citation_count), max_chars=214
        ))
    ), '')
    if not course_summary:
        course_summary = _rating_group_fallback(course_profile, 'course')
    if not editorial_summary:
        editorial_summary = _rating_group_fallback(opinion_total, 'editorial')
    course_summary = _append_rating_citations(
        course_summary,
        _rating_citation_refs(race, 'course', course_summary),
    )
    editorial_summary = _append_rating_citations(
        editorial_summary,
        _rating_citation_refs(race, 'editorial', editorial_summary),
    )

    # The stored date_specific carries research provenance ("2027: June 5
    # (Saturday, CONFIRMED — site.com; …)"); readers only ever see the clean
    # date or an honest status from public_date().
    raw_date_specific = vitals.get('date_specific', '')
    source_blocked = vitals.get('course_status') == 'source_blocked'
    # A source-blocked profile may retain the last held edition for research,
    # but that historical date must not become a scheduled event, calendar
    # export, countdown, or plan-start prompt on the public page.
    date_specific = '' if source_blocked else raw_date_specific
    break_label = (race.get('taking_a_break') or {}).get('label')
    short_date = (public_date(date_specific, project=may_estimate(race),
                              status_label=break_label)
                  if date_specific else _status_label(break_label))
    # No clean date means no date shown: never the raw vitals.date note, and
    # never a source-blocked race's historical edition.
    # Past or estimated editions say so instead of passing as confirmed.
    edition_note = (edition_display(date_specific, project=may_estimate(race))
                    if date_specific else None)

    # Parse entry cost from registration string only (No Fallbacks: omit if
    # registration text has no price).
    reg = vitals.get('registration', '')
    entry_cost = None
    cost_match = re.search(r'[\$€£][\d,]+(?:\s*[-–]\s*[\$€£]?[\d,]+)?', reg)
    if cost_match:
        entry_cost = cost_match.group(0)

    # Parse field size into short form
    field_size_raw = vitals.get('field_size', '')
    field_size_short = field_size_raw
    # Try to get just the number part
    fs_match = re.search(r'~?([\d,]+\+?)', str(field_size_raw))
    if fs_match:
        field_size_short = '~' + fs_match.group(1)

    raw_discipline = (
        rating.get("discipline")
        or vitals.get("discipline")
        or "gravel"
    )
    discipline = {
        "mountain_bike": "mtb",
        "mountain-bike": "mtb",
    }.get(raw_discipline, raw_discipline)

    return {
        'taking_a_break': race.get('taking_a_break'),
        'calculator': race_calculator_context(race),
        'results': race.get('results') or {},
        'editions': race.get('editions') or [],
        'race_plan_eligible': eligibility.get('race_plan_eligible', True),
        'eligibility': eligibility,
        'name': race.get('display_name') or race.get('name', 'Unknown Race'),
        'slug': race.get('slug', ''),
        'tagline': race.get('tagline', ''),
        'seo': race.get('seo', {}),
        'website': race.get('website', ''),
        # When this race's details were last hand-checked against a source —
        # rare in the data today (most profiles have no research_metadata),
        # so the goal card only shows this line when it is actually present.
        'last_verified': research_metadata.get('last_verified', ''),
        'discipline': discipline,
        'overall_score': rating.get('overall_score', 0),
        'tier': rating.get('tier', 4),
        'tier_label': rating.get('tier_label', f"TIER {rating.get('tier', 4)}"),
        'course_profile': course_profile,
        'opinion_total': opinion_total,
        'rating': rating,
        'explanations': explanations,
        'rating_summaries': {
            'course': course_summary,
            'editorial': editorial_summary,
        },
        'vitals': {
            'distance': f"{vitals.get('distance_mi', '--')} mi" if vitals.get('distance_mi') else '--',
            'distance_mi': vitals.get('distance_mi', 0),
            # 0 ft is "unknown" in the data, never a real climbing total.
            'elevation': f"{vitals.get('elevation_ft'):,} ft" if isinstance(vitals.get('elevation_ft'), (int, float)) and vitals.get('elevation_ft') > 0 else '--',
            'course_status': vitals.get('course_status', ''),
            'course_status_label': vitals.get('course_status_label', ''),
            'course_status_reason': vitals.get('course_status_reason', ''),
            'location': vitals.get('location', '--'),
            'location_badge': vitals.get('location_badge', vitals.get('location', '--')),
            'date': short_date or '--',
            'date_specific': date_specific,
            'edition_note': edition_note or '',
            'field_size': field_size_short,
            'field_size_raw': field_size_raw,
            'entry_cost': entry_cost,
            'start_time': vitals.get('start_time', ''),
            'registration': reg,
            'prize_purse': vitals.get('prize_purse', ''),
            'aid_stations': vitals.get('aid_stations', ''),
            'cutoff_time': vitals.get('cutoff_time', ''),
            'terrain_types': vitals.get('terrain_types', []),
        },
        'biased_opinion': {
            'verdict': bo.get('verdict', ''),
            # Historical profiles use either ``summary`` or ``overview`` for
            # the same editor-written judgment. Preserve both instead of
            # silently dropping the verdict on older profiles.
            'summary': bo.get('summary', '') or bo.get('overview', ''),
            'strengths': bo.get('strengths', []),
            'weaknesses': bo.get('weaknesses', []),
            'bottom_line': bo.get('bottom_line', ''),
        },
        'final_verdict': {
            'score': final_verdict.get('score', ''),
            'one_liner': final_verdict.get('one_liner', ''),
            'should_you_race': (
                final_verdict.get('should_you_race', '')
                or final_verdict.get('full_verdict', '')
            ),
            'alternatives': final_verdict.get('alternatives', ''),
        },
        'course': {
            'character': course.get('character', ''),
            'suffering_zones': course.get('suffering_zones', []),
            'signature_challenge': course.get('signature_challenge', ''),
            'ridewithgps_id': course.get('ridewithgps_id'),
            'ridewithgps_name': course.get('ridewithgps_name', ''),
            'ridewithgps_privacy_code': course.get('ridewithgps_privacy_code'),
            'official_route': official_route.get_official_route(course),
            'map_url': course.get('map_url', ''),
            # Historical data has used both locations. Terrain is canonical;
            # course_description remains a compatibility fallback.
            'surface_breakdown': _normalize_surface_breakdown(
                terrain.get('surface_breakdown')
                or course.get('surface_breakdown')
                or {}
            ),
        },
        'history': {
            'founded': history.get('founded'),
            'founder': history.get('founder', ''),
            'origin_story': history.get('origin_story', ''),
            'notable_moments': history.get('notable_moments', []),
            'reputation': history.get('reputation', ''),
        },
        'logistics': {
            'airport': logistics.get('airport', ''),
            'lodging_strategy': logistics.get('lodging_strategy', ''),
            'food': logistics.get('food', ''),
            'packet_pickup': logistics.get('packet_pickup', ''),
            'parking': logistics.get('parking', ''),
            'official_site': logistics.get('official_site', ''),
        },
        'youtube_videos': [
            v for v in youtube_data.get('videos', [])
            if v.get('curated')
        ][:3],
        'youtube_quotes': _merge_youtube_quotes(youtube_data),
        'rider_intel': youtube_data.get('rider_intel', {}),
        'series': race.get('series', {}),
        'terrain': terrain,
        'climate_data': race.get('climate', {}),
        'citations': race.get('citations', []),
        'racer_rating': {
            'would_race_again_pct': race.get('racer_rating', {}).get('would_race_again_pct'),
            'total_ratings': race.get('racer_rating', {}).get('total_ratings', 0),
            'star_average': race.get('racer_rating', {}).get('star_average'),
            'total_reviews': race.get('racer_rating', {}).get('total_reviews', 0),
            'reviews': race.get('racer_rating', {}).get('reviews', []),
        },
        'photos': race.get('photos', []),
        'tire_recommendations': race.get('tire_recommendations', {}),
    }


# ── Phase 2: HTML Builders ─────────────────────────────────────

def esc(text: Any) -> str:
    """HTML-escape a string."""
    return html.escape(str(text)) if text else ''


def _safe_json_for_script(obj, **kwargs) -> str:
    """Serialize obj to JSON safe for embedding inside <script> tags.

    json.dumps does NOT escape '</' sequences, so a string containing
    '</script>' would prematurely close the <script> element, breaking
    the page and potentially enabling XSS. We replace '</' with '<\\/'
    which is semantically identical in JSON/JS but prevents the HTML
    parser from seeing an end tag.
    """
    raw = json.dumps(obj, **kwargs)
    return raw.replace("</", "<\\/")


def _parse_score(raw: Any, default: float = 0) -> float:
    """Parse numeric score fields without crashing on None/empty/string data."""
    if raw is None or raw == '' or isinstance(raw, bool):
        return default
    try:
        return float(raw)
    except (TypeError, ValueError):
        return default



def score_bar_color(score: int) -> str:
    """Return brand-consistent bar color based on score (1-5).
    5: teal, 4: gold, 3: primary brown, 2: secondary brown, 1: tan."""
    return {
        5: COLORS['teal'],
        4: COLORS['gold'],
        3: COLORS['primary_brown'],
        2: COLORS['secondary_brown'],
        1: COLORS['tan'],
    }.get(score, COLORS['tan'])


RADAR_LABELS = {
    'logistics': 'Logistics',
    'length': 'Length',
    'technicality': 'Technical',
    'elevation': 'Elevation',
    'climate': 'Climate',
    'altitude': 'Altitude',
    'adventure': 'Adventure',
    'prestige': 'Prestige',
    'race_quality': 'Quality',
    'experience': 'Experience',
    'community': 'Community',
    'field_depth': 'Field',
    'value': 'Value',
    'expenses': 'Expenses',
}


def _radar_svg(dims: list, explanations: dict, color_fill: str, color_stroke: str,
               label: str, total: int, max_total: int, group_id: str) -> str:
    """Generate an SVG radar chart for a set of dimensions."""
    n = len(dims)
    w, h = 440, 380
    cx, cy, r = w // 2, 180, 100
    angle_offset = -math.pi / 2  # start at top
    label_r = r + 28

    def point(angle: float, dist: float) -> tuple:
        return (cx + dist * math.cos(angle), cy + dist * math.sin(angle))

    # Grid rings (1-5)
    grid_lines = []
    for level in range(1, 6):
        frac = level / 5
        pts = ' '.join(f'{point(angle_offset + i * 2 * math.pi / n, r * frac)[0]:.1f},'
                       f'{point(angle_offset + i * 2 * math.pi / n, r * frac)[1]:.1f}'
                       for i in range(n))
        opacity = '0.3' if level < 5 else '0.5'
        grid_lines.append(f'<polygon points="{pts}" fill="none" stroke="{COLORS["secondary_brown"]}" stroke-opacity="{opacity}" stroke-width="0.5"/>')

    # Axis lines
    axis_lines = []
    for i in range(n):
        angle = angle_offset + i * 2 * math.pi / n
        x2, y2 = point(angle, r)
        axis_lines.append(
            f'<line x1="{cx}" y1="{cy}" x2="{x2:.1f}" y2="{y2:.1f}" '
            f'stroke="{COLORS["tan"]}" stroke-width="0.5" class="gg-radar-spoke" '
            f'data-rating-group="{group_id}" data-rating-key="{esc(dims[i])}"/>'
        )

    # Data polygon
    scores = []
    for dim in dims:
        entry = explanations.get(dim, {})
        scores.append(max(0, min(5, _parse_score(entry.get('score', 0)))))

    data_pts = ' '.join(
        f'{point(angle_offset + i * 2 * math.pi / n, r * s / 5)[0]:.1f},'
        f'{point(angle_offset + i * 2 * math.pi / n, r * s / 5)[1]:.1f}'
        for i, s in enumerate(scores)
    )

    # Score dots — clickable, with hover ring
    dots = []
    for i, s in enumerate(scores):
        angle = angle_offset + i * 2 * math.pi / n
        dx, dy = point(angle, r * s / 5)
        dim_label = RADAR_LABELS.get(dims[i], dims[i].replace('_', ' ').title())
        score_label = f'{s:g}'
        # Invisible larger hit area + visible dot + hover ring
        dots.append(
            f'<circle cx="{dx:.1f}" cy="{dy:.1f}" r="12" fill="transparent" '
            f'class="gg-radar-hit" data-rating-group="{group_id}" data-rating-key="{esc(dims[i])}" '
            f'data-label="{esc(dim_label)}" data-score="{score_label}" tabindex="0" role="button" '
            f'aria-label="Explain {esc(dim_label)}, scored {score_label} out of 5"/>'
            f'<circle cx="{dx:.1f}" cy="{dy:.1f}" r="5" fill="{color_stroke}" '
            f'stroke="{COLORS["dark_brown"]}" stroke-width="1.5" class="gg-radar-dot" pointer-events="none"/>'
            f'<circle cx="{dx:.1f}" cy="{dy:.1f}" r="10" fill="none" '
            f'stroke="{color_stroke}" stroke-width="1.5" opacity="0" '
            f'class="gg-radar-ring" pointer-events="none"/>'
        )

    # Labels — two lines: name + score
    labels = []
    for i, dim in enumerate(dims):
        angle = angle_offset + i * 2 * math.pi / n
        lx, ly = point(angle, label_r)
        dim_label = RADAR_LABELS.get(dim, dim.replace('_', ' ').title())
        s = scores[i]
        score_label = f'{s:g}'
        anchor = 'middle'
        if lx < cx - 15:
            anchor = 'end'
        elif lx > cx + 15:
            anchor = 'start'
        labels.append(
            f'<text x="{lx:.1f}" y="{ly - 5:.1f}" text-anchor="{anchor}" '
            f'dominant-baseline="central" font-size="10" font-weight="700" '
            f'fill="{COLORS["dark_brown"]}" font-family="Sometype Mono, monospace" letter-spacing="0.5">'
            f'{esc(dim_label.upper())}</text>'
            f'<text x="{lx:.1f}" y="{ly + 7:.1f}" text-anchor="{anchor}" '
            f'dominant-baseline="central" font-size="10" font-weight="700" '
            f'fill="{color_stroke}" font-family="Sometype Mono, monospace">'
            f'{score_label}/5</text>'
        )

    # Total in center
    center_label = (
        f'<text x="{cx}" y="{cy - 6}" text-anchor="middle" dominant-baseline="central" '
        f'font-size="22" font-weight="700" fill="{color_stroke}" font-family="Sometype Mono, monospace">'
        f'{esc(total)}</text>'
        f'<text x="{cx}" y="{cy + 10}" text-anchor="middle" dominant-baseline="central" '
        f'font-size="9" fill="{COLORS["secondary_brown"]}" font-family="Sometype Mono, monospace" letter-spacing="1">'
        f'/{max_total}</text>'
    )

    title_id = f'gg-radar-{group_id}-title'
    return f'''<div class="gg-radar-chart" data-rating-group="{group_id}" data-color="{color_stroke}">
    <svg viewBox="0 0 {w} {h}" xmlns="http://www.w3.org/2000/svg" class="gg-radar-svg" role="img" aria-labelledby="{title_id}">
      <title id="{title_id}">{esc(label)} ratings for this race. Select a point for its explanation.</title>
      {''.join(grid_lines)}
      {''.join(axis_lines)}
      <polygon points="{data_pts}" fill="{color_fill}" class="gg-radar-polygon" fill-opacity="0.2" stroke="{color_stroke}" stroke-width="2.5"/>
      {''.join(dots)}
      {''.join(labels)}
      {center_label}
      <rect class="gg-radar-tooltip-bg" x="0" y="0" width="0" height="0" fill="{COLORS['near_black']}" rx="0" opacity="0"/>
      <text class="gg-radar-tooltip-text" x="0" y="0" fill="{COLORS['white']}" font-size="10" font-weight="700" font-family="Sometype Mono, monospace" opacity="0"></text>
    </svg>
    <div class="gg-radar-label">{esc(label)}</div>
  </div>'''


def _build_rating_tiles(dims: list, explanations: dict, group_id: str) -> str:
    """Build score tiles plus a detail region revealed after selection."""
    tiles = []
    for dim in dims:
        entry = explanations.get(dim, {})
        label = DIM_LABELS.get(dim, dim.replace('_', ' ').title())
        score = max(0, min(5, _parse_score(entry.get('score', 0))))
        score_label = f'{score:g}'
        explanation = entry.get('explanation', '').strip() or 'No written explanation is available yet.'
        tiles.append(f'''<button type="button" class="gg-rating-tile" data-rating-group="{group_id}" data-rating-key="{esc(dim)}" aria-pressed="false">
          <span class="gg-rating-tile-label">{esc(label)}</span>
          <span class="gg-rating-tile-score">{score_label}<span>/5</span></span>
          <span class="gg-rating-source" hidden>{esc(explanation)}</span>
        </button>''')

    return f'''<div class="gg-rating-breakdown" aria-label="{esc(group_id.title())} score breakdown">
        {''.join(tiles)}
      </div>
      <div class="gg-rating-explanation" id="gg-rating-detail-{group_id}" role="status" aria-live="polite" hidden>
        <div class="gg-rating-explanation-head">
          <span class="gg-rating-explanation-label"></span>
          <span class="gg-rating-explanation-score"></span>
        </div>
        <p></p>
      </div>'''


def build_radar_charts(
    explanations: dict,
    course_total: int,
    opinion_total: int,
    summaries: Optional[dict] = None,
) -> str:
    """Build tabbed, click-to-explain Course and Editorial radar charts."""
    summaries = summaries or {}
    course_chart = _radar_svg(COURSE_DIMS, explanations,
                              COLORS['teal'], COLORS['teal'],
                              'Course Profile', course_total, 35, group_id='course')
    editorial_chart = _radar_svg(OPINION_DIMS, explanations,
                                 COLORS['gold'], COLORS['gold'],
                                 'Editorial', opinion_total, 35, group_id='editorial')
    course_tiles = _build_rating_tiles(COURSE_DIMS, explanations, 'course')
    editorial_tiles = _build_rating_tiles(OPINION_DIMS, explanations, 'editorial')
    return f'''<div class="gg-rating-tabs">
      <div class="gg-rating-tablist" role="tablist" aria-label="Rating categories">
        <button type="button" id="gg-rating-tab-course" role="tab" aria-selected="true" aria-controls="gg-rating-panel-course" tabindex="0">Course <span>{esc(course_total)}/35</span></button>
        <button type="button" id="gg-rating-tab-editorial" role="tab" aria-selected="false" aria-controls="gg-rating-panel-editorial" tabindex="-1">Editorial <span>{esc(opinion_total)}/35</span></button>
      </div>
      <div id="gg-rating-panel-course" class="gg-rating-panel" role="tabpanel" aria-labelledby="gg-rating-tab-course" data-rating-group="course">
        <div class="gg-rating-summary">
          <span>Course verdict</span>
          <p>{esc(summaries.get('course', ''))}</p>
        </div>
        {course_chart}
        {course_tiles}
      </div>
      <div id="gg-rating-panel-editorial" class="gg-rating-panel" role="tabpanel" aria-labelledby="gg-rating-tab-editorial" data-rating-group="editorial" hidden>
        <div class="gg-rating-summary">
          <span>Editorial verdict</span>
          <p>{esc(summaries.get('editorial', ''))}</p>
        </div>
        {editorial_chart}
        {editorial_tiles}
      </div>
      <a class="gg-rating-methodology" href="/race/methodology/">How the scoring works &rarr;</a>
    </div>'''


def build_sticky_cta(race_name: str, slug: str = "", *, endure_href: Optional[str] = None, discipline: str = "gravel") -> str:
    """Build sticky bottom CTA bar HTML (Endure Labs primary CTA)."""
    href = endure_href or endure_signup_url(medium="sticky-bar", campaign="endure_plan", race=slug or None)
    return f'''<div class="gg-sticky-cta" id="gg-sticky-cta">
  <div class="gg-sticky-cta-inner">
    <span class="gg-sticky-cta-name">{esc(race_name)}</span>
    <div style="display:flex;align-items:center;gap:12px">
      <a href="{esc(href)}" class="gg-btn" id="gg-sticky-cta-link" data-cta="endure_sticky" data-ga="endure_plan_click" data-ga-surface="sticky-bar" data-ga-race="{esc(slug)}" data-ga-discipline="{esc(discipline)}"><span id="gg-sticky-cta-text" data-ab="race_sticky_cta">START FREE 14-DAY TRIAL</span></a>
      <button class="gg-sticky-dismiss" id="gg-sticky-dismiss" aria-label="Dismiss">&times;</button>
    </div>
  </div>
</div>'''


def build_inline_js() -> str:
    """Build the inline JavaScript for all interactive features."""
    header_js = get_site_header_js()
    _js = '<script>\n' + header_js + r'''
// ggPlanQuote() (pricing.plan_quote_js) feeds analytics only; offers show the
// rate alone, never a total or payment count (Matti, 2026-11-17).
__GG_PLAN_QUOTE_JS__

// Race day countdown (HTML shows date for crawlers; JS replaces with day count)
(function() {
  var cd = document.querySelector('.gg-countdown');
  if (!cd) return;
  var dateStr = cd.getAttribute('data-date');
  if (!dateStr) return;
  var raceDate = new Date(dateStr + 'T00:00:00');
  var now = new Date();
  var diff = Math.ceil((raceDate - now) / (1000 * 60 * 60 * 24));
  var el = document.getElementById('gg-days-left');
  if (el && diff > 0) {
    el.textContent = diff;
    // Replace "RACE NAME" with "DAYS UNTIL RACE NAME"
    var textNodes = cd.childNodes;
    for (var i = 0; i < textNodes.length; i++) {
      if (textNodes[i].nodeType === 3 && textNodes[i].textContent.trim()) {
        textNodes[i].textContent = ' DAYS UNTIL' + textNodes[i].textContent;
        break;
      }
    }
  } else if (el && diff <= 0) {
    cd.style.display = 'none';
  }
})();

// Tabbed radar chart interactions — every GA4 event below follows a real click
// or keyboard activation. Data-derived explanation copy moves via textContent.
(function() {
  var tabs = Array.prototype.slice.call(document.querySelectorAll('.gg-rating-tablist [role="tab"]'));
  function setTab(tab, shouldTrack) {
    tabs.forEach(function(candidate) {
      var selected = candidate === tab;
      candidate.setAttribute('aria-selected', selected ? 'true' : 'false');
      candidate.setAttribute('tabindex', selected ? '0' : '-1');
      var panel = document.getElementById(candidate.getAttribute('aria-controls'));
      if (panel) panel.hidden = !selected;
    });
    var activePanel = document.getElementById(tab.getAttribute('aria-controls'));
    if (shouldTrack && typeof gtag === 'function') {
      gtag('event', 'rating_tab_click', {rating_group: activePanel ? activePanel.getAttribute('data-rating-group') : ''});
    }
  }
  tabs.forEach(function(tab, index) {
    tab.addEventListener('click', function() { setTab(tab, true); });
    tab.addEventListener('keydown', function(event) {
      var next = index;
      if (event.key === 'ArrowRight') next = (index + 1) % tabs.length;
      else if (event.key === 'ArrowLeft') next = (index - 1 + tabs.length) % tabs.length;
      else if (event.key === 'Home') next = 0;
      else if (event.key === 'End') next = tabs.length - 1;
      else return;
      event.preventDefault();
      tabs[next].focus();
      setTab(tabs[next], true);
    });
  });

  function findTile(panel, key) {
    var tiles = panel.querySelectorAll('.gg-rating-tile');
    for (var i = 0; i < tiles.length; i++) {
      if (tiles[i].getAttribute('data-rating-key') === key) return tiles[i];
    }
    return null;
  }
  function selectDimension(group, key, shouldTrack) {
    var panel = document.getElementById('gg-rating-panel-' + group);
    if (!panel) return;
    var tile = findTile(panel, key);
    if (!tile) return;
    panel.querySelectorAll('.gg-rating-tile').forEach(function(candidate) {
      candidate.setAttribute('aria-pressed', candidate === tile ? 'true' : 'false');
    });
    panel.querySelectorAll('.gg-radar-hit').forEach(function(hit) {
      var active = hit.getAttribute('data-rating-key') === key;
      hit.classList.toggle('is-active', active);
      var ring = hit.nextElementSibling ? hit.nextElementSibling.nextElementSibling : null;
      if (ring) ring.style.opacity = active ? '1' : '0';
    });
    panel.querySelectorAll('.gg-radar-spoke').forEach(function(spoke) {
      spoke.classList.toggle('is-active', spoke.getAttribute('data-rating-key') === key);
    });
    var detail = document.getElementById('gg-rating-detail-' + group);
    var source = tile.querySelector('.gg-rating-source');
    if (detail && source) {
      detail.hidden = false;
      detail.querySelector('.gg-rating-explanation-label').textContent = tile.querySelector('.gg-rating-tile-label').textContent;
      detail.querySelector('.gg-rating-explanation-score').textContent = tile.querySelector('.gg-rating-tile-score').textContent;
      detail.querySelector('p').textContent = source.textContent;
    }
    if (shouldTrack && typeof gtag === 'function') {
      gtag('event', 'rating_criterion_click', {rating_group: group, rating_criterion: key});
    }
  }
  document.querySelectorAll('.gg-rating-tile').forEach(function(tile) {
    tile.addEventListener('click', function() {
      selectDimension(tile.getAttribute('data-rating-group'), tile.getAttribute('data-rating-key'), true);
    });
  });
  document.querySelectorAll('.gg-rating-panel').forEach(function(panel) {
    var initial = panel.querySelector('.gg-rating-tile[aria-pressed="true"]');
    if (initial) selectDimension(initial.getAttribute('data-rating-group'), initial.getAttribute('data-rating-key'), false);
  });

  // Click + hover on data points
  document.querySelectorAll('.gg-radar-hit').forEach(function(hit) {
    var svg = hit.closest('svg');
    var ring = hit.nextElementSibling ? hit.nextElementSibling.nextElementSibling : null;
    var tooltipBg = svg.querySelector('.gg-radar-tooltip-bg');
    var tooltipText = svg.querySelector('.gg-radar-tooltip-text');

    function showTip() {
      if (ring) ring.style.opacity = '1';
      // Show tooltip
      var label = hit.getAttribute('data-label');
      var score = hit.getAttribute('data-score');
      var txt = label + ': ' + score + '/5';
      var cx = parseFloat(hit.getAttribute('cx'));
      var cy = parseFloat(hit.getAttribute('cy'));
      tooltipText.textContent = txt;
      var tLen = txt.length * 6.5 + 16;
      tooltipText.setAttribute('x', cx);
      tooltipText.setAttribute('y', cy - 22);
      tooltipText.setAttribute('text-anchor', 'middle');
      tooltipText.style.opacity = '1';
      tooltipBg.setAttribute('x', cx - tLen / 2);
      tooltipBg.setAttribute('y', cy - 34);
      tooltipBg.setAttribute('width', tLen);
      tooltipBg.setAttribute('height', 22);
      tooltipBg.style.opacity = '0.9';
    }

    function hideTip() {
      if (ring && !hit.classList.contains('is-active')) ring.style.opacity = '0';
      tooltipText.style.opacity = '0';
      tooltipBg.style.opacity = '0';
    }
    hit.addEventListener('mouseenter', showTip);
    hit.addEventListener('focus', showTip);
    hit.addEventListener('mouseleave', hideTip);
    hit.addEventListener('blur', hideTip);

    function activate() {
      selectDimension(hit.getAttribute('data-rating-group'), hit.getAttribute('data-rating-key'), true);
    }
    hit.addEventListener('click', activate);
    hit.addEventListener('keydown', function(event) {
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        activate();
      }
    });
  });
})();

// Stat card count-up on scroll
(function() {
  if (!('IntersectionObserver' in window)) return;
  var statObs = new IntersectionObserver(function(entries) {
    entries.forEach(function(entry) {
      if (!entry.isIntersecting) return;
      var el = entry.target;
      var text = el.textContent.trim();
      var match = text.match(/^[~$]?([\d,]+)/);
      if (!match) { statObs.unobserve(el); return; }
      var prefix = text.substring(0, text.indexOf(match[1]));
      var suffix = text.substring(text.indexOf(match[1]) + match[1].length);
      var target = parseInt(match[1].replace(/,/g, ''), 10);
      if (!target || target > 100000) { statObs.unobserve(el); return; }
      var duration = 1200;
      var start = null;
      function step(ts) {
        if (!start) start = ts;
        var progress = Math.min((ts - start) / duration, 1);
        var ease = 1 - Math.pow(1 - progress, 3);
        var val = Math.round(ease * target);
        el.textContent = prefix + val.toLocaleString() + suffix;
        if (progress < 1) requestAnimationFrame(step);
      }
      requestAnimationFrame(step);
      statObs.unobserve(el);
    });
  }, { threshold: 0.5 });
  document.querySelectorAll('.gg-stat-countable').forEach(function(el) {
    statObs.observe(el);
  });
})();

// Staggered timeline + suffering zone reveals
(function() {
  if (!('IntersectionObserver' in window)) return;
  function staggerReveal(selector, baseDelay) {
    var items = document.querySelectorAll(selector);
    if (!items.length) return;
    var parent = items[0].closest('.gg-section');
    if (!parent) return;
    new IntersectionObserver(function(entries, obs) {
      if (entries[0].isIntersecting) {
        items.forEach(function(item, i) {
          setTimeout(function() { item.classList.add('is-visible'); }, baseDelay + i * 120);
        });
        obs.unobserve(parent);
      }
    }, { threshold: 0.2 }).observe(parent);
  }
  staggerReveal('.gg-timeline-item', 200);
  staggerReveal('.gg-suffering-zone', 100);
})();

// Sticky CTA + scroll fade-in
if ('IntersectionObserver' in window) {
  var stickyCta = document.getElementById('gg-sticky-cta');
  try { if (sessionStorage.getItem('gg-cta-dismissed')) { if (stickyCta) stickyCta.style.display = 'none'; stickyCta = null; } } catch(e) {}
  var dismissBtn = document.getElementById('gg-sticky-dismiss');
  if (dismissBtn) {
    dismissBtn.addEventListener('click', function() {
      if (stickyCta) stickyCta.style.display = 'none';
      stickyCta = null;
      try { sessionStorage.setItem('gg-cta-dismissed', '1'); } catch(e) {}
    });
  }
  var hero = document.querySelector('.gg-hero, .gg-cd-hero');
  var training = document.getElementById('training');

  var heroVisible = true;
  var trainingVisible = false;

  function updateSticky() {
    if (!stickyCta) return;
    if (!heroVisible && !trainingVisible) {
      stickyCta.classList.add('is-visible');
    } else {
      stickyCta.classList.remove('is-visible');
    }
  }

  if (hero) {
    new IntersectionObserver(function(entries) {
      heroVisible = entries[0].isIntersecting;
      updateSticky();
    }).observe(hero);
  }
  if (training) {
    new IntersectionObserver(function(entries) {
      trainingVisible = entries[0].isIntersecting;
      updateSticky();
    }).observe(training);
  }

  // Scroll fade-in — progressive enhancement
  // Enable animations only after JS loads; content stays visible without JS
  var pageWrapper = document.querySelector('.gg-neo-brutalist-page');
  if (pageWrapper) {
    pageWrapper.classList.add('gg-animations-ready');
  }

  var fadeObserver = new IntersectionObserver(function(entries) {
    entries.forEach(function(entry) {
      if (entry.isIntersecting) {
        entry.target.classList.add('is-visible');
        fadeObserver.unobserve(entry.target);
      }
    });
  }, { threshold: 0.15 });

  document.querySelectorAll('.gg-fade-section').forEach(function(el) {
    // If element is already in viewport on page load, make it visible immediately
    var rect = el.getBoundingClientRect();
    if (rect.top < window.innerHeight && rect.bottom > 0) {
      el.classList.add('is-visible');
    } else {
      fadeObserver.observe(el);
    }
  });

  // Back to top button
  var btt = document.getElementById('gg-back-to-top');
  if (btt && hero) {
    new IntersectionObserver(function(entries) {
      if (entries[0].isIntersecting) {
        btt.classList.remove('is-visible');
      } else {
        btt.classList.add('is-visible');
      }
    }).observe(hero);
    btt.addEventListener('click', function() {
      window.scrollTo({ top: 0, behavior: 'smooth' });
    });
  }
}

// TOC — scroll-spy + mobile toggle
(function() {
  var toc = document.getElementById('gg-toc');
  var tocToggle = document.getElementById('gg-toc-toggle');
  var tocLinks = document.getElementById('gg-toc-links');
  if (!toc) return;

  // Mobile toggle
  if (tocToggle && tocLinks) {
    tocToggle.addEventListener('click', function() {
      var expanded = tocToggle.getAttribute('aria-expanded') === 'true';
      tocToggle.setAttribute('aria-expanded', !expanded);
      tocLinks.classList.toggle('is-open', !expanded);
    });
    // Close on link click (mobile)
    tocLinks.querySelectorAll('a').forEach(function(a) {
      a.addEventListener('click', function() {
        tocToggle.setAttribute('aria-expanded', 'false');
        tocLinks.classList.remove('is-open');
      });
    });
  }

  // Scroll-spy: highlight active section in TOC
  var tocAnchors = toc.querySelectorAll('a[data-toc-target]');
  if (!tocAnchors.length) return;
  var sectionIds = Array.from(tocAnchors).map(function(a) { return a.getAttribute('data-toc-target'); });
  var sections = sectionIds.map(function(id) { return document.getElementById(id); }).filter(Boolean);
  if (!sections.length) return;

  var spyObserver = new IntersectionObserver(function(entries) {
    entries.forEach(function(entry) {
      if (entry.isIntersecting) {
        tocAnchors.forEach(function(a) { a.classList.remove('gg-toc-active'); });
        var active = toc.querySelector('a[data-toc-target="' + entry.target.id + '"]');
        if (active) active.classList.add('gg-toc-active');
      }
    });
  }, { rootMargin: '-' + (parseInt(getComputedStyle(document.documentElement).getPropertyValue('--gg-header-height')) || 80) + 'px 0px -60% 0px', threshold: 0 });

  sections.forEach(function(s) { spyObserver.observe(s); });
})();

// Reading progress bar
(function() {
  var bar = document.getElementById('gg-reading-progress-bar');
  if (!bar) return;
  var ticking = false;
  window.addEventListener('scroll', function() {
    if (!ticking) {
      requestAnimationFrame(function() {
        var scrollTop = window.scrollY;
        var docHeight = document.documentElement.scrollHeight - window.innerHeight;
        var pct = docHeight > 0 ? Math.min((scrollTop / docHeight) * 100, 100) : 0;
        bar.style.width = pct + '%';
        ticking = false;
      });
      ticking = true;
    }
  }, { passive: true });
})();

// News ticker — multi-source (Google News + Reddit)
(function() {
  var ticker = document.getElementById('gg-news-ticker');
  var feed = document.getElementById('gg-news-feed');
  if (!ticker || !feed) return;
  var query = ticker.getAttribute('data-query');
  if (!query) return;

  function parseItem(item) {
    var title = item.title || '';
    var source = item.author || '';
    var dashIdx = title.lastIndexOf(' - ');
    if (!source && dashIdx > 0) {
      source = title.substring(dashIdx + 3).trim();
      title = title.substring(0, dashIdx).trim();
    }
    return { title: title, link: item.link, source: source, date: new Date(item.pubDate) };
  }

  // Use quoted query for exact match in Google News
  var newsUrl = 'https://api.rss2json.com/v1/api.json?rss_url=' + encodeURIComponent(
    'https://news.google.com/rss/search?q=' + encodeURIComponent('"' + query.replace(/\+/g, ' ') + '"') + '&hl=en-US&gl=US&ceid=US:en');
  var redditUrl = 'https://api.rss2json.com/v1/api.json?rss_url=' + encodeURIComponent(
    'https://www.reddit.com/search.rss?q=' + encodeURIComponent('"' + query.replace(/\+/g, ' ') + '"') + '&sort=new&t=year');

  // Build keywords from race name for relevance filtering
  var nameWords = query.replace(/\+/g, ' ').toLowerCase().split(' ').filter(function(w) { return w.length > 2; });

  // Timeout helper — abort fetch after 6 seconds
  function fetchWithTimeout(url, ms) {
    var controller = new AbortController();
    var timer = setTimeout(function() { controller.abort(); }, ms);
    return fetch(url, { signal: controller.signal })
      .then(function(r) { clearTimeout(timer); return r.json(); })
      .catch(function() { clearTimeout(timer); return { items: [] }; });
  }

  Promise.allSettled([
    fetchWithTimeout(newsUrl, 6000),
    fetchWithTimeout(redditUrl, 6000)
  ]).then(function(results) {
    var all = [];
    results.forEach(function(result) {
      if (result.status === 'fulfilled' && result.value.items) {
        result.value.items.forEach(function(item) {
          var parsed = parseItem(item);
          // Relevance filter: title must contain at least one key word from race name
          var titleLow = parsed.title.toLowerCase();
          var relevant = nameWords.some(function(w) { return titleLow.indexOf(w) !== -1; });
          if (relevant) all.push(parsed);
        });
      }
    });

    // Sort by date descending, take top 8
    all.sort(function(a, b) { return b.date - a.date; });
    all = all.slice(0, 8);

    if (all.length === 0) {
      ticker.style.display = 'none';
      return;
    }
    var newsSection = document.getElementById('news');
    if (newsSection) newsSection.hidden = false;

    function buildTickerItems(items) {
      var frag = document.createDocumentFragment();
      items.forEach(function(item, i) {
        if (i > 0) {
          var sep = document.createElement('span');
          sep.className = 'gg-news-ticker-sep';
          sep.textContent = '\u25C6';
          frag.appendChild(sep);
        }
        var span = document.createElement('span');
        span.className = 'gg-news-ticker-item';
        var a = document.createElement('a');
        a.href = item.link;
        a.target = '_blank';
        a.rel = 'noopener';
        a.textContent = item.title;
        span.appendChild(a);
        if (item.source) {
          var src = document.createElement('span');
          src.className = 'gg-news-ticker-source';
          src.textContent = item.source;
          span.appendChild(src);
        }
        frag.appendChild(span);
      });
      return frag;
    }
    feed.innerHTML = '';
    feed.appendChild(buildTickerItems(all));
    ticker.style.display = '';
    // Spacer + duplicate for seamless loop
    var spacer = document.createElement('span');
    spacer.style.padding = '0 80px';
    feed.appendChild(spacer);
    feed.appendChild(buildTickerItems(all));
  });
})();

// Review expand button — no inline handlers
document.querySelectorAll('.gg-review-expand-btn').forEach(function(btn) {
  btn.addEventListener('click', function() {
    var expandable = btn.nextElementSibling;
    if (expandable) expandable.style.display = 'block';
    btn.style.display = 'none';
  });
});

// FAQ accordion toggle
document.querySelectorAll('.gg-faq-question').forEach(function(q) {
  q.addEventListener('click', function() {
    var item = this.parentElement;
    item.classList.toggle('open');
    this.setAttribute('aria-expanded', item.classList.contains('open'));
  });
  q.addEventListener('keydown', function(e) {
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault();
      this.click();
    }
  });
});

// CTA click tracking — GA4. Explicit data-cta values keep copy tests from
// silently changing event classification.
(function() {
  if (typeof gtag !== 'function') return;
  var page = document.querySelector('.gg-neo-brutalist-page');
  var raceSlug = page ? (page.getAttribute('data-race-slug') || '') : '';
  var pageFormat = page ? (page.getAttribute('data-page-format') || '') : '';
  document.querySelectorAll('a[data-cta], a.gg-btn, a.gg-btn--outline, a.gg-prep-kit-link, a.gg-email-capture-link').forEach(function(link) {
    link.addEventListener('click', function() {
      var text = this.textContent.trim().replace(/\s+/g, ' ');
      var href = this.getAttribute('href') || '';
      var T = text.toUpperCase();
      var cta_type = this.getAttribute('data-cta') || 'other';
      if (cta_type === 'other' && T.indexOf('BUILD MY') !== -1) cta_type = 'build_plan';
      else if (T.indexOf('PREP KIT') !== -1) cta_type = 'prep_kit';
      else if (T.indexOf('COACHING') !== -1) cta_type = 'coaching';
      // Prefer the measured section name so cta_section matches race_section_view
      // (the custom-plan offer is <section class="gg-approved-section">, which the
      // old '.gg-section' lookup missed — every plan-CTA click reported 'unknown').
      // Same vocabulary as race_section_view: measured name, else 'deep_' + id
      // for deep-dive sections, else the first class. The hero is measured ('hero').
      var section = this.closest('[data-measure-section], .gg-section, .gg-sticky-cta');
      var section_id = section
        ? (section.getAttribute('data-measure-section') || (section.id ? 'deep_' + section.id : section.className.split(' ')[0]))
        : 'unknown';
      gtag('event', 'cta_click', {
        source: 'race_page',
        cta_name: this.getAttribute('data-cta') || cta_type,
        cta_type: cta_type,
        cta_text: text.substring(0, 50),
        cta_section: section_id,
        section_name: section_id,
        cta_href: href,
        race_slug: raceSlug,
        page_format: pageFormat
      });
    });
  });
})();

// Section exposure — one event per measured section after it becomes visible.
// This records real scrolling/viewport behavior without synthetic page-load hits.
(function() {
  var crumb = document.getElementById('gg-races-crumb');
  if (!crumb || !document.referrer) return;
  try {
    var referrer = new URL(document.referrer);
    var path = referrer.pathname;
    var isDiscovery = referrer.origin === window.location.origin && (
      path.indexOf('/gravel-races/') === 0 ||
      path.indexOf('/race/calendar/') === 0 ||
      path.indexOf('/race/best-') === 0 ||
      path.indexOf('/race/tier-') === 0 ||
      path.indexOf('/race/series/') === 0
    );
    if (isDiscovery) {
      crumb.href = path + referrer.search;
      crumb.textContent = 'Back to results';
    }
  } catch(e) {}
})();

(function() {
  if (typeof gtag !== 'function' || !('IntersectionObserver' in window)) return;
  var page = document.querySelector('.gg-neo-brutalist-page');
  var raceSlug = page ? (page.getAttribute('data-race-slug') || '') : '';
  var pageFormat = page ? (page.getAttribute('data-page-format') || '') : '';
  var seen = {};
  var observer = new IntersectionObserver(function(entries) {
    entries.forEach(function(entry) {
      if (!entry.isIntersecting) return;
      var section = entry.target.getAttribute('data-measure-section') || ('deep_' + (entry.target.id || 'section'));
      if (!section || seen[section]) return;
      seen[section] = true;
      gtag('event', 'race_section_view', {race_slug: raceSlug, page_format: pageFormat, section: section, section_name: section});
      observer.unobserve(entry.target);
    });
  }, {threshold: 0.25});
  document.querySelectorAll('[data-measure-section], .gg-deep-dive > section[id]').forEach(function(el) { observer.observe(el); });
})();

document.querySelectorAll('a[data-related-race]').forEach(function(link) {
  link.addEventListener('click', function() {
    if (typeof gtag !== 'function') return;
    var page = document.querySelector('.gg-neo-brutalist-page');
    gtag('event', 'related_race_click', {
      race_slug: page ? (page.getAttribute('data-race-slug') || '') : '',
      page_format: page ? (page.getAttribute('data-page-format') || '') : '',
      related_race_slug: link.getAttribute('data-related-race') || ''
    });
  });
});

// Calendar download — avoids executable data in inline event attributes.
document.querySelectorAll('.gg-cal-btn--ics').forEach(function(link) {
  link.addEventListener('click', function(event) {
    event.preventDefault();
    var content = (link.getAttribute('data-ics-content') || '').replace(/\\n/g, '\n');
    if (!content) return;
    var blob = new Blob([content], {type: 'text/calendar'});
    var download = document.createElement('a');
    var objectUrl = URL.createObjectURL(blob);
    download.href = objectUrl;
    download.download = link.getAttribute('data-ics-filename') || 'race.ics';
    download.click();
    URL.revokeObjectURL(objectUrl);
  });
});

// Shared inline-form error display — never show a success state without a
// confirmed 2xx response from the worker (CLAUDE.md: "never show a success
// message without actually submitting the email").
function ggShowFormError(form, msg) {
  var err = form.querySelector('.gg-form-error');
  if (!err) {
    err = document.createElement('p');
    err.className = 'gg-form-error';
    err.setAttribute('role', 'alert');
    err.style.cssText = 'font-family:var(--gg-font-data);font-size:12px;color:var(--gg-color-error);font-weight:700;margin-top:8px';
    form.appendChild(err);
  }
  err.textContent = msg;
  err.style.display = 'block';
}
function ggClearFormError(form) {
  var err = form.querySelector('.gg-form-error');
  if (err) err.style.display = 'none';
}
var GG_FORM_ERROR_MSG = 'Something went wrong — please try again.';

// Read the localStorage trail (viewed races + last-read guide chapter)
// written by the shared header script and fold it into an email-capture
// payload — see docs/specs/friend-first-sequences.md §4.2-4.3. Never
// throws; a storage failure must never block form submission.
function ggReadTrail() {
  var trail = {};
  try {
    var races = JSON.parse(localStorage.getItem('gg_viewed_races') || '[]');
    if (Array.isArray(races) && races.length) {
      var names = races.map(function(r) { return r && r.name; }).filter(Boolean);
      if (names.length) trail.viewed_races = names.slice(0, 5);
    }
  } catch (e) {}
  try {
    var chapter = localStorage.getItem('gg_guide_chapter');
    if (chapter) trail.guide_chapter = chapter;
  } catch (e) {}
  return trail;
}

// Race watch — a quiet expansion inside the existing LATEST ledger.
(function() {
  var WORKER_URL='https://fueling-lead-intake.gravelgodcoaching.workers.dev';
  document.querySelectorAll('.gg-race-watch').forEach(function(watch) {
    var slug=watch.getAttribute('data-race-slug')||'';
    var key='gg-race-watch:'+slug;
    var toggle=watch.querySelector('.gg-race-watch-toggle');
    var form=watch.querySelector('.gg-race-watch-form');
    var success=watch.querySelector('.gg-race-watch-success');
    try {
      if(localStorage.getItem(key)==='1') {
        toggle.textContent='Watching \u2713';
        return;
      }
    } catch(e) {}
    toggle.addEventListener('click',function(){ form.hidden=!form.hidden; if(!form.hidden) form.email.focus(); });
    form.addEventListener('submit',function(e) {
      e.preventDefault();
      var email=form.email.value.trim();
      if(!email||!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) { alert('Please enter a valid email address.'); return; }
      if(form.website.value) return;
      ggClearFormError(form);
      var payload={email:email,source:'race_watch',race_slug:form.race_slug.value,race_name:form.race_name.value,website:form.website.value};
      fetch(WORKER_URL,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload),signal:(typeof AbortSignal!=='undefined'&&AbortSignal.timeout)?AbortSignal.timeout(10000):undefined})
        .then(function(r){if(!r.ok) throw new Error('bad status');try{localStorage.setItem(key,'1');}catch(ex){}form.hidden=true;toggle.textContent='Watching \u2713';success.hidden=false;})
        .catch(function(){ggShowFormError(form,GG_FORM_ERROR_MSG);});
    });
  });
})();

// Email capture form — prep kit CTA
(function() {
  var WORKER_URL='https://fueling-lead-intake.gravelgodcoaching.workers.dev';
  var LS_KEY='gg-pk-fueling';
  var EXPIRY_DAYS=90;
  var form=document.getElementById('gg-email-capture-form');
  if(!form) return;

  /* Check if already captured */
  try{
    var cached=JSON.parse(localStorage.getItem(LS_KEY)||'null');
    if(cached&&cached.email&&cached.exp>Date.now()){
      /* Already captured — show success state */
      form.style.display='none';
      var success=document.getElementById('gg-email-capture-success');
      if(success) success.style.display='block';
      return;
    }
  }catch(e){}

  form.addEventListener('submit',function(e){
    e.preventDefault();
    var email=form.email.value.trim();
    if(!email||!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)){
      alert('Please enter a valid email address.');return;
    }
    if(form.website&&form.website.value) return;
    ggClearFormError(form);
    /* POST to Worker */
    var payload={
      email:email,
      race_slug:form.race_slug.value,
      race_name:form.race_name.value,
      source:form.source.value,
      website:form.website.value
    };
    var trail=ggReadTrail();
    if(trail.viewed_races) payload.viewed_races=trail.viewed_races;
    if(trail.guide_chapter) payload.guide_chapter=trail.guide_chapter;
    fetch(WORKER_URL,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload),signal:(typeof AbortSignal!=='undefined'&&AbortSignal.timeout)?AbortSignal.timeout(10000):undefined})
      .then(function(r){
        if(!r.ok) throw new Error('bad status');
        /* Cache email — only after a confirmed successful submission */
        try{
          localStorage.setItem(LS_KEY,JSON.stringify({email:email,exp:Date.now()+EXPIRY_DAYS*86400000}));
        }catch(ex){}
        /* GA4 */
        if(typeof gtag==='function'){
          gtag('event','email_capture',{race_slug:form.race_slug.value,source:'race_profile'});
        }
        /* Show success state */
        form.style.display='none';
        var success=document.getElementById('gg-email-capture-success');
        if(success) success.style.display='block';
      })
      .catch(function(){
        ggShowFormError(form, GG_FORM_ERROR_MSG);
      });
  });
})();

// Plan ladder — race-specific plan capture (SITE-SYNC S2). Multiple
// independent forms can exist on one page (one per private/unlisted tier),
// so this attaches per-form instead of assuming a single #id like the
// prep-kit and date-reminder handlers above.
(function() {
  var WORKER_URL='https://fueling-lead-intake.gravelgodcoaching.workers.dev';
  var forms=document.querySelectorAll('.gg-plan-ladder-form');
  forms.forEach(function(form){
    form.addEventListener('submit',function(e){
      e.preventDefault();
      var email=form.email.value.trim();
      if(!email||!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)){
        alert('Please enter a valid email address.');return;
      }
      if(form.website&&form.website.value) return;
      ggClearFormError(form);
      var payload={
        email:email,
        race_slug:form.race_slug.value,
        race_name:form.race_name.value,
        tier:form.tier.value,
        source:form.source.value,
        website:form.website.value
      };
      var trail=ggReadTrail();
      if(trail.viewed_races) payload.viewed_races=trail.viewed_races;
      if(trail.guide_chapter) payload.guide_chapter=trail.guide_chapter;
      fetch(WORKER_URL,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload),signal:(typeof AbortSignal!=='undefined'&&AbortSignal.timeout)?AbortSignal.timeout(10000):undefined})
        .then(function(r){
          if(!r.ok) throw new Error('bad status');
          if(typeof gtag==='function'){
            gtag('event','email_capture',{race_slug:form.race_slug.value,tier:form.tier.value,source:'race_plan_ladder'});
          }
          form.style.display='none';
          var success=form.nextElementSibling;
          if(success&&success.classList.contains('gg-plan-ladder-success')) success.style.display='block';
        })
        .catch(function(){
          ggShowFormError(form, GG_FORM_ERROR_MSG);
        });
    });
  });
})();

// Inline review form
(function() {
  var WORKER_URL='https://review-intake.gravelgodcoaching.workers.dev';
  var form=document.getElementById('gg-review-form');
  if(!form) return;

  /* Star rating interaction */
  var starBtns=document.querySelectorAll('.gg-review-star-btn');
  var starsInput=document.getElementById('gg-review-stars-val');
  starBtns.forEach(function(btn){
    btn.addEventListener('click',function(){
      var val=parseInt(this.getAttribute('data-star'));
      starsInput.value=val;
      starBtns.forEach(function(b){
        var active=parseInt(b.getAttribute('data-star'))<=val;
        b.classList.toggle('is-active',active);
        b.setAttribute('aria-checked',active?'true':'false');
      });
    });
    btn.addEventListener('mouseenter',function(){
      var val=parseInt(this.getAttribute('data-star'));
      starBtns.forEach(function(b){
        if(parseInt(b.getAttribute('data-star'))<=val) b.style.color='var(--gg-color-gold)';
        else b.style.color='var(--gg-color-tan)';
      });
    });
    btn.addEventListener('mouseleave',function(){
      starBtns.forEach(function(b){b.style.color='';});
    });
  });

  /* Character counts on textareas */
  document.querySelectorAll('.gg-review-charcount').forEach(function(el){
    var ta=document.getElementById(el.getAttribute('data-for'));
    if(ta){ta.addEventListener('input',function(){el.textContent=ta.value.length+'/500';});}
  });

  form.addEventListener('submit',function(e){
    e.preventDefault();
    var email=form.email.value.trim();
    var stars=parseInt(starsInput.value);
    if(!stars||stars<1||stars>5){alert('Please select a star rating.');return;}
    if(!email||!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)){alert('Please enter a valid email.');return;}
    if(form.website&&form.website.value) return;

    ggClearFormError(form);
    var payload={
      email:email,
      source:'race_review',
      race_slug:form.race_slug.value,
      race_name:form.race_name.value,
      stars:stars,
      year_raced:form.year_raced.value,
      would_race_again:form.would_race_again.value,
      finish_position:form.finish_position.value,
      best:form.best.value,
      worst:form.worst.value,
      website:form.website.value
    };
    fetch(WORKER_URL,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload),signal:(typeof AbortSignal!=='undefined'&&AbortSignal.timeout)?AbortSignal.timeout(10000):undefined})
      .then(function(r){
        if(!r.ok) throw new Error('bad status');
        if(typeof gtag==='function') gtag('event','review_submit',{race_slug:form.race_slug.value,stars:stars});

        /* Show success, clear char counts */
        document.querySelectorAll('.gg-review-charcount').forEach(function(el){el.textContent='0/500';});
        document.getElementById('gg-review-form-wrap').querySelector('.gg-review-form').style.display='none';
        document.getElementById('gg-review-success').style.display='block';
      })
      .catch(function(){
        ggShowFormError(form, GG_FORM_ERROR_MSG);
      });
  });
})();

// Films — a row opens the youtube-nocookie player under it; a second click
// closes it and removes the iframe so playback stops.
document.querySelectorAll('.gg-film-play').forEach(function(btn) {
  btn.addEventListener('click', function() {
    var id = btn.getAttribute('data-videoid');
    var player = document.getElementById(btn.getAttribute('aria-controls'));
    if (!id || !player) return;
    if (btn.getAttribute('aria-expanded') === 'true') {
      btn.setAttribute('aria-expanded', 'false');
      player.hidden = true;
      player.textContent = '';
      return;
    }
    var iframe = document.createElement('iframe');
    iframe.src = 'https://www.youtube-nocookie.com/embed/' + encodeURIComponent(id) + '?autoplay=1&rel=0';
    iframe.title = btn.querySelector('.gg-film-title').textContent;
    iframe.allow = 'accelerometer; autoplay; encrypted-media; gyroscope; picture-in-picture';
    iframe.allowFullscreen = true;
    player.textContent = '';
    player.appendChild(iframe);
    player.hidden = false;
    btn.setAttribute('aria-expanded', 'true');
  });
});

/* ── Train for Race: Workout panel toggle ── */
(function() {
  var toggleBtn = document.getElementById('gg-pack-toggle-btn');
  var panel = document.getElementById('gg-pack-workouts-panel');
  var toggleText = document.getElementById('gg-pack-toggle-text');
  if (!toggleBtn || !panel) return;
  // Read actual workout count from panel instead of hardcoding
  var workoutCount = panel.querySelectorAll('.gg-pack-workout').length;
  var seeText = 'SEE ' + workoutCount + ' SAMPLE WORKOUTS';
  var hideText = 'HIDE SAMPLE WORKOUTS';
  // Set initial text from actual count (defense against generator/JS mismatch)
  if (toggleText) toggleText.textContent = seeText;
  toggleBtn.addEventListener('click', function() {
    var expanded = toggleBtn.getAttribute('aria-expanded') === 'true';
    if (expanded) {
      panel.style.display = 'none';
      toggleBtn.setAttribute('aria-expanded', 'false');
      if (toggleText) toggleText.textContent = seeText;
      toggleBtn.focus();
    } else {
      panel.style.display = 'block';
      toggleBtn.setAttribute('aria-expanded', 'true');
      if (toggleText) toggleText.textContent = hideText;
      // Move focus to panel for screen readers
      panel.setAttribute('tabindex', '-1');
      panel.focus();
      panel.removeAttribute('tabindex');
      if (typeof gtag === 'function') {
        gtag('event', 'workouts_panel_expand', {
          race_slug: (window.__GG_RACE_DATA__ || {}).slug || '',
          workout_count: workoutCount
        });
      }
    }
  });
})();

/* ── Train for Race: Workout expand/collapse ── */
document.querySelectorAll('.gg-pack-workout').forEach(function(card) {
  card.addEventListener('click', function(e) {
    if (e.target.closest('a')) return;
    var detail = this.querySelector('.gg-pack-workout-detail');
    var wasActive = this.classList.contains('active');
    // Close all others
    document.querySelectorAll('.gg-pack-workout').forEach(function(c) {
      c.classList.remove('active');
      var d = c.querySelector('.gg-pack-workout-detail');
      if (d) d.style.display = 'none';
    });
    if (!wasActive) {
      this.classList.add('active');
      if (detail) detail.style.display = 'block';
    }
  });
});

/* ── Plan Preview Mini-Configurator ── */
(function() {
  var rd = window.__GG_RACE_DATA__;
  if (!rd) return;
  var btn = document.getElementById('gg-cfg-btn');
  var dateInput = document.getElementById('gg-cfg-date');
  if (!btn || !dateInput) return;
  var previewActive = false;

  // Pre-fill race date from date_specific — handles multiple formats:
  //   "2026: June 6"                          → June 6, 2026
  //   "2026: June 6-7"                        → June 6, 2026 (first day)
  //   "July 20, 2026 (subject to ...)"        → July 20, 2026
  //   "2026: September 20 - 21"               → September 20, 2026
  //   "TBD" / "check website"                 → no pre-fill
  function parseRaceDate(ds) {
    if (!ds) return null;
    var parsed = null;
    // Format 1: "YYYY: Month Day..." (most common)
    var m1 = ds.match(/(\d{4}):\s*([A-Za-z]+)\s+(\d{1,2})/);
    if (m1) {
      parsed = new Date(m1[2] + ' ' + m1[3] + ', ' + m1[1]);
      if (!isNaN(parsed.getTime())) return parsed;
    }
    // Format 2: "Month Day, YYYY" anywhere in string
    var m2 = ds.match(/([A-Za-z]+)\s+(\d{1,2}),?\s*(\d{4})/);
    if (m2) {
      parsed = new Date(m2[1] + ' ' + m2[2] + ', ' + m2[3]);
      if (!isNaN(parsed.getTime())) return parsed;
    }
    // Format 3: ISO-ish "YYYY-MM-DD" anywhere
    var m3 = ds.match(/(\d{4})-(\d{2})-(\d{2})/);
    if (m3) {
      parsed = new Date(m3[1] + '-' + m3[2] + '-' + m3[3] + 'T00:00:00');
      if (!isNaN(parsed.getTime())) return parsed;
    }
    return null;
  }
  var raceDateParsed = parseRaceDate(rd.date_specific);
  if (raceDateParsed) {
    var y = raceDateParsed.getFullYear();
    var mo = String(raceDateParsed.getMonth() + 1).padStart(2, '0');
    var da = String(raceDateParsed.getDate()).padStart(2, '0');
    dateInput.value = y + '-' + mo + '-' + da;
  }

  // Level config: VO2 range, threshold range (matches nate_workout_generator.py scaling)
  var LEVELS = {
    beginner:     { vo2: '105\u2013108% FTP', thr: '92\u201396% FTP'  },
    intermediate: { vo2: '108\u2013112% FTP', thr: '96\u2013100% FTP' },
    advanced:     { vo2: '112\u2013118% FTP', thr: '100\u2013105% FTP'},
    elite:        { vo2: '115\u2013120% FTP', thr: '105\u2013108% FTP'}
  };

  // Hours config: quality sessions, endurance rides, avg hours
  var HOURS = {
    '6-8':  { quality: 2, endurance: 2, avg: 7  },
    '8-12': { quality: 3, endurance: 2, avg: 10 },
    '12-16':{ quality: 3, endurance: 3, avg: 14 },
    '16+':  { quality: 4, endurance: 3, avg: 18 }
  };

  // Category to phase mapping — names must match web/race-packs/*.json exactly
  // Source of truth: scripts/generate_race_pack_previews.py weight matrix (19 categories)
  var PHASE_MAP = {
    'Endurance': 'base', 'HVLI_Extended': 'base', 'LT1_MAF': 'base',
    'Tempo': 'base', 'Cadence_Work': 'base',
    'TT_Threshold': 'build', 'Over_Under': 'build', 'Mixed_Climbing': 'build',
    'SFR_Muscle_Force': 'build', 'Blended': 'build', 'G_Spot': 'build',
    'Norwegian_Double': 'build',
    'VO2max': 'peak', 'Durability': 'peak', 'Race_Simulation': 'peak',
    'Gravel_Specific': 'peak', 'Anaerobic_Capacity': 'peak',
    'Critical_Power': 'peak', 'Sprint_Neuromuscular': 'peak'
  };

  var PHASE_LABELS = { base: 'BASE PHASE', build: 'BUILD PHASE', peak: 'PEAK PHASE' };
  var PHASE_CSS = { base: 'gg-cfg-phase-base', build: 'gg-cfg-phase-build', peak: 'gg-cfg-phase-peak' };

  btn.addEventListener('click', function() {
    var level = document.getElementById('gg-cfg-level').value;
    var hours = document.getElementById('gg-cfg-hours').value;
    var raceDateStr = dateInput.value;

    if (!raceDateStr) {
      dateInput.focus();
      return;
    }

    var raceDate = new Date(raceDateStr + 'T00:00:00');
    var today = new Date();
    today.setHours(0, 0, 0, 0);
    var diffMs = raceDate.getTime() - today.getTime();
    var weeksRaw = Math.ceil(diffMs / (7 * 24 * 60 * 60 * 1000));
    // Plan shape needs at least 4 weeks to split into phases; the price
    // below is the real payment plan for the actual weeks to race day.
    var weeks = Math.max(4, weeksRaw);

    // Phase split
    var taper = 1;
    var remaining = weeks - taper;
    var base = Math.round(remaining * 0.4);
    var build = Math.round(remaining * 0.35);
    var peak = remaining - base - build;
    if (peak < 1) { peak = 1; base = Math.max(1, base - 1); }

    // Payments and total feed the analytics event below only; the page shows the rate.
    var quote = ggPlanQuote(raceDateStr);

    // Session structure
    var hCfg = HOURS[hours] || HOURS['8-12'];
    var lCfg = LEVELS[level] || LEVELS['intermediate'];
    var sessionsPerWeek = hCfg.quality + hCfg.endurance + 1; // +1 for recovery/easy ride
    var totalWorkouts = weeks * sessionsPerWeek;

    // Build summary
    var summaryEl = document.getElementById('gg-cfg-summary');
    var titleEl = document.getElementById('gg-cfg-summary-title');
    var timelineEl = document.getElementById('gg-cfg-timeline');
    var barEl = document.getElementById('gg-cfg-timeline-bar');
    var detailsEl = document.getElementById('gg-cfg-details');

    titleEl.textContent = 'YOUR ' + weeks + '-WEEK ' + rd.race_name.toUpperCase() + ' PLAN';

    // Timeline text
    timelineEl.textContent = '';
    var phases = [
      { name: 'BASE', wk: base },
      { name: 'BUILD', wk: build },
      { name: 'PEAK', wk: peak },
      { name: 'TAPER', wk: taper }
    ];
    phases.forEach(function(p, idx) {
      if (idx > 0) {
        var sep = document.createElement('span');
        sep.className = 'gg-cfg-timeline-sep';
        sep.textContent = '\u25b8';
        timelineEl.appendChild(sep);
      }
      var sp = document.createElement('span');
      sp.textContent = p.name + ' (' + p.wk + 'wk)';
      timelineEl.appendChild(sp);
    });

    // Timeline bar (proportional widths)
    barEl.textContent = '';
    var colors = ['base', 'build', 'peak', 'taper'];
    phases.forEach(function(p, idx) {
      var seg = document.createElement('div');
      seg.className = 'gg-cfg-bar-' + colors[idx];
      seg.style.flex = String(p.wk);
      barEl.appendChild(seg);
    });

    // Details text
    detailsEl.textContent = '';
    var line1 = document.createElement('div');
    line1.textContent = hCfg.quality + ' quality sessions + ' + hCfg.endurance + ' endurance rides/week \u00b7 ' + hCfg.avg + ' hrs/week';
    detailsEl.appendChild(line1);
    var line2 = document.createElement('div');
    line2.textContent = totalWorkouts + ' structured workouts \u00b7 ZWO files for Zwift/Wahoo/Garmin';
    detailsEl.appendChild(line2);

    summaryEl.style.display = 'block';

    // Phase badges on workout cards
    document.querySelectorAll('.gg-pack-workout').forEach(function(card) {
      var cat = card.getAttribute('data-workout-cat') || '';
      var phase = PHASE_MAP[cat] || 'build';
      var badge = card.querySelector('.gg-cfg-phase-badge');
      if (badge) {
        badge.textContent = PHASE_LABELS[phase] || 'BUILD PHASE';
        badge.className = 'gg-cfg-phase-badge ' + (PHASE_CSS[phase] || 'gg-cfg-phase-build');
        badge.style.display = 'block';
      }
      // Level annotation
      var note = card.querySelector('.gg-cfg-level-note');
      if (note) {
        note.textContent = 'YOUR TARGETS: VO2 at ' + lCfg.vo2 + ' \u00b7 Threshold at ' + lCfg.thr;
        note.style.display = 'block';
      }
    });

    // Update default CTA to personalized CTA
    var defaultCta = document.getElementById('gg-pack-cta-default');
    var cfgCta = document.getElementById('gg-cfg-cta');
    var cfgCtaLink = document.getElementById('gg-cfg-cta-link');
    var cfgCtaDetail = document.getElementById('gg-cfg-cta-detail');
    if (defaultCta) {
      defaultCta.style.display = 'none';
      defaultCta.setAttribute('aria-hidden', 'true');
    }
    if (cfgCta && cfgCtaLink && cfgCtaDetail) {
      var ctaText = 'GET YOUR ' + weeks + '-WEEK ' + rd.race_name.toUpperCase() + ' PLAN';
      cfgCtaLink.textContent = ctaText;
      cfgCtaLink.removeAttribute('tabindex');
      // Route configurator CTA directly to Endure Labs ($24/mo, 14-day free trial)
      var endureBase = 'https://endurelabs.app/sign-up?source=ggc&intent=training&utm_source=gravel-god&utm_medium=race-configurator&utm_campaign=endure_plan';
      cfgCtaLink.href = endureBase + '&race=' + encodeURIComponent(rd.slug);
      cfgCtaDetail.textContent = '__GG_PLAN_PRICE_LINE__ \u00b7 14-day free trial \u00b7 Phase-periodized for ' + rd.race_name;
      cfgCta.style.display = 'block';
      cfgCta.removeAttribute('aria-hidden');
    }

    // Update sticky CTA
    var stickyText = document.getElementById('gg-sticky-cta-text');
    var stickyLink = document.getElementById('gg-sticky-cta-link');
    if (stickyText) {
      stickyText.textContent = 'START FREE 14-DAY TRIAL \u2014 __GG_PLAN_CTA_PRICE__';
    }
    if (stickyLink && !stickyLink.href.includes('endurelabs.app')) {
      stickyLink.href = 'https://endurelabs.app/sign-up?source=ggc&intent=training&utm_source=gravel-god&utm_medium=sticky-bar&utm_campaign=endure_plan&race=' + encodeURIComponent(rd.slug);
    }

    previewActive = true;
    btn.textContent = 'PREVIEW MY PLAN';

    // GA4 events
    if (typeof gtag === 'function') {
      gtag('event', 'configurator_preview', {
        race_slug: rd.slug,
        level: level,
        hours: hours,
        weeks: weeks,
        price: quote ? quote.firstCents / 100 : 0,
        payments: quote ? quote.payments : 0,
        total: quote ? quote.totalCents / 100 : 0
      });
    }
  });

  // Track configurator interactions + mark preview stale when inputs change
  ['gg-cfg-level', 'gg-cfg-hours', 'gg-cfg-date'].forEach(function(id) {
    var el = document.getElementById(id);
    if (el) {
      el.addEventListener('change', function() {
        // Mark preview as stale — hide summary and reset badges
        if (previewActive) {
          var sum = document.getElementById('gg-cfg-summary');
          if (sum) sum.style.display = 'none';
          document.querySelectorAll('.gg-cfg-phase-badge').forEach(function(b) { b.style.display = 'none'; });
          document.querySelectorAll('.gg-cfg-level-note').forEach(function(n) { n.style.display = 'none'; });
          var defCta = document.getElementById('gg-pack-cta-default');
          var cfgC = document.getElementById('gg-cfg-cta');
          if (defCta) { defCta.style.display = ''; defCta.removeAttribute('aria-hidden'); }
          if (cfgC) { cfgC.style.display = 'none'; cfgC.setAttribute('aria-hidden', 'true'); }
          var stickyT = document.getElementById('gg-sticky-cta-text');
          if (stickyT) stickyT.textContent = 'BUILD MY PLAN \u2014 __GG_PLAN_CTA_PRICE__';
          previewActive = false;
          btn.textContent = 'UPDATE PREVIEW';
        }
        if (typeof gtag === 'function') {
          gtag('event', 'configurator_interact', {
            race_slug: rd.slug,
            field: id.replace('gg-cfg-', ''),
            value: el.value
          });
        }
      });
    }
  });

  // Track personalized CTA clicks
  var cfgCtaLinkEl = document.getElementById('gg-cfg-cta-link');
  if (cfgCtaLinkEl) {
    cfgCtaLinkEl.addEventListener('click', function() {
      if (typeof gtag === 'function') {
        gtag('event', 'cta_click', {
          source: 'configurator',
          cta_name: 'personalized_plan',
          race_slug: rd.slug,
          cta_text: cfgCtaLinkEl.textContent
        });
      }
    });
  }
})();

// Date reminder handler
(function() {
  var WORKER_URL='https://fueling-lead-intake.gravelgodcoaching.workers.dev';
  var button=document.getElementById('gg-date-reminder-opt-in');
  if(!button) return;
  button.addEventListener('click',function(e) {
    e.preventDefault();
    var cached=null;
    try { cached=JSON.parse(localStorage.getItem('gg-pk-fueling')||'null'); } catch(ex) {}
    var email=cached&&cached.email ? cached.email : '';
    if(!email) return;
    var slug=button.getAttribute('data-race-slug')||'';
    var raceDate=button.getAttribute('data-race-date')||'';
    var container=document.getElementById('gg-email-capture-success')||button.parentElement;
    ggClearFormError(container);
    var payload={
      email:email,
      source:'date_reminder',
      race_slug:slug,
      race_date:raceDate,
      website:''
    };
    var trail=ggReadTrail();
    if(trail.viewed_races) payload.viewed_races=trail.viewed_races;
    if(trail.guide_chapter) payload.guide_chapter=trail.guide_chapter;
    fetch(WORKER_URL,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload),signal:(typeof AbortSignal!=='undefined'&&AbortSignal.timeout)?AbortSignal.timeout(10000):undefined})
      .then(function(r){
        if(!r.ok) throw new Error('bad status');
        if(typeof gtag==='function') {
          gtag('event','email_capture',{source:'date_reminder',race_slug:slug});
        }
        button.textContent='\u2713 We will remind you 12 weeks out.';
        button.disabled=true;
      })
      .catch(function(){
        ggShowFormError(container, GG_FORM_ERROR_MSG);
      });
  });
})();

// Deep-dive disclosures — keep trust/SEO content server-rendered while reducing
// the first visual pass. Hash targets automatically open their owning section.
(function() {
  if (!window.matchMedia('(max-width: 768px)').matches) return;
  var hash = window.location.hash ? window.location.hash.substring(1) : '';
  // The ratings card stays open: it is the page's main content.
  var sections = document.querySelectorAll('.gg-deep-dive > .gg-section:not(.gg-cd-keep-open), .gg-deep-dive > .gg-racer-reviews');
  function setExpanded(section, expanded) {
    var header = section.querySelector('.gg-section-header');
    var body = section.querySelector('.gg-section-body');
    if (!header || !body) return;
    section.classList.toggle('gg-section-collapsed', !expanded);
    body.hidden = !expanded;
    header.setAttribute('aria-expanded', expanded ? 'true' : 'false');
    var chevron = header.querySelector('.gg-section-chevron');
    if (chevron) chevron.textContent = expanded ? '\u25B4' : '\u25BE';
  }
  sections.forEach(function(section) {
    var target = hash ? document.getElementById(hash) : null;
    var startExpanded = Boolean(target && (target === section || section.contains(target)));
    if (startExpanded && target && target.tagName === 'DETAILS') target.open = true;
    section.classList.add('gg-section-collapsible');
    var header = section.querySelector('.gg-section-header');
    var body = section.querySelector('.gg-section-body');
    if (!header || !body) return;
    header.setAttribute('role', 'button');
    header.setAttribute('tabindex', '0');
    header.style.cursor = 'pointer';
    var chevron = document.createElement('span');
    chevron.className = 'gg-section-chevron';
    chevron.setAttribute('aria-hidden', 'true');
    header.appendChild(chevron);
    function toggle() {
      setExpanded(section, section.classList.contains('gg-section-collapsed'));
    }
    header.addEventListener('click', toggle);
    header.addEventListener('keydown', function(e) {
      if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggle(); }
    });
    setExpanded(section, startExpanded);
  });
  document.querySelectorAll('.gg-breakdown-tile, .gg-toc a, .gg-cd-track a, .gg-cd-cite').forEach(function(link) {
    link.addEventListener('click', function() {
      var id = (link.getAttribute('href') || '').replace(/^#/, '');
      var target = id ? document.getElementById(id) : null;
      var section = target ? target.closest('.gg-deep-dive > .gg-section, .gg-deep-dive > .gg-racer-reviews') : null;
      if (target && target.tagName === 'DETAILS') target.open = true;
      if (section) setExpanded(section, true);
    });
  });
})();
</script>'''
    head, _sep, tail = _js.rpartition('\n</script>')
    _js = head + '\n' + course_dossier.get_js() + '\n</script>' + tail
    # Pricing sentinels come from data/pricing.json, not literals (D18).
    return (_js
            .replace('__GG_PLAN_QUOTE_JS__', plan_quote_js())
            .replace('__GG_PLAN_PRICE_LINE__', ENDURE_PRICE_SHORT)
            .replace('__GG_PLAN_CTA_PRICE__', ENDURE_CTA_PRICE))


# ── Phase 3D: JSON-LD Schema ──────────────────────────────────

def build_sports_event_jsonld(rd: dict) -> Optional[dict]:
    """Build SportsEvent JSON-LD from normalized race data.

    Returns None when startDate cannot be parsed (TBD, check website, etc.)
    — omitting SportsEvent entirely is better than emitting it without a date,
    which triggers GSC "missing startDate" errors with no rich-result upside.
    """
    # Parse ISO date via shared helper
    date_specific = rd['vitals'].get('date_specific', '')
    start_date, end_date = parse_event_dates(date_specific)

    # No parseable date → skip SportsEvent entirely
    if not start_date:
        return None
    # Ranges with weekday notes ("April 30 (Fri) - May 2 (Sun)")
    edition_end = parse_edition(date_specific).end_date
    if edition_end and edition_end.isoformat() > end_date:
        end_date = edition_end.isoformat()

    jsonld = {
        "@context": "https://schema.org",
        "@type": "SportsEvent",
        "name": rd['name'],
        "description": rd['tagline'],
        "sport": DISCIPLINE_SPORTS.get(
            rd.get("discipline", "gravel"),
            "Gravel Cycling",
        ),
        "eventAttendanceMode": "https://schema.org/OfflineEventAttendanceMode",
        "startDate": start_date,
        "endDate": end_date,
    }

    # Scheduled only for an upcoming edition; a past one is history.
    status = edition_event_status(rd)
    if status:
        jsonld["eventStatus"] = status

    # Location with PostalAddress — detect country from location string
    location = rd['vitals'].get('location', '')
    if location and location != '--':
        parts = [p.strip() for p in location.split(',')]
        country = detect_country(location)
        place = {"@type": "Place", "name": location}
        if len(parts) >= 2:
            place["address"] = {
                "@type": "PostalAddress",
                "addressLocality": parts[0],
                "addressRegion": parts[1] if len(parts) > 2 else parts[-1],
                "addressCountry": country,
            }
        else:
            # Single-part location — still emit address to satisfy GSC
            place["address"] = {
                "@type": "PostalAddress",
                "addressLocality": parts[0],
                "addressCountry": country,
            }
        jsonld["location"] = place

    # Image array: OG image first, then race photos (not GIFs)
    image_urls = [f"{SITE_BASE_URL}/og/{rd['slug']}.jpg"]
    for photo in rd.get('photos', []):
        photo_url = photo.get('url', '')
        if photo_url and not _is_video_derived(photo):
            image_urls.append(f"{SITE_BASE_URL}{photo_url}")
    jsonld["image"] = image_urls if len(image_urls) > 1 else image_urls[0]

    # Organizer from history.founder — skip generic stub text
    founder = rd.get('history', {}).get('founder', '')
    official_site = rd['logistics'].get('official_site', '')
    if founder and not founder.endswith('organizers') and founder != 'Unknown':
        org = {"@type": organizer_type(founder), "name": founder}
        if official_site and official_site.startswith('http'):
            org["url"] = official_site
        jsonld["organizer"] = org

    # Parse price — supports $, €, £ and "NNN EUR/GBP" formats
    reg = rd['vitals'].get('registration', '')
    price_match = re.search(r'\$(\d+)', reg)
    euro_match = re.search(r'€\s*(\d+)', reg)
    gbp_match = re.search(r'£\s*(\d+)', reg)
    eur_text_match = re.search(r'(\d+)\s*EUR', reg)
    gbp_text_match = re.search(r'(\d+)\s*GBP', reg)
    if price_match or euro_match or gbp_match or eur_text_match or gbp_text_match:
        if price_match:
            price, currency = price_match.group(1), "USD"
        elif euro_match:
            price, currency = euro_match.group(1), "EUR"
        elif eur_text_match:
            price, currency = eur_text_match.group(1), "EUR"
        elif gbp_match:
            price, currency = gbp_match.group(1), "GBP"
        else:
            price, currency = gbp_text_match.group(1), "GBP"
        offer = {
            "@type": "Offer",
            "price": price,
            "priceCurrency": currency,
            "availability": "https://schema.org/LimitedAvailability",
        }
        if official_site and official_site.startswith('http'):
            offer["url"] = official_site
        jsonld["offers"] = offer

    # Racer Rating → AggregateRating (only with 3+ ratings)
    racer_rating = rd.get('racer_rating', {})
    if racer_rating.get('total_ratings', 0) >= RACER_RATING_THRESHOLD and racer_rating.get('star_average'):
        agg = {
            "@type": "AggregateRating",
            "ratingValue": str(round(racer_rating['star_average'], 1)),
            "bestRating": "5",
            "worstRating": "1",
            "ratingCount": str(racer_rating['total_ratings']),
        }
        total_reviews = racer_rating.get('total_reviews', 0)
        if total_reviews > 0:
            agg["reviewCount"] = str(total_reviews)
        jsonld["aggregateRating"] = agg

    if official_site and official_site.startswith('http'):
        jsonld["url"] = official_site

    return jsonld


def build_faq_jsonld(rd: dict) -> Optional[dict]:
    """Build FAQPage JSON-LD from top rating explanations + verdict."""
    explanations = rd.get('explanations', {})
    name = rd['name']

    questions = []
    # Pick top 5 dimensions by FAQ_PRIORITY that have explanations
    for dim in FAQ_PRIORITY:
        if len(questions) >= 5:
            break
        entry = explanations.get(dim, {})
        expl = entry.get('explanation', '').strip()
        if not expl:
            continue
        q_template = FAQ_TEMPLATES.get(dim, f'What about {dim} at {{name}}?')
        questions.append({
            "@type": "Question",
            "name": q_template.format(name=name),
            "acceptedAnswer": {
                "@type": "Answer",
                "text": expl,
            }
        })

    # Add verdict question
    should_race = rd['final_verdict'].get('should_you_race', '').strip()
    if should_race:
        verdict_question = (
            f"Should I race {name}?"
            if rd.get('race_plan_eligible', True)
            else f"Is {name} a race?"
        )
        questions.append({
            "@type": "Question",
            "name": verdict_question,
            "acceptedAnswer": {
                "@type": "Answer",
                "text": should_race,
            }
        })

    if not questions:
        return None

    return {
        "@context": "https://schema.org",
        "@type": "FAQPage",
        "mainEntity": questions,
    }


# ── Phase 3: Section Builders ─────────────────────────────────

def upcoming_race_start(date_specific) -> str | None:
    """ISO start date of the next edition, or None when it has passed or is undated.

    The one gate for anything that counts down to race day: countdowns,
    weeks-to-race, plan start dates, reminders. A past edition never drives one.
    """
    if not date_specific or edition_state(date_specific) != UPCOMING:
        return None
    start, _end = parse_event_dates(date_specific)
    if not start or start < season_today().isoformat():
        return None
    return start


def _hero_rider_cell(rd: dict) -> str:
    """Rider Score cell: a real threshold-gated number, or an honest ask."""
    rr = rd.get('racer_rating', {})
    if (rr.get('total_ratings', 0) >= RACER_RATING_THRESHOLD
            and rr.get('star_average')):
        rider_value = round(float(rr['star_average']) * 20)
        n = rr['total_ratings']
        rider_cell = (
            f'<div class="gg-hero-score-number gg-hero-rider-number">{rider_value}</div>\n'
            f'    <div class="gg-hero-score-label">RIDER SCORE &middot; {n} RATING{"S" if n != 1 else ""}</div>'
        )
    else:
        # No number and no dash: a dash beside the Lab score reads as broken.
        # Below the display threshold the count is still true, so say it.
        n = rr.get('total_ratings') or 0
        so_far = (f'{n} RATING{"S" if n != 1 else ""} SO FAR' if n > 0
                  else 'NO RATINGS YET')
        if rd.get('race_plan_eligible', True):
            rider_cell = (
                '<a class="gg-hero-score-label gg-hero-rider-ask gg-hero-rider-empty" href="#racer-reviews" data-cta="hero_rate_race">'
                f'RIDER SCORE &middot; {so_far} &middot; RATE IT &rarr;</a>'
            )
        else:
            rider_cell = (
                '<div class="gg-hero-score-label gg-hero-rider-empty">'
                f'RIDER SCORE &middot; {so_far}</div>'
            )
    return rider_cell


def build_hero(rd: dict) -> str:
    """Build clean editorial hero — race name + score masthead."""
    score = rd['overall_score']

    series = rd.get('series', {})
    series_badge = ''
    if series.get('id') and series.get('name'):
        series_badge = f' <a href="/race/series/{esc(series["id"])}/" class="gg-series-badge">{esc(series["name"]).upper()} SERIES</a>'

    discipline = rd.get("discipline", "gravel")
    discipline_badge = ""
    if discipline != "gravel":
        discipline_badge = (
            f' <span class="gg-series-badge">'
            f'{DISCIPLINE_LABELS.get(discipline, discipline.upper())}</span>'
        )

    # Build vitals line: location + date only. Distance/elevation live in the
    # canonical breakdown tiles immediately below the rating spine.
    vitals = rd.get('vitals', {})
    parts = []
    location = vitals.get('location', '')
    if location:
        parts.append(esc(location))
    # Only the normalized public date; no raw month or note as a stand-in.
    if vitals.get('date') and vitals['date'] != '--':
        parts.append(esc(vitals['date']))
    vitals_line = " &middot; ".join(parts)

    # Editorial verdict stays in the critic's register. It is intentionally
    # separate from every training CTA: the rating earns trust; it does not sell.
    verdict_text = (
        rd.get('final_verdict', {}).get('one_liner', '').strip()
        or rd.get('biased_opinion', {}).get('summary', '').strip()
        or rd.get('biased_opinion', {}).get('bottom_line', '').strip()
        or rd.get('final_verdict', {}).get('should_you_race', '').strip()
    )
    verdict_html = (
        f'<p class="gg-hero-verdict"><span>VERDICT</span> {esc(verdict_text)}</p>'
        if verdict_text else ''
    )

    # Rider Score — the RottenTomatoes audience-score mechanic (northstar
    # P1.4). Only real, threshold-gated submitted ratings ever display a
    # number; below threshold the cell is an honest ask that feeds the
    # review form. star_average (1-5) maps to 0-100 for visual parity with
    # the Lab score.
    rider_cell = _hero_rider_cell(rd)

    # "Taking a break" strip — races kept in the catalog between editions
    # (race-data key `taking_a_break: {label, line}`, parent-authored).
    break_note = rd.get('taking_a_break') or {}
    break_html = ''
    if break_note.get('label') and break_note.get('line'):
        break_html = (
            '\n    <div class="gg-break-strip" style="border:2px solid var(--gg-color-gold);'
            'background:var(--gg-color-warm-paper);padding:10px 14px;margin:14px 0 0">'
            f'<div style="font-family:var(--gg-font-data);font-size:11px;font-weight:700;'
            f'color:var(--gg-color-gold);letter-spacing:var(--gg-letter-spacing-wider)">{esc(break_note["label"])}</div>'
            f'<div style="font-family:var(--gg-font-editorial);color:var(--gg-color-dark-brown);'
            f'margin-top:4px">{esc(break_note["line"])}</div></div>'
        )

    return f'''<section class="gg-hero" data-measure-section="hero">
  <div class="gg-hero-content">
    <span class="gg-hero-tier">{esc(rd['tier_label'])}</span>{discipline_badge}{series_badge}
    <h1>{esc(rd['name'])}</h1>
    <div class="gg-hero-vitals">{vitals_line}</div>
    {verdict_html}
    {break_html}
  </div>
  <div class="gg-hero-scores">
  <div class="gg-hero-score">
    <div class="gg-hero-score-number" data-target="{esc(score)}">{esc(score)}</div>
    <div class="gg-hero-score-label">LAB SCORE</div>
  </div>
  <div class="gg-hero-score gg-hero-score--rider">
    {rider_cell}
  </div>
  </div>
</section>'''


def build_toc(active_sections=None) -> str:
    """Build table of contents nav.

    If *active_sections* is provided, only show links whose anchor id is
    in the set.  Pass ``None`` to show all links (backward-compatible).
    """
    all_links = [
        ('course', '01 Course Overview'),
        ('history', '02 Facts &amp; History'),
        ('editions', 'Editions'),
        ('results', 'Results'),
        ('route', '03 The Course'),
        ('from-the-field', '04 From the Field'),
        ('ratings', '05 The Ratings'),
        ('verdict', '06 Final Verdict'),
        ('training', '07 Training'),
        ('train-for-race', '08 Train for This Race'),
        ('race-calculator', 'Race Calculator'),
        ('logistics', '09 Race Logistics'),
        ('tires', '10 Tire Picks'),
        ('citations', '11 Sources'),
    ]
    links = [(href, label) for href, label in all_links
             if active_sections is None or href in active_sections]
    items = '\n    '.join(
        f'<a href="#{href}" data-toc-target="{href}">{label}</a>'
        for href, label in links
    )
    return f'''<nav class="gg-toc" id="gg-toc" aria-label="Table of contents">
  <button class="gg-toc-toggle" id="gg-toc-toggle" aria-expanded="false" aria-controls="gg-toc-links">
    <span class="gg-toc-toggle-label">On This Page</span>
    <span class="gg-toc-toggle-icon">+</span>
  </button>
  <div class="gg-toc-links" id="gg-toc-links">
    {items}
  </div>
</nav>'''


def _extract_state(location: str) -> str:
    """Extract state/country from location string like 'Emporia, Kansas'."""
    if not location:
        return ''
    m = re.match(r'.+,\s+([A-Z][a-z]+(?:\s+[A-Z][a-z]+)*|[A-Z]{2})', location)
    return m.group(1) if m else ''


def _build_nearby_races(rd: dict, race_index: list) -> str:
    """Build 'More in [State]' contextual links for in-content SEO."""
    if not race_index:
        return ''
    location = rd['vitals'].get('location', '')
    state = _extract_state(location)
    if not state:
        return ''
    slug = rd['slug']
    # Find other races in same state, prefer higher-tier races
    nearby = []
    for r in race_index:
        if r.get('slug') == slug:
            continue
        r_loc = r.get('location', '')
        if _extract_state(r_loc) == state:
            nearby.append(r)
    if not nearby:
        return ''
    # Sort by score descending, take top 3
    nearby.sort(key=lambda r: r.get('overall_score', 0), reverse=True)
    links = []
    for r in nearby[:3]:
        links.append(f'<a href="/race/{esc(r["slug"])}/">{esc(r["name"])}</a>')
    return f'''<div class="gg-nearby-races">
        <span class="gg-nearby-label">MORE IN {esc(state.upper())}:</span> {" &middot; ".join(links)}
      </div>'''


def build_route_embed(rd: dict) -> str:
    """The course map: a RideWithGPS embed, or the organizer's official route
    published elsewhere (issue #670). Nothing when neither is on file."""
    course = rd['course']
    # Prefer explicit ridewithgps_id, else extract one from map_url.
    rwgps_id = course.get('ridewithgps_id')
    if not rwgps_id:
        map_url = course.get('map_url', '') or ''
        m = re.search(r'ridewithgps\.com/routes/(\d+)', map_url)
        if m:
            rwgps_id = m.group(1)
    if rwgps_id:
        src = official_route.rwgps_embed_url(
            rwgps_id, course.get('ridewithgps_name', ''),
            course.get('ridewithgps_privacy_code'))
        return f'''<div class="gg-map-embed">
        <iframe src="{esc(src)}" title="Course map for {esc(rd['name'])}" allowfullscreen loading="lazy"></iframe>
      </div>'''

    route = course.get('official_route')
    if not route:
        return ''
    # Both the route and the organizer page that links it must be in the
    # page's numbered sources; an uncited route isn't shown at all.
    route_ref = official_route.citation_number(rd.get('citations'), route['url'])
    page_ref = official_route.citation_number(rd.get('citations'), route['provenance_url'])
    if not (route_ref and page_ref):
        return ''
    provider = official_route.provider_label(route)
    route_name = route.get('name') or f"{rd['name']} course"
    link = (f'<p class="gg-official-route-link">Official course: '
            f'<a href="{esc(route["url"])}" target="_blank" rel="noopener nofollow">'
            f'{esc(route_name)} ({esc(provider)}) &#x2197;</a>[{route_ref}] '
            f'<span class="gg-official-route-source">linked from '
            f'<a href="{esc(route["provenance_url"])}" target="_blank" rel="noopener nofollow">'
            f'{esc(official_route.provenance_host(route))}</a>[{page_ref}]</span></p>')
    embed = official_route.strava_embed_url(route)
    if embed:
        visual = (f'<div class="gg-map-embed gg-map-embed--strava">'
                  f'<iframe src="{esc(embed)}" title="Course map for {esc(rd["name"])}" '
                  f'allowfullscreen loading="lazy"></iframe></div>')
    else:
        geometry = official_route.load_official_geometry(rd['slug'], route)
        visual = (official_route.route_svg_html(geometry, rd['name'], provider)
                  if geometry else '')
    return f'''<div class="gg-official-route">
        {visual}
        {link}
      </div>'''


def build_course_overview(rd: dict, race_index: list = None, figure_html: str = '') -> str:
    """Build [01] Course Overview section — tagline lead + map + stat cards.

    ``figure_html`` is the Course Dossier's own drawing of the listed
    RideWithGPS route (map, elevation, marks). When given it replaces the
    RideWithGPS iframe, which stays one click away as a link.
    """
    v = rd['vitals']

    # Tagline — relocated from hero as editorial lead paragraph
    tagline = rd.get('tagline', '').strip()
    tagline_html = ''
    if tagline:
        tagline_html = f'<p class="gg-overview-tagline">{esc(tagline)}</p>'

    if figure_html:
        rid = rd['course'].get('ridewithgps_id')
        route_url = official_route.rwgps_route_url(
            rid, rd['course'].get('ridewithgps_privacy_code'))
        map_html = (f'{figure_html}<p class="gg-cd-route-link"><a href="{esc(route_url)}" '
                    f'target="_blank" rel="noopener">Open the route on RideWithGPS &#x2197;</a></p>')
    else:
        map_html = build_route_embed(rd)

    # Stat cards — (value, label, countable). Nothing counts up: a count-up
    # shows readers and screenshots numbers the race doesn't have.
    stats = [
        (v.get('distance', '--'), 'Distance', False),
        (v.get('elevation', '--'), 'Elevation', False),
        (v.get('location', '--'), 'Location', False),
        (v.get('date', '--'), 'Date', False),
        (v.get('field_size', '--'), 'Field Size', False),
    ]
    if v.get('entry_cost'):
        stats.append((v['entry_cost'], 'Entry Cost', False))

    cards = '\n      '.join(
        f'''<div class="gg-stat-card">
          <div class="gg-stat-value{' gg-stat-countable' if countable else ''}">{esc(val)}</div>
          <div class="gg-stat-label">{esc(label)}</div>
        </div>'''
        for val, label, countable in stats
    )

    # Calendar export — Google Calendar link + .ics download
    cal_html = ''
    date_specific = v.get('date_specific', '')
    cal_start, cal_end = (parse_event_dates(date_specific)
                          if upcoming_race_start(date_specific) else (None, None))

    if cal_start:
        iso_date = cal_start.replace('-', '')
        calendar_end = date.fromisoformat(cal_end or cal_start) + timedelta(days=1)
        iso_end = calendar_end.strftime('%Y%m%d')
        race_title = rd['name']
        location_str = v.get('location', '')
        event_noun = DISCIPLINE_NOUNS.get(rd.get("discipline", "gravel"), "Gravel")
        event_type = f"{event_noun} race" if rd.get('race_plan_eligible', True) else f"{event_noun} event"
        event_description = f"{event_type} — {race_title}. More info at gravelgodcycling.com"
        from urllib.parse import quote
        gcal_url = (
            f"https://calendar.google.com/calendar/render?action=TEMPLATE"
            f"&text={quote(race_title)}"
            f"&dates={iso_date}/{iso_end}"
            f"&details={quote(event_description)}"
            f"&location={quote(location_str)}"
        )
        ics_data = (
            f"BEGIN:VCALENDAR\\nVERSION:2.0\\nPRODID:-//GravelGod//EN\\n"
            f"BEGIN:VEVENT\\n"
            f"DTSTART;VALUE=DATE:{iso_date}\\n"
            f"DTEND;VALUE=DATE:{iso_end}\\n"
            f"SUMMARY:{race_title}\\n"
            f"LOCATION:{location_str}\\n"
            f"DESCRIPTION:{event_type}. More info at gravelgodcycling.com\\n"
            f"END:VEVENT\\nEND:VCALENDAR"
        )
        cal_html = f'''<div class="gg-calendar-export">
        <a href="{esc(gcal_url)}" target="_blank" rel="noopener" class="gg-cal-btn gg-cal-btn--google">+ Google Calendar</a>
        <a href="#" class="gg-cal-btn gg-cal-btn--ics" data-ics-content="{esc(ics_data)}" data-ics-filename="{esc(rd['slug'])}.ics">Download .ics</a>
      </div>'''

    nearby_html = _build_nearby_races(rd, race_index or [])

    return f'''<section id="course" class="gg-section gg-fade-section">
    <div class="gg-section-header">
      <span class="gg-section-kicker">[01]</span>
      <h2 class="gg-section-title">Course Overview</h2>
    </div>
    <div class="gg-section-body">
      {tagline_html}
      {map_html}
      <div class="gg-stat-grid">
      {cards}
      </div>
      {cal_html}
      {nearby_html}
    </div>
  </section>'''


def _history_body(rd: dict) -> str:
    """Facts & History content (origin, reputation, timeline), or ''."""
    h = rd['history']

    # Skip entirely if no meaningful content
    if not h.get('origin_story') and not h.get('notable_moments') and not h.get('reputation'):
        return ''

    body_parts = []

    # Origin story — suppress generic stub text (< 60 chars ending in "event." etc.)
    origin = h.get('origin_story', '').strip()
    is_stub_origin = len(origin) < 60 and origin.endswith(('event.', 'race.', 'community.'))
    if origin and not is_stub_origin:
        # Only a stated year ("2016", "2016 (UCI status since 2018)"), never
        # a placeholder like "DATA NOT FOUND" or a guess like "~2019".
        founded_raw = str(h.get('founded') or '').strip()
        founded = f" Founded in {founded_raw}." if re.match(r'(19|20)\d{2}\b', founded_raw) else ''
        # Suppress generic "X organizers" founder text
        founder_text = h.get('founder', '')
        founder = f" By {founder_text}." if founder_text and founder_text != 'Unknown' and not founder_text.endswith('organizers') else ''
        body_parts.append(f'<div class="gg-prose"><p>{esc(origin)}{esc(founded)}{esc(founder)}</p></div>')

    # Reputation
    if h.get('reputation'):
        body_parts.append(f'<div class="gg-prose"><p><strong>Reputation:</strong> {esc(h["reputation"])}</p></div>')

    # Timeline
    moments = h.get('notable_moments', [])
    if moments:
        items = '\n        '.join(
            f'<div class="gg-timeline-item"><div class="gg-timeline-text">{esc(m)}</div></div>'
            for m in moments
        )
        body_parts.append(f'''<div class="gg-timeline">
        {items}
      </div>''')

    if not body_parts:
        return ''

    return '\n      '.join(body_parts)


def build_history_card(rd: dict) -> str:
    """Facts & History as a Course Dossier section card."""
    body = _history_body(rd)
    if not body:
        return ''
    founded = str(rd['history'].get('founded') or '').strip()
    sub = (f'<span class="gg-cd-sub">Since {esc(founded[:4])}</span>'
           if re.match(r'(19|20)\d{2}\b', founded) else '')
    return f'''<section id="history" class="gg-section gg-history-card" data-measure-section="history">
    <div class="gg-section-header">{sub}
      <h2 class="gg-section-title">Facts &amp; History</h2>
    </div>
    <div class="gg-section-body">{body}</div>
  </section>'''


def build_history(rd: dict) -> str:
    """Build a server-rendered Facts & History disclosure for the Course area."""
    body = _history_body(rd)
    if not body:
        return ''

    return f'''<details id="history" class="gg-history-disclosure">
      <summary>Facts &amp; History</summary>
      <div class="gg-history-body">{body}</div>
    </details>'''


def _edition_dates(entry: dict) -> str:
    """'Sep 12', 'Sep 12–13' or 'Jun 30 – Jul 2' (the year has its own column)."""
    start = date.fromisoformat(entry['date'])
    text = f"{start:%b} {start.day}"
    if entry.get('end_date'):
        end = date.fromisoformat(entry['end_date'])
        text += f"\u2013{end.day}" if end.month == start.month else f" \u2013 {end:%b} {end.day}"
    return text


RECENT_TABLE_ROWS = 10


def _table_with_earlier(table_class: str, head: str, rows: list[str], years: list[int],
                        what: str) -> str:
    """The newest RECENT_TABLE_ROWS rows in the table; older ones in a disclosure below it.

    ``rows`` and ``years`` run newest first. A native <details> needs no JS.
    """
    def table(part):
        body = '\n        '.join(part)
        return (f'<table class="{table_class}">\n        <thead><tr>{head}</tr></thead>\n'
                f'        <tbody>\n        {body}\n        </tbody>\n      </table>')
    html = table(rows[:RECENT_TABLE_ROWS])
    older = years[RECENT_TABLE_ROWS:]
    if older:
        html += (f'\n      <details class="gg-earlier-rows">\n'
                 f'        <summary>Earlier {what}: {older[-1]}&ndash;{older[0]}</summary>\n'
                 f'      {table(rows[RECENT_TABLE_ROWS:])}\n      </details>')
    return html


def build_editions(rd: dict) -> str:
    """Build the Editions section: every edition on record, newest first.

    Rows come from ``race.editions`` plus what ``date_specific`` confirms.
    Estimates never appear. Renders nothing with fewer than two rows.
    """
    rows = edition_rows({'vitals': {'date_specific': rd['vitals'].get('date_specific')},
                         'editions': rd.get('editions') or []})
    if len(rows) < 2:
        return ''
    show_notes = any(r.get('note') or r.get('edition') for r in rows)
    body = []
    for r in rows:
        if r.get('status'):
            when = f'<span class="gg-editions-status">{esc(EDITION_STATUSES[r["status"]])}</span>'
        elif r.get('date'):
            when = esc(_edition_dates(r))
        else:
            when = '&mdash;'
        if r.get('source'):
            when = f'<a href="{esc(r["source"])}" target="_blank" rel="noopener">{when}</a>'
        cells = f'<th scope="row" class="gg-results-year">{r["year"]}</th><td class="gg-editions-date">{when}</td>'
        if show_notes:
            parts = []
            if r.get('edition'):
                parts.append(f"{ordinal(r['edition'])} edition")
            if r.get('note'):
                parts.append(r['note'])
            cells += f'<td>{esc(" · ".join(parts))}</td>'
        body.append(f'<tr>{cells}</tr>')
    note_head = '<th scope="col">Notes</th>' if show_notes else ''
    tables = _table_with_earlier(
        'gg-results-table gg-editions-table',
        f'<th scope="col">Year</th><th scope="col">Date</th>{note_head}',
        body, [r['year'] for r in rows], 'editions')
    return f'''<section id="editions" class="gg-section gg-fade-section">
    <div class="gg-section-header">
      <h2 class="gg-section-title">Editions</h2>
    </div>
    <div class="gg-section-body">
      {tables}
    </div>
  </section>'''


def _results_cell(name, time) -> str:
    """One winner cell: name, then time when known. Empty values stay empty."""
    if name is None or str(name).strip() == '':
        return '<td>&mdash;</td>'
    time_html = ''
    if time is not None and str(time).strip() != '':
        time_html = f'<span class="gg-results-time">{esc(time)}</span>'
    return f'<td><span class="gg-results-name">{esc(name)}</span>{time_html}</td>'


def build_results(rd: dict) -> str:
    """Build the Results section: one row per year with winners, newest first.

    Renders nothing when no year has a winner (no empty heading).
    """
    if newest_results_year(rd) is None:
        return ''
    results = rd.get('results') or {}
    years = results.get('years') or {}
    by_year = {int(str(y).strip()): data for y, data in years.items()
               if str(y).strip().isdigit()}
    rows = []
    row_years = []
    for year in sorted(by_year, reverse=True):
        if not has_results(rd, year):
            continue
        row_years.append(year)
        data = by_year[year] or {}
        label = data.get('race')
        label_html = ''
        if label is not None and str(label).strip() != '':
            label_html = f'<span class="gg-results-race">{esc(label)}</span>'
        rows.append(
            f'<tr><th scope="row" class="gg-results-year">{year}{label_html}</th>'
            f'{_results_cell(data.get("winner_female"), data.get("winning_time_female"))}'
            f'{_results_cell(data.get("winner_male"), data.get("winning_time_male"))}</tr>'
        )
    note = results.get('note')
    note_html = ''
    if note is not None and str(note).strip() != '':
        note_html = f'<p class="gg-results-note">{esc(note)}</p>'
    tables = _table_with_earlier(
        'gg-results-table',
        '<th scope="col">Year</th><th scope="col">Women</th><th scope="col">Men</th>',
        rows, row_years, 'results')
    return f'''<section id="results" class="gg-section gg-fade-section">
    <div class="gg-section-header">
      <h2 class="gg-section-title">Results</h2>
    </div>
    <div class="gg-section-body">
      {tables}
      {note_html}
    </div>
  </section>'''


@functools.lru_cache(maxsize=None)
def _pickem_game(slug: str):
    return game_for_race(slug)


def build_pickem_cta(rd: dict) -> str:
    """Link to the race's pick'em, next to Results. Renders only for a race
    with a game file in data/pickem/ (race_slug match), so a second race
    needs only its own JSON."""
    game = _pickem_game(rd.get('slug') or '')
    if not game:
        return ''
    return (f'<div class="gg-pickem-cta"><a class="gg-btn gg-btn--secondary" '
            f'href="{esc(game["path"])}" data-cta="pickem">Pick the {esc(game["edition"])} podium</a></div>')


def _build_riders_report(groups: list[tuple[list[dict], str]]) -> str:
    """Build a single RIDERS REPORT callout box from one or more item groups.

    Each group is a (items, item_type) tuple:
      - item_type "named": items with name + description + optional mile_marker
      - item_type "text": items with text field

    Returns '' if all groups are empty. One badge per callout, regardless of
    how many item types are combined.
    """
    active = [(items, itype) for items, itype in groups if items]
    if not active:
        return ''

    parts = ['<div class="gg-riders-report">',
             '<div class="gg-riders-report-badge">RIDERS REPORT</div>']

    for items, item_type in active:
        for item in items:
            if item_type == "named":
                name = esc(item.get("name", ""))
                desc = esc(item.get("description", ""))
                mile = str(item.get("mile_marker", "")) if item.get("mile_marker") is not None else ""
                mile_html = f' <span class="gg-riders-report-mile">MI {esc(mile)}</span>' if mile else ''
                parts.append(
                    f'<div class="gg-riders-report-item">'
                    f'<div class="gg-riders-report-name">{name}{mile_html}</div>'
                    f'<div class="gg-riders-report-desc">{desc}</div>'
                    f'</div>'
                )
            else:
                text = esc(item.get("text", ""))
                parts.append(
                    f'<div class="gg-riders-report-item">'
                    f'<div class="gg-riders-report-desc">{text}</div>'
                    f'</div>'
                )

    parts.append('</div>')
    return '\n      '.join(parts)


def _is_video_derived(photo: dict) -> bool:
    """True for stills and GIFs cut from YouTube videos (#679)."""
    photo_type = str(photo.get('type') or '')
    credit = str(photo.get('credit') or '')
    return bool(photo.get('gif') or photo_type == 'preview-gif'
                or photo_type.startswith('video-')
                or credit.lower().startswith('youtube'))


def build_course_route(rd: dict, history_html: str = '') -> str:
    """Build [03] The Course section — suffering zones."""
    c = rd['course']
    zones = c.get('suffering_zones', [])

    body_parts = []

    # Frames pulled from YouTube videos are never shown as photos (#679):
    # they crop badly, can carry burned-in captions, and the footage isn't
    # ours to present as photography. Films live in From the Field instead.
    gallery = []
    for photo in rd.get('photos', []):
        photo_url = str(photo.get('url') or '')
        if (not photo_url or _is_video_derived(photo)
                or photo_url.lower().split('?', 1)[0].endswith('.gif')):
            continue
        gallery.append(photo)
        if len(gallery) >= 4:
            break
    if gallery:
        items = []
        for p in gallery:
            alt = esc(p.get('alt', rd['name']))
            credit = p.get('credit', '')
            credit_html = (
                f'<span class="gg-photo-credit">Photo: {esc(credit)}</span>'
                if credit else ''
            )
            items.append(
                f'<figure class="gg-photo-item">'
                f'<img src="{esc(p["url"])}" alt="{alt}" loading="lazy"'
                f' width="600" height="400">'
                f'{credit_html}'
                f'</figure>'
            )
        body_parts.append(
            f'<div class="gg-photo-grid">{"".join(items)}</div>'
        )

    if c.get('character'):
        body_parts.append(f'<div class="gg-prose"><p>{esc(c["character"])}</p></div>')

    if c.get('signature_challenge'):
        body_parts.append(f'<div class="gg-prose"><p><strong>Signature challenge:</strong> {esc(c["signature_challenge"])}</p></div>')

    # Surface breakdown bar chart
    surface = c.get('surface_breakdown', {})
    if surface:
        surface_colors = {
            'gravel': 'var(--gg-color-teal)',
            'pavement': 'var(--gg-color-gold)',
            'dirt': 'var(--gg-color-warm-brown)',
            'singletrack': 'var(--gg-color-primary-brown)',
            'doubletrack': 'var(--gg-color-secondary-brown)',
            'trail': 'var(--gg-color-secondary-brown)',
            'sand': 'var(--gg-color-tan)',
            'mud': 'var(--gg-color-dark-brown)',
        }
        bars_html = []
        for dist_label, surfaces in surface.items():
            segs = []
            normalized_surfaces = [
                (
                    stype,
                    max(0, min(100, _parse_score(
                        pct[:-1] if isinstance(pct, str) and pct.endswith('%') else pct
                    ))),
                )
                for stype, pct in surfaces.items()
            ]
            normalized_surfaces.sort(key=lambda x: -x[1])
            for stype, pct in normalized_surfaces:
                color = surface_colors.get(stype, 'var(--gg-color-tan)')
                pct_label = f'{pct:g}'
                label_text = f'{esc(stype)} {pct_label}%' if pct >= 10 else ''
                segs.append(
                    f'<div class="gg-surface-seg" style="width:{pct_label}%;background:{color}" '
                    f'title="{esc(stype)} {pct_label}%">{label_text}</div>'
                )
            legend_items = [
                f'<span class="gg-surface-legend-item">'
                f'<span class="gg-surface-legend-dot" style="background:{surface_colors.get(s, "var(--gg-color-tan)")}">'
                f'</span>{esc(s)} {p:g}%</span>'
                for s, p in normalized_surfaces
            ]
            bars_html.append(f'''<div class="gg-surface-row">
              <div class="gg-surface-dist">{esc(dist_label)}</div>
              <div class="gg-surface-bar">{"".join(segs)}</div>
              <div class="gg-surface-legend">{"".join(legend_items)}</div>
            </div>''')
        body_parts.append(f'''<div class="gg-surface-breakdown">
          <div class="gg-surface-header">SURFACE COMPOSITION</div>
          {"".join(bars_html)}
        </div>''')

    if zones:
        zone_html = []
        for z in zones:
            zone_html.append(f'''<div class="gg-suffering-zone">
          <div class="gg-suffering-mile">
            <div class="gg-suffering-mile-num">{esc(z.get("mile", "?"))}</div>
            <div class="gg-suffering-mile-label">MILE</div>
          </div>
          <div class="gg-suffering-content">
            <div class="gg-suffering-name">{esc(z.get("label", z.get("named_section", "")))}</div>
            <div class="gg-suffering-desc">{esc(z.get("desc", ""))}</div>
          </div>
        </div>''')
        body_parts.append('\n      '.join(zone_html))

    if history_html:
        body_parts.append(history_html)

    # Riders Report: key challenges + terrain notes (single combined callout)
    intel = rd.get('rider_intel', {})
    course_report = _build_riders_report([
        (intel.get('key_challenges', []), "named"),
        (intel.get('terrain_notes', []), "text"),
    ])
    if course_report:
        body_parts.append(course_report)

    if not body_parts:
        return ''
    body = '\n      '.join(body_parts)

    return f'''<section id="route" class="gg-section gg-section--accent gg-fade-section">
    <div class="gg-section-header">
      <span class="gg-section-kicker">[03]</span>
      <h2 class="gg-section-title">The Course</h2>
    </div>
    <div class="gg-section-body">
      {body}
    </div>
  </section>'''


def _format_view_count(count: int) -> str:
    """Format a view count as a compact string (e.g., 68980 → '69K')."""
    if not count or count < 0:
        return ''
    if count >= 1_000_000:
        return f'{count / 1_000_000:.1f}M'.replace('.0M', 'M')
    if count >= 1_000:
        return f'{count / 1_000:.1f}K'.replace('.0K', 'K')
    return str(count)


def build_from_the_field(rd: dict) -> str:
    """Build [04] From the Field section — rider quotes + YouTube video embeds.

    Returns '' if no youtube_data exists, so unenriched pages render identically.
    Uses lite-youtube facade for zero performance cost until user clicks play.
    Embeds use youtube-nocookie.com for GDPR/privacy compliance.
    """
    videos = rd.get('youtube_videos', [])
    quotes = rd.get('youtube_quotes', [])

    if not videos and not quotes:
        return ''

    body_parts = []

    # Rider quotes — teal-bordered blockquotes
    if quotes:
        for q in quotes:
            source_channel = esc(q.get('source_channel', ''))
            view_count = _format_view_count(q.get('source_view_count', 0))
            attribution = source_channel
            if view_count:
                attribution += f' &middot; {esc(view_count)} views'
            body_parts.append(
                f'<blockquote class="gg-field-quote">'
                f'<p class="gg-field-quote-text">{esc(q.get("text", ""))}</p>'
                f'<cite class="gg-field-quote-cite">{attribution}</cite>'
                f'</blockquote>'
            )

    # Films — a typographic list, no YouTube artwork (#679: creator thumbnails
    # are clickbait art cropped into fixed frames). Each row is a play action;
    # the youtube-nocookie player opens in a 16:9 frame under it on click.
    if videos:
        rows = []
        for v in sorted(videos, key=lambda x: x.get('display_order', 99)):
            vid = esc(v.get('video_id', ''))
            if not vid:
                continue
            title = esc(v.get('title', ''))
            channel = esc(v.get('channel', ''))
            duration = esc(v.get('duration_string', ''))
            view_count = _format_view_count(v.get('view_count', 0))
            meta_parts = [channel] if channel else []
            if view_count:
                meta_parts.append(f'{esc(view_count)} views')
            if duration:
                meta_parts.append(duration)
            meta_text = ' &middot; '.join(meta_parts)
            rows.append(
                f'<li class="gg-film">'
                f'<button type="button" class="gg-film-play" data-videoid="{vid}" '
                f'aria-expanded="false" aria-controls="gg-film-{vid}">'
                f'<span class="gg-film-mark" aria-hidden="true"></span>'
                f'<span class="gg-film-title">{title}</span>'
                f'<span class="gg-film-meta">{meta_text}</span>'
                f'</button>'
                f'<div class="gg-film-player" id="gg-film-{vid}" hidden></div>'
                f'</li>'
            )
        if rows:
            body_parts.append(f'<ol class="gg-film-list">{"".join(rows)}</ol>')

    body = '\n      '.join(body_parts)

    return f'''<section id="from-the-field" class="gg-section gg-section--teal-accent gg-fade-section">
    <div class="gg-section-header gg-section-header--teal">
      <span class="gg-section-kicker">[04]</span>
      <h2 class="gg-section-title">From the Field</h2>
    </div>
    <div class="gg-section-body">
      {body}
    </div>
  </section>'''


def build_ratings(rd: dict) -> str:
    """Build the centerpiece tabbed Course/Opinion rating component."""
    radar = build_radar_charts(
        rd['explanations'],
        rd['course_profile'],
        rd['opinion_total'],
        rd.get('rating_summaries'),
    )

    return f'''<section id="ratings" class="gg-section gg-section--teal-accent gg-fade-section" data-measure-section="rating">
    <div class="gg-section-header gg-section-header--dark">
      <span class="gg-section-kicker">[05]</span>
      <h2 class="gg-section-title">The Ratings</h2>
    </div>
    <div class="gg-section-body">
      {radar}
    </div>
  </section>'''


def build_verdict(rd: dict, race_index: list = None) -> str:
    """Build [05] Final Verdict section — Race This If / Skip This If."""
    bo = rd['biased_opinion']
    fv = rd['final_verdict']

    strengths = bo.get('strengths', [])
    weaknesses = bo.get('weaknesses', [])

    if not strengths and not weaknesses:
        # Thin/legacy profiles often have a sourced one-line editorial verdict
        # but no Race/Skip lists. Show that real copy rather than omitting the
        # decision from the spine or padding it with generic list items.
        verdict_text = (
            bo.get('summary')
            or fv.get('should_you_race')
            or fv.get('one_liner')
        )
        if verdict_text:
            return f'''<section id="verdict" class="gg-section gg-section--dark gg-fade-section" data-measure-section="verdict">
    <div class="gg-section-header gg-section-header--gold">
      <span class="gg-section-kicker">[06]</span>
      <h2 class="gg-section-title">Final Verdict</h2>
    </div>
    <div class="gg-section-body">
      <div class="gg-prose"><p>{esc(verdict_text)}</p></div>
    </div>
  </section>'''
        return ''

    # Build Race This If / Skip This If
    race_items = '\n          '.join(f'<li>{esc(s)}</li>' for s in strengths) if strengths else '<li>See the ratings above for details.</li>'
    skip_items = '\n          '.join(f'<li>{esc(w)}</li>' for w in weaknesses) if weaknesses else '<li>See the ratings above for details.</li>'

    positive_label = "Race This If" if rd.get('race_plan_eligible', True) else "Ride This If"
    verdict_grid = f'''<div class="gg-verdict-grid">
        <div class="gg-verdict-box gg-verdict-box--race">
          <div class="gg-verdict-box-title">{positive_label}</div>
          <ul class="gg-verdict-list">
          {race_items}
          </ul>
        </div>
        <div class="gg-verdict-box gg-verdict-box--skip">
          <div class="gg-verdict-box-title">Skip This If</div>
          <ul class="gg-verdict-list">
          {skip_items}
          </ul>
        </div>
      </div>'''

    bottom_line = ''
    bl_text = bo.get('bottom_line') or fv.get('should_you_race', '')
    if bl_text:
        bottom_line = f'''<div class="gg-verdict-bottom-line">
        <strong>Bottom Line:</strong> {esc(bl_text)}
      </div>'''

    # Alternatives with race links
    alt_html = ''
    if fv.get('alternatives'):
        linked = linkify_alternatives(fv['alternatives'], race_index or [])
        alt_html = f'''<div class="gg-prose gg-mt-md"><p><strong>Alternatives:</strong> {linked}</p></div>'''

    return f'''<section id="verdict" class="gg-section gg-section--dark gg-fade-section" data-measure-section="verdict">
    <div class="gg-section-header gg-section-header--gold">
      <span class="gg-section-kicker">[06]</span>
      <h2 class="gg-section-title">Final Verdict</h2>
    </div>
    <div class="gg-section-body">
      {verdict_grid}
      {bottom_line}
      {alt_html}
    </div>
  </section>'''


def build_breakdown_tiles(active_sections: set[str]) -> str:
    """Build compact jump tiles into the retained trust/SEO deep dive."""
    candidates = [
        ('route', 'Course & Route', 'Surface, signature challenge, and hard parts.'),
        ('course', 'Elevation', 'Distance, climbing, map, date, and field size.'),
        ('ratings', 'Altitude / Weather', 'Open the scored climate and altitude criteria.'),
        ('tires', 'Tires', 'Width, pressure, and three race-specific picks.'),
        ('history', 'History', 'Origins, reputation, and notable moments.'),
        ('logistics', 'Logistics', 'Travel, lodging, packet pickup, and parking.'),
        ('racer-reviews', 'Racer Reviews', 'Real rider scores, reviews, and your rating.'),
    ]
    tiles = []
    for target, label, description in candidates:
        if target not in active_sections:
            continue
        tiles.append(
            f'<a class="gg-breakdown-tile" href="#{target}">'
            f'<span>{esc(label)}</span><small>{esc(description)}</small></a>'
        )
    media_target = 'from-the-field' if 'from-the-field' in active_sections else 'news'
    if media_target in active_sections:
        tiles.append(
            f'<a class="gg-breakdown-tile" href="#{media_target}">'
            f'<span>Photos / News</span><small>See the race through sourced field media.</small></a>'
        )
    return f'''<nav id="breakdown" class="gg-breakdown" aria-label="Full race breakdown" data-measure-section="breakdown">
      <div class="gg-breakdown-head"><span>FULL BREAKDOWN</span><p>Jump to the detail you need.</p></div>
      <div class="gg-breakdown-grid">{''.join(tiles)}</div>
    </nav>'''


def build_training_transition(race_name: str) -> str:
    """Build the quiet editorial-to-offer hinge without sales language."""
    return f'''<div class="gg-training-transition" data-measure-section="transition">
      <span>GET READY FOR {esc(race_name.upper())}</span>
      <p>You&rsquo;ve seen what it asks. Here&rsquo;s how you answer it.</p>
    </div>'''


def _build_inline_review_form(slug: str, name: str) -> str:
    """Build inline review form HTML — replaces Google Forms link."""
    years = "".join(f'<option value="{y}">{y}</option>' for y in range(int(CURRENT_YEAR), 2019, -1))
    return f'''<div class="gg-review-form-wrap" id="gg-review-form-wrap">
      <h3 class="gg-review-form-title">RATE {esc(name.upper())}</h3>
      <form class="gg-review-form" id="gg-review-form" autocomplete="off">
        <input type="hidden" name="race_slug" value="{esc(slug)}">
        <input type="hidden" name="race_name" value="{esc(name)}">
        <input type="hidden" name="website" value="">
        <div class="gg-review-stars-input" id="gg-review-stars-input">
          <label class="gg-review-field-label" id="gg-review-star-label">Overall Experience <span style="color:var(--gg-color-teal)">*</span></label>
          <div class="gg-review-star-row" role="radiogroup" aria-labelledby="gg-review-star-label">
            {"".join(f'<button type="button" class="gg-review-star-btn" data-star="{i}" role="radio" aria-checked="false" aria-label="{i} star{"s" if i>1 else ""}">&#9733;</button>' for i in range(1, 6))}
          </div>
          <input type="hidden" name="stars" id="gg-review-stars-val" value="">
        </div>
        <div class="gg-review-form-row">
          <div class="gg-review-field">
            <label for="gg-review-email">Email <span style="color:var(--gg-color-teal)">*</span></label>
            <input type="email" id="gg-review-email" name="email" required placeholder="you@example.com" class="gg-review-input">
          </div>
          <div class="gg-review-field">
            <label for="gg-review-year">Year Raced</label>
            <select id="gg-review-year" name="year_raced" class="gg-review-select">
              <option value="">Select</option>
              {years}
            </select>
          </div>
        </div>
        <div class="gg-review-form-row">
          <div class="gg-review-field">
            <label for="gg-review-again">Would you race again?</label>
            <select id="gg-review-again" name="would_race_again" class="gg-review-select">
              <option value="">Select</option>
              <option value="yes">Yes</option>
              <option value="no">No</option>
            </select>
          </div>
          <div class="gg-review-field">
            <label for="gg-review-finish">Finish Position</label>
            <select id="gg-review-finish" name="finish_position" class="gg-review-select">
              <option value="">Select</option>
              <option value="Top 10%">Top 10%</option>
              <option value="Top Quarter">Top Quarter</option>
              <option value="Mid-Pack">Mid-Pack</option>
              <option value="Back Half">Back Half</option>
              <option value="DNF">DNF</option>
            </select>
          </div>
        </div>
        <div class="gg-review-field gg-review-field--full">
          <label for="gg-review-best">Best thing about this race</label>
          <textarea id="gg-review-best" name="best" maxlength="500" rows="2" class="gg-review-textarea" placeholder="What made it great?"></textarea>
          <span class="gg-review-charcount" data-for="gg-review-best">0/500</span>
        </div>
        <div class="gg-review-field gg-review-field--full">
          <label for="gg-review-worst">Worst thing about this race</label>
          <textarea id="gg-review-worst" name="worst" maxlength="500" rows="2" class="gg-review-textarea" placeholder="What could improve?"></textarea>
          <span class="gg-review-charcount" data-for="gg-review-worst">0/500</span>
        </div>
        <button type="submit" class="gg-btn gg-btn--rate">SUBMIT REVIEW</button>
      </form>
      <div class="gg-review-success" id="gg-review-success" style="display:none">
        <div class="gg-review-success-icon">&#10003;</div>
        <p class="gg-review-success-text">Review submitted — thank you! It will appear after moderation.</p>
      </div>
    </div>'''


def build_racer_reviews(rd: dict) -> str:
    """Build Racer Reviews section — star summary, text reviews, inline form."""
    rr = rd.get('racer_rating', {})
    total_ratings = rr.get('total_ratings', 0)
    total_reviews = rr.get('total_reviews', 0)
    star_avg = rr.get('star_average')
    reviews = rr.get('reviews', [])
    name = rd['name']
    slug = rd['slug']

    review_form = _build_inline_review_form(slug, name)

    # No ratings at all — compact empty state with collapsible form
    if total_ratings == 0:
        return f'''<section class="gg-racer-reviews gg-fade-section" id="racer-reviews">
    <div class="gg-section-header gg-section-header--teal">
      <span class="gg-section-kicker">RACER</span>
      <h2 class="gg-section-title">Racer Reviews</h2>
    </div>
    <div class="gg-section-body">
      <div class="gg-racer-empty">
        <div class="gg-racer-empty-text">Raced {esc(name)}? Be the first to rate it.</div>
        <button class="gg-btn gg-btn--outline gg-review-expand-btn">RATE THIS RACE</button>
        <div class="gg-review-expandable" style="display:none">
          {review_form}
        </div>
      </div>
    </div>
  </section>'''

    # Below threshold — pending state
    if total_ratings < RACER_RATING_THRESHOLD:
        needed = RACER_RATING_THRESHOLD - total_ratings
        return f'''<section class="gg-racer-reviews gg-fade-section" id="racer-reviews">
    <div class="gg-section-header gg-section-header--teal">
      <span class="gg-section-kicker">RACER</span>
      <h2 class="gg-section-title">Racer Reviews</h2>
    </div>
    <div class="gg-section-body">
      <div class="gg-racer-pending">
        <div class="gg-racer-pending-text">{total_ratings} rating{"s" if total_ratings != 1 else ""} so far &mdash; {needed} more needed to display the Racer Rating.</div>
        {review_form}
      </div>
    </div>
  </section>'''

    # Full display — star summary + reviews
    parts = []

    # Star summary bar
    if star_avg is not None:
        full_stars = int(star_avg)
        half_star = (star_avg - full_stars) >= 0.5
        stars_html = '&#9733;' * full_stars
        if half_star:
            stars_html += '&#9733;'
            empty = 5 - full_stars - 1
        else:
            empty = 5 - full_stars
        stars_html += '&#9734;' * empty
        parts.append(f'''<div class="gg-racer-stars">
      <span class="gg-racer-stars-icons">{stars_html}</span>
      <span class="gg-racer-stars-avg">{star_avg:.1f} avg</span>
      <span class="gg-racer-stars-sep">&middot;</span>
      <span class="gg-racer-stars-count">{total_reviews} review{"s" if total_reviews != 1 else ""}</span>
    </div>''')

    # Text reviews (up to 5)
    for review in reviews[:5]:
        text = review.get('text', '')
        if not text:
            continue
        stars = review.get('stars')
        finish = review.get('finish_category', '')
        meta_parts = []
        if stars:
            meta_parts.append(f'{"&#9733;" * stars}')
        if finish:
            meta_parts.append(f'<span class="gg-review-finish">{esc(finish)}</span>')
        meta_html = f'<div class="gg-review-meta">{" ".join(meta_parts)}</div>' if meta_parts else ''
        parts.append(f'''<div class="gg-review-item">
      <div class="gg-review-text">{esc(text)}</div>
      {meta_html}
    </div>''')

    parts.append(review_form)

    inner = '\n    '.join(parts)
    return f'''<section class="gg-racer-reviews gg-fade-section" id="racer-reviews">
    <div class="gg-section-header gg-section-header--teal">
      <span class="gg-section-kicker">RACER</span>
      <h2 class="gg-section-title">Racer Reviews</h2>
    </div>
    <div class="gg-section-body">
    {inner}
    </div>
  </section>'''


def build_training(rd: dict) -> str:
    """Build the custom-plan-first offer with coaching as the clear up-tier."""
    race_name = rd['name']

    # Race date countdown — parsed from date_specific
    countdown_html = ''
    date_specific = rd['vitals'].get('date_specific', '')
    cd_start = upcoming_race_start(date_specific)
    if cd_start:
        # Reconstruct display date from ISO for no-JS/crawlers
        parts = cd_start.split('-')
        month_names = {v: k.capitalize() for k, v in MONTH_NUMBERS.items()}
        display_month = month_names.get(parts[1], parts[1])
        display_date = f"{display_month} {int(parts[2])}, {parts[0]}"
        countdown_html = f'<div class="gg-countdown" data-date="{cd_start}"><span class="gg-countdown-num" id="gg-days-left">{esc(display_date)}</span> {esc(race_name.upper())}</div>'

    # Gear intel stays as distinct sourced rider evidence, after the offer.
    gear_html = _build_riders_report([
        (rd.get('rider_intel', {}).get('gear_mentions', []), "text"),
    ])

    source_blocked = rd['vitals'].get('course_status') == 'source_blocked'
    break_note = rd.get('taking_a_break') or {}
    if source_blocked or break_note:
        official_site = rd.get('logistics', {}).get('official_site', '')
        if break_note:
            status_label = break_note.get('label') or 'NO CURRENT EDITION'
            status_reason = break_note.get('line') or (
                'The organizer has not announced a current edition.'
            )
        else:
            status_label = rd['vitals'].get('course_status_label') or 'COURSE DETAILS PENDING'
            status_reason = rd['vitals'].get('course_status_reason') or (
                'The organizer has confirmed the event, but not the exact distance, '
                'elevation, route, aid plan, or cutoff. We will publish the '
                'training-plan ladder after those details are official.'
            )
        official_link = (
            f'<a href="{esc(official_site)}" class="gg-btn gg-btn--outline" '
            f'target="_blank" rel="noopener">CHECK OFFICIAL UPDATES</a>'
            if str(official_site).startswith('http') else ''
        )
        return f'''<section id="training" class="gg-section gg-fade-section">
    <div class="gg-section-header">
      <span class="gg-section-kicker">[07]</span>
      <h2 class="gg-section-title">Training</h2>
    </div>
    <div class="gg-section-body">
      {countdown_html}
      {gear_html}
      <div class="gg-training-primary">
        <h3>{esc(status_label.title())}</h3>
        <p class="gg-training-subtitle">No race-specific plan is for sale yet.</p>
        <p>{esc(status_reason)}</p>
        {official_link}
      </div>
    </div>
  </section>'''

    endure_href = (
        endure_plan_url(rd, campaign="endure_plan")
        or endure_signup_url(medium="race-page", campaign="endure_plan", race=rd['slug'])
    )
    disc = str(rd.get('discipline') or (rd.get('rating') or {}).get('discipline') or 'gravel').strip().lower() or 'gravel'
    return f'''<section id="training" class="gg-section gg-training-offer gg-fade-section" data-measure-section="offer">
    <div class="gg-section-header">
      <span class="gg-section-kicker">BUILT FOR THIS</span>
      <h2 class="gg-section-title">A plan for {esc(race_name)}</h2>
    </div>
    <div class="gg-section-body">
      {countdown_html}
      <div class="gg-training-primary">
        <h3>Train in Endure Labs</h3>
        <p class="gg-training-subtitle" data-ab="race_offer_price">{esc(ENDURE_TRIAL_NOTE)}.</p>
        <p class="gg-training-built-for">Your race date, your available hours, and the demands above shape your plan &mdash; and Endure adjusts the week as you respond to the work.</p>
        <ul class="gg-training-bullets">
          <li>Race-specific workouts built for your schedule and fitness</li>
          <li>Daily readiness check-ins that adapt your workouts when life or fatigue shifts</li>
          <li>Fueling, pacing, and strength built around {esc(race_name)}</li>
        </ul>
        <a href="{esc(endure_href)}" class="gg-btn" data-cta="endure_plan" data-ga="endure_plan_click" data-ga-surface="race-page" data-ga-race="{esc(rd['slug'])}" data-ga-discipline="{esc(disc)}"><span data-ab="race_offer_cta">{esc(ENDURE_RACE_CTA.upper())}</span></a>
        <p class="gg-training-terms">{esc(ENDURE_TERMS_SHORT)}</p>
      </div>
      <div class="gg-training-secondary">
        <div class="gg-training-secondary-text">
          <h4>Really want to find out what you can do?</h4>
          <p class="gg-training-subtitle">Get a coach. From $199 / 4 weeks.</p>
          <p>The plan adapts week to week when work, weather, fatigue, or life moves the target.</p>
        </div>
        <a href="{esc(COACHING_URL)}" class="gg-btn" data-cta="coaching">GET A COACH</a>
      </div>
      {gear_html}
    </div>
  </section>'''


def build_custom_plan_offer(rd: dict) -> str:
    """Build the owner-approved Endure Labs training-plan offer used in the short spine."""
    race_name = rd['name']
    if rd.get('slug') == 'unbound-200':
        copy = (
            "A training plan for Unbound's 200 miles of heat, wind, and rough "
            "flint—shaped to your fitness and the hours you have."
        )
    else:
        copy = (
            f"A training plan for {race_name}—shaped to your fitness and the "
            "hours you have."
        )
    endure_href = (
        endure_plan_url(rd, campaign="endure_plan")
        or endure_signup_url(medium="race-page", campaign="endure_plan", race=rd['slug'])
    )
    disc = str(rd.get('discipline') or (rd.get('rating') or {}).get('discipline') or 'gravel').strip().lower() or 'gravel'
    return f'''<section class="gg-approved-section gg-offer" data-measure-section="endure-plan">
  <div class="gg-approved-inner">
    <span class="gg-approved-kicker">Endure Labs</span>
    <h2>Train for {esc(race_name)}</h2>
    <p>{esc(copy)}</p>
  </div>
  <div class="gg-approved-inner gg-offer-action">
    <a class="gg-plan-cta" href="{esc(endure_href)}" data-cta="approved_endure_plan" data-ga="endure_plan_click" data-ga-surface="race-page" data-ga-race="{esc(rd['slug'])}" data-ga-discipline="{esc(disc)}" data-endure-plan>{esc(ENDURE_RACE_CTA.upper())} &rarr;</a>
    <span class="gg-offer-price">{esc(ENDURE_TRIAL_NOTE)}</span>
  </div>
</section>'''


def build_coaching_footnote(rd: dict) -> str:
    """Build the approved coaching footnote beneath the custom-plan offer."""
    href = f"{COACHING_URL}?race={rd['slug']}"
    return f'''<aside class="gg-coaching-note" data-measure-section="coaching">
  <div>
    <h2>Really want to see what you can do?</h2>
    <p>Hire a coach. You&rsquo;ll never become what you could be alone.</p>
  </div>
  <a class="gg-coaching-link" href="{esc(href)}" data-cta="approved_coaching">GET ME IN YOUR CORNER &rarr;</a>
</aside>'''


# Year-round race-page goal card (replaces the Oct 1 - Jan 31 goal strip
# from PR #381 — GOAL_STRIP_COPY / build_goal_strip). Every visitor-facing
# string lives in this one dict so Matti's copy pass only has to edit here;
# {race}/{year}/{days}/{weekday}/{date} are filled in by the client-side
# script (GOAL_CARD_SCRIPT below), not at build time — see build_goal_card.
GOAL_CARD_COPY = {
    "far": {
        "headline": "{race} {year} is {days} out.",
        "sub": "What are you going there to do?",
    },
    "near": {
        "headline": "{days} to {race}.",
        "sub": "Still the goal?",
    },
    "week": {
        "headline": "{race} is {weekday}.",
        "sub": "",
    },
    "post": {
        "headline": "{race} was {days} ago.",
        "sub": "Same goal next year, or a bigger one?",
    },
    "buttons": {
        "finish": "Finish",
        "beat_time": "Beat a time",
        "race_it": "Race it",
        "same": "Same",
        "bigger": "Bigger",
    },
    "goal_lines": {
        "finish": "Finish {race}.",
        "beat_time": "Finish {race} faster than last time.",
        "race_it": "Race {race}, not just ride it.",
        "same": "Ride {race} again, and ride it better.",
        "bigger": "Take on something bigger than {race}.",
    },
    "poster_label": "BY {date}, I WILL",
    # A past date in "BY {date}, I WILL" reads as nonsense once the race is
    # over (sol review) — the post-race states (Same/Bigger) get their own
    # label with no date claim, since there's no confirmed next edition yet.
    "poster_label_post": "NEXT TIME, I WILL",
    "poster_cta": "Finish the poster →",
    "prep_kit_link": "Open the {race} prep kit →",
    "freshness": "Details last checked {date}",
}

# The state math — which of the 4 time windows applies, the pluralized day
# count, the weekday, the display date — run against the real "today" in
# the browser (race pages aren't rebuilt daily, so a value baked in at
# generation time would go stale the moment the calendar turns). This is
# the single source of truth: tests/test_neo_brutalist.py pins it by
# running this exact source through Node, not a Python reimplementation.
#
# Takes the race's start AND end date (a multi-day event, e.g. "September
# 21-25", must not fall into the post-race state while it is still
# running — sol review caught this: Rift Valley Odyssey went to "was 3
# days ago" on day 3 of a 5-day event). Once today is within [start, end]
# inclusive it is treated as "week" (the far/near/post math never applies
# while the event is actually happening); the post-race day count is
# measured from the END date, not the start.
GOAL_CARD_STATE_JS = r'''function ggGoalCardCompute(startISO, endISO, todayISO) {
  var WD = ["Sunday","Monday","Tuesday","Wednesday","Thursday","Friday","Saturday"];
  var MO = ["January","February","March","April","May","June","July","August","September","October","November","December"];
  var start = new Date(startISO + "T00:00:00Z");
  var end = new Date((endISO || startISO) + "T00:00:00Z");
  var today = new Date(todayISO + "T00:00:00Z");
  if (isNaN(start.getTime()) || isNaN(end.getTime()) || isNaN(today.getTime())) { return { state: "hidden" }; }
  var msDay = 86400000;
  var diffToStart = Math.round((start.getTime() - today.getTime()) / msDay);
  var diffFromEnd = Math.round((today.getTime() - end.getTime()) / msDay);
  var state, days;
  if (diffFromEnd > 0) {
    // The event (including any multi-day span) has fully ended.
    if (diffFromEnd > 60) { state = "hidden"; }
    else { state = "post"; days = diffFromEnd === 1 ? "1 day" : (diffFromEnd + " days"); }
  } else if (diffToStart > 90) {
    state = "far"; days = diffToStart === 1 ? "1 day" : (diffToStart + " days");
  } else if (diffToStart >= 8) {
    state = "near"; days = diffToStart === 1 ? "1 day" : (diffToStart + " days");
  } else {
    // 0-7 days before the start, or the event is currently in progress
    // (today is between start and end inclusive) — either way, race week.
    state = "week";
  }
  return {
    state: state,
    days: days,
    weekday: WD[start.getUTCDay()],
    year: String(start.getUTCFullYear()),
    date: MO[start.getUTCMonth()] + " " + start.getUTCDate() + ", " + start.getUTCFullYear()
  };
}'''

# Plain template (not an f-string — the JS below has real braces of its
# own). __GOAL_CARD_STATIC__ / __GOAL_CARD_COPY__ / __GOAL_CARD_STATE_FN__
# are replaced with real values in build_goal_card.
GOAL_CARD_SCRIPT = r'''<script>
(function() {
  var D = __GOAL_CARD_STATIC__;
  var COPY = __GOAL_CARD_COPY__;
__GOAL_CARD_STATE_FN__
  function fill(tpl, vars) {
    return tpl.replace(/\{(\w+)\}/g, function(m, k) { return vars[k] != null ? vars[k] : ""; });
  }
  function drawPoster(canvas, header, goal) {
    var ctx = canvas.getContext("2d");
    if (!ctx) { return; }
    var W = canvas.width, pad = 28;
    var ink = "#1a1613", paper = "#f5efe6", teal = "#178079";
    var maxW = W - pad * 2;
    var goalFont = "700 32px 'Source Serif 4', Georgia, serif";
    // Wrap first, size the canvas to the result, THEN draw — this card's
    // poster is a one-line teaser (not the full multi-field poster at
    // /goals/), so it should read as complete at whatever height the goal
    // needs rather than framing a mostly-empty box below a short line.
    ctx.font = goalFont;
    var words = String(goal).split(/\s+/), lines = [], line = "";
    words.forEach(function(w) {
      var next = line ? line + " " + w : w;
      if (ctx.measureText(next).width <= maxW || !line) { line = next; }
      else { lines.push(line); line = w; }
    });
    if (line) { lines.push(line); }
    lines = lines.slice(0, 4);
    var goalTop = pad + 46;
    var H = goalTop + lines.length * 40 + 8 + 5 + pad;
    canvas.height = H; // resizing clears the canvas AND resets context state
    ctx.fillStyle = paper; ctx.fillRect(0, 0, W, H);
    ctx.textBaseline = "top";
    ctx.font = "700 15px 'Sometype Mono', monospace";
    ctx.fillStyle = teal;
    ctx.fillText(header, pad, pad);
    ctx.font = goalFont;
    ctx.fillStyle = ink;
    var y = goalTop;
    lines.forEach(function(l) { ctx.fillText(l, pad, y); y += 40; });
    ctx.fillStyle = teal;
    ctx.fillRect(pad, y + 8, 120, 5);
  }
  var card = document.getElementById("goal-card");
  var headline = document.getElementById("gg-goal-card-headline");
  var sub = document.getElementById("gg-goal-card-sub");
  var buttons = document.getElementById("gg-goal-card-buttons");
  var prepLink = document.getElementById("gg-goal-card-prep-link");
  var posterWrap = document.getElementById("gg-goal-card-poster-wrap");
  var posterCanvas = document.getElementById("gg-goal-card-poster-canvas");
  var posterCta = document.getElementById("gg-goal-card-poster-cta");
  if (!card || !headline || !posterCanvas) { return; }

  // The visitor's own local calendar day, not UTC — using UTC getters here
  // would flip the state a day early every evening for anyone west of
  // Greenwich (sol review).
  var now = new Date();
  var todayISO = now.getFullYear() + "-" + String(now.getMonth() + 1).padStart(2, "0") + "-" + String(now.getDate()).padStart(2, "0");
  var computed = ggGoalCardCompute(D.startISO, D.endISO, todayISO);
  if (computed.state === "hidden") { return; }

  var vars = { race: D.race, year: computed.year, days: computed.days, weekday: computed.weekday, date: computed.date };
  headline.textContent = fill(COPY[computed.state].headline, vars);
  var subText = COPY[computed.state].sub;
  if (subText) { sub.textContent = subText; sub.hidden = false; } else { sub.hidden = true; }

  var showButtons = computed.state === "far" || computed.state === "near" || computed.state === "post";
  buttons.hidden = !showButtons;
  var isPost = computed.state === "post";
  var goalTypes = isPost ? ["same", "bigger"] : ["finish", "beat_time", "race_it"];
  var allButtons = buttons.querySelectorAll("[data-goal]");
  for (var i = 0; i < allButtons.length; i++) {
    var goal = allButtons[i].getAttribute("data-goal");
    allButtons[i].hidden = !(showButtons && goalTypes.indexOf(goal) !== -1);
  }
  prepLink.hidden = !(computed.state === "near" || computed.state === "week");

  var lastGoalType = "";
  function fireClick(goalType) {
    if (typeof gtag === "function") {
      gtag("event", "goal_hero_click", { src: "race", race_slug: D.slug, goal_type: goalType });
    }
  }
  buttons.addEventListener("click", function(e) {
    var btn = e.target.closest ? e.target.closest("[data-goal]") : null;
    if (!btn || btn.hidden) { return; }
    var goalType = btn.getAttribute("data-goal");
    lastGoalType = goalType;
    var goalLine = fill(COPY.goal_lines[goalType], vars);
    var labelTpl = isPost ? COPY.poster_label_post : COPY.poster_label;
    drawPoster(posterCanvas, fill(labelTpl, vars).toUpperCase(), goalLine);
    posterWrap.hidden = false;
    posterCta.setAttribute("href", D.goalsHref + "&goal_type=" + encodeURIComponent(goalType));
    fireClick(goalType);
  });
  posterCta.addEventListener("click", function() {
    if (lastGoalType) { fireClick(lastGoalType); }
  });

  card.hidden = false;
})();
</script>'''


def build_goal_card(rd: dict) -> str:
    """Year-round race-page goal card. Replaces the Oct 1 - Jan 31 goal
    strip (PR #381) with a small interactive card linking into /goals/.

    Which of the 4 time-window states applies (>90 days out / 8-90 days
    out / race week / 1-60 days after) is computed client-side from the
    race's real date — race pages are not rebuilt daily, so a build-time
    check would go stale the moment the calendar turns. No confirmed date,
    or more than 60 days past the race with nothing forward-looking in the
    data, hides the card entirely (GOAL_CARD_STATE_JS's "hidden" branch).
    Hidden by default; unhidden by the inline script only when a visible
    state is computed.
    """
    race_iso, end_iso = parse_event_dates(rd['vitals'].get('date_specific', ''))
    if not race_iso:
        # TBD / unparseable date — nothing to build a countdown from.
        return ''

    slug = rd['slug']
    name = esc(rd['name'])
    goals_href = f"{SITE_BASE_URL}/goals/?src=race&race={slug}"
    prep_kit_href = f"/race/{slug}/prep-kit/"
    prep_kit_text = esc(GOAL_CARD_COPY['prep_kit_link'].replace('{race}', rd['name']))

    # Freshness line — only when the source data actually has a checked
    # date (research_metadata.last_verified, normalize_race_data's
    # 'last_verified'). Most profiles don't have one; never invent it.
    last_checked_html = ''
    last_verified = rd.get('last_verified', '')
    date_parts = last_verified.split('-') if last_verified else []
    if len(date_parts) == 3:
        month_names = {v: k.capitalize() for k, v in MONTH_NUMBERS.items()}
        display_month = month_names.get(date_parts[1], date_parts[1])
        display_date = f"{display_month} {int(date_parts[2])}, {date_parts[0]}"
        freshness_text = esc(GOAL_CARD_COPY['freshness'].replace('{date}', display_date))
        last_checked_html = f'<p class="gg-goal-card-freshness">{freshness_text}</p>'

    static_data = {
        'slug': slug, 'race': rd['name'], 'goalsHref': goals_href,
        'startISO': race_iso, 'endISO': end_iso or race_iso,
    }

    html_out = f'''<section class="gg-goal-card" id="goal-card" data-measure-section="goal-card" hidden>
  <div class="gg-goal-card-body">
    <p class="gg-goal-card-headline" id="gg-goal-card-headline"></p>
    <p class="gg-goal-card-sub" id="gg-goal-card-sub" hidden></p>
    <div class="gg-goal-card-buttons" id="gg-goal-card-buttons" hidden>
      <button type="button" class="gg-goal-card-btn" data-goal="finish" hidden>{esc(GOAL_CARD_COPY['buttons']['finish'])}</button>
      <button type="button" class="gg-goal-card-btn" data-goal="beat_time" hidden>{esc(GOAL_CARD_COPY['buttons']['beat_time'])}</button>
      <button type="button" class="gg-goal-card-btn" data-goal="race_it" hidden>{esc(GOAL_CARD_COPY['buttons']['race_it'])}</button>
      <button type="button" class="gg-goal-card-btn" data-goal="same" hidden>{esc(GOAL_CARD_COPY['buttons']['same'])}</button>
      <button type="button" class="gg-goal-card-btn" data-goal="bigger" hidden>{esc(GOAL_CARD_COPY['buttons']['bigger'])}</button>
    </div>
    <a href="{esc(prep_kit_href)}" class="gg-goal-card-prep-link" id="gg-goal-card-prep-link" hidden>{prep_kit_text}</a>
    <div class="gg-goal-card-poster-wrap" id="gg-goal-card-poster-wrap" hidden aria-live="polite">
      <canvas class="gg-goal-card-poster-canvas" id="gg-goal-card-poster-canvas" width="640" height="300"></canvas>
      <a class="gg-goal-card-poster-cta" id="gg-goal-card-poster-cta" href="{esc(goals_href)}">{esc(GOAL_CARD_COPY['poster_cta'])}</a>
    </div>
    {last_checked_html}
  </div>
</section>
'''
    script_out = (
        GOAL_CARD_SCRIPT
        .replace('__GOAL_CARD_STATIC__', _safe_json_for_script(static_data))
        .replace('__GOAL_CARD_COPY__', _safe_json_for_script(GOAL_CARD_COPY))
        .replace('__GOAL_CARD_STATE_FN__', GOAL_CARD_STATE_JS)
    )
    return html_out + script_out


def build_training_intelligence(rd: dict) -> str:
    """Restore [07] Training as editorial rider intelligence, without sales."""
    race_name = rd['name']
    countdown_html = ''
    date_specific = rd['vitals'].get('date_specific', '')
    cd_start = upcoming_race_start(date_specific)
    if cd_start:
        parts = cd_start.split('-')
        month_names = {v: k.capitalize() for k, v in MONTH_NUMBERS.items()}
        display_month = month_names.get(parts[1], parts[1])
        display_date = f"{display_month} {int(parts[2])}, {parts[0]}"
        countdown_html = (
            f'<div class="gg-countdown" data-date="{cd_start}">'
            f'<span class="gg-countdown-num" id="gg-days-left">'
            f'{esc(display_date)}</span> {esc(race_name.upper())}</div>'
        )
    gear_html = _build_riders_report([
        (rd.get('rider_intel', {}).get('gear_mentions', []), 'text'),
    ])
    body = countdown_html + gear_html
    if not body:
        body = '<p class="gg-prose">Race-specific preparation details are included in the demand profile below.</p>'
    return f'''<section id="training" class="gg-section gg-fade-section">
    <div class="gg-section-header">
      <span class="gg-section-kicker">[07]</span>
      <h2 class="gg-section-title">Training</h2>
    </div>
    <div class="gg-section-body">{body}</div>
  </section>'''


# ── Workout showcase data for race-specific training section ──
# Each entry: viz structure, duration, descriptions for the flagship workout
# per archetype category. Viz format matches training-plans.html.
WORKOUT_SHOWCASE = {
    'Tired VO2max': {
        'duration': '2.5hr',
        'summary': 'VO2max intervals after 2 hours of endurance — power when it matters most.',
        'viz': [
            {"z":"z2","w":40,"h":48,"l":"Z2 Base 2hr"},
            {"z":"z5","w":12,"h":85,"l":"4m VO2"},
            {"z":"z1","w":8,"h":28,"l":"4m"},
            {"z":"z5","w":12,"h":88,"l":"4m VO2"},
            {"z":"z1","w":8,"h":28,"l":"4m"},
            {"z":"z2","w":10,"h":40,"l":"CD"},
        ],
        'structure': '2hr Zone 2 \u2192 2\u00d74min @ 110% FTP / 4min recovery \u2192 10min cool-down',
        'execution': 'Hold steady Zone 2 for 2 hours. Then hit VO2max intervals on tired legs. They will feel significantly harder than fresh \u2014 that\'s the point. This is what separates race-ready athletes from gym-fit athletes. Fight for form when fatigue hits.',
        'cadence': '85\u201390rpm during Z2 base | 95\u2013100rpm on VO2 efforts',
        'position': 'Hoods for Z2 base. Drops for VO2 intervals \u2014 aggressive, race position.',
        'rpe': 'Z2 base: 3\u20134 | VO2 intervals: 8\u20139',
        'power': 'Z2: 65\u201370% FTP | VO2: 110% FTP | Recovery: 55% FTP',
    },
    '5x3 VO2 Classic': {
        'duration': '1hr',
        'summary': 'The gold standard VO2max session \u2014 5 efforts at your aerobic ceiling.',
        'viz': [
            {"z":"z2","w":14,"h":45,"l":"WU 10m"},
            {"z":"z5","w":8,"h":85,"l":"3m"},{"z":"z1","w":6,"h":28,"l":"3m"},
            {"z":"z5","w":8,"h":87,"l":"3m"},{"z":"z1","w":6,"h":28,"l":"3m"},
            {"z":"z5","w":8,"h":89,"l":"3m"},{"z":"z1","w":6,"h":28,"l":"3m"},
            {"z":"z5","w":8,"h":91,"l":"3m"},{"z":"z1","w":6,"h":28,"l":"3m"},
            {"z":"z5","w":8,"h":93,"l":"3m"},
            {"z":"z2","w":8,"h":40,"l":"CD"},
        ],
        'structure': '10min warm-up \u2192 5\u00d73min @ 115% FTP / 3min recovery \u2192 5min cool-down',
        'execution': 'Build into each interval over the first 30 seconds. Hold steady \u2014 don\'t surge and fade. If you can\'t hold power on rep 5, the target was too high. These should be controlled suffering, not panicked sprinting.',
        'cadence': '95\u2013105rpm throughout intervals',
        'position': 'Seated in drops, elbows bent. Standing OK for final 30s of each rep.',
        'rpe': 'Reps 1\u20133: 8 | Reps 4\u20135: 9',
        'power': 'Intervals: 112\u2013118% FTP | Recovery: 50\u201355% FTP',
    },
    'HVLI Extended Z2': {
        'duration': '3hr',
        'summary': 'Pure endurance volume \u2014 the aerobic engine that fuels everything else.',
        'viz': [
            {"z":"z2","w":12,"h":46,"l":"WU 15m"},
            {"z":"z2","w":70,"h":52,"l":"Z2 Steady 2.5hr"},
            {"z":"z2","w":12,"h":42,"l":"CD 15m"},
        ],
        'structure': '15min progressive warm-up \u2192 2.5hr steady Zone 2 \u2192 15min cool-down',
        'execution': 'This is the foundation ride. Perfectly steady Zone 2 \u2014 no surges, no coasting, no excuses. Nasal breathing pace. This is where fat oxidation improves, mitochondrial density increases, and your body learns to go long. The most important ride of the week.',
        'cadence': '80\u201390rpm \u2014 find your sustainable rhythm and hold it',
        'position': 'Alternate every 30min: hoods \u2192 drops \u2192 tops. Build position endurance.',
        'rpe': '3\u20134 throughout \u2014 conversational pace, never labored',
        'power': '65\u201370% FTP steady \u2014 if heart rate drifts above Z2, reduce power',
    },
    'Breakaway Simulation': {
        'duration': '1.5hr',
        'summary': 'Attack, then hold \u2014 the tactical pattern that wins gravel races.',
        'viz': [
            {"z":"z2","w":12,"h":45,"l":"WU 15m"},
            {"z":"z5","w":10,"h":82,"l":"5m ATK"},
            {"z":"z4","w":18,"h":65,"l":"10m HOLD"},
            {"z":"z2","w":6,"h":35,"l":"5m"},
            {"z":"z5","w":10,"h":85,"l":"5m ATK"},
            {"z":"z4","w":18,"h":68,"l":"10m HOLD"},
            {"z":"z2","w":8,"h":40,"l":"CD"},
        ],
        'structure': '15min warm-up \u2192 2\u00d7(5min @ 110% FTP attack + 10min @ 88% FTP hold) / 5min recovery \u2192 cool-down',
        'execution': 'This is race tactics on the trainer. Attack hard for 5 minutes \u2014 simulate bridging a gap or cresting a climb. Then immediately settle to tempo and HOLD. The transition from attack to hold is where races are lost. Practice it.',
        'cadence': '95\u2013105rpm on attacks | 85\u201395rpm on holds',
        'position': 'Out of saddle for first 60s of attacks. Seated in drops for holds.',
        'rpe': 'Attacks: 8\u20139 | Holds: 6\u20137 | Recovery: 2\u20133',
        'power': 'Attacks: 108\u2013112% FTP | Holds: 86\u201390% FTP | Recovery: 50% FTP',
    },
    'Single Sustained Threshold': {
        'duration': '1.25hr',
        'summary': '2\u00d720min at threshold \u2014 the ultimate FTP builder.',
        'viz': [
            {"z":"z2","w":12,"h":45,"l":"WU 10m"},
            {"z":"z4","w":28,"h":72,"l":"20m FTP"},
            {"z":"z2","w":6,"h":38,"l":"5m"},
            {"z":"z4","w":28,"h":74,"l":"20m FTP"},
            {"z":"z2","w":10,"h":40,"l":"CD"},
        ],
        'structure': '10min warm-up \u2192 20min @ 95\u2013100% FTP \u2192 5min recovery \u2192 20min @ 95\u2013100% FTP \u2192 cool-down',
        'execution': 'Lock in your power. Don\'t start too hard \u2014 the first 5 minutes should feel almost easy. Build into it. At minute 15, you\'ll want to quit. That\'s where the adaptation happens. Breathing should be heavy but controlled.',
        'cadence': '85\u201395rpm seated \u2014 constant, metronomic',
        'position': 'Primary: seated on hoods. Switch to drops at minute 10 for aero practice.',
        'rpe': '7\u20138 throughout \u2014 sustainable suffering',
        'power': 'Intervals: 95\u2013100% FTP | Recovery: 55% FTP',
    },
    'G-Spot Standard': {
        'duration': '1.5hr',
        'summary': '2\u00d720min at 88\u201392% FTP \u2014 the workhorse of gravel training.',
        'viz': [
            {"z":"z2","w":12,"h":45,"l":"WU 10m"},
            {"z":"z3","w":6,"h":55,"l":"5m"},
            {"z":"z4","w":22,"h":68,"l":"20m G-Spot"},
            {"z":"z2","w":6,"h":38,"l":"5m"},
            {"z":"z4","w":22,"h":70,"l":"20m G-Spot"},
            {"z":"z3","w":6,"h":52,"l":"5m"},
            {"z":"z2","w":10,"h":40,"l":"CD"},
        ],
        'structure': '10min warm-up \u2192 5min tempo ramp \u2192 20min @ 88\u201392% FTP \u2192 5min recovery \u2192 20min @ 88\u201392% FTP \u2192 5min tempo \u2192 cool-down',
        'execution': 'The G-Spot is the sweet spot that actually works for gravel. Slightly below threshold \u2014 enough stimulus for FTP gains, low enough for recovery within 24 hours. This is your bread-and-butter session. Nail the power. Nail the position. Nail the cadence.',
        'cadence': '85\u201395rpm throughout \u2014 seated, smooth pedal stroke',
        'position': 'Hoods, seated. Practice race posture \u2014 relaxed shoulders, bent elbows.',
        'rpe': '6\u20137 \u2014 hard but repeatable. You could do a third set but shouldn\'t.',
        'power': 'G-Spot: 88\u201392% FTP | Tempo ramp: 76\u201385% FTP | Recovery: 55% FTP',
    },
    'Seated/Standing Climbs': {
        'duration': '1.25hr',
        'summary': 'Alternating seated and standing efforts \u2014 builds climbing versatility.',
        'viz': [
            {"z":"z2","w":12,"h":45,"l":"WU 10m"},
            {"z":"z4","w":10,"h":70,"l":"3m SEAT"},
            {"z":"z5","w":7,"h":80,"l":"2m STAND"},
            {"z":"z2","w":5,"h":35,"l":"5m"},
            {"z":"z4","w":10,"h":72,"l":"3m SEAT"},
            {"z":"z5","w":7,"h":82,"l":"2m STAND"},
            {"z":"z2","w":5,"h":35,"l":"5m"},
            {"z":"z4","w":10,"h":74,"l":"3m SEAT"},
            {"z":"z5","w":7,"h":84,"l":"2m STAND"},
            {"z":"z2","w":8,"h":40,"l":"CD"},
        ],
        'structure': '10min warm-up \u2192 3\u00d7(3min seated @ 95% FTP + 2min standing @ 105% FTP) / 5min recovery \u2192 cool-down',
        'execution': 'Alternate between seated grinding and standing power. The transition is key \u2014 shift up 1\u20132 gears when standing, maintain cadence. This builds the ability to change climbing style mid-effort, exactly what variable-grade gravel climbs demand.',
        'cadence': 'Seated: 70\u201380rpm (force) | Standing: 60\u201370rpm (torque)',
        'position': 'Seated: hands on hoods, core engaged | Standing: hands on hoods, bike rocking gently',
        'rpe': 'Seated: 7 | Standing: 8\u20139',
        'power': 'Seated: 93\u201397% FTP | Standing: 103\u2013107% FTP | Recovery: 55% FTP',
    },
    'Classic Over-Unders': {
        'duration': '1hr',
        'summary': 'Oscillating above and below threshold \u2014 trains lactate clearance under load.',
        'viz': [
            {"z":"z2","w":12,"h":45,"l":"WU 10m"},
            {"z":"z4","w":9,"h":64,"l":"3m UNDER"},
            {"z":"z5","w":4,"h":82,"l":"1m OVER"},
            {"z":"z4","w":9,"h":64,"l":"3m UNDER"},
            {"z":"z5","w":4,"h":84,"l":"1m OVER"},
            {"z":"z4","w":9,"h":64,"l":"3m UNDER"},
            {"z":"z5","w":4,"h":86,"l":"1m OVER"},
            {"z":"z2","w":6,"h":35,"l":"REST"},
            {"z":"z4","w":14,"h":66,"l":"SET 2"},
            {"z":"z2","w":6,"h":35,"l":"REST"},
            {"z":"z4","w":14,"h":68,"l":"SET 3"},
            {"z":"z2","w":8,"h":40,"l":"CD"},
        ],
        'structure': '10min warm-up \u2192 3 sets of (3min @ 90% + 1min @ 106% FTP)\u00d73 reps / 3min recovery between sets \u2192 cool-down',
        'execution': 'The "under" should feel controlled \u2014 right at threshold. The "over" is a punch above. Your body learns to clear lactate while still working. The transitions should be INSTANT \u2014 no ramping, no soft-pedaling. That\'s what a gravel surge feels like.',
        'cadence': '90rpm on unders | 95\u2013100rpm on overs',
        'position': 'Seated throughout. Hands on drops during overs.',
        'rpe': 'Unders: 7 | Overs: 8\u20139',
        'power': 'Unders: 88\u201392% FTP | Overs: 104\u2013108% FTP | Rest: 50% FTP',
    },
    'Surge and Settle': {
        'duration': '1hr',
        'summary': 'Explosive surges into tempo settling \u2014 the signature gravel-specific workout.',
        'viz': [
            {"z":"z2","w":14,"h":45,"l":"WU 15m"},
            {"z":"z6","w":4,"h":92,"l":"SURGE"},
            {"z":"z3","w":9,"h":58,"l":"SETTLE"},
            {"z":"z6","w":4,"h":94,"l":"SURGE"},
            {"z":"z3","w":9,"h":58,"l":"SETTLE"},
            {"z":"z6","w":4,"h":95,"l":"SURGE"},
            {"z":"z3","w":9,"h":58,"l":"SETTLE"},
            {"z":"z2","w":6,"h":35,"l":"5m"},
            {"z":"z6","w":3,"h":92,"l":"S"},
            {"z":"z3","w":7,"h":58,"l":"SET 2"},
            {"z":"z6","w":3,"h":94,"l":"S"},
            {"z":"z3","w":7,"h":58,"l":""},
            {"z":"z6","w":3,"h":95,"l":"S"},
            {"z":"z3","w":7,"h":58,"l":""},
            {"z":"z2","w":8,"h":40,"l":"CD"},
        ],
        'structure': '15min warm-up \u2192 2 sets of 3\u00d7(20sec surge @ 130% FTP + 90sec settle @ 85% FTP) / 5min between sets \u2192 cool-down',
        'execution': 'Out of the saddle for every surge \u2014 explosive, violent power. Then immediately drop to tempo and SETTLE. Smooth your breathing. Recover while still working. This is what gravel racing IS: attack the rock garden, settle on the straight, attack the climb, settle on the descent. Over and over.',
        'cadence': '100\u2013120rpm surge (explosive) | 85\u201390rpm settle (smooth)',
        'position': 'Standing for surges | Seated in drops for settle',
        'rpe': 'Surges: 9\u201310 | Settle: 5\u20136',
        'power': 'Surges: 125\u2013135% FTP | Settle: 83\u201387% FTP',
    },
    'Pre-Race Openers': {
        'duration': '45min',
        'summary': 'Race-eve activation \u2014 short, sharp efforts to prime the neuromuscular system.',
        'viz': [
            {"z":"z2","w":25,"h":46,"l":"WU 15m"},
            {"z":"z5","w":6,"h":80,"l":"30s"},
            {"z":"z2","w":10,"h":40,"l":"3m"},
            {"z":"z5","w":6,"h":85,"l":"30s"},
            {"z":"z2","w":10,"h":40,"l":"3m"},
            {"z":"z5","w":6,"h":88,"l":"30s"},
            {"z":"z2","w":25,"h":42,"l":"CD 10m"},
        ],
        'structure': '15min warm-up \u2192 3\u00d730sec @ 120% FTP / 3min easy \u2192 10min cool-down',
        'execution': 'Race is tomorrow. This isn\'t a workout \u2014 it\'s an activation. Three short openers to remind your legs what hard feels like. Don\'t go deep. Don\'t go long. Feel the snap. Spin easy. Go to bed.',
        'cadence': '100\u2013110rpm on openers | 85\u201390rpm easy spin',
        'position': 'Race position for openers. Comfortable for everything else.',
        'rpe': 'Openers: 7\u20138 | Easy: 2\u20133',
        'power': 'Openers: 115\u2013125% FTP | Easy: 55\u201365% FTP',
    },
    'Above CP Repeats': {
        'duration': '1hr',
        'summary': 'Sustained efforts above critical power \u2014 expands your high-end ceiling.',
        'viz': [
            {"z":"z2","w":14,"h":45,"l":"WU 10m"},
            {"z":"z5","w":10,"h":80,"l":"5m"},
            {"z":"z1","w":8,"h":28,"l":"5m"},
            {"z":"z5","w":10,"h":83,"l":"5m"},
            {"z":"z1","w":8,"h":28,"l":"5m"},
            {"z":"z5","w":10,"h":86,"l":"5m"},
            {"z":"z1","w":8,"h":28,"l":"5m"},
            {"z":"z5","w":10,"h":88,"l":"5m"},
            {"z":"z2","w":8,"h":40,"l":"CD"},
        ],
        'structure': '10min warm-up \u2192 4\u00d75min @ 106\u2013110% FTP / 5min recovery \u2192 cool-down',
        'execution': 'These are above your critical power but below VO2max \u2014 the no-man\'s-land where W\' depletion meets aerobic capacity. Hold each effort perfectly even. If you fade in the last minute, you started too hard.',
        'cadence': '90\u2013100rpm \u2014 high turnover reduces muscular fatigue',
        'position': 'Seated in drops. Aero position practice under load.',
        'rpe': '8 across all reps \u2014 consistent, not progressive',
        'power': 'Intervals: 106\u2013110% FTP | Recovery: 50\u201355% FTP',
    },
    '2min Killers': {
        'duration': '50min',
        'summary': 'Short, brutal anaerobic repeats \u2014 builds the punch for climbs and attacks.',
        'viz': [
            {"z":"z2","w":14,"h":45,"l":"WU 10m"},
            {"z":"z5","w":7,"h":88,"l":"2m"},{"z":"z1","w":7,"h":28,"l":"3m"},
            {"z":"z5","w":7,"h":90,"l":"2m"},{"z":"z1","w":7,"h":28,"l":"3m"},
            {"z":"z5","w":7,"h":92,"l":"2m"},{"z":"z1","w":7,"h":28,"l":"3m"},
            {"z":"z5","w":7,"h":94,"l":"2m"},{"z":"z1","w":7,"h":28,"l":"3m"},
            {"z":"z5","w":7,"h":95,"l":"2m"},
            {"z":"z2","w":8,"h":40,"l":"CD"},
        ],
        'structure': '10min warm-up \u2192 5\u00d72min @ 120\u2013130% FTP / 3min recovery \u2192 cool-down',
        'execution': 'Two minutes of controlled violence. Start strong, hold on. These are short enough to survive but long enough to demand anaerobic capacity. By rep 4, your legs will burn. Rep 5 is where champions are made.',
        'cadence': '95\u2013105rpm \u2014 spin the gear, don\'t mash it',
        'position': 'Seated for reps 1\u20133. Standing for the final 30s of reps 4\u20135 if needed.',
        'rpe': '9 \u2014 near-maximal for every rep',
        'power': 'Intervals: 120\u2013130% FTP | Recovery: 50% FTP',
    },
    'Attack Repeats': {
        'duration': '45min',
        'summary': 'Sprint attacks with short recovery \u2014 neuromuscular power for race moves.',
        'viz': [
            {"z":"z2","w":16,"h":45,"l":"WU 12m"},
            {"z":"z6","w":4,"h":95,"l":"15s"},{"z":"z1","w":8,"h":28,"l":"2m"},
            {"z":"z6","w":4,"h":95,"l":"15s"},{"z":"z1","w":8,"h":28,"l":"2m"},
            {"z":"z6","w":4,"h":95,"l":"15s"},{"z":"z1","w":8,"h":28,"l":"2m"},
            {"z":"z6","w":4,"h":95,"l":"15s"},{"z":"z1","w":8,"h":28,"l":"2m"},
            {"z":"z6","w":4,"h":95,"l":"15s"},{"z":"z1","w":8,"h":28,"l":"2m"},
            {"z":"z6","w":4,"h":95,"l":"15s"},
            {"z":"z2","w":10,"h":40,"l":"CD"},
        ],
        'structure': '12min warm-up \u2192 6\u00d715sec all-out sprint / 2min recovery \u2192 cool-down',
        'execution': 'Maximum intensity. Every sprint is an all-out race attack \u2014 imagine you\'re jumping away from a group on a gravel climb. Recruit every muscle fiber. Full commitment for 15 seconds, then completely recover. Quality over quantity.',
        'cadence': '120\u2013140rpm \u2014 pure leg speed and explosive power',
        'position': 'Standing, hands in drops, bike rocking side to side',
        'rpe': '10 \u2014 absolute maximum on every sprint',
        'power': 'Sprints: 150\u2013200%+ FTP | Recovery: 45\u201350% FTP',
    },
    'Norwegian 4x8 Classic': {
        'duration': '1.25hr',
        'summary': '4\u00d78min at threshold \u2014 the Norwegian method for sustained power.',
        'viz': [
            {"z":"z2","w":12,"h":45,"l":"WU 10m"},
            {"z":"z4","w":14,"h":72,"l":"8m"},
            {"z":"z2","w":5,"h":38,"l":"4m"},
            {"z":"z4","w":14,"h":74,"l":"8m"},
            {"z":"z2","w":5,"h":38,"l":"4m"},
            {"z":"z4","w":14,"h":76,"l":"8m"},
            {"z":"z2","w":5,"h":38,"l":"4m"},
            {"z":"z4","w":14,"h":78,"l":"8m"},
            {"z":"z2","w":10,"h":40,"l":"CD"},
        ],
        'structure': '10min warm-up \u2192 4\u00d78min @ 90\u201395% FTP / 4min recovery \u2192 cool-down',
        'execution': 'The Norwegian double-threshold method \u2014 longer intervals at a controlled intensity. The key is RESTRAINT. Don\'t push above target. These should feel hard but manageable until the final set. If you\'re dying on set 3, you went too hard on set 1.',
        'cadence': '85\u201395rpm throughout \u2014 steady, metronomic',
        'position': 'Seated on hoods. Switch to drops for the final 2 minutes of each interval.',
        'rpe': 'Sets 1\u20132: 7 | Sets 3\u20134: 8',
        'power': 'Intervals: 90\u201395% FTP | Recovery: 55\u201360% FTP',
    },
    'SFR Low Cadence': {
        'duration': '1hr',
        'summary': 'Low-cadence force work \u2014 builds muscular strength for climbing and headwinds.',
        'viz': [
            {"z":"z2","w":14,"h":45,"l":"WU 10m"},
            {"z":"z3","w":12,"h":60,"l":"8m 55rpm"},
            {"z":"z2","w":6,"h":38,"l":"4m"},
            {"z":"z3","w":12,"h":62,"l":"8m 55rpm"},
            {"z":"z2","w":6,"h":38,"l":"4m"},
            {"z":"z3","w":12,"h":64,"l":"8m 55rpm"},
            {"z":"z2","w":6,"h":38,"l":"4m"},
            {"z":"z3","w":12,"h":66,"l":"8m 55rpm"},
            {"z":"z2","w":8,"h":40,"l":"CD"},
        ],
        'structure': '10min warm-up \u2192 4\u00d78min @ 80\u201385% FTP at 50\u201360rpm / 4min recovery at 90rpm \u2192 cool-down',
        'execution': 'Big gear, low cadence, steady torque. This is strength work on the bike. Keep your upper body quiet \u2014 all force through the pedals. If your knees complain, reduce resistance. Recovery spins at normal cadence to flush the legs.',
        'cadence': 'Efforts: 50\u201360rpm (force) | Recovery: 90rpm (flush)',
        'position': 'Seated, hands on hoods. Core braced, no rocking.',
        'rpe': '6\u20137 \u2014 hard on muscles, moderate on heart',
        'power': 'Efforts: 80\u201385% FTP | Recovery: 55% FTP',
    },
    'High Cadence Drills': {
        'duration': '50min',
        'summary': 'Cadence pyramids and spin-ups \u2014 neuromuscular efficiency and pedal smoothness.',
        'viz': [
            {"z":"z2","w":16,"h":45,"l":"WU 10m"},
            {"z":"z2","w":10,"h":52,"l":"100rpm"},
            {"z":"z2","w":10,"h":56,"l":"110rpm"},
            {"z":"z2","w":10,"h":60,"l":"120rpm"},
            {"z":"z2","w":10,"h":56,"l":"110rpm"},
            {"z":"z2","w":10,"h":52,"l":"100rpm"},
            {"z":"z2","w":10,"h":46,"l":"90rpm"},
            {"z":"z2","w":10,"h":42,"l":"CD"},
        ],
        'structure': '10min warm-up \u2192 Cadence pyramid: 3min each at 100\u2192110\u2192120\u2192110\u2192100rpm \u2192 repeat \u2192 cool-down',
        'execution': 'Same power, increasing cadence. Your legs spin faster while your upper body stays perfectly still. No bouncing. No hip rocking. The moment you bounce, drop 5rpm and stabilize. This is skill work \u2014 it makes every other workout more efficient.',
        'cadence': 'Progressive: 100 \u2192 110 \u2192 120 \u2192 110 \u2192 100rpm',
        'position': 'Seated, light grip, relaxed shoulders. Upper body is a statue.',
        'rpe': '4\u20135 \u2014 moderate effort, high neuromuscular focus',
        'power': '65\u201375% FTP throughout \u2014 power stays constant, only cadence changes',
    },
    'Z2 + VO2 Combo': {
        'duration': '1.5hr',
        'summary': 'Long endurance ride bookended with VO2 efforts \u2014 endurance with a bite.',
        'viz': [
            {"z":"z2","w":12,"h":45,"l":"WU 10m"},
            {"z":"z5","w":6,"h":85,"l":"3m"},
            {"z":"z1","w":4,"h":28,"l":"3m"},
            {"z":"z5","w":6,"h":87,"l":"3m"},
            {"z":"z2","w":35,"h":50,"l":"Z2 Steady 50m"},
            {"z":"z5","w":6,"h":88,"l":"3m"},
            {"z":"z1","w":4,"h":28,"l":"3m"},
            {"z":"z5","w":6,"h":90,"l":"3m"},
            {"z":"z2","w":10,"h":40,"l":"CD"},
        ],
        'structure': '10min warm-up \u2192 2\u00d73min VO2 @ 115% FTP \u2192 50min Zone 2 \u2192 2\u00d73min VO2 \u2192 cool-down',
        'execution': 'VO2 bookends around a long Z2 block. The first set is fresh \u2014 lock in your power. The Z2 middle builds endurance. The second VO2 set on tired legs builds durability. A complete session in 90 minutes.',
        'cadence': 'VO2: 95\u2013100rpm | Z2: 85\u201390rpm',
        'position': 'Drops for VO2 intervals. Alternating hoods/drops for Z2.',
        'rpe': 'VO2: 8\u20139 | Z2: 3\u20134',
        'power': 'VO2: 112\u2013118% FTP | Z2: 65\u201370% FTP',
    },
    'Tempo Blocks': {
        'duration': '1.25hr',
        'summary': 'Extended tempo efforts \u2014 muscular endurance for sustained gravel power.',
        'viz': [
            {"z":"z2","w":12,"h":45,"l":"WU 10m"},
            {"z":"z3","w":28,"h":60,"l":"20m TEMPO"},
            {"z":"z2","w":6,"h":38,"l":"5m"},
            {"z":"z3","w":28,"h":62,"l":"20m TEMPO"},
            {"z":"z2","w":10,"h":40,"l":"CD"},
        ],
        'structure': '10min warm-up \u2192 2\u00d720min @ 76\u201385% FTP / 5min recovery \u2192 cool-down',
        'execution': 'Tempo is the engine behind long races. Harder than Z2, easier than threshold. You should be able to speak in short sentences but not hold a conversation. This power range is where you\'ll spend most of your race \u2014 make it feel like home.',
        'cadence': '85\u201395rpm \u2014 steady, comfortable',
        'position': 'Race position. Practice staying aero for the full 20 minutes.',
        'rpe': '5\u20136 \u2014 moderate, sustainable discomfort',
        'power': 'Tempo: 76\u201385% FTP | Recovery: 55% FTP',
    },
    'MAF Capped Ride': {
        'duration': '1.5hr',
        'summary': 'Heart rate capped endurance \u2014 pure aerobic development below LT1.',
        'viz': [
            {"z":"z2","w":12,"h":44,"l":"WU 10m"},
            {"z":"z2","w":72,"h":48,"l":"MAF Zone 1.5hr"},
            {"z":"z2","w":12,"h":42,"l":"CD"},
        ],
        'structure': '10min warm-up \u2192 1.5hr capped at MAF heart rate (180 \u2212 age) \u2192 cool-down',
        'execution': 'Ego-free riding. Set your heart rate cap and obey it. When hills push you above MAF, reduce power \u2014 even if it means crawling. Over weeks, your pace at the same heart rate will increase. That\'s aerobic development. That\'s what wins 100+ mile races.',
        'cadence': '80\u201390rpm \u2014 whatever keeps HR below cap',
        'position': 'Comfortable. This is about time and heart rate, not power.',
        'rpe': '2\u20134 \u2014 easy, sometimes frustratingly so',
        'power': 'Variable \u2014 whatever keeps HR below MAF cap (typically 55\u201370% FTP)',
    },
    'Easy Spin': {
        'duration': '30\u201345min',
        'summary': 'Active recovery \u2014 blood flow without training stress.',
        'viz': [
            {"z":"z1","w":15,"h":35,"l":"Easy 5m"},
            {"z":"z1","w":60,"h":38,"l":"Recovery Spin 25\u201335m"},
            {"z":"z1","w":15,"h":35,"l":"Easy 5m"},
        ],
        'structure': '5min easy spin \u2192 25\u201335min @ 50\u201355% FTP \u2192 5min easy spin',
        'execution': 'The easiest ride you can do. No ego. No Strava. No pushing. Light resistance, smooth pedaling. This ride exists to flush metabolic waste and promote recovery between hard sessions. If it felt hard, you did it wrong.',
        'cadence': '85\u201395rpm \u2014 light, smooth, effortless',
        'position': 'Upright, relaxed grip, zero tension in shoulders',
        'rpe': '1\u20132 \u2014 barely above sitting on the couch',
        'power': '50\u201355% FTP maximum \u2014 err on the side of too easy',
    },
    'Double Day Simulation': {
        'duration': '2hr (AM+PM)',
        'summary': 'Two sessions in one day \u2014 AM endurance, PM intensity. Trains the double-day fatigue of multi-day events.',
        'viz': [
            {"z":"z2","w":35,"h":48,"l":"AM: Z2 1hr"},
            {"z":"z1","w":6,"h":25,"l":"REST"},
            {"z":"z2","w":14,"h":46,"l":"PM WU"},
            {"z":"z4","w":12,"h":72,"l":"10m FTP"},
            {"z":"z2","w":5,"h":38,"l":"5m"},
            {"z":"z4","w":12,"h":74,"l":"10m FTP"},
            {"z":"z2","w":8,"h":40,"l":"CD"},
        ],
        'structure': 'AM: 1hr Zone 2 | PM: 10min warm-up \u2192 2\u00d710min @ 95% FTP / 5min recovery \u2192 cool-down',
        'execution': 'The AM ride loads fatigue. The PM session tests your ability to produce quality power on pre-stressed legs. This is what stage racing and back-to-back hard days feel like. Don\u2019t skip the AM ride \u2014 that\u2019s the whole point.',
        'cadence': 'AM: 85\u201390rpm easy | PM: 85\u201395rpm on intervals',
        'position': 'AM: comfortable, any position | PM: race position for intervals',
        'rpe': 'AM: 3\u20134 | PM intervals: 7\u20138',
        'power': 'AM: 65\u201370% FTP | PM intervals: 93\u201397% FTP | PM recovery: 55% FTP',
    },
    'Progressive Fatigue': {
        'duration': '2hr',
        'summary': 'Power targets INCREASE as duration goes on \u2014 reverse-pacing that builds race-finishing strength.',
        'viz': [
            {"z":"z2","w":14,"h":45,"l":"WU 15m"},
            {"z":"z2","w":18,"h":50,"l":"Z2 30m"},
            {"z":"z3","w":16,"h":58,"l":"TEMPO 20m"},
            {"z":"z4","w":14,"h":68,"l":"G-SPOT 15m"},
            {"z":"z4","w":12,"h":75,"l":"FTP 10m"},
            {"z":"z5","w":8,"h":85,"l":"VO2 5m"},
            {"z":"z2","w":8,"h":40,"l":"CD"},
        ],
        'structure': '15min warm-up \u2192 30min Z2 \u2192 20min Tempo \u2192 15min G-Spot \u2192 10min Threshold \u2192 5min VO2 \u2192 cool-down',
        'execution': 'Each block is harder than the last. By the time you hit threshold, you\u2019ve been riding for 80+ minutes. The final VO2 effort is the test \u2014 can you go HARD when everything says stop? This is how you win the last 20 miles of a gravel race.',
        'cadence': 'Z2: 85rpm | Tempo: 88rpm | G-Spot: 90rpm | Threshold: 92rpm | VO2: 95\u2013100rpm',
        'position': 'Progressive: hoods \u2192 drops as intensity rises',
        'rpe': 'Z2: 3 | Tempo: 5 | G-Spot: 6\u20137 | Threshold: 8 | VO2: 9',
        'power': 'Z2: 65\u201370% | Tempo: 78\u201385% | G-Spot: 88\u201392% | Threshold: 95\u2013100% | VO2: 110\u2013115% FTP',
    },
    'Descending VO2 Pyramid': {
        'duration': '55min',
        'summary': '5-4-3-2-1 minute intervals at ascending power \u2014 a VO2 pyramid that gets shorter and harder.',
        'viz': [
            {"z":"z2","w":14,"h":45,"l":"WU 10m"},
            {"z":"z5","w":12,"h":80,"l":"5m"},
            {"z":"z1","w":6,"h":28,"l":"4m"},
            {"z":"z5","w":10,"h":84,"l":"4m"},
            {"z":"z1","w":5,"h":28,"l":"3m"},
            {"z":"z5","w":8,"h":88,"l":"3m"},
            {"z":"z1","w":5,"h":28,"l":"2m"},
            {"z":"z5","w":6,"h":92,"l":"2m"},
            {"z":"z1","w":4,"h":28,"l":"1m"},
            {"z":"z6","w":4,"h":95,"l":"1m"},
            {"z":"z2","w":8,"h":40,"l":"CD"},
        ],
        'structure': '10min warm-up \u2192 5min @ 108% \u2192 4min @ 112% \u2192 3min @ 116% \u2192 2min @ 120% \u2192 1min @ 130% FTP (equal rest) \u2192 cool-down',
        'execution': 'Each interval gets shorter but HARDER. The 5-minute effort is controlled. The 1-minute finale is all-out. This pyramid teaches pacing discipline \u2014 start conservative, finish violent. Recovery between efforts equals the interval just completed.',
        'cadence': '95\u2013100rpm throughout | 105rpm+ on the 1-minute finale',
        'position': 'Seated for 5-4-3 min intervals. Standing option for 2-1 min intervals.',
        'rpe': '5min: 7\u20138 | 4min: 8 | 3min: 8\u20139 | 2min: 9 | 1min: 10',
        'power': '5min: 108% | 4min: 112% | 3min: 116% | 2min: 120% | 1min: 130% FTP',
    },
    'Norwegian 4x8': {
        'duration': '1.25hr',
        'summary': '4\u00d78min at VO2max intensity \u2014 the Norwegian method pushed to aerobic ceiling.',
        'viz': [
            {"z":"z2","w":12,"h":45,"l":"WU 10m"},
            {"z":"z5","w":14,"h":80,"l":"8m"},
            {"z":"z2","w":5,"h":38,"l":"4m"},
            {"z":"z5","w":14,"h":83,"l":"8m"},
            {"z":"z2","w":5,"h":38,"l":"4m"},
            {"z":"z5","w":14,"h":86,"l":"8m"},
            {"z":"z2","w":5,"h":38,"l":"4m"},
            {"z":"z5","w":14,"h":88,"l":"8m"},
            {"z":"z2","w":10,"h":40,"l":"CD"},
        ],
        'structure': '10min warm-up \u2192 4\u00d78min @ 106\u2013112% FTP / 4min recovery \u2192 cool-down',
        'execution': 'Longer VO2 intervals demand pacing. Don\u2019t start at 120% and crater at minute 4. Hold steady at your 8-minute maximum sustainable intensity. Breathing should be maximal but controlled. If you can\u2019t finish set 4, your target was too high.',
        'cadence': '95\u2013105rpm throughout intervals',
        'position': 'Seated in drops. Aero position for final 2 minutes of each set if possible.',
        'rpe': 'Sets 1\u20132: 8 | Sets 3\u20134: 9',
        'power': 'Intervals: 106\u2013112% FTP | Recovery: 55\u201360% FTP',
    },
    'Multi-Hour Z2': {
        'duration': '4hr',
        'summary': 'The long ride. 4 hours of pure Zone 2 \u2014 massive aerobic volume for ultra-distance preparation.',
        'viz': [
            {"z":"z2","w":8,"h":46,"l":"WU"},
            {"z":"z2","w":78,"h":52,"l":"Z2 Steady 3.5hr"},
            {"z":"z2","w":8,"h":42,"l":"CD"},
        ],
        'structure': '15min progressive warm-up \u2192 3.5hr steady Zone 2 \u2192 15min cool-down',
        'execution': 'This is the big one. Four hours in the saddle. Perfectly steady Z2 \u2014 no caf\u00e9 stops, no coasting downhill, no surges. Practice race-day nutrition (80g carbs/hr). Alternate positions every 30 minutes. This ride builds the aerobic capacity that makes everything else possible.',
        'cadence': '80\u201390rpm \u2014 find your rhythm and lock it in for 4 hours',
        'position': 'Rotate every 30min: hoods \u2192 drops \u2192 tops \u2192 aero. Build position endurance.',
        'rpe': '3\u20134 throughout \u2014 if it drifts above 5, reduce power immediately',
        'power': '65\u201370% FTP \u2014 if heart rate creeps up after hour 3, drop to 60\u201365%',
    },
    'Back-to-Back Long': {
        'duration': '2.5hr + 2hr',
        'summary': 'Saturday long ride, Sunday medium ride \u2014 back-to-back volume that mimics multi-day fatigue.',
        'viz': [
            {"z":"z2","w":40,"h":52,"l":"SAT: Z2 2.5hr"},
            {"z":"z1","w":6,"h":25,"l":"SLEEP"},
            {"z":"z2","w":35,"h":48,"l":"SUN: Z2 2hr"},
            {"z":"z2","w":8,"h":42,"l":"CD"},
        ],
        'structure': 'Saturday: 2.5hr Zone 2 | Sunday: 2hr Zone 2 with 3\u00d75min tempo inserts',
        'execution': 'Saturday loads the fatigue. Sunday tests your ability to ride steady on tired legs. The Sunday tempo inserts at minutes 45, 75, and 105 simulate the surges you\u2019ll face late in a race when your legs are already cooked. This is durability training.',
        'cadence': 'Saturday: 85\u201390rpm | Sunday: 85\u201390rpm, 90\u201395rpm on tempo inserts',
        'position': 'Both days: rotate positions. Sunday tempo inserts in drops.',
        'rpe': 'Saturday: 3\u20134 | Sunday Z2: 4\u20135 | Sunday tempo: 5\u20136',
        'power': 'Both: 65\u201370% FTP | Sunday tempo: 76\u201382% FTP',
    },
    'Variable Pace Chaos': {
        'duration': '1.25hr',
        'summary': 'Unpredictable power changes \u2014 no pattern, no rhythm, pure gravel race simulation.',
        'viz': [
            {"z":"z2","w":12,"h":45,"l":"WU 10m"},
            {"z":"z3","w":5,"h":55,"l":"2m"},
            {"z":"z5","w":3,"h":82,"l":"30s"},
            {"z":"z4","w":8,"h":68,"l":"3m"},
            {"z":"z2","w":5,"h":42,"l":"90s"},
            {"z":"z5","w":4,"h":85,"l":"1m"},
            {"z":"z3","w":6,"h":58,"l":"2m"},
            {"z":"z6","w":3,"h":92,"l":"20s"},
            {"z":"z4","w":7,"h":70,"l":"3m"},
            {"z":"z2","w":4,"h":42,"l":"1m"},
            {"z":"z5","w":4,"h":88,"l":"1m"},
            {"z":"z3","w":8,"h":55,"l":"3m"},
            {"z":"z4","w":6,"h":65,"l":"2m"},
            {"z":"z2","w":8,"h":40,"l":"CD"},
        ],
        'structure': '10min warm-up \u2192 20min chaos block: random 30sec\u20133min efforts @ 85\u2013130% FTP \u2192 5min recovery \u2192 repeat \u2192 cool-down',
        'execution': 'There is no pattern. That\u2019s the point. Power jumps randomly between zones \u2014 like a gravel race where terrain, wind, and competitors dictate your effort. Don\u2019t anticipate. React. Recover when you can. Suffer when you must. This workout teaches metabolic flexibility.',
        'cadence': 'Variable \u2014 match the effort. 80rpm on tempo, 100rpm on VO2, 120rpm on sprints.',
        'position': 'Change constantly. That\u2019s the chaos.',
        'rpe': 'Varies wildly: 4\u201310 within a single block',
        'power': 'Range: 85\u2013130% FTP | No two minutes at the same power',
    },
    'Sector Simulation': {
        'duration': '1.5hr',
        'summary': 'Timed race sectors with transitions \u2014 practice racing in segments, not just riding.',
        'viz': [
            {"z":"z2","w":12,"h":45,"l":"WU 10m"},
            {"z":"z4","w":14,"h":70,"l":"SECTOR 1 12m"},
            {"z":"z2","w":5,"h":38,"l":"TRANSIT"},
            {"z":"z5","w":8,"h":82,"l":"SECTOR 2 6m"},
            {"z":"z2","w":5,"h":38,"l":"TRANSIT"},
            {"z":"z4","w":14,"h":72,"l":"SECTOR 3 12m"},
            {"z":"z2","w":5,"h":38,"l":"TRANSIT"},
            {"z":"z5","w":8,"h":85,"l":"SECTOR 4 6m"},
            {"z":"z2","w":5,"h":38,"l":"TRANSIT"},
            {"z":"z4","w":10,"h":74,"l":"FINAL 8m"},
            {"z":"z2","w":8,"h":40,"l":"CD"},
        ],
        'structure': '10min warm-up \u2192 5 sectors (12-6-12-6-8min) at race pace / 4min transit between \u2192 cool-down',
        'execution': 'Each sector is a race within the race. Sector 1: settle into race pace. Sector 2: short, hard \u2014 a hill or technical section. Sector 3: sustained power. Sector 4: another hard punch. Final sector: everything you have left. The transits are active recovery \u2014 drink, eat, prepare for the next sector.',
        'cadence': 'Sectors: 88\u201395rpm | Transits: 80\u201385rpm (easy spin)',
        'position': 'Race position on sectors. Sit up and eat during transits.',
        'rpe': 'Long sectors: 7\u20138 | Short sectors: 8\u20139 | Transits: 3',
        'power': 'Long sectors: 90\u201395% FTP | Short sectors: 105\u2013110% FTP | Transits: 55% FTP',
    },
    'Threshold Ramps': {
        'duration': '1hr',
        'summary': 'Progressive threshold ramps \u2014 start below, finish above. Teaches threshold precision.',
        'viz': [
            {"z":"z2","w":12,"h":45,"l":"WU 10m"},
            {"z":"z3","w":6,"h":58,"l":"88%"},
            {"z":"z4","w":6,"h":65,"l":"92%"},
            {"z":"z4","w":6,"h":70,"l":"96%"},
            {"z":"z4","w":6,"h":75,"l":"100%"},
            {"z":"z2","w":6,"h":38,"l":"5m"},
            {"z":"z3","w":6,"h":58,"l":"88%"},
            {"z":"z4","w":6,"h":65,"l":"92%"},
            {"z":"z4","w":6,"h":70,"l":"96%"},
            {"z":"z4","w":6,"h":75,"l":"100%"},
            {"z":"z5","w":4,"h":82,"l":"104%"},
            {"z":"z2","w":8,"h":40,"l":"CD"},
        ],
        'structure': '10min warm-up \u2192 Ramp 1: 4\u00d74min @ 88\u2192100% FTP \u2192 5min rest \u2192 Ramp 2: 5\u00d74min @ 88\u2192104% \u2192 cool-down',
        'execution': 'Start easy, finish hard. The ramp teaches you where your threshold REALLY is \u2014 the point where controlled becomes desperate. The second ramp pushes one step further. If you survive the 104% block, your FTP might be higher than you think.',
        'cadence': '88\u201392rpm throughout \u2014 steady, no changes as power rises',
        'position': 'Seated on hoods. Switch to drops above 96%.',
        'rpe': '88%: 5\u20136 | 92%: 6\u20137 | 96%: 7\u20138 | 100%: 8 | 104%: 9',
        'power': 'Ramp: 88% \u2192 92% \u2192 96% \u2192 100% \u2192 104% FTP in 4min steps',
    },
    'Descending Threshold': {
        'duration': '1hr',
        'summary': '20-15-10-5 minute threshold blocks with descending duration \u2014 intensity through fatigue.',
        'viz': [
            {"z":"z2","w":10,"h":45,"l":"WU"},
            {"z":"z4","w":24,"h":72,"l":"20m FTP"},
            {"z":"z2","w":5,"h":38,"l":"5m"},
            {"z":"z4","w":18,"h":74,"l":"15m FTP"},
            {"z":"z2","w":5,"h":38,"l":"4m"},
            {"z":"z4","w":12,"h":76,"l":"10m FTP"},
            {"z":"z2","w":4,"h":38,"l":"3m"},
            {"z":"z4","w":8,"h":78,"l":"5m FTP"},
            {"z":"z2","w":8,"h":40,"l":"CD"},
        ],
        'structure': '10min warm-up \u2192 20min @ 95% \u2192 15min @ 97% \u2192 10min @ 100% \u2192 5min @ 103% FTP (decreasing rest) \u2192 cool-down',
        'execution': 'The intervals get shorter but harder. By the 5-minute block, you\u2019re above FTP on tired legs \u2014 this is the finish-line effort. The decreasing rest (5-4-3 min) compounds the fatigue. If you can hold the 5-minute block, you\u2019re race-ready.',
        'cadence': '88\u201395rpm throughout',
        'position': 'Seated. Drops for the final 10min and 5min blocks.',
        'rpe': '20min: 7 | 15min: 7\u20138 | 10min: 8 | 5min: 9',
        'power': '20min: 95% | 15min: 97% | 10min: 100% | 5min: 103% FTP',
    },
    'G-Spot Extended': {
        'duration': '1.75hr',
        'summary': '3\u00d715min at 88\u201392% FTP \u2014 extended G-Spot for deep muscular endurance.',
        'viz': [
            {"z":"z2","w":10,"h":45,"l":"WU 10m"},
            {"z":"z3","w":5,"h":55,"l":"5m"},
            {"z":"z4","w":18,"h":68,"l":"15m G-Spot"},
            {"z":"z2","w":5,"h":38,"l":"5m"},
            {"z":"z4","w":18,"h":70,"l":"15m G-Spot"},
            {"z":"z2","w":5,"h":38,"l":"5m"},
            {"z":"z4","w":18,"h":72,"l":"15m G-Spot"},
            {"z":"z3","w":5,"h":52,"l":"5m"},
            {"z":"z2","w":8,"h":40,"l":"CD"},
        ],
        'structure': '10min warm-up \u2192 5min tempo ramp \u2192 3\u00d715min @ 88\u201392% FTP / 5min recovery \u2192 5min tempo \u2192 cool-down',
        'execution': '45 total minutes in the G-Spot zone. This is the workhorse session for gravel racers who need to hold high power for hours. The third set is where the real adaptation happens \u2014 maintaining form and power when everything wants to quit.',
        'cadence': '85\u201395rpm throughout \u2014 no grinding, no spinning',
        'position': 'Race position. Practice staying in drops for the full 15 minutes.',
        'rpe': 'Set 1: 6 | Set 2: 7 | Set 3: 7\u20138',
        'power': 'G-Spot: 88\u201392% FTP | Tempo ramp: 76\u201385% | Recovery: 55% FTP',
    },
    'Criss-Cross': {
        'duration': '1.25hr',
        'summary': 'Alternating between G-Spot and tempo in 2-minute blocks \u2014 relentless oscillation.',
        'viz': [
            {"z":"z2","w":12,"h":45,"l":"WU 10m"},
            {"z":"z4","w":6,"h":68,"l":"2m G"},
            {"z":"z3","w":6,"h":55,"l":"2m T"},
            {"z":"z4","w":6,"h":70,"l":"2m G"},
            {"z":"z3","w":6,"h":55,"l":"2m T"},
            {"z":"z4","w":6,"h":72,"l":"2m G"},
            {"z":"z3","w":6,"h":55,"l":"2m T"},
            {"z":"z2","w":5,"h":38,"l":"5m"},
            {"z":"z4","w":6,"h":70,"l":"SET 2"},
            {"z":"z3","w":6,"h":55,"l":""},
            {"z":"z4","w":6,"h":72,"l":""},
            {"z":"z3","w":6,"h":55,"l":""},
            {"z":"z4","w":6,"h":74,"l":""},
            {"z":"z2","w":8,"h":40,"l":"CD"},
        ],
        'structure': '10min warm-up \u2192 2 sets of 6\u00d72min alternating G-Spot (90%)/Tempo (80%) / 5min recovery \u2192 cool-down',
        'execution': 'No rest. Just oscillation. 2 minutes hard, 2 minutes moderate, repeat. The tempo blocks aren\u2019t recovery \u2014 they\u2019re active maintenance. Your body never fully recovers, just like mid-race gravel where terrain constantly shifts the effort.',
        'cadence': 'G-Spot: 90rpm | Tempo: 85rpm \u2014 rhythm changes every 2 minutes',
        'position': 'G-Spot: drops | Tempo: hoods. Practice transitions.',
        'rpe': 'G-Spot: 6\u20137 | Tempo: 5\u20136 | The cumulative effect hits by set 2',
        'power': 'G-Spot: 88\u201392% FTP | Tempo: 78\u201382% FTP | Recovery: 55% FTP',
    },
    'Variable Grade Simulation': {
        'duration': '1.25hr',
        'summary': 'Simulated climb with grade changes every 2 minutes \u2014 builds pacing for real-world climbs.',
        'viz': [
            {"z":"z2","w":12,"h":45,"l":"WU 10m"},
            {"z":"z3","w":6,"h":58,"l":"4%"},
            {"z":"z4","w":5,"h":70,"l":"8%"},
            {"z":"z3","w":6,"h":55,"l":"3%"},
            {"z":"z4","w":6,"h":75,"l":"10%"},
            {"z":"z3","w":5,"h":52,"l":"2%"},
            {"z":"z5","w":4,"h":82,"l":"15%"},
            {"z":"z2","w":5,"h":38,"l":"5m"},
            {"z":"z3","w":6,"h":58,"l":"4%"},
            {"z":"z4","w":6,"h":72,"l":"8%"},
            {"z":"z5","w":5,"h":80,"l":"12%"},
            {"z":"z3","w":5,"h":55,"l":"3%"},
            {"z":"z4","w":6,"h":78,"l":"10%"},
            {"z":"z2","w":8,"h":40,"l":"CD"},
        ],
        'structure': '10min warm-up \u2192 2 sets of simulated variable-grade climb (2min blocks @ 75\u2013110% FTP matching grade) / 5min recovery \u2192 cool-down',
        'execution': 'Imagine a real climb with constantly changing gradient. Power adjusts every 2 minutes \u2014 from 4% grade (tempo) to 15% grade (above threshold). The key is smooth transitions: don\u2019t surge when grade increases, don\u2019t coast when it eases.',
        'cadence': 'Low grade: 85\u201390rpm | Mid grade: 75\u201385rpm | Steep: 60\u201370rpm',
        'position': 'Low grade: seated hoods | Steep: standing or low-cadence seated',
        'rpe': 'Flat: 5 | Moderate: 7 | Steep: 8\u20139',
        'power': 'Maps to gradient: 4%=78% | 8%=92% | 10%=98% | 12%=105% | 15%=110% FTP',
    },
    'Ladder Over-Unders': {
        'duration': '1.1hr',
        'summary': 'Over-unders with increasing over-duration \u2014 the ladder adds progressive stress.',
        'viz': [
            {"z":"z2","w":12,"h":45,"l":"WU 10m"},
            {"z":"z4","w":8,"h":64,"l":"3m U"},
            {"z":"z5","w":3,"h":82,"l":"30s O"},
            {"z":"z4","w":8,"h":64,"l":"3m U"},
            {"z":"z5","w":4,"h":84,"l":"45s O"},
            {"z":"z4","w":8,"h":64,"l":"3m U"},
            {"z":"z5","w":5,"h":86,"l":"60s O"},
            {"z":"z4","w":8,"h":64,"l":"3m U"},
            {"z":"z5","w":6,"h":88,"l":"75s O"},
            {"z":"z4","w":8,"h":64,"l":"3m U"},
            {"z":"z5","w":7,"h":90,"l":"90s O"},
            {"z":"z2","w":8,"h":40,"l":"CD"},
        ],
        'structure': '10min warm-up \u2192 5\u00d7(3min under @ 90% + ladder over @ 106%: 30s, 45s, 60s, 75s, 90s) \u2192 cool-down',
        'execution': 'Same under, increasing over. Each rung of the ladder demands more time above threshold. By the 90-second over, your lactate is screaming \u2014 and you\u2019re still clearing it at 90% FTP. This builds the lactate tolerance that wins races.',
        'cadence': 'Unders: 90rpm | Overs: 95\u2013100rpm',
        'position': 'Seated throughout. Hands on drops during overs.',
        'rpe': 'Unders: 7 | 30s over: 8 | 90s over: 9\u201310',
        'power': 'Unders: 88\u201392% FTP | Overs: 104\u2013108% FTP',
    },
    'Terrain Microbursts': {
        'duration': '50min',
        'summary': '15-second microbursts every 45 seconds \u2014 the relentless terrain-driven surges of gravel.',
        'viz': [
            {"z":"z2","w":16,"h":45,"l":"WU 10m"},
            {"z":"z6","w":3,"h":90,"l":"15s"},{"z":"z2","w":4,"h":42,"l":"45s"},
            {"z":"z6","w":3,"h":90,"l":"15s"},{"z":"z2","w":4,"h":42,"l":"45s"},
            {"z":"z6","w":3,"h":90,"l":"15s"},{"z":"z2","w":4,"h":42,"l":"45s"},
            {"z":"z6","w":3,"h":90,"l":"15s"},{"z":"z2","w":4,"h":42,"l":"45s"},
            {"z":"z6","w":3,"h":90,"l":"15s"},{"z":"z2","w":4,"h":42,"l":"45s"},
            {"z":"z6","w":3,"h":90,"l":"15s"},{"z":"z2","w":4,"h":42,"l":"45s"},
            {"z":"z6","w":3,"h":90,"l":"15s"},{"z":"z2","w":4,"h":42,"l":"45s"},
            {"z":"z6","w":3,"h":90,"l":"15s"},{"z":"z2","w":4,"h":42,"l":"45s"},
            {"z":"z2","w":10,"h":40,"l":"CD"},
        ],
        'structure': '10min warm-up \u2192 2 sets of 8\u00d7(15sec @ 150% FTP / 45sec @ 65% FTP) / 5min between sets \u2192 cool-down',
        'execution': 'Every 60 seconds, EXPLODE. 15 seconds of maximum power \u2014 like hitting a rock garden, a short kicker, or responding to an attack. Then recover just enough to do it again. And again. This is what technical gravel terrain actually feels like: relentless microbursts with incomplete recovery.',
        'cadence': 'Bursts: 100\u2013130rpm (explosive) | Recovery: 85\u201390rpm',
        'position': 'Standing for every burst. Seated for recovery.',
        'rpe': 'Bursts: 9\u201310 | Recovery: 3\u20134 | Cumulative: devastating',
        'power': 'Bursts: 140\u2013160% FTP | Recovery: 60\u201365% FTP',
    },
    'Terrain Simulation Z2': {
        'duration': '2hr',
        'summary': 'Zone 2 with rolling terrain simulation \u2014 undulating power that builds fat oxidation.',
        'viz': [
            {"z":"z2","w":10,"h":45,"l":"WU"},
            {"z":"z2","w":8,"h":55,"l":"RISE"},
            {"z":"z2","w":10,"h":45,"l":"FLAT"},
            {"z":"z2","w":8,"h":55,"l":"RISE"},
            {"z":"z2","w":10,"h":42,"l":"VALLEY"},
            {"z":"z2","w":8,"h":55,"l":"RISE"},
            {"z":"z2","w":10,"h":45,"l":"FLAT"},
            {"z":"z2","w":8,"h":55,"l":"RISE"},
            {"z":"z2","w":10,"h":42,"l":"VALLEY"},
            {"z":"z2","w":8,"h":55,"l":"RISE"},
            {"z":"z2","w":8,"h":42,"l":"CD"},
        ],
        'structure': '10min warm-up \u2192 1.75hr alternating 4min @ 72\u201378% FTP (rises) and 6min @ 62\u201368% FTP (valleys) \u2192 cool-down',
        'execution': 'Stay in Zone 2 the entire time, but undulate your power to simulate rolling terrain. The rises push the top of Z2; the valleys ease off. This builds terrain-responsive pacing without leaving the aerobic zone. Your body learns to modulate power without thinking.',
        'cadence': 'Rises: 80\u201385rpm | Valleys: 88\u201392rpm',
        'position': 'Alternate: hoods on rises, drops on flats. Build position endurance.',
        'rpe': '3\u20134 throughout \u2014 never hard, but never mindless',
        'power': 'Rises: 72\u201378% FTP | Valleys: 62\u201368% FTP | All within Zone 2',
    },
    'W-Prime Depletion': {
        'duration': '1hr',
        'summary': 'Repeated efforts that systematically drain your anaerobic battery \u2014 then test what\u2019s left.',
        'viz': [
            {"z":"z2","w":12,"h":45,"l":"WU 10m"},
            {"z":"z5","w":8,"h":82,"l":"3m"},
            {"z":"z1","w":5,"h":28,"l":"3m"},
            {"z":"z5","w":8,"h":84,"l":"3m"},
            {"z":"z1","w":5,"h":28,"l":"3m"},
            {"z":"z5","w":8,"h":86,"l":"3m"},
            {"z":"z1","w":5,"h":28,"l":"3m"},
            {"z":"z5","w":8,"h":88,"l":"3m"},
            {"z":"z1","w":5,"h":28,"l":"2m"},
            {"z":"z5","w":8,"h":90,"l":"3m ALL OUT"},
            {"z":"z2","w":8,"h":40,"l":"CD"},
        ],
        'structure': '10min warm-up \u2192 5\u00d73min @ 108\u2013115% FTP with DECREASING recovery (3-3-3-2-0min) \u2192 cool-down',
        'execution': 'Each effort chips away at your W\u2019 (anaerobic work capacity). Recovery gets shorter \u2014 by rep 5, there\u2019s no rest at all. The final effort with a depleted W\u2019 is the moment of truth. Can you still produce power when the tank is empty? That\u2019s what decides gravel races.',
        'cadence': '95\u2013100rpm throughout \u2014 spin, don\u2019t mash when depleted',
        'position': 'Seated for reps 1\u20133. Standing option for reps 4\u20135 when desperate.',
        'rpe': 'Rep 1: 7\u20138 | Rep 3: 8\u20139 | Rep 5: 10 (empty tank effort)',
        'power': 'Reps 1\u20134: 108\u2013112% FTP | Rep 5: all-out (target 115%+ FTP)',
    },
    '90sec Repeats': {
        'duration': '50min',
        'summary': '90-second anaerobic repeats \u2014 the sweet spot between sprint and sustained suffering.',
        'viz': [
            {"z":"z2","w":14,"h":45,"l":"WU 10m"},
            {"z":"z5","w":6,"h":88,"l":"90s"},{"z":"z1","w":6,"h":28,"l":"3m"},
            {"z":"z5","w":6,"h":90,"l":"90s"},{"z":"z1","w":6,"h":28,"l":"3m"},
            {"z":"z5","w":6,"h":92,"l":"90s"},{"z":"z1","w":6,"h":28,"l":"3m"},
            {"z":"z5","w":6,"h":93,"l":"90s"},{"z":"z1","w":6,"h":28,"l":"3m"},
            {"z":"z5","w":6,"h":95,"l":"90s"},{"z":"z1","w":6,"h":28,"l":"3m"},
            {"z":"z5","w":6,"h":95,"l":"90s"},
            {"z":"z2","w":8,"h":40,"l":"CD"},
        ],
        'structure': '10min warm-up \u2192 6\u00d790sec @ 120\u2013130% FTP / 3min recovery \u2192 cool-down',
        'execution': '90 seconds is long enough to hurt, short enough to survive. Pure anaerobic capacity work. Each rep should feel like a 2-minute climb where you\u2019re fighting to hold the wheel ahead of you. Hold form \u2014 when your upper body starts flailing, the power is going to the wrong places.',
        'cadence': '95\u2013105rpm \u2014 high cadence reduces muscular strain',
        'position': 'Seated for first 60s. Standing for final 30s if needed.',
        'rpe': '9 across all reps \u2014 consistently near-maximal',
        'power': 'Reps: 120\u2013130% FTP | Recovery: 50% FTP',
    },
    'Sprint Buildups': {
        'duration': '45min',
        'summary': 'Progressive sprint buildups \u2014 from moderate to maximum over 20 seconds.',
        'viz': [
            {"z":"z2","w":18,"h":45,"l":"WU 12m"},
            {"z":"z3","w":3,"h":55,"l":""},{"z":"z5","w":3,"h":78,"l":""},{"z":"z6","w":3,"h":95,"l":"MAX"},
            {"z":"z1","w":8,"h":28,"l":"3m"},
            {"z":"z3","w":3,"h":55,"l":""},{"z":"z5","w":3,"h":80,"l":""},{"z":"z6","w":3,"h":95,"l":"MAX"},
            {"z":"z1","w":8,"h":28,"l":"3m"},
            {"z":"z3","w":3,"h":55,"l":""},{"z":"z5","w":3,"h":82,"l":""},{"z":"z6","w":3,"h":95,"l":"MAX"},
            {"z":"z1","w":8,"h":28,"l":"3m"},
            {"z":"z3","w":3,"h":55,"l":""},{"z":"z5","w":3,"h":84,"l":""},{"z":"z6","w":3,"h":95,"l":"MAX"},
            {"z":"z2","w":12,"h":40,"l":"CD"},
        ],
        'structure': '12min warm-up \u2192 4\u00d720sec buildups (moderate \u2192 hard \u2192 all-out over 20sec) / 3min recovery \u2192 cool-down',
        'execution': 'Each buildup starts moderate and finishes at absolute maximum. Don\u2019t go all-out from the start \u2014 the buildup teaches neuromuscular recruitment patterns. By the final 5 seconds, you should be producing peak power. Full recovery between efforts \u2014 this is quality, not fatigue work.',
        'cadence': 'Start: 90rpm | Build to: 120\u2013140rpm by the end of each sprint',
        'position': 'Start seated, transition to standing as power builds. Full sprint position at peak.',
        'rpe': 'Start of each buildup: 5 | Peak: 10',
        'power': 'Build: 100% \u2192 150% \u2192 200%+ FTP over 20 seconds | Recovery: 45\u201350% FTP',
    },
    'Double Threshold': {
        'duration': '1.5hr',
        'summary': 'Two threshold sessions separated by Z2 \u2014 the Norwegian double-session in one ride.',
        'viz': [
            {"z":"z2","w":10,"h":45,"l":"WU"},
            {"z":"z4","w":14,"h":72,"l":"8m FTP"},
            {"z":"z2","w":4,"h":38,"l":"4m"},
            {"z":"z4","w":14,"h":74,"l":"8m FTP"},
            {"z":"z2","w":14,"h":48,"l":"Z2 20m"},
            {"z":"z4","w":14,"h":72,"l":"8m FTP"},
            {"z":"z2","w":4,"h":38,"l":"4m"},
            {"z":"z4","w":14,"h":76,"l":"8m FTP"},
            {"z":"z2","w":8,"h":40,"l":"CD"},
        ],
        'structure': '10min warm-up \u2192 2\u00d78min @ 92\u201395% FTP \u2192 20min Z2 \u2192 2\u00d78min @ 92\u201395% FTP \u2192 cool-down',
        'execution': 'The Z2 middle block is NOT recovery \u2014 it\u2019s an aerobic buffer that simulates the pattern of real racing. The second pair of threshold intervals on partially fatigued legs is where the magic happens. This builds lactate clearance capacity more effectively than a single continuous block.',
        'cadence': 'Threshold: 88\u201395rpm | Z2: 85\u201390rpm',
        'position': 'Threshold: drops, race position | Z2: hoods, relaxed',
        'rpe': 'First pair: 7\u20138 | Z2: 3\u20134 | Second pair: 8\u20139',
        'power': 'Threshold: 92\u201395% FTP | Z2 block: 65\u201370% FTP | Recovery: 55% FTP',
    },
    'Force Repeats': {
        'duration': '55min',
        'summary': 'Short, maximal-force efforts at very low cadence \u2014 pure neuromuscular strength.',
        'viz': [
            {"z":"z2","w":16,"h":45,"l":"WU 12m"},
            {"z":"z4","w":6,"h":65,"l":"2m 50rpm"},
            {"z":"z2","w":6,"h":40,"l":"3m 90rpm"},
            {"z":"z4","w":6,"h":68,"l":"2m 50rpm"},
            {"z":"z2","w":6,"h":40,"l":"3m 90rpm"},
            {"z":"z4","w":6,"h":70,"l":"2m 50rpm"},
            {"z":"z2","w":6,"h":40,"l":"3m 90rpm"},
            {"z":"z4","w":6,"h":72,"l":"2m 50rpm"},
            {"z":"z2","w":6,"h":40,"l":"3m 90rpm"},
            {"z":"z4","w":6,"h":74,"l":"2m 50rpm"},
            {"z":"z2","w":6,"h":40,"l":"3m 90rpm"},
            {"z":"z4","w":6,"h":76,"l":"2m 50rpm"},
            {"z":"z2","w":10,"h":40,"l":"CD"},
        ],
        'structure': '12min warm-up \u2192 6\u00d72min @ 85\u201395% FTP at 45\u201355rpm / 3min recovery at 90rpm \u2192 cool-down',
        'execution': 'Big gear. Low cadence. Maximum force per pedal stroke. This is strength training on the bike. Keep your core engaged and upper body still \u2014 all force through the pedals. If your knees protest, reduce the gear by one. Recovery spins at normal cadence flush the muscular fatigue.',
        'cadence': 'Efforts: 45\u201355rpm (force) | Recovery: 90rpm (flush)',
        'position': 'Seated, hands on hoods, core braced. No rocking, no pulling on bars.',
        'rpe': '7\u20138 \u2014 muscularly hard, cardiovascularly moderate',
        'power': 'Efforts: 85\u201395% FTP | Recovery: 55% FTP',
    },
    'Cadence Pyramids': {
        'duration': '50min',
        'summary': 'Full cadence pyramid from 70rpm to 130rpm and back \u2014 builds complete pedaling range.',
        'viz': [
            {"z":"z2","w":14,"h":45,"l":"WU 10m"},
            {"z":"z2","w":6,"h":42,"l":"70rpm"},
            {"z":"z2","w":6,"h":48,"l":"80rpm"},
            {"z":"z2","w":6,"h":52,"l":"90rpm"},
            {"z":"z2","w":6,"h":56,"l":"100rpm"},
            {"z":"z2","w":6,"h":60,"l":"110rpm"},
            {"z":"z2","w":6,"h":64,"l":"120rpm"},
            {"z":"z2","w":6,"h":68,"l":"130rpm"},
            {"z":"z2","w":6,"h":64,"l":"120rpm"},
            {"z":"z2","w":6,"h":60,"l":"110rpm"},
            {"z":"z2","w":6,"h":56,"l":"100rpm"},
            {"z":"z2","w":6,"h":52,"l":"90rpm"},
            {"z":"z2","w":6,"h":48,"l":"80rpm"},
            {"z":"z2","w":6,"h":42,"l":"70rpm"},
            {"z":"z2","w":8,"h":40,"l":"CD"},
        ],
        'structure': '10min warm-up \u2192 Pyramid: 2min each at 70\u219280\u219290\u2192100\u2192110\u2192120\u2192130\u2192120\u2192...\u219270rpm \u2192 cool-down',
        'execution': 'Same power throughout \u2014 only cadence changes. The low end (70rpm) is muscular strength. The high end (130rpm) is neuromuscular speed. The transition zones are where most people are inefficient. This pyramid fills those gaps.',
        'cadence': '70rpm \u2192 130rpm \u2192 70rpm in 10rpm steps, 2min each',
        'position': 'Seated throughout. Zero upper-body movement at all cadences.',
        'rpe': 'Low cadence: 5 (muscular) | Mid: 3 | High: 5 (coordination)',
        'power': '65\u201375% FTP constant \u2014 power does not change, only cadence',
    },
    'Endurance with Spikes': {
        'duration': '1.5hr',
        'summary': 'Long Z2 ride peppered with random high-intensity spikes \u2014 endurance meets unpredictability.',
        'viz': [
            {"z":"z2","w":12,"h":48,"l":"WU"},
            {"z":"z2","w":10,"h":50,"l":"Z2"},
            {"z":"z5","w":3,"h":85,"l":"30s"},
            {"z":"z2","w":12,"h":50,"l":"Z2"},
            {"z":"z6","w":2,"h":92,"l":"15s"},
            {"z":"z2","w":14,"h":50,"l":"Z2"},
            {"z":"z5","w":4,"h":82,"l":"1m"},
            {"z":"z2","w":10,"h":50,"l":"Z2"},
            {"z":"z6","w":2,"h":95,"l":"20s"},
            {"z":"z2","w":12,"h":50,"l":"Z2"},
            {"z":"z5","w":3,"h":85,"l":"30s"},
            {"z":"z2","w":8,"h":42,"l":"CD"},
        ],
        'structure': '10min warm-up \u2192 75min Zone 2 with 5\u20136 random spikes (15\u201360sec @ 120\u2013150% FTP) scattered throughout \u2192 cool-down',
        'execution': 'Mostly Zone 2, with occasional violence. The spikes simulate race moments \u2014 a sudden climb, an attack, a technical section that demands a burst. Return to Z2 immediately after each spike. The aerobic system learns to absorb these disruptions without derailing.',
        'cadence': 'Z2: 85\u201390rpm | Spikes: 100\u2013120rpm (explosive)',
        'position': 'Z2: comfortable, rotating | Spikes: race position, aggressive',
        'rpe': 'Z2: 3\u20134 | Spikes: 8\u201310 | Overall: mostly easy with moments of violence',
        'power': 'Z2: 65\u201370% FTP | Spikes: 120\u2013150% FTP',
    },
    'Extended Tempo': {
        'duration': '1.5hr',
        'summary': '45 minutes of continuous tempo \u2014 the longest sustained effort below threshold.',
        'viz': [
            {"z":"z2","w":12,"h":45,"l":"WU 10m"},
            {"z":"z3","w":5,"h":55,"l":"RAMP"},
            {"z":"z3","w":52,"h":62,"l":"TEMPO 45min"},
            {"z":"z3","w":5,"h":55,"l":"RAMP DOWN"},
            {"z":"z2","w":10,"h":40,"l":"CD"},
        ],
        'structure': '10min warm-up \u2192 5min ramp to tempo \u2192 45min @ 78\u201385% FTP \u2192 5min ramp down \u2192 cool-down',
        'execution': '45 unbroken minutes at tempo. No intervals, no recovery, no escape. This builds the muscular endurance for hours of sustained gravel racing. The first 15 minutes feel easy. Minutes 30\u201345 reveal your actual tempo fitness. Hold power. Hold position. Hold focus.',
        'cadence': '85\u201395rpm throughout \u2014 metronomic consistency',
        'position': 'Race position for the full 45 minutes. Practice aero comfort.',
        'rpe': 'Minutes 1\u201315: 5 | Minutes 15\u201330: 5\u20136 | Minutes 30\u201345: 6\u20137',
        'power': 'Tempo: 78\u201385% FTP | Ramps: 70\u201378% FTP',
    },
    'LT1 Assessment': {
        'duration': '1hr',
        'summary': 'Step test to find your LT1 \u2014 the aerobic threshold that defines your endurance ceiling.',
        'viz': [
            {"z":"z2","w":14,"h":45,"l":"WU 10m"},
            {"z":"z2","w":10,"h":48,"l":"STEP 1"},
            {"z":"z2","w":10,"h":52,"l":"STEP 2"},
            {"z":"z2","w":10,"h":56,"l":"STEP 3"},
            {"z":"z3","w":10,"h":60,"l":"STEP 4"},
            {"z":"z3","w":10,"h":64,"l":"STEP 5"},
            {"z":"z3","w":10,"h":68,"l":"STEP 6"},
            {"z":"z4","w":8,"h":72,"l":"STEP 7"},
            {"z":"z2","w":10,"h":40,"l":"CD"},
        ],
        'structure': '10min warm-up \u2192 7 steps of 5min each, starting at 55% FTP and increasing by 5% per step \u2192 cool-down',
        'execution': 'This is an assessment, not a workout. Increase power by 5% FTP every 5 minutes. At each step, note your heart rate and breathing. LT1 is where breathing first shifts from nasal to mouth, or where heart rate-to-power ratio breaks from linear. Once identified, LT1 becomes your endurance ceiling for all Z2 work.',
        'cadence': '90rpm throughout all steps \u2014 cadence must stay constant',
        'position': 'Seated, hoods. Don\u2019t change position between steps \u2014 it affects heart rate.',
        'rpe': 'Steps 1\u20133: 2\u20133 | Step 4\u20135: 4\u20135 | Step 6\u20137: 6\u20137',
        'power': 'Steps: 55% \u2192 60% \u2192 65% \u2192 70% \u2192 75% \u2192 80% \u2192 85% FTP',
    },
    'Active Recovery': {
        'duration': '30min',
        'summary': 'The gentlest ride possible \u2014 active recovery to flush fatigue between hard sessions.',
        'viz': [
            {"z":"z1","w":20,"h":32,"l":"Easy 5m"},
            {"z":"z1","w":55,"h":36,"l":"Recovery 20m"},
            {"z":"z1","w":20,"h":32,"l":"Easy 5m"},
        ],
        'structure': '5min easy spin \u2192 20min @ 45\u201350% FTP \u2192 5min easy spin',
        'execution': 'Easier than easy. If you\u2019re sweating, you\u2019re going too hard. This ride exists only to promote blood flow and recovery. Zero training stress. Zero Strava bragging. The discipline to ride this easy is harder than any interval session.',
        'cadence': '85\u201395rpm \u2014 light, smooth, no resistance',
        'position': 'Upright, relaxed. Hands on tops. Zero tension anywhere.',
        'rpe': '1 \u2014 easier than walking',
        'power': '45\u201350% FTP maximum \u2014 if in doubt, go easier',
    },
}

# ── Showcase eligibility rules ──
# Each workout can have constraints: min_dist, max_dist, min_climbing,
# _never_showcase (assessments/taper/recovery that don't demonstrate training).
# If ALL workouts in a category fail eligibility, the category is skipped.
SHOWCASE_ELIGIBILITY = {
    # Durability — 2hr base ride requires a race long enough to justify it
    'Tired VO2max':          {'min_dist': 60},
    'Double Day Simulation': {'min_dist': 200},   # ultra/multi-day only
    'Progressive Fatigue':   {},                   # universal

    # VO2max — irrelevant for ultra-bikepacking
    '5x3 VO2 Classic':        {'max_dist': 400},
    'Descending VO2 Pyramid': {'max_dist': 400},
    'Norwegian 4x8':          {'max_dist': 400},

    # HVLI_Extended — volume work needs distance to justify
    'HVLI Extended Z2':  {'min_dist': 80},
    'Multi-Hour Z2':     {'min_dist': 100},
    'Back-to-Back Long': {'min_dist': 120},

    # Race_Simulation — competitive race concepts, not ultra-endurance
    'Breakaway Simulation': {'max_dist': 300},
    'Variable Pace Chaos':  {'max_dist': 300},
    'Sector Simulation':    {'max_dist': 300},

    # Threshold — universal
    'Single Sustained Threshold': {},
    'Threshold Ramps':            {},
    'Descending Threshold':       {},

    # G_Spot — universal, extended version needs endurance
    'G-Spot Standard':  {},
    'G-Spot Extended':  {'min_dist': 60},
    'Criss-Cross':      {},

    # Climbing — only show if climbing demand warrants it
    'Seated/Standing Climbs':    {'min_climbing': 5},
    'Variable Grade Simulation': {'min_climbing': 5},

    # Over_Under — universal
    'Classic Over-Unders': {},
    'Ladder Over-Unders':  {},

    # Gravel_Specific — surging not relevant for ultra
    'Surge and Settle':    {'max_dist': 300},
    'Terrain Microbursts': {'max_dist': 300},

    # Endurance
    'Pre-Race Openers':    {'_never_showcase': True},   # taper, not training
    'Terrain Simulation Z2': {},                        # universal

    # Critical_Power — high-intensity, not for ultra
    'Above CP Repeats':  {'max_dist': 300},
    'W-Prime Depletion': {'max_dist': 300},

    # Anaerobic — short-race focused
    '2min Killers':  {'max_dist': 200},
    '90sec Repeats': {'max_dist': 200},

    # Sprint — competitive race context
    'Attack Repeats':  {'max_dist': 200},
    'Sprint Buildups': {'max_dist': 200},

    # Norwegian_Double — irrelevant for ultra
    'Norwegian 4x8 Classic': {'max_dist': 400},
    'Double Threshold':      {'max_dist': 400},

    # SFR/Force — universal (grinding is always relevant)
    'SFR Low Cadence': {},
    'Force Repeats':   {},

    # Cadence — universal
    'High Cadence Drills': {},
    'Cadence Pyramids':    {},

    # Blended
    'Z2 + VO2 Combo':      {'max_dist': 300},
    'Endurance with Spikes': {},

    # Tempo — universal
    'Tempo Blocks':    {},
    'Extended Tempo':  {'min_dist': 60},

    # Assessments — never showcase
    'MAF Capped Ride':  {'_never_showcase': True},
    'LT1 Assessment':   {'_never_showcase': True},

    # Recovery — never showcase
    'Easy Spin':        {'_never_showcase': True},
    'Active Recovery':  {'_never_showcase': True},
}


def _workout_eligible(name: str, distance_mi: float, demands: dict) -> bool:
    """Check if a workout passes eligibility for this race context."""
    rules = SHOWCASE_ELIGIBILITY.get(name, {})
    if rules.get('_never_showcase'):
        return False
    if 'min_dist' in rules and distance_mi < rules['min_dist']:
        return False
    if 'max_dist' in rules and distance_mi > rules['max_dist']:
        return False
    if 'min_climbing' in rules and demands.get('climbing', 0) < rules['min_climbing']:
        return False
    return True


def build_prep_strip(rd: dict) -> str:
    """Build the above-the-fold Preparation Profile strip.

    Northstar Phase 1: the full training section at [08] converted 0.5% of
    race-page visitors because it sits below 7 sections of editorial (first
    funnel report, Jun 2026). This strip surfaces the same intelligence —
    top demands, weeks-to-race, plan price — directly under the hero, and
    links down to [08] for the full profile. Renders only when the race has
    a race-pack preview (same condition as [08]); weeks/price fill in
    client-side from data-race-date so stale or past dates degrade to
    generic copy instead of a wrong price.
    """
    slug = rd['slug']
    race_name = rd['name']

    preview_path = Path(__file__).resolve().parent.parent / 'web' / 'race-packs' / f'{slug}.json'
    if not preview_path.exists():
        return ''
    try:
        with open(preview_path) as f:
            preview = json.load(f)
    except (json.JSONDecodeError, OSError):
        return ''

    demands = preview.get('demands', {})
    if not demands:
        return ''

    dim_labels = {
        'durability': 'Durability',
        'climbing': 'Climbing',
        'vo2_power': 'VO2 Power',
        'threshold': 'Threshold',
        'technical': 'Technical',
        'heat_resilience': 'Heat',
        'altitude': 'Altitude',
        'race_specificity': 'Race Specificity',
    }
    top3 = sorted(((k, v) for k, v in demands.items() if k in dim_labels),
                  key=lambda kv: kv[1], reverse=True)[:3]
    if not top3:
        return ''
    chips = '\n      '.join(
        f'<span class="gg-prep-chip">{esc(dim_labels[k])}'
        f' <strong>{esc(v)}/10</strong></span>'
        for k, v in top3)

    cd_start = upcoming_race_start(rd['vitals'].get('date_specific', ''))
    date_attr = f' data-race-date="{esc(cd_start)}"' if cd_start else ''

    plan_url = (
        endure_plan_url(rd, medium="prep-strip", campaign="endure_plan")
        or endure_signup_url(medium="prep-strip", campaign="endure_plan", race=slug)
    )
    disc = str(rd.get('discipline') or (rd.get('rating') or {}).get('discipline') or 'gravel').strip().lower() or 'gravel'

    return f'''<section id="prep-strip" class="gg-prep-strip"{date_attr} aria-label="Preparation profile summary">
    <div class="gg-prep-head">
      <span class="gg-prep-kicker">Preparation Profile</span>
      <span class="gg-prep-countdown" id="gg-prep-countdown"></span>
    </div>
    <p class="gg-prep-lede">The rating tells you what {esc(race_name)} is. This is what it takes.</p>
    <div class="gg-prep-chips">
      {chips}
    </div>
    <div class="gg-prep-actions">
      <a href="#train-for-race" class="gg-btn gg-btn--outline" data-cta="prep_profile_full">FULL PREP PROFILE &darr;</a>
      <a href="{esc(plan_url)}" class="gg-btn" data-cta="prep_strip_build" id="gg-prep-cta" data-ga="endure_plan_click" data-ga-surface="prep-strip" data-ga-race="{esc(slug)}" data-ga-discipline="{esc(disc)}">TRAIN IN ENDURE &mdash; {ENDURE_CTA_PRICE}</a>
      <a href="#prep-kit-capture" class="gg-prep-kit-link" data-cta="prep_strip_kit">Free {esc(race_name)} prep kit &rarr;</a>
    </div>
  </section>'''


def build_train_for_race(
        rd: dict, prep_kit_html: str = '', include_commerce: bool = True) -> str:
    """Build the deep-dive demand profile and capped workout previews.

    ``include_commerce=False`` retains the useful training intelligence while
    removing the configurator, plan links, and all other purchase paths.
    """
    slug = rd['slug']
    race_name = rd['name']

    # Load race-pack preview JSON. When a race has no preview JSON (or empty
    # demands/categories), still return any supplied prep_kit_html so the
    # #prep-kit-capture email capture is never silently dropped on live pages
    # (returns '' when prep_kit_html is omitted).
    preview_path = Path(__file__).resolve().parent.parent / 'web' / 'race-packs' / f'{slug}.json'
    if not preview_path.exists():
        return prep_kit_html

    try:
        with open(preview_path) as f:
            preview = json.load(f)
    except (json.JSONDecodeError, OSError):
        return prep_kit_html

    demands = preview.get('demands', {})
    top_categories = preview.get('top_categories', [])
    race_overlay = preview.get('race_overlay', {})
    distance_mi = preview.get('distance_mi', 0)

    if not demands or not top_categories:
        return prep_kit_html

    # Build demand bars (8 dimensions, each 0-10)
    dim_labels = {
        'durability': 'Durability',
        'climbing': 'Climbing',
        'vo2_power': 'VO2 Power',
        'threshold': 'Threshold',
        'technical': 'Technical',
        'heat_resilience': 'Heat',
        'altitude': 'Altitude',
        'race_specificity': 'Race Specificity',
    }
    demand_bars = []
    for dim_key in ['durability', 'climbing', 'vo2_power', 'threshold',
                     'technical', 'heat_resilience', 'altitude', 'race_specificity']:
        score = demands.get(dim_key, 0)
        label = dim_labels.get(dim_key, dim_key)
        pct = score * 10  # 0-10 -> 0-100%
        demand_bars.append(
            f'<div class="gg-pack-demand">'
            f'<span class="gg-pack-demand-label">{esc(label)}</span>'
            f'<div class="gg-pack-demand-track">'
            f'<div class="gg-pack-demand-fill" style="width:{pct}%"></div>'
            f'</div>'
            f'<span class="gg-pack-demand-score">{score}</span>'
            f'</div>'
        )
    demands_html = '\n      '.join(demand_bars)

    # Build at most 3 showcase workout cards — the indexed training guide
    # carries the full protocol library without turning this page into a manual.
    # skip categories where no workout passes eligibility.
    workout_cards = []
    card_idx = 0
    for tc in top_categories:
        if card_idx >= 3:
            break
        cat_name = tc['category'].replace('_', ' ')
        workouts_list = tc.get('workouts', [])
        if not workouts_list:
            continue
        # Filter to workouts that exist in showcase AND pass eligibility
        eligible = [w for w in workouts_list
                    if w in WORKOUT_SHOWCASE
                    and _workout_eligible(w, distance_mi, demands)]
        if not eligible:
            continue  # skip this category entirely
        # Deterministic rotation among eligible workouts
        h = int(hashlib.md5(f"{slug}-{tc['category']}".encode()).hexdigest(), 16)
        workout_name = eligible[h % len(eligible)]
        showcase = WORKOUT_SHOWCASE.get(workout_name)
        if not showcase:
            continue
        i = card_idx
        card_idx += 1

        # Build viz HTML (static, no JS needed)
        viz_blocks = []
        for block in showcase['viz']:
            h_px = int(block['h'] * 0.95)
            z_cls = block['z']
            w_pct = block['w']
            lbl = esc(block.get('l', ''))
            viz_blocks.append(
                f'<div class="gg-pack-viz-block gg-pack-viz-{z_cls}" '
                f'style="flex-basis:{w_pct}%;height:{h_px}px;">'
                f'<span class="gg-pack-viz-label">{lbl}</span></div>'
            )
        viz_html = '\n            '.join(viz_blocks)

        # Build expanded detail HTML
        # Race overlay items (filter to non-empty)
        overlay_items = []
        if race_overlay.get('heat'):
            overlay_items.append(
                f'<div class="gg-pack-wo-overlay-item">'
                f'<span class="gg-pack-wo-overlay-tag">HEAT PREP</span> '
                f'{esc(race_overlay["heat"])}</div>')
        if race_overlay.get('nutrition'):
            overlay_items.append(
                f'<div class="gg-pack-wo-overlay-item">'
                f'<span class="gg-pack-wo-overlay-tag">NUTRITION</span> '
                f'{esc(race_overlay["nutrition"])}</div>')
        if race_overlay.get('altitude'):
            overlay_items.append(
                f'<div class="gg-pack-wo-overlay-item">'
                f'<span class="gg-pack-wo-overlay-tag">ALTITUDE</span> '
                f'{esc(race_overlay["altitude"])}</div>')
        if race_overlay.get('terrain'):
            overlay_items.append(
                f'<div class="gg-pack-wo-overlay-item">'
                f'<span class="gg-pack-wo-overlay-tag">TERRAIN</span> '
                f'{esc(race_overlay["terrain"])}</div>')
        overlay_html = '\n            '.join(overlay_items) if overlay_items else ''

        overlay_section = ''
        if overlay_html:
            overlay_section = (
                f'<div class="gg-pack-wo-overlay">'
                f'<div class="gg-pack-wo-overlay-title">RACE-SPECIFIC: {esc(race_name.upper())}</div>'
                f'{overlay_html}</div>'
            )

        context_text = tc.get('workout_context', '')
        context_line = (
            f'          <p class="gg-pack-workout-context">{esc(context_text)}</p>\n'
            if context_text else ''
        )

        card_html = (
            f'<div class="gg-pack-workout" data-workout-idx="{i}" data-workout-cat="{esc(tc["category"])}">\n'
            f'          <div class="gg-cfg-phase-badge" style="display:none;"></div>\n'
            f'          <div class="gg-pack-workout-header">\n'
            f'            <div class="gg-pack-workout-info">\n'
            f'              <span class="gg-pack-workout-cat">{esc(cat_name)}</span>\n'
            f'              <span class="gg-pack-workout-name">{esc(workout_name)}</span>\n'
            f'            </div>\n'
            f'            <div class="gg-pack-workout-meta">\n'
            f'              <span class="gg-pack-workout-dur">{esc(showcase["duration"])}</span>\n'
            f'              <span class="gg-pack-workout-expand">+</span>\n'
            f'            </div>\n'
            f'          </div>\n'
            f'          <p class="gg-pack-workout-summary">{esc(showcase["summary"])}</p>\n'
            f'{context_line}'
            f'          <div class="gg-cfg-level-note" style="display:none;"></div>\n'
            f'          <div class="gg-pack-workout-viz">\n'
            f'            {viz_html}\n'
            f'          </div>\n'
            f'          <div class="gg-pack-workout-detail" style="display:none;">\n'
            f'            <div class="gg-pack-wo-field">\n'
            f'              <span class="gg-pack-wo-label">STRUCTURE</span>\n'
            f'              <span class="gg-pack-wo-value">{esc(showcase["structure"])}</span>\n'
            f'            </div>\n'
            f'            <div class="gg-pack-wo-field">\n'
            f'              <span class="gg-pack-wo-label">EXECUTION</span>\n'
            f'              <span class="gg-pack-wo-value">{esc(showcase["execution"])}</span>\n'
            f'            </div>\n'
            f'            <div class="gg-pack-wo-field">\n'
            f'              <span class="gg-pack-wo-label">POWER</span>\n'
            f'              <span class="gg-pack-wo-value">{esc(showcase["power"])}</span>\n'
            f'            </div>\n'
            f'            <div class="gg-pack-wo-field">\n'
            f'              <span class="gg-pack-wo-label">CADENCE</span>\n'
            f'              <span class="gg-pack-wo-value">{esc(showcase["cadence"])}</span>\n'
            f'            </div>\n'
            f'            <div class="gg-pack-wo-field">\n'
            f'              <span class="gg-pack-wo-label">POSITION</span>\n'
            f'              <span class="gg-pack-wo-value">{esc(showcase["position"])}</span>\n'
            f'            </div>\n'
            f'            <div class="gg-pack-wo-field">\n'
            f'              <span class="gg-pack-wo-label">RPE</span>\n'
            f'              <span class="gg-pack-wo-value">{esc(showcase["rpe"])}</span>\n'
            f'            </div>\n'
            f'            {overlay_section}\n'
            f'          </div>\n'
            f'        </div>'
        )
        workout_cards.append(card_html)

    workouts_html = '\n      '.join(workout_cards)
    num_workouts = len(workout_cards)

    plan_url = (
        endure_plan_url(rd, medium="train-for-race", campaign="endure_plan")
        or endure_signup_url(medium="train-for-race", campaign="endure_plan", race=slug)
    )

    # Embed race data for client-side configurator
    race_data_js = {
        'slug': slug,
        'race_name': race_name,
        'date_specific': (rd['vitals'].get('date_specific', '')
                          if upcoming_race_start(rd['vitals'].get('date_specific', '')) else ''),
        'distance_mi': distance_mi,
    }
    race_data_json = _safe_json_for_script(race_data_js, ensure_ascii=False, separators=(',', ':'))

    # Workout toggle + panel — only render if we have workouts
    workouts_section = ''
    if num_workouts > 0:
        guide_link = (
            f'        <p class="gg-pack-workouts-more"><a href="/race/{esc(slug)}/training-plan/" '
            f'data-cta="pack_plan_guide">Read the full {esc(race_name)} training guide &rarr;</a></p>\n'
            if include_commerce else ''
        )
        workouts_section = (
            f'<div class="gg-pack-workouts-toggle" id="gg-pack-workouts-toggle">\n'
            f'        <button type="button" class="gg-pack-toggle-btn" id="gg-pack-toggle-btn" '
            f'aria-expanded="false" aria-controls="gg-pack-workouts-panel">\n'
            f'          <span id="gg-pack-toggle-text">SEE {num_workouts} SAMPLE WORKOUTS</span>\n'
            f'          <span class="gg-pack-toggle-arrow" aria-hidden="true">&#9662;</span>\n'
            f'        </button>\n'
            f'      </div>\n'
            f'      <div class="gg-pack-workouts" id="gg-pack-workouts-panel" '
            f'style="display:none;" role="region" aria-label="Sample workouts">\n'
            f'        <h3 class="gg-pack-subtitle">{num_workouts} WORKOUTS BUILT FOR THIS RACE</h3>\n'
            f'        <p class="gg-pack-workouts-intro">Each workout below is selected from our '
            f'archetype library based on {esc(race_name)}&rsquo;s specific demands. '
            f'Click any workout to see the full execution protocol.</p>\n'
            f'        {workouts_html}\n'
            f'{guide_link}'
            f'      </div>'
        )

    commerce_html = ''
    race_data_script = ''
    if include_commerce:
        disc = str(rd.get('discipline') or (rd.get('rating') or {}).get('discipline') or 'gravel').strip().lower() or 'gravel'
        commerce_html = f'''<div class="gg-cfg-bar">
        <h3 class="gg-cfg-title">PREVIEW YOUR TRAINING PLAN</h3>
        <div class="gg-cfg-inputs">
          <div class="gg-cfg-field">
            <label class="gg-cfg-label" for="gg-cfg-level">YOUR FITNESS</label>
            <select id="gg-cfg-level" class="gg-cfg-select">
              <option value="beginner">Beginner</option>
              <option value="intermediate" selected>Intermediate</option>
              <option value="advanced">Advanced</option>
              <option value="elite">Elite</option>
            </select>
          </div>
          <div class="gg-cfg-field">
            <label class="gg-cfg-label" for="gg-cfg-hours">HOURS/WEEK</label>
            <select id="gg-cfg-hours" class="gg-cfg-select">
              <option value="6-8">6&ndash;8 hrs</option>
              <option value="8-12" selected>8&ndash;12 hrs</option>
              <option value="12-16">12&ndash;16 hrs</option>
              <option value="16+">16+ hrs</option>
            </select>
          </div>
          <div class="gg-cfg-field">
            <label class="gg-cfg-label" for="gg-cfg-date">RACE DATE</label>
            <input type="date" id="gg-cfg-date" class="gg-cfg-input">
          </div>
        </div>
        <button type="button" id="gg-cfg-btn" class="gg-btn gg-cfg-preview-btn">PREVIEW MY PLAN</button>
      </div>
      <div id="gg-cfg-summary" class="gg-cfg-summary" style="display:none;" aria-live="polite" role="region" aria-label="Training plan preview">
        <div class="gg-cfg-summary-title" id="gg-cfg-summary-title"></div>
        <div class="gg-cfg-timeline" id="gg-cfg-timeline"></div>
        <div class="gg-cfg-timeline-bar" id="gg-cfg-timeline-bar"></div>
        <div class="gg-cfg-details" id="gg-cfg-details"></div>
      </div>
      <div class="gg-pack-cta" id="gg-pack-cta-default">
        <a href="{esc(plan_url)}" class="gg-btn" id="gg-pack-cta-link" data-ga="endure_plan_click" data-ga-surface="train-for-race" data-ga-race="{esc(slug)}" data-ga-discipline="{esc(disc)}">TRAIN IN ENDURE &mdash; {ENDURE_CTA_PRICE}</a>
        <p class="gg-pack-cta-detail">Race-specific. Built for {esc(race_name)} in Endure Labs. {esc(ENDURE_TRIAL_NOTE)}.</p>
        <p class="gg-pack-cta-detail"><a href="/race/{esc(slug)}/training-plan/" data-cta="pack_plan_guide">Read the full {esc(race_name)} training guide &rarr;</a></p>
      </div>
      <div class="gg-pack-cta gg-cfg-cta" id="gg-cfg-cta" style="display:none;" aria-hidden="true">
        <a href="{esc(plan_url)}" class="gg-btn gg-cfg-cta-btn" id="gg-cfg-cta-link" tabindex="-1" data-ga="endure_plan_click" data-ga-surface="race-configurator" data-ga-race="{esc(slug)}" data-ga-discipline="{esc(disc)}">TRAIN IN ENDURE</a>
        <p class="gg-pack-cta-detail" id="gg-cfg-cta-detail"></p>
      </div>'''
        race_data_script = f'<script>window.__GG_RACE_DATA__={race_data_json};</script>'

    return f'''<section id="train-for-race" class="gg-section gg-fade-section">
    <div class="gg-section-header">
      <span class="gg-section-kicker">[08]</span>
      <h2 class="gg-section-title">Train for {esc(race_name)}</h2>
    </div>
    <div class="gg-section-body">
      <div class="gg-pack-demands">
        <h3 class="gg-pack-subtitle">RACE DEMAND PROFILE</h3>
        <div class="gg-pack-demands-inline">
          {demands_html}
        </div>
      </div>
      {commerce_html}
      {workouts_section}
      {prep_kit_html}
    </div>
    {race_data_script}
  </section>'''


def build_logistics_section(rd: dict) -> str:
    """Build [09] Race Logistics section."""
    lg = rd['logistics']

    items_data = [
        ('Airport', lg.get('airport', '')),
        ('Lodging', lg.get('lodging_strategy', '')),
        ('Food', lg.get('food', '')),
        ('Packet Pickup', lg.get('packet_pickup', '')),
        ('Parking', lg.get('parking', '')),
    ]

    # Filter out empty items and placeholder text ("Check X website/calendars")
    items_data = [(label, val) for label, val in items_data
                  if val and not re.match(r'^Check\s', val, re.IGNORECASE)]

    if not items_data:
        return ''

    items = '\n      '.join(
        f'''<div class="gg-logistics-item">
          <div class="gg-logistics-item-label">{esc(label)}</div>
          <div class="gg-logistics-item-value">{esc(val)}</div>
        </div>'''
        for label, val in items_data
    )

    # Official site link
    official = lg.get('official_site', '')
    site_html = ''
    if official and official.startswith('http'):
        site_html = f'''<div class="gg-mt-md">
        <a href="{esc(official)}" class="gg-btn gg-btn--secondary" target="_blank" rel="noopener">OFFICIAL SITE</a>
      </div>'''

    # Riders Report: race day tips after logistics grid
    tips_html = _build_riders_report([
        (rd.get('rider_intel', {}).get('race_day_tips', []), "text"),
    ])

    return f'''<section id="logistics" class="gg-section gg-section--accent gg-fade-section">
    <div class="gg-section-header">
      <span class="gg-section-kicker">[09]</span>
      <h2 class="gg-section-title">Race Logistics</h2>
    </div>
    <div class="gg-section-body">
      <div class="gg-logistics-grid">
      {items}
      </div>
      {tips_html}
      {site_html}
    </div>
  </section>'''


def build_tire_picks(rd: dict) -> str:
    """Build compact tire recommendation section — top 3 picks + link to full guide."""
    tr = rd.get('tire_recommendations', {})
    primary = tr.get('primary', [])
    if not primary:
        return ''

    slug = rd['slug']
    width_mm = tr.get('recommended_width_mm')
    surface = tr.get('race_surface_profile', '')

    width_badge = ''
    if width_mm:
        width_badge = (
            f'<span class="gg-tire-badge">{esc(str(width_mm))}mm</span>'
        )
    surface_badge = ''
    if surface:
        surface_badge = (
            f'<span class="gg-tire-badge">{esc(surface.upper())}</span>'
        )

    def tire_name_html(tire_id, name):
        # Every database tire has a /tire/{id}/ page (generate_tire_pages.py).
        if not tire_id:
            return esc(name)
        return f'<a href="/tire/{esc(tire_id)}/" class="gg-tire-link">{esc(name)}</a>'

    picks_html = []
    for t in primary[:3]:
        rank = t.get('rank', '')
        name = t.get('name', '')
        w = t.get('recommended_width_mm', '')
        price = t.get('msrp_usd')
        why = t.get('why', '')

        # Rolling resistance stays out of the meta line: a bare "32W" means
        # nothing here. The why line cites it, with units, when it's the reason.
        meta_parts = []
        if w:
            meta_parts.append(f'{w}mm')
        if price:
            meta_parts.append(f'${price:.0f}')
        meta = ' · '.join(meta_parts)
        meta_html = f'<div class="gg-tire-meta">{esc(meta)}</div>' if meta else ''

        why_html = f'<div class="gg-tire-why">{esc(why)}</div>' if why else ''
        picks_html.append(
            f'<div class="gg-tire-pick">'
            f'<div class="gg-tire-rank">{esc(str(rank))}</div>'
            f'<div class="gg-tire-info">'
            f'<div class="gg-tire-name">{tire_name_html(t.get("tire_id"), name)}</div>'
            f'{meta_html}'
            f'{why_html}'
            f'</div>'
            f'</div>'
        )

    # Front/rear split callout
    split = tr.get('front_rear_split', {})
    split_html = ''
    if split.get('applicable') and split.get('front') and split.get('rear'):
        front = split['front']
        rear = split['rear']
        rationale = split.get('rationale', '')
        rationale_html = f'<span class="gg-tire-split-why">{esc(rationale)}</span>' if rationale else ''
        split_html = (
            f'<div class="gg-tire-split">'
            f'<span class="gg-tire-split-label">FRONT/REAR SPLIT</span> '
            f'<span class="gg-tire-split-combo">'
            f'{tire_name_html(front.get("tire_id"), front.get("name", ""))} '
            f'{esc(str(front.get("width_mm", "")))}mm'
            f' / '
            f'{tire_name_html(rear.get("tire_id"), rear.get("name", ""))} '
            f'{esc(str(rear.get("width_mm", "")))}mm'
            f'</span>'
            f'{rationale_html}'
            f'</div>'
        )

    return f'''<section id="tires" class="gg-section gg-fade-section">
    <div class="gg-section-header">
      <span class="gg-section-kicker">[10]</span>
      <h2 class="gg-section-title">Tire Picks</h2>
    </div>
    <div class="gg-section-body">
      <div class="gg-tire-badges">{width_badge}{surface_badge}</div>
      <div class="gg-tire-list">
        {"".join(picks_html)}
      </div>
      {split_html}
      <div class="gg-mt-md">
        <a href="/race/{esc(slug)}/tires/" class="gg-btn gg-btn--outline">FULL TIRE GUIDE &amp; PRESSURE TABLE</a>
      </div>
    </div>
  </section>'''


def build_tire_guide_callout(rd: dict) -> str:
    """Prominent inline callout linking to the full tire guide for this race.

    Shown in races that have tire recommendations — positioned near the course
    section to catch users while they're thinking about terrain.

    DEPENDENCY: Links to /race/{slug}/tires/ which must be generated by
    generate_tire_pages.py.  If tire_recommendations exists in the JSON but
    the tire page hasn't been generated, this link will 404.  There is
    currently no preflight check that validates internal cross-page links;
    the deploy pipeline should add one (see preflight_quality.py).
    """
    tr = rd.get('tire_recommendations', {})
    if not tr.get('primary'):
        return ''

    slug = rd['slug']
    name = rd['name']
    surface = tr.get('race_surface_profile', '')
    width_mm = tr.get('recommended_width_mm')

    detail_parts = []
    if surface:
        detail_parts.append(surface.replace('_', ' ').title())
    if width_mm:
        detail_parts.append(f'{width_mm}mm')
    detail = ' · '.join(detail_parts)
    detail_html = f'<span class="gg-tire-callout-detail">{esc(detail)}</span>' if detail else ''

    return f'''<div class="gg-tire-callout gg-fade-section">
    <a href="/race/{esc(slug)}/tires/" class="gg-tire-callout-link" data-cta="tire_guide">
      <span class="gg-tire-callout-label">TIRE GUIDE</span>
      <span class="gg-tire-callout-text">Top 3 tire picks + pressure table for {esc(name)}</span>
      {detail_html}
    </a>
  </div>'''


def build_coaching_teaser(rd: dict) -> str:
    """Contextual coaching bridge using rider intel data.

    Uses real rider quotes about challenges to create a natural segue into
    coaching — not just a CTA, but a content-driven connection.
    """
    intel = rd.get('rider_intel', {})
    challenges = intel.get('key_challenges', [])
    race_name = rd['name']

    if challenges:
        # Use the first challenge as the hook
        challenge = challenges[0]
        if isinstance(challenge, dict):
            challenge_text = challenge.get('text', challenge.get('name', ''))
        else:
            challenge_text = str(challenge)

        if not challenge_text:
            return ''

        return f'''<div class="gg-coaching-teaser">
    <div class="gg-coaching-teaser-quote">
      <span class="gg-coaching-teaser-label">RIDERS SAY</span>
      <p>&ldquo;{esc(challenge_text)}&rdquo;</p>
    </div>
    <div class="gg-coaching-teaser-body">
      <p>Our coached athletes train specifically for challenges like this.
      A coach who knows {esc(race_name)} builds your plan around it.</p>
      <a href="{esc(COACHING_URL)}" class="gg-btn gg-btn--outline" data-cta="coaching" data-ab="race_coaching_cta">TALK TO A COACH</a>
    </div>
  </div>'''

    # Fallback: difficulty-based teaser for races without rider intel
    score = rd.get('overall_score', 0)
    if score >= 60:
        return f'''<div class="gg-coaching-teaser">
    <div class="gg-coaching-teaser-body">
      <p>{esc(race_name)} is a serious effort. A coach adapts your training
      week to week and builds race-day strategy with you.</p>
      <a href="{esc(COACHING_URL)}" class="gg-btn gg-btn--outline" data-cta="coaching" data-ab="race_coaching_cta">TALK TO A COACH</a>
    </div>
  </div>'''

    return ''


def build_news_section(rd: dict) -> str:
    """Build Latest News section — fetches Google News RSS via rss2json.com at runtime.
    Only renders for T1/T2 races (T3/T4 rarely have news, wastes API calls).
    Starts hidden to prevent layout shift — JS reveals it if headlines load."""
    tier = rd.get('tier', 4)
    if tier > 2:
        return ''
    name = rd['name']
    search_query = name.replace(' ', '+')

    return f'''<section id="news" class="gg-section gg-fade-section" hidden>
    <div class="gg-section-header">
      <span class="gg-section-kicker">NEWS</span>
      <h2 class="gg-section-title">Latest Coverage</h2>
    </div>
    <div class="gg-section-body">
      <div class="gg-news-ticker" id="gg-news-ticker" role="region" aria-label="Latest news" data-query="{esc(search_query)}" style="display:none">
        <div class="gg-news-ticker-label" aria-hidden="true">LATEST NEWS</div>
        <div class="gg-news-ticker-track">
          <div class="gg-news-ticker-content" id="gg-news-feed" aria-live="polite" aria-atomic="true"></div>
        </div>
      </div>
    </div>
  </section>'''


def load_race_intel(path: Path = RACE_INTEL_PATH) -> dict:
    """Load generated race intel, degrading to an empty feed."""
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def build_latest_sidebar(rd: dict, events: list[dict] | None) -> str:
    """Render at most three deterministic race-data history events."""
    slug = esc(rd.get("slug", ""))
    name = esc(rd.get("name", ""))
    watch = f'''<div class="gg-race-watch" data-race-slug="{slug}">
      <button type="button" class="gg-race-watch-toggle">WATCH THIS RACE <span>— email me when this entry changes.</span></button>
      <form class="gg-race-watch-form" hidden autocomplete="off">
        <label>Email <input type="email" name="email" required placeholder="you@email.com" aria-label="Email address"></label>
        <input type="text" name="website" class="gg-honeypot" tabindex="-1" autocomplete="off" aria-hidden="true">
        <input type="hidden" name="race_slug" value="{slug}"><input type="hidden" name="race_name" value="{name}">
        <button type="submit">WATCH</button>
      </form>
      <p class="gg-race-watch-success" hidden>Watching. I'll email you when something changes.</p>
    </div>'''
    if not events:
        return f'<aside class="gg-latest gg-latest-empty" aria-label="Race updates">{watch}</aside>'
    website = rd.get("website", "")
    if not isinstance(website, str) or not website.startswith(("https://", "http://")):
        website = ""
    items = []
    for event in events:
        if len(items) >= 3:
            break
        try:
            month = datetime.strptime(str(event.get("date", "")), "%Y-%m-%d").strftime("%b %Y")
        except ValueError:
            continue
        if event.get("type") == "rescored":
            m = re.search(r"\u2192\s*(\d+(?:\.\d+)?)", str(event.get("text", "")))
            current = (rd.get("rating") or {}).get("overall_score", rd.get("overall_score"))
            # Drop only a rescore that contradicts the score on the page.
            if m and current is not None and float(m.group(1)) != float(current):
                continue
        text = esc(event.get("text", ""))
        if not text:
            continue
        if event.get("type") == "date_confirmed" and website:
            text_html = f'<a href="{esc(website)}" rel="noopener">{text}</a>'
        else:
            text_html = f"<span>{text}</span>"
        items.append(
            f'<li class="gg-latest-item"><time datetime="{esc(event.get("date", ""))}">'
            f'{month}</time>{text_html}</li>'
        )
    if not items:
        return f'<aside class="gg-latest gg-latest-empty" aria-label="Race updates">{watch}</aside>'
    return f'''<aside class="gg-latest" aria-labelledby="gg-latest-title">
    <h2 id="gg-latest-title">LATEST</h2>
    <ol>{"".join(items)}</ol>
    <a class="gg-latest-wire-link" href="/latest/">full wire &rarr;</a>
    {watch}
  </aside>'''


def build_pullquote(rd: dict) -> str:
    """Build a pull-quote block from the biased opinion summary.
    Uses summary (not bottom_line) to avoid duplicating the verdict section."""
    bo = rd['biased_opinion']
    fv = rd['final_verdict']
    # Use summary first; only use bottom_line if summary is empty AND bottom_line
    # differs from what the verdict section will show
    text = bo.get('summary', '').strip()
    if not text:
        bl = bo.get('bottom_line', '').strip()
        should_race = fv.get('should_you_race', '').strip()
        # Only use bottom_line for pullquote if it won't be shown in verdict
        if bl and bl != should_race:
            text = bl
    if not text:
        return ''

    return f'''<div class="gg-pullquote gg-fade-section">
    <blockquote class="gg-pullquote-text">&ldquo;{esc(text)}&rdquo;</blockquote>
  </div>'''


def _build_race_name_map(race_index: list) -> dict:
    """Build name → slug mapping from the full race index for linkification."""
    name_map = {}
    for r in race_index:
        slug = r.get('slug', '')
        name = r.get('name', '')
        if name and slug:
            name_map[name] = slug
    return name_map


def linkify_alternatives(alt_text: str, race_index: list) -> str:
    """Parse race names from alternatives text and link to profile pages.
    Builds name→slug mapping from the full race index."""
    if not alt_text:
        return ''

    # Build mapping from index; include common aliases as fallback
    name_map = _build_race_name_map(race_index) if race_index else {}
    # Add well-known aliases that differ from display names
    aliases = {
        'Unbound': 'unbound-200',
        'Unbound Gravel': 'unbound-200',
        'BWR': 'bwr-california',
        'Belgian Waffle Ride': 'bwr-california',
        'Big Sugar': 'big-sugar',
        'Land Run': 'mid-south',
        'Leadville': 'leadville-trail-100-mtb',
    }
    for alias, slug in aliases.items():
        if alias not in name_map:
            name_map[alias] = slug

    result = esc(alt_text)
    # Sort by length descending to match longer names first
    for name, slug in sorted(name_map.items(), key=lambda x: len(x[0]), reverse=True):
        escaped_name = esc(name)
        if escaped_name in result:
            link = f'<a href="/race/{slug}/" class="gg-alt-link">{escaped_name}</a>'
            result = result.replace(escaped_name, link, 1)

    return result


def build_email_capture(rd: dict) -> str:
    """Build email capture section — prep kit CTA + Substack subscribe."""
    slug = esc(rd["slug"])
    name = esc(rd["name"])
    race_date = upcoming_race_start(rd['vitals'].get('date_specific', ''))
    reminder_opt_in = ''
    if race_date:
        reminder_opt_in = f'''<button type="button" class="gg-date-reminder-opt-in" id="gg-date-reminder-opt-in"
          data-race-slug="{slug}" data-race-date="{esc(race_date)}">ALSO REMIND ME 12 WEEKS OUT</button>'''
    return f'''<div class="gg-email-capture gg-fade-section" id="prep-kit-capture">
    <div class="gg-email-capture-inner">
      <div class="gg-email-capture-badge">FREE</div>
      <h3 class="gg-email-capture-title">GET THE {name.upper()} PREP KIT</h3>
      <p class="gg-email-capture-text">12-week training timeline, race-day checklists, packing list, and personalized fueling calculator — unlocked instantly.</p>
      <form class="gg-email-capture-form" id="gg-email-capture-form" autocomplete="off">
        <input type="hidden" name="race_slug" value="{slug}">
        <input type="hidden" name="race_name" value="{name}">
        <input type="hidden" name="source" value="race_profile">
        <input type="hidden" name="website" value="">
        <div class="gg-email-capture-row">
          <input type="email" name="email" required placeholder="your@email.com" class="gg-email-capture-input" aria-label="Email address">
          <button type="submit" class="gg-email-capture-btn">GET PREP KIT</button>
        </div>
      </form>
      <div class="gg-email-capture-success" id="gg-email-capture-success" style="display:none">
        <p class="gg-email-capture-check">\u2713 Prep kit unlocked!</p>
        <a href="/race/{slug}/prep-kit/" class="gg-email-capture-link">Open Your {name} Prep Kit \u2192</a>
        {reminder_opt_in}
      </div>
      <p class="gg-email-capture-fine">No spam. Unsubscribe anytime.</p>
    </div>
  </div>'''


def build_date_reminder(rd: dict) -> str:
    """Build race date reminder capture — drives return visits 12 weeks before race."""
    date_specific = rd['vitals'].get('date_specific', '')
    cd_start = upcoming_race_start(date_specific)
    if not cd_start:
        return ''

    slug = esc(rd['slug'])
    name = esc(rd['name'])
    # Parse month for display
    parts = cd_start.split('-')
    month_names = {v: k.capitalize() for k, v in MONTH_NUMBERS.items()}
    display_month = month_names.get(parts[1], parts[1])

    return f'''<div class="gg-date-reminder">
    <p class="gg-date-reminder-text">
      <span class="gg-date-reminder-icon">\u23f0</span>
      Get reminded 12 weeks before {name} to start training ({display_month} {parts[0]}).
    </p>
    <form id="gg-date-reminder-form" class="gg-date-reminder-form">
      <input type="email" name="email" placeholder="you@email.com" required class="gg-date-reminder-input" aria-label="Email for race date reminder">
      <input type="text" name="hp" style="display:none" tabindex="-1" autocomplete="off">
      <input type="hidden" name="race_slug" value="{slug}">
      <input type="hidden" name="race_date" value="{cd_start}">
      <button type="submit" class="gg-date-reminder-btn">REMIND ME</button>
    </form>
  </div>'''


_PLANS_BY_SLUG_CACHE: Optional[dict] = None

# Race-page slug -> plans-db race_slug, for races whose canonical page slug
# diverged from the slug the plan ladder was built under. The plans-db slug is
# load-bearing (deployed guide URLs are baked into published TP plans' notes),
# so the page side aliases to it rather than the other way around.
PLAN_SLUG_ALIASES = {
    "bighorn-gravel": "big-horn-gravel",  # dedup kept bighorn-gravel.json (a0b85bdf)
    "the-majestics-gravel": "the-majestics",  # original TP suite predates the current page slug (was gravel-suisse)
}


def configure_plans_db(path: Path) -> None:
    """Select an explicit plan database and invalidate the module cache."""
    global PLANS_DB_PATH, _PLANS_BY_SLUG_CACHE
    PLANS_DB_PATH = Path(path).resolve()
    _PLANS_BY_SLUG_CACHE = None


def _load_plans_by_slug() -> dict:
    """Load ../gravel-god-training-plans/db/plans.json, grouped by race_slug.

    Cached at module scope \u2014 the db has 500+ entries and `--all` regenerates
    the full active catalog, so this should be read once, not once per race.
    A missing file or malformed JSON degrades to an empty dict rather than
    crashing the generator: SITE-SYNC S2 requires races with no plan data to
    render nothing, which is exactly what an empty lookup produces.
    """
    global _PLANS_BY_SLUG_CACHE
    if _PLANS_BY_SLUG_CACHE is not None:
        return _PLANS_BY_SLUG_CACHE
    by_slug: dict = {}
    try:
        with open(PLANS_DB_PATH, 'r', encoding='utf-8') as f:
            db = json.load(f)
        for plan in db.get('plans', []):
            slug = plan.get('race_slug')
            if not slug:
                continue
            by_slug.setdefault(slug, []).append(plan)
    except (OSError, json.JSONDecodeError):
        by_slug = {}
    _PLANS_BY_SLUG_CACHE = by_slug
    return by_slug


def build_plan_ladder(rd: dict) -> str:
    """Build the SITE-SYNC S2 "Train for this race" plan block.

    Sourced from db/plans.json (sibling gravel-god-training-plans repo),
    keyed by race_slug \u2014 NOT read/written here, this is display-only.
    Published rows with a live marketplace_url get a buy CTA linking
    straight to the TP store page. Every other row (private-ready, or
    published-but-not-yet-backfilled with a store URL) gets an email-gate
    "notify me" capture tagged with race_slug + tier so the lead is
    attributable per-SKU. Renders '' for races with no plans in the db \u2014
    no empty shell \u2014 and is gated by PLAN_LADDER_ENABLED.
    Normie-safe copy only: tier / length / price, no TSS/FTP/watts.
    """
    if not PLAN_LADDER_ENABLED:
        return ''

    slug = rd['slug']
    lookup = _load_plans_by_slug()
    plans = lookup.get(slug) or lookup.get(PLAN_SLUG_ALIASES.get(slug, ''), [])
    if not plans:
        return ''

    name = rd['name']

    # Validate + normalize each plan; skip malformed rows instead of
    # crashing an otherwise-good page over one bad db record.
    valid = []
    for plan in plans:
        tier = plan.get('tier')
        try:
            length_wk = int(plan.get('length_wk'))
            price = int(round(float(plan.get('price'))))
        except (TypeError, ValueError):
            continue
        if not tier or length_wk <= 0 or price < 0:
            continue
        valid.append({
            'tier': tier,
            'length_wk': length_wk,
            'price': price,
            'status': plan.get('status'),
            'marketplace_url': (plan.get('marketplace_url') or '').strip(),
        })
    if not valid:
        return ''

    valid.sort(key=lambda p: (-p['length_wk'], PLAN_TIER_ORDER.get(p['tier'], 99)))

    rows = []
    for plan in valid:
        tier_esc = esc(plan['tier'])
        info = (
            f'<div class="gg-plan-ladder-info">'
            f'<span class="gg-plan-ladder-tier">{tier_esc}</span>'
            f'<span class="gg-plan-ladder-sep">&middot;</span>'
            f'<span class="gg-plan-ladder-length">{plan["length_wk"]} wk</span>'
            f'<span class="gg-plan-ladder-sep">&middot;</span>'
            f'<span class="gg-plan-ladder-price">${plan["price"]}</span>'
            f'</div>'
        )

        if plan['status'] == 'published' and plan['marketplace_url']:
            cta = (
                f'<a href="{esc(plan["marketplace_url"])}" class="gg-btn gg-plan-ladder-cta" '
                f'data-cta="plan_ladder_buy" data-tier="{tier_esc}" target="_blank" rel="noopener">'
                f'Get the plan</a>'
            )
        else:
            cta = f'''<form class="gg-plan-ladder-form" data-tier="{tier_esc}">
        <input type="hidden" name="race_slug" value="{esc(slug)}">
        <input type="hidden" name="race_name" value="{esc(name)}">
        <input type="hidden" name="tier" value="{tier_esc}">
        <input type="hidden" name="source" value="race_plan_ladder">
        <input type="hidden" name="website" value="">
        <input type="email" name="email" required placeholder="you@email.com" class="gg-plan-ladder-input" aria-label="Email me when the {tier_esc} plan for {esc(name)} is ready">
        <button type="submit" class="gg-plan-ladder-btn" data-cta="plan_ladder_notify">Get notified</button>
      </form>
      <p class="gg-plan-ladder-success" style="display:none">You&rsquo;re on the list.</p>'''

        rows.append(f'''<div class="gg-plan-ladder-row" data-tier="{tier_esc}">
      {info}
      {cta}
    </div>''')

    return f'''<section class="gg-plan-ladder gg-section gg-fade-section" id="plan-ladder">
    <div class="gg-section-header">
      <span class="gg-section-kicker">[PLANS]</span>
      <h2 class="gg-section-title">Train for this race</h2>
    </div>
    <div class="gg-section-body">
      <div class="gg-plan-ladder-table">
        {"".join(rows)}
      </div>
    </div>
  </section>'''


def build_visible_faq(rd: dict) -> str:
    """Build visible FAQ section for long-tail SEO. Uses same data as FAQ schema
    but renders as on-page content with H3 headings for search engines."""
    explanations = rd.get('explanations', {})
    name = rd['name']
    fv = rd['final_verdict']

    questions = []
    # Top FAQ dimensions
    for dim in FAQ_PRIORITY:
        if len(questions) >= 4:
            break
        entry = explanations.get(dim, {})
        expl = entry.get('explanation', '').strip()
        if not expl:
            continue
        q_template = FAQ_TEMPLATES.get(dim, f'What about {dim} at {{name}}?')
        questions.append((q_template.format(name=name), expl))

    # Verdict question
    should_race = fv.get('should_you_race', '').strip()
    if should_race:
        verdict_question = (
            f"Should I race {name}?"
            if rd.get('race_plan_eligible', True)
            else f"Is {name} a race?"
        )
        questions.append((verdict_question, should_race))

    if not questions:
        return ''

    items = []
    for q, a in questions:
        items.append(f'''<div class="gg-faq-item">
        <div class="gg-faq-question" role="button" tabindex="0" aria-expanded="false">
          <h3>{esc(q)}</h3>
          <span class="gg-faq-toggle" aria-hidden="true">+</span>
        </div>
        <div class="gg-faq-answer"><p>{esc(a)}</p></div>
      </div>''')

    return f'''<section id="faq" class="gg-section gg-fade-section">
    <div class="gg-section-header">
      <span class="gg-section-kicker">[&mdash;]</span>
      <h2 class="gg-section-title">Frequently Asked Questions</h2>
    </div>
    <div class="gg-section-body">
      {''.join(items)}
    </div>
  </section>'''


_EXPLORE_LINK_CACHE: dict = {}


def _explore_link_maps(race_index: list) -> tuple:
    """Map race slug -> state hub slug and race slug -> vs page slugs.

    Uses the same grouping and pairing as generate_state_hubs.py and
    generate_vs_pages.py, so every link points at a page those generators
    emit. Without these links the hubs and vs pages had no inbound links
    (orphans), found only through the sitemap.
    """
    key = id(race_index)
    if key not in _EXPLORE_LINK_CACHE:
        from generate_state_hubs import _slugify, group_races_by_state
        from generate_vs_pages import select_pairs
        hub_by_slug = {}
        hub_names = {}
        for state, races in group_races_by_state(race_index).items():
            hub = f"best-gravel-races-{_slugify(state)}"
            hub_names[hub] = state
            for r in races:
                hub_by_slug[r["slug"]] = hub
        names = {r["slug"]: r.get("name", r["slug"]) for r in race_index}
        vs_by_slug: dict = {}
        for a, b in select_pairs(race_index):
            if a in names and b in names:
                vs_by_slug.setdefault(a, []).append((f"{a}-vs-{b}", b))
                vs_by_slug.setdefault(b, []).append((f"{a}-vs-{b}", a))
        _EXPLORE_LINK_CACHE.clear()
        _EXPLORE_LINK_CACHE[key] = (hub_by_slug, hub_names, vs_by_slug, names)
    return _EXPLORE_LINK_CACHE[key]


def build_explore_links(rd: dict, race_index: list) -> str:
    """Plain links to this race's state hub and head-to-head pages."""
    if not race_index:
        return ''
    hub_by_slug, hub_names, vs_by_slug, names = _explore_link_maps(race_index)
    slug = rd['slug']
    links = []
    hub = hub_by_slug.get(slug)
    if hub:
        links.append(f'<a href="/race/{esc(hub)}/">Best gravel races in {esc(hub_names[hub])}</a>')
    for vs_slug, other in vs_by_slug.get(slug, []):
        links.append(f'<a href="/race/{esc(vs_slug)}/">{esc(rd["name"])} vs {esc(names[other])}</a>')
    if not links:
        return ''
    return ('\n      <p class="gg-similar-explore">'
            + ' &middot; '.join(links) + '</p>')


def build_similar_races(rd: dict, race_index: list) -> str:
    """Build Similar Races section from the race index.
    Finds 4 races in same region or adjacent tier, excluding self."""
    if not race_index:
        return ''

    slug = rd['slug']
    tier = rd.get('tier', 4)
    score = rd.get('overall_score', 0)
    # Derive region from location
    location = rd['vitals'].get('location', '')

    # Find region by matching this slug in the index
    my_region = ''
    for r in race_index:
        if r.get('slug') == slug:
            my_region = r.get('region', '')
            break

    my_distance = rd['vitals'].get('distance_mi') or 0
    if isinstance(my_distance, str):
        try:
            my_distance = float(re.sub(r'[^\d.]', '', str(my_distance)))
        except (ValueError, TypeError):
            my_distance = 0

    candidates = []
    for r in race_index:
        if r.get('slug') == slug:
            continue
        r_region = r.get('region', '')
        r_tier = r.get('tier', 4)
        r_score = r.get('overall_score', 0)
        r_dist = r.get('distance_mi', 0) or 0
        # Score: same region = 10, same tier = 5, adjacent tier = 2, score + distance proximity
        relevance = 0
        if my_region and r_region == my_region:
            relevance += 10
        if r_tier == tier:
            relevance += 5
        elif abs(r_tier - tier) == 1:
            relevance += 2
        relevance += max(0, 10 - abs(r_score - score) / 5)
        # Distance similarity bonus (up to 5 points)
        if my_distance > 0 and r_dist > 0:
            dist_ratio = min(my_distance, r_dist) / max(my_distance, r_dist)
            relevance += dist_ratio * 5
        candidates.append((relevance, r))

    # Sort by relevance descending, take top 6
    candidates.sort(key=lambda x: x[0], reverse=True)
    top = [c[1] for c in candidates[:6]]

    if not top:
        return ''

    cards = []
    for r in top:
        tier_num = r.get('tier', 4)
        dist = r.get('distance_mi', '')
        dist_str = f" &middot; {dist} mi" if dist else ''
        cards.append(f'''<a href="/race/{esc(r['slug'])}/" class="gg-similar-card" data-related-race="{esc(r['slug'])}">
        <span class="gg-similar-tier">T{tier_num}</span>
        <span class="gg-similar-name">{esc(r['name'])}</span>
        <span class="gg-similar-meta">{esc(r.get('location', ''))}{dist_str} &middot; {r.get('overall_score', 0)}/100</span>
      </a>''')

    return f'''<section class="gg-section gg-fade-section" id="similar-races">
    <div class="gg-section-header gg-section-header--dark">
      <span class="gg-section-kicker">[&mdash;]</span>
      <h2 class="gg-section-title">Similar Races</h2>
    </div>
    <div class="gg-section-body">
      <div class="gg-similar-grid">
        {''.join(cards)}
      </div>{build_explore_links(rd, race_index)}
    </div>
  </section>'''


def _citation_label(label, url: str) -> str:
    """A source's name as a reader should see it.

    Stored labels are sometimes URL-encoded ("Unbound%20200") or just the
    domain capitalised ("Ircbike"); the latter shows the real host instead
    ("ircbike.com"), which says more than a made-up name.
    """
    text = unquote(str(label or "")).strip()
    host = (urlparse(url).hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if not text:
        return host or "Source"
    squash = re.sub(r"[^a-z0-9]", "", text.lower())
    if host and squash and squash == re.sub(r"[^a-z0-9]", "", host.split(".")[0]):
        return host
    return text


def build_citations_section(rd: dict, extra_items: list | None = None) -> str:
    """Build Sources & Citations section from race.citations data.

    ``extra_items`` are ready-made list items numbered after the race's own
    citations (the finish-time planner's research sources)."""
    citations = rd.get('citations', [])
    if not citations and not extra_items:
        return ''

    category_labels = {
        'official': 'Official',
        'route': 'Route Maps',
        'media': 'Media & Press',
        'community': 'Community',
        'video': 'Video',
        'registration': 'Registration',
        'social': 'Social',
        'tracking': 'Live Tracking',
        'reference': 'Reference',
        'activity': 'Activity',
        'other': 'Other Sources',
    }

    items = []
    for index, c in enumerate(citations, start=1):
        cat_label = category_labels.get(c.get('category', 'other'), 'Other Sources')
        url = c.get('url', '')
        label = _citation_label(c.get('label', ''), url)
        # Preserve source-array order so an inline [n] always resolves to item n.
        display_url = url.replace('https://', '').replace('http://', '')
        if len(display_url) > 60:
            display_url = display_url[:57] + '...'
        items.append(
            f'<li class="gg-citation-item" id="gg-citation-{index}">'
            f'<span class="gg-citation-cat">{esc(cat_label)}</span> '
            f'<a href="{esc(url)}" target="_blank" rel="noopener noreferrer" '
            f'class="gg-citation-link">{esc(label)}</a>'
            f'<span class="gg-citation-url">{esc(display_url)}</span>'
            f'</li>'
        )

    items.extend(extra_items or [])
    if not items:
        return ''

    return f'''<section class="gg-section gg-fade-section" id="citations">
    <div class="gg-section-header gg-section-header--dark">
      <span class="gg-section-kicker">[11]</span>
      <h2 class="gg-section-title">Sources &amp; Citations</h2>
    </div>
    <div class="gg-section-body">
      <p class="gg-citations-intro">Research sources used to build this race profile. Always verify details with official race sources before making travel or registration decisions.</p>
      <ol class="gg-citations-list">
        {''.join(items)}
      </ol>
    </div>
  </section>'''


def build_breadcrumb_jsonld(rd: dict, race_index: list) -> dict:
    """Build BreadcrumbList JSON-LD schema."""
    return {
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": "Home",
             "item": SITE_BASE_URL},
            {"@type": "ListItem", "position": 2, "name": "Gravel Races",
             "item": f"{SITE_BASE_URL}/gravel-races/"},
            {"@type": "ListItem", "position": 3, "name": rd['tier_label'],
             "item": f"{SITE_BASE_URL}/race/tier-{rd['tier']}/"},
            {"@type": "ListItem", "position": 4, "name": rd['name'],
             "item": f"{SITE_BASE_URL}/race/{rd['slug']}/"},
        ]
    }


RATED_BY_NAME = "Matti Rowe"


def build_author_jsonld() -> dict:
    """Person JSON-LD for the race page's rater. Schema only: nothing visible."""
    return {
        "@type": "Person",
        "name": RATED_BY_NAME,
        "jobTitle": "Head Coach",
        "url": f"{SITE_BASE_URL}/about/",
        "worksFor": {
            "@type": "Organization",
            "name": "Gravel God Cycling",
            "url": SITE_BASE_URL,
        },
    }


def build_webpage_jsonld(rd: dict) -> dict:
    """Build WebPage JSON-LD with speakable targeting key content sections."""
    canonical_url = f"{SITE_BASE_URL}/race/{rd['slug']}/"
    return {
        "@context": "https://schema.org",
        "@type": "WebPage",
        "name": build_seo_title(rd),
        "url": canonical_url,
        "dateModified": rd.get('_updated_date', date.today().isoformat()),
        "author": build_author_jsonld(),
        "isPartOf": {
            "@type": "WebSite",
            "name": "Gravel God Cycling",
            "url": SITE_BASE_URL,
        },
        "speakable": {
            "@type": "SpeakableSpecification",
            "cssSelector": [
                ".gg-overview-tagline",
                ".gg-verdict-text",
                ".gg-faq-answer",
            ],
        },
    }


def _build_breadcrumb_series_segment(rd: dict) -> str:
    """Build the series breadcrumb segment if the race belongs to a series."""
    series = rd.get('series', {})
    if series.get('id') and series.get('name'):
        return (
            f'<a href="{SITE_BASE_URL}/race/series/{esc(series["id"])}/">'
            f'{esc(series["name"])} Series</a>\n'
            f'    <span class="gg-breadcrumb-sep">&rsaquo;</span>\n    '
        )
    # Fallback: tier link
    return (
        f'<a href="{SITE_BASE_URL}/race/tier-{rd["tier"]}/">{esc(rd["tier_label"])}</a>\n'
        f'    <span class="gg-breadcrumb-sep">&rsaquo;</span>\n    '
    )


def build_nav_header(rd: dict, race_index: list) -> str:
    """Build visible navigation header with breadcrumb trail."""
    return get_site_header_html(active="races") + '''
  <div class="gg-reading-progress" id="gg-reading-progress"><div class="gg-reading-progress-bar" id="gg-reading-progress-bar"></div></div>
''' + f'''  <nav class="gg-breadcrumb" aria-label="Breadcrumb">
    <a href="{SITE_BASE_URL}/">Home</a>
    <span class="gg-breadcrumb-sep">&rsaquo;</span>
    <a href="{SITE_BASE_URL}/gravel-races/" id="gg-races-crumb">Gravel Races</a>
    <span class="gg-breadcrumb-sep">&rsaquo;</span>
    {_build_breadcrumb_series_segment(rd)}
    <span class="gg-breadcrumb-current">{esc(rd['name'])}</span>
  </nav>'''


def build_footer(rd: dict = None) -> str:
    """Build page footer with last-updated line and shared mega-footer."""
    updated = ''
    if rd and rd.get('_updated_date'):
        try:
            dt = datetime.strptime(rd['_updated_date'], '%Y-%m-%d')
            updated = f'<p class="gg-footer-updated">Last updated {dt.strftime("%B %Y")}</p>'
        except ValueError:
            pass
    return updated + get_mega_footer_html()


# ── CSS ────────────────────────────────────────────────────────

def get_page_css() -> str:
    """Return the full page CSS with brand tokens, self-hosted fonts, and editorial typography."""
    tokens = get_tokens_css()
    fonts = get_font_face_css("/race/assets/fonts")
    return f'''<style>
{fonts}

{tokens}

/* Skip link */
.gg-skip-link {{ position: absolute; top: -100px; left: 16px; background: var(--gg-color-gold); color: var(--gg-color-dark-brown); padding: 8px 16px; font-family: var(--gg-font-data); font-size: 12px; font-weight: 700; text-decoration: none; z-index: 999; border: var(--gg-border-standard); }}
.gg-skip-link:focus {{ top: 8px; outline: 3px solid var(--gg-color-near-black); outline-offset: 2px; }}

/* Focus indicators */
.gg-neo-brutalist-page a:focus-visible, .gg-neo-brutalist-page button:focus-visible, .gg-neo-brutalist-page [role="button"]:focus-visible, .gg-neo-brutalist-page .gg-btn:focus-visible {{ outline: 3px solid var(--gg-color-gold); outline-offset: 2px; }}
.gg-neo-brutalist-page .gg-faq-question:focus-visible {{ outline: 3px solid var(--gg-color-gold); outline-offset: -3px; }}

/* Mobile touch resets — targeted to interactive elements only */
.gg-neo-brutalist-page a,
.gg-neo-brutalist-page button,
.gg-neo-brutalist-page [role="button"],
.gg-neo-brutalist-page select,
.gg-neo-brutalist-page input,
.gg-neo-brutalist-page .gg-btn {{
  -webkit-tap-highlight-color: transparent;
  touch-action: manipulation;
}}

/* Active/pressed states — mobile-only tap feedback (no transform on desktop) */
@media (max-width: 768px) {{
  .gg-neo-brutalist-page .gg-btn:active {{ opacity: 0.85; }}
  .gg-neo-brutalist-page .gg-rating-tile:active {{ background: var(--gg-color-sand); }}
  .gg-neo-brutalist-page .gg-faq-question:active {{ background: var(--gg-color-sand); }}
  .gg-neo-brutalist-page .gg-toc a:active {{ color: var(--gg-color-gold); }}
  .gg-neo-brutalist-page .gg-similar-card:active {{ border-color: var(--gg-color-gold); background: var(--gg-color-sand); }}
  .gg-neo-brutalist-page .gg-pack-workout:active {{ border-color: var(--gg-color-teal); }}
  .gg-neo-brutalist-page .gg-pack-toggle-btn:active {{ border-color: var(--gg-color-primary-brown); color: var(--gg-color-primary-brown); }}
  .gg-neo-brutalist-page .gg-email-capture-btn:active {{ opacity: 0.85; }}
  .gg-neo-brutalist-page .gg-date-reminder-btn:active {{ opacity: 0.85; }}
  .gg-sticky-cta .gg-btn:active {{ opacity: 0.85; }}
  .gg-sticky-dismiss:active {{ opacity: 1; }}
  .gg-back-to-top:active {{ background: var(--gg-color-warm-paper); color: var(--gg-color-dark-brown); }}
}}
@media (max-width: 768px) and (prefers-reduced-motion: no-preference) {{
  .gg-neo-brutalist-page .gg-btn:active {{ transform: scale(0.98); }}
  .gg-sticky-cta .gg-btn:active {{ transform: scale(0.98); }}
}}

/* Utility */
.gg-mt-md {{ margin-top: var(--gg-spacing-md); }}

/* Smooth scrolling for anchor links */
html {{ scroll-behavior: smooth; }}
@media (prefers-reduced-motion: reduce) {{ html {{ scroll-behavior: auto; }} }}

/* Page canvas — without this the browser-default white body shows as a void
   around the 960px column on wide screens */
body {{ margin: 0; background: var(--gg-color-warm-paper); }}

/* Page wrapper */
.gg-neo-brutalist-page {{
  max-width: 1200px;
  margin: 0 auto;
  padding: 0 20px;
  font-family: var(--gg-font-data);
  color: var(--gg-color-dark-brown);
  line-height: 1.6;
  background: var(--gg-color-warm-paper);
}}
.gg-neo-brutalist-page *, .gg-neo-brutalist-page *::before, .gg-neo-brutalist-page *::after {{
  border-radius: 0 !important;
  box-shadow: none !important;
  box-sizing: border-box;
}}

/* Deterministic race-data changelog. The two-column shell exists only when
   this race has recent events, so empty feeds preserve the current layout. */
.gg-neo-brutalist-page .gg-page-body-with-latest {{ display: grid; grid-template-columns: minmax(0, 1fr) 220px; gap: var(--gg-spacing-lg); align-items: start; }}
.gg-neo-brutalist-page .gg-page-main {{ min-width: 0; }}
.gg-neo-brutalist-page .gg-latest {{ border: var(--gg-border-standard); padding: var(--gg-spacing-md); margin-top: var(--gg-spacing-lg); }}
.gg-neo-brutalist-page .gg-latest h2 {{ margin: 0 0 var(--gg-spacing-sm); font-family: var(--gg-font-data); font-size: var(--gg-font-size-xs); letter-spacing: var(--gg-letter-spacing-ultra-wide); color: var(--gg-color-gold); }}
.gg-neo-brutalist-page .gg-latest ol {{ list-style: none; padding: 0; margin: 0; }}
.gg-neo-brutalist-page .gg-latest-item {{ border-top: 1px solid var(--gg-color-tan); padding: var(--gg-spacing-sm) 0; font-family: var(--gg-font-editorial); font-size: var(--gg-font-size-xs); line-height: 1.45; }}
.gg-neo-brutalist-page .gg-latest-item:first-child {{ border-top: 0; padding-top: 0; }}
.gg-neo-brutalist-page .gg-latest-item time {{ display: block; margin-bottom: var(--gg-spacing-2xs); font-family: var(--gg-font-data); font-size: var(--gg-font-size-2xs); letter-spacing: var(--gg-letter-spacing-wider); text-transform: uppercase; color: var(--gg-color-secondary-brown); }}
.gg-neo-brutalist-page .gg-latest-item a {{ color: var(--gg-color-dark-brown); text-decoration-color: var(--gg-color-gold); text-underline-offset: 3px; }}
.gg-neo-brutalist-page .gg-latest-wire-link {{ display:inline-block;margin-top:var(--gg-spacing-xs);font-family:var(--gg-font-data);font-size:var(--gg-font-size-2xs);color:var(--gg-color-secondary-brown);text-underline-offset:3px; }}
.gg-neo-brutalist-page .gg-race-watch {{ margin-top:var(--gg-spacing-sm);padding-top:var(--gg-spacing-sm);border-top:1px solid var(--gg-color-tan);font-family:var(--gg-font-data);font-size:var(--gg-font-size-2xs); }}
.gg-neo-brutalist-page .gg-latest-empty .gg-race-watch {{ margin-top:0;padding-top:0;border-top:0; }}
.gg-neo-brutalist-page .gg-race-watch-toggle {{ padding:0;border:0;background:transparent;color:var(--gg-color-dark-brown);font:inherit;font-weight:700;text-align:left;cursor:pointer; }}
.gg-neo-brutalist-page .gg-race-watch-toggle span {{ font-weight:400; }}
.gg-neo-brutalist-page .gg-race-watch-form {{ margin-top:var(--gg-spacing-sm); }}
.gg-neo-brutalist-page .gg-race-watch-form label {{ display:block; }}
.gg-neo-brutalist-page .gg-race-watch-form input[type=email] {{ width:100%;box-sizing:border-box;margin:var(--gg-spacing-2xs) 0;border:var(--gg-border-standard);padding:var(--gg-spacing-xs);font:inherit;background:var(--gg-color-cream); }}
.gg-neo-brutalist-page .gg-race-watch-form button {{ border:var(--gg-border-standard);padding:var(--gg-spacing-xs) var(--gg-spacing-sm);background:var(--gg-color-gold);font:inherit;font-weight:700;cursor:pointer; }}
.gg-neo-brutalist-page .gg-honeypot {{ position:absolute;left:-9999px;width:1px;height:1px; }}
.gg-neo-brutalist-page .gg-race-watch-success {{ margin:var(--gg-spacing-xs) 0 0;color:var(--gg-color-teal);font-weight:700; }}

/* Hero — clean editorial masthead: name left, score right */
.gg-neo-brutalist-page .gg-hero {{ background: var(--gg-color-warm-paper); color: var(--gg-color-dark-brown); padding: 48px 32px; border-bottom: 2px solid var(--gg-color-gold); margin-bottom: 0; display: flex; align-items: flex-end; justify-content: space-between; gap: 32px; }}
.gg-neo-brutalist-page .gg-hero-content {{ flex: 1; min-width: 0; }}
.gg-neo-brutalist-page .gg-hero-tier {{ display: inline-block; font-family: var(--gg-font-data); font-size: var(--gg-font-size-2xs); font-weight: var(--gg-font-weight-bold); letter-spacing: var(--gg-letter-spacing-ultra-wide); text-transform: uppercase; color: var(--gg-color-secondary-brown); margin-bottom: var(--gg-spacing-sm); }}
.gg-neo-brutalist-page .gg-series-badge {{ display: inline-block; margin-left: 12px; color: var(--gg-color-teal); font-family: var(--gg-font-data); font-size: 11px; font-weight: var(--gg-font-weight-bold); letter-spacing: var(--gg-letter-spacing-wider); text-transform: uppercase; text-decoration: none; border-bottom: 1px solid var(--gg-color-teal); padding-bottom: 1px; }}
.gg-neo-brutalist-page .gg-series-badge:hover {{ color: var(--gg-color-dark-teal); }}
.gg-neo-brutalist-page .gg-hero h1 {{ font-family: var(--gg-font-editorial); font-size: 42px; font-weight: var(--gg-font-weight-bold); line-height: 1.05; letter-spacing: var(--gg-letter-spacing-tight); margin: 0; color: var(--gg-color-dark-brown); }}
.gg-neo-brutalist-page .gg-hero-vitals {{ font-family: var(--gg-font-data); font-size: 11px; color: var(--gg-color-secondary-brown); letter-spacing: 1px; text-transform: uppercase; margin-top: 14px; }}
.gg-neo-brutalist-page .gg-hero-verdict {{ max-width: 620px; margin: 18px 0 0; font-family: var(--gg-font-editorial); font-size: var(--gg-font-size-base); line-height: var(--gg-line-height-relaxed); color: var(--gg-color-primary-brown); }}
.gg-neo-brutalist-page .gg-hero-verdict span {{ display: block; margin-bottom: 4px; font-family: var(--gg-font-data); font-size: 10px; font-weight: 700; letter-spacing: var(--gg-letter-spacing-ultra-wide); color: var(--gg-color-gold); }}
.gg-neo-brutalist-page .gg-hero-scores {{ display: flex; gap: 28px; flex-shrink: 0; align-items: flex-start; }}
.gg-neo-brutalist-page .gg-hero-score {{ text-align: center; flex-shrink: 0; }}
.gg-neo-brutalist-page .gg-hero-score--rider {{ padding-left: 28px; border-left: 2px solid var(--gg-color-cream); max-width: 130px; }}
.gg-neo-brutalist-page .gg-hero-rider-number {{ color: var(--gg-color-teal); }}
.gg-neo-brutalist-page .gg-hero-rider-empty {{ color: var(--gg-color-tan); }}
.gg-neo-brutalist-page a.gg-hero-rider-ask {{ display: block; text-decoration: underline; text-underline-offset: 3px; color: var(--gg-color-teal); }}
@media (max-width: 700px) {{ .gg-neo-brutalist-page .gg-hero-scores {{ gap: 18px; }} .gg-neo-brutalist-page .gg-hero-score--rider {{ padding-left: 18px; }} }}
.gg-neo-brutalist-page .gg-hero-score-number {{ font-family: var(--gg-font-editorial); font-size: 72px; font-weight: var(--gg-font-weight-bold); line-height: 1; color: var(--gg-color-gold); }}
.gg-neo-brutalist-page .gg-hero-score-label {{ font-family: var(--gg-font-data); font-size: 10px; font-weight: var(--gg-font-weight-bold); letter-spacing: 3px; text-transform: uppercase; color: var(--gg-color-secondary-brown); margin-top: 4px; }}

/* Spine: compact evidence navigation and the editorial-to-training hinge */
.gg-neo-brutalist-page .gg-breakdown {{ margin: 0 0 32px; border: 1px solid var(--gg-color-tan); background: var(--gg-color-warm-paper); }}
.gg-neo-brutalist-page .gg-breakdown-head {{ display: flex; align-items: baseline; justify-content: space-between; gap: 16px; padding: 14px 18px; border-bottom: 1px solid var(--gg-color-gold); }}
.gg-neo-brutalist-page .gg-breakdown-head span {{ font-size: 11px; font-weight: 700; letter-spacing: var(--gg-letter-spacing-ultra-wide); color: var(--gg-color-dark-brown); }}
.gg-neo-brutalist-page .gg-breakdown-head p {{ margin: 0; font-family: var(--gg-font-editorial); font-size: 12px; color: var(--gg-color-secondary-brown); }}
.gg-neo-brutalist-page .gg-breakdown-grid {{ display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); }}
.gg-neo-brutalist-page .gg-breakdown-tile {{ min-height: 104px; padding: 16px; border-right: 1px solid var(--gg-color-tan); border-bottom: 1px solid var(--gg-color-tan); color: var(--gg-color-dark-brown); text-decoration: none; }}
.gg-neo-brutalist-page .gg-breakdown-tile:nth-child(4n) {{ border-right: none; }}
.gg-neo-brutalist-page .gg-breakdown-tile span {{ display: block; font-size: 11px; font-weight: 700; letter-spacing: var(--gg-letter-spacing-wider); text-transform: uppercase; color: var(--gg-color-teal); }}
.gg-neo-brutalist-page .gg-breakdown-tile small {{ display: block; margin-top: 8px; font-family: var(--gg-font-editorial); font-size: 11px; line-height: 1.45; color: var(--gg-color-secondary-brown); }}
.gg-neo-brutalist-page .gg-breakdown-tile:hover, .gg-neo-brutalist-page .gg-breakdown-tile:focus-visible {{ background: var(--gg-color-sand); outline: 2px solid var(--gg-color-gold); outline-offset: -2px; }}
.gg-neo-brutalist-page .gg-training-transition {{ margin: 44px 0 16px; padding: 26px 28px; border: 2px solid var(--gg-color-gold); text-align: center; background: var(--gg-color-warm-paper); }}
.gg-neo-brutalist-page .gg-training-transition span {{ display: block; font-size: 11px; font-weight: 700; letter-spacing: var(--gg-letter-spacing-ultra-wide); color: var(--gg-color-gold); }}
.gg-neo-brutalist-page .gg-training-transition p {{ margin: 8px 0 0; font-family: var(--gg-font-editorial); font-size: var(--gg-font-size-md); color: var(--gg-color-dark-brown); }}
.gg-neo-brutalist-page .gg-deep-dive {{ margin-top: 32px; }}
.gg-neo-brutalist-page .gg-deep-dive::before {{ content: 'DEEP DIVE'; display: block; margin-bottom: 12px; font-size: 11px; font-weight: 700; letter-spacing: var(--gg-letter-spacing-ultra-wide); color: var(--gg-color-secondary-brown); }}
.gg-neo-brutalist-page .gg-history-disclosure {{ margin-top: 24px; border-top: 1px solid var(--gg-color-gold); }}
.gg-neo-brutalist-page .gg-history-disclosure summary {{ padding: 12px 0; cursor: pointer; font-family: var(--gg-font-data); font-size: 11px; font-weight: 700; letter-spacing: var(--gg-letter-spacing-wider); text-transform: uppercase; color: var(--gg-color-teal); }}
.gg-neo-brutalist-page .gg-history-body {{ padding: 4px 0 8px; }}

/* TOC — sticky with scroll-spy */
.gg-neo-brutalist-page .gg-toc {{
  position: sticky; top: var(--gg-header-height, 72px); z-index: 50;
  background: var(--gg-color-warm-paper);
  padding: 16px 20px;
  border-bottom: 1px solid var(--gg-color-gold);
  margin-bottom: 32px;
}}
.gg-neo-brutalist-page .gg-toc-toggle {{
  display: none; /* Hidden on desktop */
}}
.gg-neo-brutalist-page .gg-toc-links {{
  display: flex; flex-wrap: wrap; gap: 8px 20px;
}}
.gg-neo-brutalist-page .gg-toc a {{
  color: var(--gg-color-secondary-brown); text-decoration: none;
  font-family: var(--gg-font-data); font-size: 11px; font-weight: 700;
  letter-spacing: var(--gg-letter-spacing-wider); text-transform: uppercase;
  transition: color 0.2s; padding: 2px 0;
  border-bottom: 2px solid transparent;
}}
.gg-neo-brutalist-page .gg-toc a:hover {{ color: var(--gg-color-gold); }}
.gg-neo-brutalist-page .gg-toc a.gg-toc-active {{
  color: var(--gg-color-gold);
  border-bottom-color: var(--gg-color-gold);
}}
/* TOC — mobile: collapsible dropdown */
@media (max-width: 768px) {{
  .gg-neo-brutalist-page .gg-page-body-with-latest {{ grid-template-columns: minmax(0, 1fr); }}
  .gg-neo-brutalist-page .gg-latest {{ grid-row: 1; margin-top: var(--gg-spacing-md); }}
  .gg-neo-brutalist-page .gg-toc {{ position: sticky; top: var(--gg-header-height, 56px); padding: 0; }}
  .gg-neo-brutalist-page .gg-toc-toggle {{
    display: flex; align-items: center; justify-content: space-between;
    width: 100%; padding: 12px 20px;
    background: none; border: none; cursor: pointer;
    font-family: var(--gg-font-data); font-size: 11px; font-weight: 700;
    letter-spacing: var(--gg-letter-spacing-wider); text-transform: uppercase;
    color: var(--gg-color-dark-brown);
  }}
  .gg-neo-brutalist-page .gg-toc-toggle-icon {{
    font-size: 16px; color: var(--gg-color-secondary-brown);
    transition: transform 0.2s;
  }}
  .gg-neo-brutalist-page .gg-toc-toggle[aria-expanded="true"] .gg-toc-toggle-icon {{
    transform: rotate(45deg);
  }}
  .gg-neo-brutalist-page .gg-toc-links {{
    display: none; flex-direction: column; gap: 0;
    padding: 0 20px 12px;
    border-top: 1px solid var(--gg-color-tan);
  }}
  .gg-neo-brutalist-page .gg-toc-links.is-open {{ display: flex; }}
  .gg-neo-brutalist-page .gg-toc a {{ padding: 8px 0; border-bottom: none; }}
}}

/* Section common — Variant F: warm paper bg, gold hairlines */
.gg-neo-brutalist-page .gg-section {{ margin-bottom: 32px; border: 1px solid var(--gg-color-tan); background: var(--gg-color-warm-paper); }}
.gg-neo-brutalist-page .gg-section-header {{ background: var(--gg-color-warm-paper); color: var(--gg-color-dark-brown); padding: 14px 20px; display: flex; align-items: center; gap: 12px; border-bottom: 1px solid var(--gg-color-gold); }}
.gg-neo-brutalist-page .gg-section-kicker {{ font-family: var(--gg-font-data); font-size: var(--gg-font-size-2xs); font-weight: 700; letter-spacing: var(--gg-letter-spacing-ultra-wide); text-transform: uppercase; color: var(--gg-color-gold); white-space: nowrap; }}
.gg-neo-brutalist-page .gg-section-title {{ font-family: var(--gg-font-editorial); font-size: var(--gg-font-size-md); font-weight: var(--gg-font-weight-semibold); letter-spacing: var(--gg-letter-spacing-normal); color: var(--gg-color-dark-brown); margin: 0; }}
.gg-neo-brutalist-page .gg-section-body {{ padding: 24px 20px; }}
/* Mobile collapsible sections — chevron indicator */
.gg-neo-brutalist-page .gg-section-chevron {{ margin-left: auto; font-size: 16px; color: var(--gg-color-secondary-brown); }}
@media (prefers-reduced-motion: no-preference) {{ .gg-neo-brutalist-page .gg-section-chevron {{ transition: transform 0.2s; }} }}
.gg-neo-brutalist-page .gg-section-collapsible .gg-section-header {{ border-bottom-color: var(--gg-color-tan); }}
.gg-neo-brutalist-page .gg-section-collapsible:not(.gg-section-collapsed) .gg-section-header {{ border-bottom-color: var(--gg-color-gold); }}
/* Editorial font for prose paragraphs — data labels and stats keep monospace */
.gg-neo-brutalist-page .gg-section-body > p,
.gg-neo-brutalist-page .gg-section-body .gg-prose p,
.gg-neo-brutalist-page .gg-section-body > .gg-overview-tagline {{
  font-family: var(--gg-font-editorial);
  font-size: var(--gg-font-size-base);
  line-height: var(--gg-line-height-prose);
}}

/* Section header variant: dark — now uses primary-brown text on warm paper */
.gg-neo-brutalist-page .gg-section-header--dark {{ background: var(--gg-color-warm-paper); }}
.gg-neo-brutalist-page .gg-section-header--dark .gg-section-kicker {{ color: var(--gg-color-gold); }}

/* Section variant: accent (subtle warm bg) */
.gg-neo-brutalist-page .gg-section--accent {{ background: var(--gg-color-warm-paper); }}

/* Section variant: dark — now warm-paper with brown text (no dark backgrounds) */
.gg-neo-brutalist-page .gg-section--dark {{ background: var(--gg-color-warm-paper); }}
.gg-neo-brutalist-page .gg-section--dark .gg-section-body {{ color: var(--gg-color-primary-brown); }}
.gg-neo-brutalist-page .gg-section--dark .gg-prose {{ color: var(--gg-color-primary-brown); }}
.gg-neo-brutalist-page .gg-section--dark .gg-prose p {{ color: var(--gg-color-primary-brown); }}
.gg-neo-brutalist-page .gg-section--dark .gg-prose strong {{ color: var(--gg-color-dark-brown); }}
.gg-neo-brutalist-page .gg-section--dark .gg-timeline {{ border-left-color: var(--gg-color-gold); }}
.gg-neo-brutalist-page .gg-section--dark .gg-timeline-text {{ color: var(--gg-color-primary-brown); }}
.gg-neo-brutalist-page .gg-section--dark .gg-verdict-grid {{ gap: 16px; }}
.gg-neo-brutalist-page .gg-section--dark .gg-verdict-box--race {{ background: var(--gg-color-warm-paper); border-color: var(--gg-color-tan); }}
.gg-neo-brutalist-page .gg-section--dark .gg-verdict-box--skip {{ background: var(--gg-color-warm-paper); border-color: var(--gg-color-tan); }}
.gg-neo-brutalist-page .gg-section--dark .gg-verdict-box-title {{ color: var(--gg-color-dark-brown); }}
.gg-neo-brutalist-page .gg-section--dark .gg-verdict-list li {{ color: var(--gg-color-primary-brown); }}
.gg-neo-brutalist-page .gg-section--dark .gg-verdict-bottom-line {{ background: var(--gg-color-warm-paper); border-color: var(--gg-color-gold); color: var(--gg-color-primary-brown); }}
.gg-neo-brutalist-page .gg-section--dark .gg-verdict-bottom-line strong {{ color: var(--gg-color-gold); }}

/* Section variant: teal accent (teal top border) */
.gg-neo-brutalist-page .gg-section--teal-accent {{ border-top: 2px solid var(--gg-color-teal); }}

/* Section header variant: teal — now warm-paper with teal text */
.gg-neo-brutalist-page .gg-section-header--teal {{ background: var(--gg-color-warm-paper); border-bottom-color: var(--gg-color-teal); }}
.gg-neo-brutalist-page .gg-section-header--teal .gg-section-title {{ color: var(--gg-color-teal); }}
.gg-neo-brutalist-page .gg-section-header--teal .gg-section-kicker {{ color: var(--gg-color-teal); opacity: 0.6; }}

/* Section header variant: gold — now warm-paper with gold text */
.gg-neo-brutalist-page .gg-section-header--gold {{ background: var(--gg-color-warm-paper); border-bottom-color: var(--gg-color-gold); }}
.gg-neo-brutalist-page .gg-section-header--gold .gg-section-title {{ color: var(--gg-color-gold); }}
.gg-neo-brutalist-page .gg-section-header--gold .gg-section-kicker {{ color: var(--gg-color-gold); opacity: 0.6; }}

/* Stat cards */
.gg-neo-brutalist-page .gg-stat-grid {{ display: grid; grid-template-columns: repeat(3, 1fr); gap: 16px; }}
.gg-neo-brutalist-page .gg-stat-card {{ border: 1px solid var(--gg-color-tan); padding: var(--gg-spacing-md); text-align: center; background: var(--gg-color-warm-paper); transition: border-color var(--gg-transition-hover); }}
.gg-neo-brutalist-page .gg-stat-card:hover {{ border-color: var(--gg-color-gold); }}
.gg-neo-brutalist-page .gg-stat-value {{ font-family: var(--gg-font-editorial); font-size: var(--gg-font-size-xl); font-weight: var(--gg-font-weight-bold); color: var(--gg-color-dark-brown); line-height: var(--gg-line-height-tight); }}
.gg-neo-brutalist-page .gg-stat-label {{ font-family: var(--gg-font-data); font-size: var(--gg-font-size-2xs); font-weight: var(--gg-font-weight-bold); letter-spacing: var(--gg-letter-spacing-wider); text-transform: uppercase; color: var(--gg-color-gold); margin-top: var(--gg-spacing-2xs); }}

/* Calendar export */
.gg-neo-brutalist-page .gg-calendar-export {{ display: flex; gap: 8px; margin-top: 12px; flex-wrap: wrap; }}
.gg-neo-brutalist-page .gg-cal-btn {{ font-family: var(--gg-font-data); font-size: 11px; font-weight: 700; letter-spacing: var(--gg-letter-spacing-wider); text-transform: uppercase; padding: 6px 14px; border: 2px solid var(--gg-color-dark-brown); text-decoration: none; transition: background var(--gg-transition-hover), color var(--gg-transition-hover); cursor: pointer; }}
.gg-neo-brutalist-page .gg-cal-btn--google {{ background: var(--gg-color-warm-paper); color: var(--gg-color-dark-brown); }}
.gg-neo-brutalist-page .gg-cal-btn--google:hover {{ background: var(--gg-color-teal); color: var(--gg-color-white); }}
.gg-neo-brutalist-page .gg-cal-btn--ics {{ background: var(--gg-color-warm-paper); color: var(--gg-color-dark-brown); }}
.gg-neo-brutalist-page .gg-cal-btn--ics:hover {{ background: var(--gg-color-gold); color: var(--gg-color-dark-brown); }}

/* Difficulty gauge */

/* Nearby races — in-content cross-links */
.gg-neo-brutalist-page .gg-nearby-races {{ margin-top: 16px; padding: 10px 16px; background: var(--gg-color-sand); border: 1px solid var(--gg-color-tan); font-family: var(--gg-font-data); font-size: 11px; }}
.gg-neo-brutalist-page .gg-nearby-label {{ font-weight: 700; letter-spacing: var(--gg-letter-spacing-wider); color: var(--gg-color-gold); }}
.gg-neo-brutalist-page .gg-nearby-races a {{ color: var(--gg-color-primary-brown); text-decoration: none; }}
.gg-neo-brutalist-page .gg-nearby-races a:hover {{ color: var(--gg-color-gold); text-decoration: underline; }}

/* Overview tagline — editorial lead */
.gg-neo-brutalist-page .gg-overview-tagline {{ font-family: var(--gg-font-editorial); font-size: var(--gg-font-size-md); font-style: italic; line-height: var(--gg-line-height-prose); color: var(--gg-color-primary-brown); margin: 0 0 20px 0; }}

/* Map embed */
.gg-neo-brutalist-page .gg-map-embed {{ border: var(--gg-border-subtle); margin-bottom: 16px; overflow: hidden; }}
.gg-neo-brutalist-page .gg-map-embed iframe {{ width: 100%; height: 500px; border: none; display: block; }}
.gg-neo-brutalist-page .gg-official-route {{ margin-bottom: 16px; }}
.gg-neo-brutalist-page .gg-official-route .gg-map-embed {{ margin-bottom: 0; }}
.gg-neo-brutalist-page .gg-official-route-map {{ background: var(--gg-color-near-black); margin: 0; overflow: hidden; max-height: 560px; width: 100%; }}
.gg-neo-brutalist-page .gg-official-route-map__svg {{ width: 100%; height: 100%; display: block; }}
.gg-neo-brutalist-page .gg-official-route-map__glow {{ fill: none; stroke: var(--gg-color-light-teal); stroke-width: 7; stroke-linecap: round; stroke-linejoin: round; opacity: 0.2; }}
.gg-neo-brutalist-page .gg-official-route-map__line {{ fill: none; stroke: var(--gg-color-teal); stroke-width: 2.5; stroke-linecap: round; stroke-linejoin: round; }}
.gg-neo-brutalist-page .gg-official-route-link {{ font-family: var(--gg-font-data); font-size: var(--gg-font-size-2xs); letter-spacing: var(--gg-letter-spacing-wide); text-transform: uppercase; color: var(--gg-color-secondary-brown); padding: var(--gg-spacing-sm) var(--gg-spacing-md); background: var(--gg-color-warm-paper); border: var(--gg-border-subtle); border-top: none; margin: 0; overflow-wrap: anywhere; }}
.gg-neo-brutalist-page .gg-official-route-link:first-child {{ border-top: var(--gg-border-subtle); }}
.gg-neo-brutalist-page .gg-official-route-link a {{ color: var(--gg-color-teal); text-decoration: underline; text-underline-offset: 2px; }}

/* Prose — editorial font */
.gg-neo-brutalist-page .gg-prose {{ max-width: 68ch; font-family: var(--gg-font-editorial); font-size: var(--gg-font-size-base); line-height: var(--gg-line-height-prose); color: var(--gg-color-dark-brown); }}
.gg-neo-brutalist-page .gg-prose p {{ margin-bottom: 14px; }}
.gg-neo-brutalist-page .gg-prose p:last-child {{ margin-bottom: 0; }}

/* Timeline */
.gg-neo-brutalist-page .gg-timeline {{ border-left: var(--gg-border-standard); border-left-color: var(--gg-color-gold); margin: 16px 0 0 12px; padding-left: 20px; }}
.gg-neo-brutalist-page .gg-timeline-item {{ position: relative; margin-bottom: 16px; padding-bottom: 4px; opacity: 0; transform: translateY(10px); transition: opacity 0.4s, transform 0.4s; }}
.gg-neo-brutalist-page .gg-timeline-item.is-visible {{ opacity: 1; transform: translateY(0); }}
.gg-neo-brutalist-page .gg-timeline-item::before {{ content: ''; position: absolute; left: -27px; top: 6px; width: 10px; height: 10px; background: var(--gg-color-gold); border: 2px solid var(--gg-color-dark-brown); }}
.gg-neo-brutalist-page .gg-timeline-text {{ font-family: var(--gg-font-editorial); font-size: var(--gg-font-size-xs); color: var(--gg-color-dark-brown); line-height: 1.5; }}

/* Surface breakdown chart */
.gg-neo-brutalist-page .gg-surface-breakdown {{ border: var(--gg-border-standard); padding: var(--gg-spacing-md); background: var(--gg-color-warm-paper); margin-bottom: 20px; }}
.gg-neo-brutalist-page .gg-surface-header {{ font-family: var(--gg-font-data); font-size: 10px; font-weight: 700; letter-spacing: var(--gg-letter-spacing-wider); text-transform: uppercase; color: var(--gg-color-warm-brown); margin-bottom: 12px; }}
.gg-neo-brutalist-page .gg-surface-row {{ margin-bottom: 10px; }}
.gg-neo-brutalist-page .gg-surface-row:last-child {{ margin-bottom: 0; }}
.gg-neo-brutalist-page .gg-surface-dist {{ font-family: var(--gg-font-data); font-size: var(--gg-font-size-xs); font-weight: 700; text-transform: uppercase; letter-spacing: 1px; margin-bottom: 4px; color: var(--gg-color-dark-brown); }}
.gg-neo-brutalist-page .gg-surface-bar {{ display: flex; height: 24px; border: 1px solid var(--gg-color-dark-brown); overflow: hidden; }}
.gg-neo-brutalist-page .gg-surface-seg {{ display: flex; align-items: center; justify-content: center; font-family: var(--gg-font-data); font-size: 9px; font-weight: 700; color: var(--gg-color-white); text-transform: uppercase; letter-spacing: 0.5px; white-space: nowrap; overflow: hidden; }}
.gg-neo-brutalist-page .gg-surface-legend {{ display: flex; flex-wrap: wrap; gap: 8px; margin-top: 4px; }}
.gg-neo-brutalist-page .gg-surface-legend-item {{ font-family: var(--gg-font-data); font-size: 10px; color: var(--gg-color-dark-brown); display: flex; align-items: center; gap: 4px; text-transform: capitalize; }}
.gg-neo-brutalist-page .gg-surface-legend-dot {{ width: 8px; height: 8px; border: 1px solid var(--gg-color-dark-brown); flex-shrink: 0; }}

/* Tire picks */
.gg-neo-brutalist-page .gg-tire-badges {{ display: flex; gap: 8px; margin-bottom: 16px; }}
.gg-neo-brutalist-page .gg-tire-badge {{ font-family: var(--gg-font-data); font-size: 10px; font-weight: 700; letter-spacing: var(--gg-letter-spacing-wider); text-transform: uppercase; color: var(--gg-color-teal); border: 2px solid var(--gg-color-teal); padding: 2px 10px; }}
.gg-neo-brutalist-page .gg-tire-list {{ display: flex; flex-direction: column; gap: 0; }}
.gg-neo-brutalist-page .gg-tire-pick {{ display: flex; gap: 12px; padding: 12px 0; border-bottom: 1px solid var(--gg-color-muted-tan); }}
.gg-neo-brutalist-page .gg-tire-pick:last-child {{ border-bottom: none; }}
.gg-neo-brutalist-page .gg-tire-rank {{ font-family: var(--gg-font-data); font-size: var(--gg-font-size-xl); font-weight: 700; color: var(--gg-color-gold); min-width: 28px; text-align: center; line-height: 1; padding-top: 2px; }}
.gg-neo-brutalist-page .gg-tire-info {{ flex: 1; }}
.gg-neo-brutalist-page .gg-tire-name {{ font-family: var(--gg-font-data); font-size: var(--gg-font-size-sm); font-weight: 700; text-transform: uppercase; letter-spacing: 1px; color: var(--gg-color-dark-brown); }}
.gg-neo-brutalist-page .gg-tire-link {{ color: inherit; text-decoration: underline; text-decoration-thickness: 2px; text-underline-offset: 3px; }}
.gg-neo-brutalist-page .gg-tire-link:hover {{ color: var(--gg-color-teal); }}
.gg-neo-brutalist-page .gg-tire-meta {{ font-family: var(--gg-font-data); font-size: var(--gg-font-size-xs); color: var(--gg-color-secondary-brown); margin-top: 2px; }}
.gg-neo-brutalist-page .gg-tire-why {{ font-family: var(--gg-font-editorial); font-size: var(--gg-font-size-xs); color: var(--gg-color-primary-brown); margin-top: 4px; line-height: var(--gg-line-height-relaxed); }}
.gg-neo-brutalist-page .gg-tire-split {{ border: var(--gg-border-subtle); padding: 12px 16px; background: var(--gg-color-warm-paper); margin-top: 16px; }}
.gg-neo-brutalist-page .gg-tire-split-label {{ font-family: var(--gg-font-data); font-size: 10px; font-weight: 700; letter-spacing: var(--gg-letter-spacing-wider); text-transform: uppercase; color: var(--gg-color-teal); }}
.gg-neo-brutalist-page .gg-tire-split-combo {{ font-family: var(--gg-font-data); font-size: var(--gg-font-size-xs); color: var(--gg-color-dark-brown); font-weight: 700; }}
.gg-neo-brutalist-page .gg-tire-split-why {{ display: block; font-family: var(--gg-font-editorial); font-size: var(--gg-font-size-xs); color: var(--gg-color-secondary-brown); margin-top: 4px; line-height: var(--gg-line-height-relaxed); }}

/* Tire guide callout */
.gg-neo-brutalist-page .gg-tire-callout {{ margin: 16px 0; }}
.gg-neo-brutalist-page .gg-tire-callout-link {{ display: block; padding: 16px 20px; border: 2px solid var(--gg-color-gold); text-decoration: none; color: var(--gg-color-dark-brown); transition: border-color 0.2s, background 0.2s; }}
.gg-neo-brutalist-page .gg-tire-callout-link:hover {{ border-color: var(--gg-color-light-gold); background: rgba(183,149,11,0.04); }}
.gg-neo-brutalist-page .gg-tire-callout-label {{ display: block; font-family: var(--gg-font-data); font-size: 10px; font-weight: 700; letter-spacing: var(--gg-letter-spacing-wider); text-transform: uppercase; color: var(--gg-color-teal); margin-bottom: 4px; }}
.gg-neo-brutalist-page .gg-tire-callout-text {{ display: block; font-family: var(--gg-font-editorial); font-size: 14px; line-height: 1.5; }}
.gg-neo-brutalist-page .gg-tire-callout-detail {{ display: block; font-family: var(--gg-font-data); font-size: 11px; color: var(--gg-color-secondary-brown); margin-top: 4px; letter-spacing: 0.5px; }}

/* Coaching teaser */
.gg-neo-brutalist-page .gg-coaching-teaser {{ margin: 24px 0; border: 2px solid var(--gg-color-sand); padding: 20px 24px; }}
.gg-neo-brutalist-page .gg-coaching-teaser-label {{ display: block; font-family: var(--gg-font-data); font-size: 10px; font-weight: 700; letter-spacing: var(--gg-letter-spacing-wider); text-transform: uppercase; color: var(--gg-color-teal); margin-bottom: 8px; }}
.gg-neo-brutalist-page .gg-coaching-teaser-quote {{ margin-bottom: 16px; }}
.gg-neo-brutalist-page .gg-coaching-teaser-quote p {{ font-family: var(--gg-font-editorial); font-size: 15px; font-style: italic; line-height: 1.6; color: var(--gg-color-dark-brown); margin: 0; }}
.gg-neo-brutalist-page .gg-coaching-teaser-body p {{ font-family: var(--gg-font-editorial); font-size: 13px; line-height: 1.6; color: var(--gg-color-secondary-brown); margin: 0 0 12px; }}

/* Suffering zones */
.gg-neo-brutalist-page .gg-suffering-zone {{ border: var(--gg-border-subtle); margin-bottom: 12px; display: flex; background: var(--gg-color-warm-paper); opacity: 0; transform: translateX(-30px); transition: opacity 0.5s, transform 0.5s; }}
.gg-neo-brutalist-page .gg-suffering-zone.is-visible {{ opacity: 1; transform: translateX(0); }}
.gg-neo-brutalist-page .gg-suffering-mile {{ background: var(--gg-color-teal); color: var(--gg-color-white); min-width: 80px; display: flex; flex-direction: column; align-items: center; justify-content: center; padding: 12px; border-right: var(--gg-border-width-subtle) solid var(--gg-color-dark-brown); }}
.gg-neo-brutalist-page .gg-suffering-mile-num {{ font-family: var(--gg-font-data); font-size: var(--gg-font-size-xl); font-weight: 700; }}
.gg-neo-brutalist-page .gg-suffering-mile-label {{ font-family: var(--gg-font-data); font-size: 9px; letter-spacing: var(--gg-letter-spacing-wider); text-transform: uppercase; color: rgba(255,255,255,0.7); }}
.gg-neo-brutalist-page .gg-suffering-content {{ padding: 12px 16px; flex: 1; }}
.gg-neo-brutalist-page .gg-suffering-name {{ font-family: var(--gg-font-data); font-size: var(--gg-font-size-sm); font-weight: 700; text-transform: uppercase; letter-spacing: 1px; margin-bottom: 4px; }}
.gg-neo-brutalist-page .gg-suffering-desc {{ font-family: var(--gg-font-editorial); font-size: 12px; color: var(--gg-color-secondary-brown); line-height: 1.5; }}

/* Course photos + preview GIF */
.gg-neo-brutalist-page .gg-photo-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 12px; margin-bottom: 24px; }}
.gg-neo-brutalist-page .gg-photo-item {{ margin: 0; border: 2px solid var(--gg-color-dark-brown); }}
.gg-neo-brutalist-page .gg-photo-item img {{ display: block; width: 100%; aspect-ratio: 3/2; object-fit: cover; }}
.gg-neo-brutalist-page .gg-photo-item .gg-photo-credit {{ display: block; font-family: var(--gg-font-data); font-size: 9px; letter-spacing: var(--gg-letter-spacing-wider); text-transform: uppercase; color: var(--gg-color-secondary-brown); padding: 4px 8px; background: var(--gg-color-warm-paper); }}
.gg-neo-brutalist-page .gg-gif-gallery {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 12px; margin: 24px 0; }}
.gg-neo-brutalist-page .gg-gif-gallery .gg-course-preview {{ margin: 0; }}
.gg-neo-brutalist-page .gg-course-preview {{ margin: 24px 0; border: 2px solid var(--gg-color-dark-brown); }}
.gg-neo-brutalist-page .gg-preview-gif {{ display: block; width: 100%; aspect-ratio: 16/9; object-fit: cover; }}
.gg-neo-brutalist-page .gg-course-preview .gg-photo-credit {{ display: block; font-family: var(--gg-font-data); font-size: 9px; letter-spacing: var(--gg-letter-spacing-wider); text-transform: uppercase; color: var(--gg-color-secondary-brown); padding: 4px 8px; background: var(--gg-color-warm-paper); }}

/* Interactive rating: one radar at a time with criterion-level explanations */
.gg-neo-brutalist-page .gg-rating-tablist {{ display: grid; grid-template-columns: 1fr 1fr; border: 1px solid var(--gg-color-tan); border-bottom-color: var(--gg-color-gold); }}
.gg-neo-brutalist-page .gg-rating-tablist button {{ padding: 14px 16px; border: 0; border-right: 1px solid var(--gg-color-tan); background: var(--gg-color-warm-paper); cursor: pointer; font-family: var(--gg-font-data); font-size: 11px; font-weight: 700; letter-spacing: var(--gg-letter-spacing-wider); text-transform: uppercase; color: var(--gg-color-secondary-brown); }}
.gg-neo-brutalist-page .gg-rating-tablist button:last-child {{ border-right: 0; }}
.gg-neo-brutalist-page .gg-rating-tablist button[aria-selected="true"] {{ background: var(--gg-color-sand); color: var(--gg-color-dark-brown); border-bottom: 3px solid var(--gg-color-gold); }}
.gg-neo-brutalist-page .gg-rating-tablist button span {{ color: var(--gg-color-teal); }}
.gg-neo-brutalist-page .gg-rating-panel {{ display: grid; grid-template-columns: minmax(300px, 1.1fr) minmax(260px, .9fr); grid-template-areas: 'summary summary' 'radar tiles' 'radar detail'; gap: 16px; padding-top: 20px; }}
.gg-neo-brutalist-page .gg-rating-panel[hidden] {{ display: none; }}
.gg-neo-brutalist-page .gg-rating-summary {{ grid-area: summary; padding: 18px 20px; border: 1px solid var(--gg-color-gold); background: var(--gg-color-sand); }}
.gg-neo-brutalist-page .gg-rating-summary span {{ display: block; font-family: var(--gg-font-data); font-size: 10px; font-weight: 700; letter-spacing: var(--gg-letter-spacing-ultra-wide); text-transform: uppercase; color: var(--gg-color-teal); }}
.gg-neo-brutalist-page .gg-rating-summary p {{ max-width: 72ch; margin: 7px 0 0; font-family: var(--gg-font-editorial); font-size: var(--gg-font-size-md); font-weight: 650; line-height: 1.45; color: var(--gg-color-dark-brown); }}
.gg-neo-brutalist-page .gg-radar-chart {{ grid-area: radar; border: var(--gg-border-subtle); background: var(--gg-color-warm-paper); padding: 12px 8px; text-align: center; }}
.gg-neo-brutalist-page .gg-radar-svg {{ width: 100%; height: auto; display: block; margin: 0 auto; }}
.gg-neo-brutalist-page .gg-radar-label {{ font-family: var(--gg-font-data); font-size: var(--gg-font-size-2xs); font-weight: 700; text-transform: uppercase; letter-spacing: var(--gg-letter-spacing-wider); color: var(--gg-color-secondary-brown); margin-top: var(--gg-spacing-2xs); }}
.gg-neo-brutalist-page .gg-radar-polygon {{ fill-opacity: 0.2; }}
.gg-neo-brutalist-page .gg-radar-dot {{ opacity: 1; }}
.gg-neo-brutalist-page .gg-radar-hit:focus {{ outline: none; }}
.gg-neo-brutalist-page .gg-radar-chart .gg-radar-ring {{ transition: opacity 0.2s; }}
.gg-neo-brutalist-page [data-rating-group="course"] .gg-radar-spoke.is-active {{ stroke: var(--gg-color-teal); stroke-width: 2; }}
.gg-neo-brutalist-page [data-rating-group="editorial"] .gg-radar-spoke.is-active {{ stroke: var(--gg-color-gold); stroke-width: 2; }}
.gg-neo-brutalist-page .gg-rating-breakdown {{ grid-area: tiles; display: grid; grid-template-columns: 1fr 1fr; align-content: start; border-top: 1px solid var(--gg-color-tan); border-left: 1px solid var(--gg-color-tan); }}
.gg-neo-brutalist-page .gg-rating-tile {{ min-height: 66px; padding: 10px 12px; border: 0; border-right: 1px solid var(--gg-color-tan); border-bottom: 1px solid var(--gg-color-tan); background: var(--gg-color-warm-paper); text-align: left; cursor: pointer; }}
.gg-neo-brutalist-page .gg-rating-tile[aria-pressed="true"] {{ background: var(--gg-color-sand); border-left: 3px solid var(--gg-color-teal); }}
.gg-neo-brutalist-page .gg-rating-tile-label {{ display: block; font-family: var(--gg-font-data); font-size: 10px; font-weight: 700; letter-spacing: var(--gg-letter-spacing-wider); text-transform: uppercase; color: var(--gg-color-secondary-brown); }}
.gg-neo-brutalist-page .gg-rating-tile-score {{ display: block; margin-top: 3px; font-family: var(--gg-font-editorial); font-size: var(--gg-font-size-md); font-weight: 700; color: var(--gg-color-dark-brown); }}
.gg-neo-brutalist-page .gg-rating-tile-score span {{ font-size: 11px; color: var(--gg-color-secondary-brown); }}
.gg-neo-brutalist-page .gg-rating-explanation {{ grid-area: detail; align-self: stretch; padding: 16px; border: 1px solid var(--gg-color-gold); background: var(--gg-color-warm-paper); }}
.gg-neo-brutalist-page .gg-rating-explanation-head {{ display: flex; justify-content: space-between; gap: 16px; }}
.gg-neo-brutalist-page .gg-rating-explanation-label, .gg-neo-brutalist-page .gg-rating-explanation-score {{ font-family: var(--gg-font-data); font-size: 11px; font-weight: 700; letter-spacing: var(--gg-letter-spacing-wider); text-transform: uppercase; }}
.gg-neo-brutalist-page .gg-rating-explanation-score {{ color: var(--gg-color-teal); }}
.gg-neo-brutalist-page .gg-rating-explanation p {{ margin: 10px 0 0; font-family: var(--gg-font-editorial); font-size: 13px; line-height: 1.6; color: var(--gg-color-primary-brown); }}
.gg-neo-brutalist-page .gg-rating-methodology {{ display: inline-block; margin-top: 16px; font-family: var(--gg-font-data); font-size: 10px; font-weight: 700; letter-spacing: var(--gg-letter-spacing-wider); text-transform: uppercase; color: var(--gg-color-teal); }}

/* Verdict box hover */
.gg-neo-brutalist-page .gg-verdict-box {{ transition: border-color var(--gg-transition-hover); }}
.gg-neo-brutalist-page .gg-verdict-box:hover {{ border-color: var(--gg-color-gold); }}

/* Verdict */
.gg-neo-brutalist-page .gg-verdict-grid {{ display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }}
.gg-neo-brutalist-page .gg-verdict-box {{ border: var(--gg-border-standard); padding: var(--gg-spacing-md); }}
.gg-neo-brutalist-page .gg-verdict-box-title {{ font-family: var(--gg-font-editorial); font-size: var(--gg-font-size-base); font-weight: var(--gg-font-weight-semibold); margin-bottom: var(--gg-spacing-sm); color: var(--gg-color-dark-brown); }}
.gg-neo-brutalist-page .gg-verdict-box--race {{ background: var(--gg-color-sand); border-left: 4px solid var(--gg-color-gold); }}
.gg-neo-brutalist-page .gg-verdict-box--race .gg-verdict-box-title {{ color: var(--gg-color-gold); }}
.gg-neo-brutalist-page .gg-verdict-box--skip {{ background: var(--gg-color-warm-paper); border-left: 4px solid var(--gg-color-warm-brown); }}
.gg-neo-brutalist-page .gg-verdict-list {{ list-style: none; padding: 0; }}
.gg-neo-brutalist-page .gg-verdict-list li {{ font-family: var(--gg-font-editorial); font-size: var(--gg-font-size-xs); line-height: var(--gg-line-height-relaxed); color: var(--gg-color-dark-brown); padding: 6px 0; padding-left: 24px; position: relative; }}
.gg-neo-brutalist-page .gg-verdict-list li::before {{ content: '\\2014'; position: absolute; left: 0; top: 6px; color: var(--gg-color-warm-brown); font-weight: var(--gg-font-weight-regular); }}
.gg-neo-brutalist-page .gg-verdict-box--race .gg-verdict-list li::before {{ color: var(--gg-color-gold); }}
.gg-neo-brutalist-page .gg-verdict-bottom-line {{ margin-top: var(--gg-spacing-md); padding: var(--gg-spacing-md); border: var(--gg-border-standard); border-top: var(--gg-border-double); background: var(--gg-color-warm-paper); font-family: var(--gg-font-editorial); font-size: var(--gg-font-size-xs); line-height: var(--gg-line-height-relaxed); color: var(--gg-color-dark-brown); }}
.gg-neo-brutalist-page .gg-verdict-bottom-line strong {{ color: var(--gg-color-gold); }}

/* Pull quote — Desert Editorial: centered, tan bg, double-rule, curly quotes */
.gg-neo-brutalist-page .gg-pullquote {{ margin: var(--gg-spacing-xl) 0; padding: var(--gg-spacing-2xl); background: var(--gg-color-tan); border-top: var(--gg-border-double); border-bottom: var(--gg-border-double); text-align: center; position: relative; }}
.gg-neo-brutalist-page .gg-pullquote-text {{ font-family: var(--gg-font-editorial); font-size: var(--gg-font-size-lg); font-weight: var(--gg-font-weight-regular); font-style: italic; line-height: var(--gg-line-height-relaxed); color: var(--gg-color-dark-brown); margin: 0 0 var(--gg-spacing-sm) 0; position: relative; }}
.gg-neo-brutalist-page .gg-pullquote-text::before {{ content: '\\201c'; font-family: var(--gg-font-editorial); font-size: var(--gg-font-size-4xl); font-style: normal; color: var(--gg-color-gold); position: absolute; top: -10px; left: -20px; line-height: 1; }}
.gg-neo-brutalist-page .gg-pullquote-text::after {{ content: '\\201d'; font-family: var(--gg-font-editorial); font-size: var(--gg-font-size-4xl); font-style: normal; color: var(--gg-color-gold); position: relative; top: 10px; margin-left: 4px; line-height: 1; }}
.gg-neo-brutalist-page .gg-pullquote-attr {{ font-family: var(--gg-font-data); font-size: 11px; color: var(--gg-color-secondary-brown); letter-spacing: var(--gg-letter-spacing-wide); text-transform: uppercase; font-style: normal; }}

/* Alternative links */
.gg-neo-brutalist-page .gg-alt-link {{ color: var(--gg-color-teal); text-decoration: underline; text-underline-offset: 2px; }}
.gg-neo-brutalist-page .gg-alt-link:hover {{ color: var(--gg-color-dark-teal); }}

/* Buttons */
.gg-neo-brutalist-page .gg-btn {{ display: inline-block; padding: 10px 24px; font-family: var(--gg-font-data); font-size: var(--gg-font-size-xs); font-weight: 700; text-transform: uppercase; letter-spacing: var(--gg-letter-spacing-wider); text-decoration: none; cursor: pointer; border: var(--gg-border-standard); transition: background 0.15s, color 0.15s; }}
.gg-neo-brutalist-page .gg-btn--primary {{ background: var(--gg-color-gold); color: var(--gg-color-dark-brown); }}
.gg-neo-brutalist-page .gg-btn--primary:hover {{ background: var(--gg-color-light-gold); }}
.gg-neo-brutalist-page .gg-btn--secondary {{ background: var(--gg-color-teal); color: var(--gg-color-white); }}
.gg-neo-brutalist-page .gg-btn--secondary:hover {{ background: var(--gg-color-light-teal); }}

/* Training */
.gg-neo-brutalist-page .gg-training-primary {{ border: 1px solid var(--gg-color-tan); border-left: 4px solid var(--gg-color-gold); background: var(--gg-color-warm-paper); color: var(--gg-color-dark-brown); padding: 32px; margin-bottom: 16px; }}
.gg-neo-brutalist-page .gg-training-primary h3 {{ font-family: var(--gg-font-editorial); font-size: var(--gg-font-size-lg); font-weight: 700; text-transform: uppercase; letter-spacing: var(--gg-letter-spacing-wider); margin-bottom: 6px; color: var(--gg-color-dark-brown); }}
.gg-neo-brutalist-page .gg-training-primary .gg-training-subtitle {{ font-family: var(--gg-font-editorial); font-size: 12px; color: var(--gg-color-secondary-brown); margin-bottom: 20px; }}
.gg-neo-brutalist-page .gg-training-terms {{ font-family: var(--gg-font-editorial); font-size: 12px; line-height: var(--gg-line-height-relaxed); color: var(--gg-color-secondary-brown); margin: 12px 0 0; }}
.gg-neo-brutalist-page .gg-training-bullets {{ list-style: none; padding: 0; margin-bottom: 24px; }}
.gg-neo-brutalist-page .gg-training-bullets li {{ font-family: var(--gg-font-editorial); font-size: var(--gg-font-size-xs); line-height: var(--gg-line-height-relaxed); color: var(--gg-color-primary-brown); padding: 6px 0; padding-left: 20px; position: relative; }}
.gg-neo-brutalist-page .gg-training-bullets li::before {{ content: '\\2014'; position: absolute; left: 0; color: var(--gg-color-gold); }}
.gg-neo-brutalist-page .gg-training-primary .gg-btn {{ background: var(--gg-color-gold); color: var(--gg-color-dark-brown); border-color: var(--gg-color-gold); }}
.gg-neo-brutalist-page .gg-training-primary .gg-btn:hover {{ background: var(--gg-color-light-gold); }}
.gg-neo-brutalist-page .gg-training-divider {{ display: flex; align-items: center; gap: 16px; margin: 20px 0; }}
.gg-neo-brutalist-page .gg-training-divider-line {{ flex: 1; height: 1px; background: var(--gg-color-tan); }}
.gg-neo-brutalist-page .gg-training-divider-text {{ font-family: var(--gg-font-data); font-size: 11px; font-weight: 700; color: var(--gg-color-secondary-brown); letter-spacing: var(--gg-letter-spacing-ultra-wide); }}
.gg-neo-brutalist-page .gg-training-secondary {{ border: 1px solid var(--gg-color-tan); border-top: 2px solid var(--gg-color-gold); background: var(--gg-color-warm-paper); padding: 28px 32px; display: flex; align-items: center; justify-content: space-between; gap: 24px; }}
.gg-neo-brutalist-page .gg-training-secondary-text h4 {{ font-family: var(--gg-font-data); font-size: var(--gg-font-size-sm); font-weight: 700; text-transform: uppercase; letter-spacing: var(--gg-letter-spacing-wider); margin-bottom: 6px; color: var(--gg-color-dark-brown); }}
.gg-neo-brutalist-page .gg-training-secondary-text .gg-training-subtitle {{ font-family: var(--gg-font-editorial); font-size: 12px; color: var(--gg-color-secondary-brown); margin: 0 0 8px 0; }}
.gg-neo-brutalist-page .gg-training-secondary-text p {{ font-family: var(--gg-font-editorial); font-size: 12px; color: var(--gg-color-secondary-brown); line-height: 1.5; margin: 0; }}
.gg-neo-brutalist-page .gg-training-secondary .gg-btn {{ background: transparent; color: var(--gg-color-primary-brown); border-color: var(--gg-color-primary-brown); }}
.gg-neo-brutalist-page .gg-training-secondary .gg-btn:hover {{ background: var(--gg-color-primary-brown); color: var(--gg-color-warm-paper); }}

/* Free Prep Kit CTA */
.gg-neo-brutalist-page .gg-training-free {{ text-align: center; margin-bottom: 20px; padding: 20px; border: var(--gg-border-subtle); background: var(--gg-color-warm-paper); }}
.gg-neo-brutalist-page .gg-training-free-desc {{ font-family: var(--gg-font-editorial); font-size: 12px; color: var(--gg-color-secondary-brown); margin: 8px 0 0; }}
.gg-neo-brutalist-page .gg-btn--outline {{ background: transparent; color: var(--gg-color-teal); border-color: var(--gg-color-teal); }}
.gg-neo-brutalist-page .gg-btn--outline:hover {{ background: var(--gg-color-teal); color: var(--gg-color-white); }}

/* ── Preparation Profile strip (above the fold) ── */
.gg-neo-brutalist-page .gg-prep-strip {{ margin: 20px 0 28px; padding: 18px 20px; border: var(--gg-border-standard); background: var(--gg-color-warm-paper); }}
.gg-neo-brutalist-page .gg-prep-head {{ display: flex; justify-content: space-between; align-items: baseline; gap: 12px; margin-bottom: 8px; }}
.gg-neo-brutalist-page .gg-prep-kicker {{ font-family: var(--gg-font-data); font-size: var(--gg-font-size-2xs); font-weight: 700; letter-spacing: var(--gg-letter-spacing-ultra-wide); text-transform: uppercase; color: var(--gg-color-secondary-brown); }}
.gg-neo-brutalist-page .gg-prep-countdown {{ font-family: var(--gg-font-data); font-size: var(--gg-font-size-2xs); font-weight: 700; letter-spacing: var(--gg-letter-spacing-wider); text-transform: uppercase; color: var(--gg-color-teal); }}
.gg-neo-brutalist-page .gg-prep-lede {{ font-family: var(--gg-font-editorial); font-size: 14px; line-height: 1.5; color: var(--gg-color-primary-brown); margin: 0 0 12px; }}
.gg-neo-brutalist-page .gg-prep-chips {{ display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 14px; }}
.gg-neo-brutalist-page .gg-prep-chip {{ font-family: var(--gg-font-data); font-size: 11px; text-transform: uppercase; letter-spacing: var(--gg-letter-spacing-wider); color: var(--gg-color-primary-brown); background: var(--gg-color-white); border: var(--gg-border-subtle); padding: 5px 10px; }}
.gg-neo-brutalist-page .gg-prep-chip strong {{ color: var(--gg-color-teal); }}
.gg-neo-brutalist-page .gg-prep-actions {{ display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }}
.gg-neo-brutalist-page .gg-prep-kit-link {{ font-family: var(--gg-font-data); font-size: 12px; color: var(--gg-color-primary-brown); text-decoration: underline; text-underline-offset: 3px; }}
.gg-neo-brutalist-page .gg-prep-kit-link:hover {{ color: var(--gg-color-teal); }}
@media (max-width: 600px) {{ .gg-neo-brutalist-page .gg-prep-actions {{ flex-direction: column; }} .gg-neo-brutalist-page .gg-prep-actions .gg-btn {{ text-align: center; }} }}

/* ── Train for This Race ── */
.gg-neo-brutalist-page .gg-pack-subtitle {{ font-family: var(--gg-font-data); font-size: var(--gg-font-size-2xs); font-weight: 700; letter-spacing: var(--gg-letter-spacing-ultra-wide); text-transform: uppercase; color: var(--gg-color-secondary-brown); margin-bottom: 12px; }}
.gg-neo-brutalist-page .gg-pack-demands {{ margin-bottom: 24px; }}
.gg-neo-brutalist-page .gg-pack-demands-inline {{ display: grid; grid-template-columns: 1fr 1fr; gap: 4px 24px; }}
.gg-neo-brutalist-page .gg-pack-demand {{ display: flex; align-items: center; gap: 6px; }}
.gg-neo-brutalist-page .gg-pack-demand-label {{ font-family: var(--gg-font-data); font-size: 11px; width: clamp(65px, 18vw, 90px); min-width: 65px; text-transform: uppercase; letter-spacing: var(--gg-letter-spacing-wider); color: var(--gg-color-primary-brown); }}
.gg-neo-brutalist-page .gg-pack-demand-track {{ flex: 1; height: 6px; background: var(--gg-color-tan); border: 1px solid var(--gg-color-tan); }}
.gg-neo-brutalist-page .gg-pack-demand-fill {{ height: 100%; background: var(--gg-color-teal); transition: width 0.6s ease-out; }}
.gg-neo-brutalist-page .gg-pack-demand-score {{ font-family: var(--gg-font-data); font-size: 10px; width: 16px; text-align: right; color: var(--gg-color-secondary-brown); }}
@media (max-width: 600px) {{ .gg-neo-brutalist-page .gg-pack-demands-inline {{ grid-template-columns: 1fr; }} }}
.gg-neo-brutalist-page .gg-pack-workouts-toggle {{ text-align: center; margin: 24px 0 8px; }}
.gg-neo-brutalist-page .gg-pack-toggle-btn {{ width: 100%; background: transparent; color: var(--gg-color-secondary-brown); border: 2px solid var(--gg-color-tan); border-radius: 0; font-family: var(--gg-font-data); font-size: 12px; font-weight: 700; text-transform: uppercase; letter-spacing: var(--gg-letter-spacing-wider); display: flex; align-items: center; justify-content: center; gap: 8px; padding: 12px 16px; cursor: pointer; transition: border-color 0.2s, color 0.2s; -webkit-appearance: none; appearance: none; }}
.gg-neo-brutalist-page .gg-pack-toggle-btn:hover {{ border-color: var(--gg-color-primary-brown); color: var(--gg-color-primary-brown); background: transparent; }}
.gg-neo-brutalist-page .gg-pack-toggle-btn:focus-visible {{ outline: 2px solid var(--gg-color-teal); outline-offset: 2px; }}
.gg-neo-brutalist-page .gg-pack-toggle-arrow {{ font-size: 10px; transition: transform 0.2s; }}
@media (prefers-reduced-motion: reduce) {{ .gg-neo-brutalist-page .gg-pack-toggle-arrow {{ transition: none; }} }}
.gg-neo-brutalist-page .gg-pack-toggle-btn[aria-expanded="true"] .gg-pack-toggle-arrow {{ transform: rotate(180deg); }}
.gg-neo-brutalist-page .gg-pack-workouts {{ margin-bottom: 16px; margin-top: 16px; }}
.gg-neo-brutalist-page .gg-pack-workouts-intro {{ font-family: var(--gg-font-editorial); font-size: var(--gg-font-size-sm); color: var(--gg-color-secondary-brown); line-height: 1.6; margin-bottom: 20px; }}
.gg-neo-brutalist-page .gg-pack-workout {{ border: 2px solid var(--gg-color-tan); margin-bottom: 12px; background: var(--gg-color-warm-paper); cursor: pointer; transition: border-color 0.2s; }}
.gg-neo-brutalist-page .gg-pack-workout:hover {{ border-color: var(--gg-color-primary-brown); }}
.gg-neo-brutalist-page .gg-pack-workout.active {{ border-color: var(--gg-color-teal); border-width: 2px; }}
.gg-neo-brutalist-page .gg-pack-workout-header {{ display: flex; justify-content: space-between; align-items: flex-start; padding: 16px 16px 0; }}
.gg-neo-brutalist-page .gg-pack-workout-info {{ display: flex; flex-direction: column; gap: 2px; }}
.gg-neo-brutalist-page .gg-pack-workout-cat {{ font-family: var(--gg-font-data); font-size: 10px; font-weight: 700; text-transform: uppercase; letter-spacing: var(--gg-letter-spacing-ultra-wide); color: var(--gg-color-teal); }}
.gg-neo-brutalist-page .gg-pack-workout-name {{ font-family: var(--gg-font-data); font-size: var(--gg-font-size-sm); font-weight: 700; text-transform: uppercase; letter-spacing: var(--gg-letter-spacing-wider); color: var(--gg-color-dark-brown); }}
.gg-neo-brutalist-page .gg-pack-workout-meta {{ display: flex; align-items: center; gap: 12px; }}
.gg-neo-brutalist-page .gg-pack-workout-dur {{ font-family: var(--gg-font-data); font-size: 11px; color: var(--gg-color-secondary-brown); text-transform: uppercase; }}
.gg-neo-brutalist-page .gg-pack-workout-expand {{ font-family: var(--gg-font-data); font-size: 18px; font-weight: 700; color: var(--gg-color-teal); line-height: 1; width: 24px; height: 24px; display: flex; align-items: center; justify-content: center; transition: transform 0.2s; }}
.gg-neo-brutalist-page .gg-pack-workout.active .gg-pack-workout-expand {{ transform: rotate(45deg); }}
.gg-neo-brutalist-page .gg-pack-workout-summary {{ font-family: var(--gg-font-editorial); font-size: 12px; color: var(--gg-color-secondary-brown); line-height: 1.5; padding: 4px 16px 12px; }}
.gg-neo-brutalist-page .gg-pack-workout-context {{ font-family: var(--gg-font-editorial); font-size: 12px; font-style: italic; color: var(--gg-color-teal); line-height: 1.5; padding: 0 16px 8px; border-left: 3px solid var(--gg-color-teal); margin: 0 16px 8px; }}
.gg-neo-brutalist-page .gg-pack-workout-viz {{ display: flex; align-items: flex-end; gap: 1px; padding: 0 16px 16px; min-height: 50px; }}
.gg-neo-brutalist-page .gg-pack-viz-block {{ display: flex; align-items: flex-end; justify-content: center; border: 1px solid var(--gg-color-tan); font-family: var(--gg-font-data); font-size: 9px; font-weight: 600; overflow: hidden; }}
.gg-neo-brutalist-page .gg-pack-viz-label {{ padding: 2px; text-align: center; word-break: break-all; }}
.gg-neo-brutalist-page .gg-pack-viz-z1 {{ background: color-mix(in srgb, var(--gg-color-near-black) 8%, var(--gg-color-white)); color: var(--gg-color-near-black); }}
.gg-neo-brutalist-page .gg-pack-viz-z2 {{ background: var(--gg-color-sand); border-color: var(--gg-color-primary-brown); color: var(--gg-color-near-black); }}
.gg-neo-brutalist-page .gg-pack-viz-z3 {{ background: var(--gg-color-tan); color: var(--gg-color-near-black); }}
.gg-neo-brutalist-page .gg-pack-viz-z4 {{ background: var(--gg-color-primary-brown); color: var(--gg-color-sand); }}
.gg-neo-brutalist-page .gg-pack-viz-z5 {{ background: var(--gg-color-near-black); color: var(--gg-color-sand); }}
.gg-neo-brutalist-page .gg-pack-viz-z6 {{ background: var(--gg-color-near-black); color: var(--gg-color-light-teal); }}
.gg-neo-brutalist-page .gg-pack-workout-detail {{ padding: 0 16px 16px; border-top: 1px solid var(--gg-color-tan); margin: 0 16px; }}
.gg-neo-brutalist-page .gg-pack-wo-field {{ display: flex; gap: 12px; padding: 10px 0; border-bottom: 1px solid color-mix(in srgb, var(--gg-color-tan) 50%, transparent); }}
.gg-neo-brutalist-page .gg-pack-wo-field:last-child {{ border-bottom: none; }}
.gg-neo-brutalist-page .gg-pack-wo-label {{ font-family: var(--gg-font-data); font-size: 10px; font-weight: 700; text-transform: uppercase; letter-spacing: var(--gg-letter-spacing-ultra-wide); color: var(--gg-color-primary-brown); min-width: 80px; padding-top: 2px; }}
.gg-neo-brutalist-page .gg-pack-wo-value {{ font-family: var(--gg-font-editorial); font-size: 13px; color: var(--gg-color-near-black); line-height: 1.55; }}
.gg-neo-brutalist-page .gg-pack-wo-overlay {{ margin-top: 16px; padding: 16px; border: 2px solid var(--gg-color-teal); background: color-mix(in srgb, var(--gg-color-teal) 5%, var(--gg-color-warm-paper)); }}
.gg-neo-brutalist-page .gg-pack-wo-overlay-title {{ font-family: var(--gg-font-data); font-size: 11px; font-weight: 700; text-transform: uppercase; letter-spacing: var(--gg-letter-spacing-ultra-wide); color: var(--gg-color-teal); margin-bottom: 12px; }}
.gg-neo-brutalist-page .gg-pack-wo-overlay-item {{ margin-bottom: 10px; font-family: var(--gg-font-editorial); font-size: 12px; color: var(--gg-color-near-black); line-height: 1.5; }}
.gg-neo-brutalist-page .gg-pack-wo-overlay-item:last-child {{ margin-bottom: 0; }}
.gg-neo-brutalist-page .gg-pack-wo-overlay-tag {{ font-family: var(--gg-font-data); font-size: 10px; font-weight: 700; text-transform: uppercase; letter-spacing: var(--gg-letter-spacing-wider); color: var(--gg-color-teal); margin-right: 8px; }}
.gg-neo-brutalist-page .gg-pack-cta {{ text-align: center; padding: 24px; border: 2px solid var(--gg-color-tan); border-top: 3px solid var(--gg-color-teal); background: var(--gg-color-warm-paper); }}
.gg-neo-brutalist-page .gg-pack-cta .gg-btn {{ background: var(--gg-color-teal); color: var(--gg-color-white); border-color: var(--gg-color-teal); }}
.gg-neo-brutalist-page .gg-pack-cta .gg-btn:hover {{ background: var(--gg-color-light-teal); }}
.gg-neo-brutalist-page .gg-pack-cta-detail {{ font-family: var(--gg-font-editorial); font-size: 12px; color: var(--gg-color-secondary-brown); margin-top: 8px; }}

/* ── Plan Preview Configurator ── */
.gg-neo-brutalist-page .gg-cfg-bar {{ background: var(--gg-color-warm-paper); border: 3px solid var(--gg-color-primary-brown); padding: 24px; margin-bottom: 32px; }}
.gg-neo-brutalist-page .gg-cfg-title {{ font-family: var(--gg-font-data); font-size: var(--gg-font-size-2xs); font-weight: 700; letter-spacing: var(--gg-letter-spacing-ultra-wide); text-transform: uppercase; color: var(--gg-color-primary-brown); margin-bottom: 16px; }}
.gg-neo-brutalist-page .gg-cfg-inputs {{ display: flex; gap: 16px; margin-bottom: 16px; flex-wrap: wrap; }}
.gg-neo-brutalist-page .gg-cfg-field {{ display: flex; flex-direction: column; gap: 4px; flex: 1; min-width: min(140px, 100%); }}
.gg-neo-brutalist-page .gg-cfg-label {{ font-family: var(--gg-font-data); font-size: 10px; font-weight: 700; text-transform: uppercase; letter-spacing: var(--gg-letter-spacing-wider); color: var(--gg-color-secondary-brown); }}
.gg-neo-brutalist-page .gg-cfg-select, .gg-neo-brutalist-page .gg-cfg-input {{ font-family: var(--gg-font-data); font-size: 13px; border: 2px solid var(--gg-color-primary-brown); border-radius: 0; background: var(--gg-color-white); padding: 8px 12px; color: var(--gg-color-near-black); -webkit-appearance: none; appearance: none; }}
.gg-neo-brutalist-page .gg-cfg-select {{ background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='12' viewBox='0 0 12 12'%3E%3Cpath d='M2 4l4 4 4-4' fill='none' stroke='%2359473c' stroke-width='2'/%3E%3C/svg%3E"); background-repeat: no-repeat; background-position: right 10px center; padding-right: 32px; }}
.gg-neo-brutalist-page .gg-cfg-preview-btn {{ width: 100%; background: var(--gg-color-primary-brown); color: var(--gg-color-warm-paper); border-color: var(--gg-color-primary-brown); font-size: 13px; letter-spacing: var(--gg-letter-spacing-wider); }}
.gg-neo-brutalist-page .gg-cfg-preview-btn:hover {{ background: var(--gg-color-near-black); border-color: var(--gg-color-near-black); }}
.gg-neo-brutalist-page .gg-cfg-summary {{ border: 3px solid var(--gg-color-teal); background: var(--gg-color-warm-paper); padding: 24px; margin-bottom: 32px; }}
.gg-neo-brutalist-page .gg-cfg-summary-title {{ font-family: var(--gg-font-data); font-size: var(--gg-font-size-base); font-weight: 700; text-transform: uppercase; letter-spacing: var(--gg-letter-spacing-wider); color: var(--gg-color-near-black); margin-bottom: 16px; }}
.gg-neo-brutalist-page .gg-cfg-timeline {{ display: flex; gap: 4px; align-items: center; font-family: var(--gg-font-data); font-size: 11px; font-weight: 700; text-transform: uppercase; letter-spacing: var(--gg-letter-spacing-wider); color: var(--gg-color-secondary-brown); margin-bottom: 8px; flex-wrap: wrap; }}
.gg-neo-brutalist-page .gg-cfg-timeline-sep {{ color: var(--gg-color-tan); }}
.gg-neo-brutalist-page .gg-cfg-timeline-bar {{ display: flex; height: 8px; margin-bottom: 16px; }}
.gg-neo-brutalist-page .gg-cfg-bar-base {{ background: var(--gg-color-primary-brown); }}
.gg-neo-brutalist-page .gg-cfg-bar-build {{ background: var(--gg-color-teal); }}
.gg-neo-brutalist-page .gg-cfg-bar-peak {{ background: var(--gg-color-gold); }}
.gg-neo-brutalist-page .gg-cfg-bar-taper {{ background: var(--gg-color-tan); }}
.gg-neo-brutalist-page .gg-cfg-details {{ font-family: var(--gg-font-data); font-size: 12px; color: var(--gg-color-secondary-brown); line-height: 1.8; }}
.gg-neo-brutalist-page .gg-cfg-phase-badge {{ font-family: var(--gg-font-data); font-size: 10px; font-weight: 700; text-transform: uppercase; letter-spacing: var(--gg-letter-spacing-wider); padding: 4px 12px 0; }}
.gg-neo-brutalist-page .gg-cfg-phase-base {{ color: var(--gg-color-primary-brown); }}
.gg-neo-brutalist-page .gg-cfg-phase-build {{ color: var(--gg-color-teal); }}
.gg-neo-brutalist-page .gg-cfg-phase-peak {{ color: var(--gg-color-gold); }}
.gg-neo-brutalist-page .gg-cfg-level-note {{ font-family: var(--gg-font-data); font-size: 0.85em; color: var(--gg-color-secondary-brown); padding: 0 16px 8px; line-height: 1.5; }}
.gg-neo-brutalist-page .gg-cfg-cta {{ border-color: var(--gg-color-teal); }}
.gg-neo-brutalist-page .gg-cfg-cta-btn {{ background: var(--gg-color-teal); color: var(--gg-color-white); border-color: var(--gg-color-teal); font-size: 14px; letter-spacing: var(--gg-letter-spacing-wider); }}
.gg-neo-brutalist-page .gg-cfg-cta-btn:hover {{ background: var(--gg-color-light-teal); }}

/* Logistics */
.gg-neo-brutalist-page .gg-logistics-grid {{ display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }}
.gg-neo-brutalist-page .gg-logistics-item {{ border: var(--gg-border-subtle); padding: 12px; background: var(--gg-color-warm-paper); }}
.gg-neo-brutalist-page .gg-logistics-item-label {{ font-family: var(--gg-font-data); font-size: var(--gg-font-size-2xs); font-weight: 700; letter-spacing: var(--gg-letter-spacing-wider); text-transform: uppercase; color: var(--gg-color-secondary-brown); margin-bottom: var(--gg-spacing-2xs); }}
.gg-neo-brutalist-page .gg-logistics-item-value {{ font-family: var(--gg-font-editorial); font-size: var(--gg-font-size-sm); color: var(--gg-color-dark-brown); line-height: 1.5; }}
.gg-neo-brutalist-page .gg-results-table {{ width: 100%; border-collapse: collapse; border: var(--gg-border-standard); }}
.gg-neo-brutalist-page .gg-results-table th, .gg-neo-brutalist-page .gg-results-table td {{ padding: 10px 12px; text-align: left; vertical-align: top; border-bottom: 1px solid var(--gg-color-tan); }}
.gg-neo-brutalist-page .gg-results-table thead th {{ font-family: var(--gg-font-data); font-size: var(--gg-font-size-2xs); font-weight: 700; letter-spacing: var(--gg-letter-spacing-wider); text-transform: uppercase; color: var(--gg-color-secondary-brown); background: var(--gg-color-warm-paper); border-bottom: var(--gg-border-standard); }}
.gg-neo-brutalist-page .gg-results-year {{ font-family: var(--gg-font-data); font-size: var(--gg-font-size-sm); font-weight: 700; color: var(--gg-color-dark-brown); white-space: nowrap; }}
.gg-neo-brutalist-page .gg-results-race {{ display: block; font-size: var(--gg-font-size-2xs); font-weight: 400; color: var(--gg-color-secondary-brown); white-space: normal; }}
.gg-neo-brutalist-page .gg-results-name {{ display: block; font-family: var(--gg-font-editorial); font-size: var(--gg-font-size-sm); color: var(--gg-color-dark-brown); }}
.gg-neo-brutalist-page .gg-results-time {{ display: block; font-family: var(--gg-font-data); font-size: var(--gg-font-size-2xs); font-variant-numeric: tabular-nums; color: var(--gg-color-teal); }}
.gg-neo-brutalist-page .gg-editions-date {{ font-family: var(--gg-font-data); font-size: var(--gg-font-size-xs); font-variant-numeric: tabular-nums; color: var(--gg-color-dark-brown); white-space: nowrap; }}
.gg-neo-brutalist-page .gg-editions-date a {{ color: inherit; }}
.gg-neo-brutalist-page .gg-earlier-rows {{ margin-top: 12px; }}
.gg-neo-brutalist-page .gg-earlier-rows summary {{ padding: 12px 0; cursor: pointer; font-family: var(--gg-font-data); font-size: 11px; font-weight: 700; letter-spacing: var(--gg-letter-spacing-wider); text-transform: uppercase; color: var(--gg-color-teal); }}
.gg-neo-brutalist-page .gg-editions-status {{ font-size: var(--gg-font-size-2xs); font-weight: 700; letter-spacing: var(--gg-letter-spacing-wider); text-transform: uppercase; color: var(--gg-color-secondary-brown); }}
.gg-neo-brutalist-page .gg-pickem-cta {{ margin: var(--gg-spacing-md) 0; }}
.gg-neo-brutalist-page .gg-results-note {{ margin-top: var(--gg-spacing-sm); font-family: var(--gg-font-editorial); font-size: var(--gg-font-size-xs); color: var(--gg-color-secondary-brown); line-height: 1.5; }}

/* Riders Report callout */
.gg-neo-brutalist-page .gg-riders-report {{ border-left: 3px solid var(--gg-color-teal); padding: var(--gg-spacing-md) var(--gg-spacing-lg); margin-top: var(--gg-spacing-lg); background: var(--gg-color-warm-paper); }}
.gg-neo-brutalist-page .gg-riders-report-badge {{ font-family: var(--gg-font-data); font-size: 10px; font-weight: 700; letter-spacing: var(--gg-letter-spacing-wider); text-transform: uppercase; color: var(--gg-color-teal); margin-bottom: var(--gg-spacing-sm); }}
.gg-neo-brutalist-page .gg-riders-report-item {{ margin-bottom: var(--gg-spacing-sm); }}
.gg-neo-brutalist-page .gg-riders-report-item:last-child {{ margin-bottom: 0; }}
.gg-neo-brutalist-page .gg-riders-report-name {{ font-family: var(--gg-font-data); font-size: var(--gg-font-size-xs); font-weight: 700; color: var(--gg-color-primary-brown); }}
.gg-neo-brutalist-page .gg-riders-report-mile {{ font-family: var(--gg-font-data); font-size: var(--gg-font-size-2xs); color: var(--gg-color-teal); margin-left: var(--gg-spacing-xs); }}
.gg-neo-brutalist-page .gg-riders-report-desc {{ font-family: var(--gg-font-editorial); font-size: var(--gg-font-size-sm); color: var(--gg-color-dark-brown); line-height: 1.5; margin-top: 2px; }}
@media (max-width: 600px) {{
  .gg-neo-brutalist-page .gg-riders-report {{ padding: var(--gg-spacing-sm) var(--gg-spacing-md); }}
}}

/* News ticker */
.gg-neo-brutalist-page .gg-news-ticker {{ background: var(--gg-color-sand); border: 1px solid var(--gg-color-tan); margin-bottom: 32px; display: flex; align-items: stretch; overflow: hidden; height: 48px; }}
.gg-neo-brutalist-page .gg-news-ticker-label {{ background: var(--gg-color-gold); color: var(--gg-color-warm-paper); font-family: var(--gg-font-data); font-size: var(--gg-font-size-2xs); font-weight: 700; letter-spacing: var(--gg-letter-spacing-wider); text-transform: uppercase; padding: 0 var(--gg-spacing-md); display: flex; align-items: center; white-space: nowrap; min-width: fit-content; border-right: 1px solid var(--gg-color-tan); }}
.gg-neo-brutalist-page .gg-news-ticker-track {{ flex: 1; overflow: hidden; position: relative; display: flex; align-items: center; }}
.gg-neo-brutalist-page .gg-news-ticker-content {{ display: flex; align-items: center; white-space: nowrap; animation: gg-ticker-scroll 80s linear infinite; padding-left: 100%; }}
.gg-neo-brutalist-page .gg-news-ticker-content:hover {{ animation-play-state: paused; }}
.gg-neo-brutalist-page .gg-news-ticker-item {{ display: inline-flex; align-items: center; gap: 6px; padding: 0 32px; }}
.gg-neo-brutalist-page .gg-news-ticker-item a {{ color: var(--gg-color-primary-brown); text-decoration: none; font-family: var(--gg-font-data); font-size: 12px; font-weight: 700; letter-spacing: 0.5px; }}
.gg-neo-brutalist-page .gg-news-ticker-item a:hover {{ color: var(--gg-color-teal); }}
.gg-neo-brutalist-page .gg-news-ticker-source {{ color: var(--gg-color-secondary-brown); font-size: var(--gg-font-size-2xs); font-weight: 400; }}
.gg-neo-brutalist-page .gg-news-ticker-sep {{ color: var(--gg-color-teal); font-size: 8px; margin: 0 8px; }}
.gg-neo-brutalist-page .gg-news-ticker-loading {{ color: var(--gg-color-secondary-brown); font-size: 11px; letter-spacing: 1px; padding-left: 16px; }}
.gg-neo-brutalist-page .gg-news-ticker-empty {{ color: var(--gg-color-secondary-brown); font-size: 11px; letter-spacing: 1px; padding-left: 16px; }}
@keyframes gg-ticker-scroll {{ 0% {{ transform: translateX(0); }} 100% {{ transform: translateX(-100%); }} }}

/* Reading progress bar */
.gg-reading-progress {{ position: sticky; top: var(--gg-header-height, 72px); z-index: 899; height: 3px; background: var(--gg-color-tan); transition: top var(--gg-transition-hover); }}
.gg-site-header.gg-header-hidden + .gg-reading-progress {{ top: 0; }}
.gg-reading-progress-bar {{ height: 100%; width: 0%; background: var(--gg-color-gold); transition: width 0.1s linear; }}
@media (max-width: 768px) {{ .gg-reading-progress {{ top: var(--gg-header-height, 56px); }} .gg-site-header.gg-header-hidden + .gg-reading-progress {{ top: 0; }} }}

/* Sticky CTA */
.gg-sticky-cta {{ position: fixed; bottom: 0; left: 0; right: 0; z-index: 200; background: var(--gg-color-near-black); border-top: 3px solid var(--gg-color-teal); padding: 12px 24px; transform: translateY(100%); transition: transform 0.3s ease; }}
.gg-sticky-cta.is-visible {{ transform: translateY(0); }}
.gg-sticky-cta-inner {{ max-width: 1200px; margin: 0 auto; display: flex; align-items: center; justify-content: space-between; gap: 16px; }}
.gg-sticky-cta-name {{ font-family: var(--gg-font-data); font-size: 13px; font-weight: 700; color: var(--gg-color-white); text-transform: uppercase; letter-spacing: 1px; }}
.gg-sticky-cta .gg-btn {{ font-family: var(--gg-font-data); background: var(--gg-color-teal); color: var(--gg-color-white); border: var(--gg-border-width-subtle) solid var(--gg-color-teal); padding: var(--gg-spacing-xs) 20px; font-size: 11px; font-weight: 700; text-transform: uppercase; letter-spacing: var(--gg-letter-spacing-wider); text-decoration: none; cursor: pointer; }}
.gg-sticky-cta .gg-btn:hover {{ background: var(--gg-color-dark-teal); border-color: var(--gg-color-dark-teal); }}
.gg-sticky-dismiss {{ background: none; border: none; color: var(--gg-color-white); font-size: 22px; cursor: pointer; opacity: 0.6; padding: 0 4px; line-height: 1; }}
.gg-sticky-dismiss:hover {{ opacity: 1; }}


/* Back to top */
.gg-back-to-top {{ position: fixed; bottom: 72px; right: 20px; z-index: 199; width: 40px; height: 40px; background: var(--gg-color-dark-brown); color: var(--gg-color-warm-paper); border: 2px solid var(--gg-color-warm-paper); font-size: 18px; cursor: pointer; opacity: 0; visibility: hidden; transition: opacity 0.2s, visibility 0.2s; display: flex; align-items: center; justify-content: center; }}
.gg-back-to-top.is-visible {{ opacity: 1; visibility: visible; }}
.gg-back-to-top:hover {{ background: var(--gg-color-warm-paper); color: var(--gg-color-dark-brown); }}

/* Scroll fade-in — progressive enhancement: visible by default, animated only when JS adds .gg-animations-ready */
.gg-neo-brutalist-page.gg-animations-ready .gg-fade-section {{ opacity: 0; transform: translateY(20px); transition: opacity 0.6s ease, transform 0.6s ease; }}
.gg-neo-brutalist-page.gg-animations-ready .gg-fade-section.is-visible {{ opacity: 1; transform: translateY(0); }}
/* Anchor-linked sections: make instantly visible when targeted via URL hash */
.gg-neo-brutalist-page.gg-animations-ready .gg-fade-section:target {{ opacity: 1; transform: translateY(0); transition: none; }}

/* Email capture */
.gg-neo-brutalist-page .gg-email-capture {{ margin-bottom: var(--gg-spacing-xl); border: 1px solid var(--gg-color-tan); border-top: 2px solid var(--gg-color-teal); background: var(--gg-color-warm-paper); padding: 0; }}
.gg-neo-brutalist-page .gg-email-capture-inner {{ padding: var(--gg-spacing-lg) var(--gg-spacing-xl); text-align: center; }}
.gg-neo-brutalist-page .gg-email-capture-badge {{ display: inline-block; font-family: var(--gg-font-data); font-size: 10px; font-weight: 700; letter-spacing: 3px; text-transform: uppercase; background: var(--gg-color-teal); color: var(--gg-color-white); padding: 3px 10px; margin-bottom: var(--gg-spacing-xs); }}
.gg-neo-brutalist-page .gg-email-capture-title {{ font-family: var(--gg-font-data); font-size: var(--gg-font-size-sm); font-weight: 700; letter-spacing: var(--gg-letter-spacing-ultra-wide); color: var(--gg-color-dark-brown); margin: 0 0 var(--gg-spacing-2xs) 0; }}
.gg-neo-brutalist-page .gg-email-capture-text {{ font-family: var(--gg-font-editorial); font-size: 12px; color: var(--gg-color-secondary-brown); line-height: var(--gg-line-height-relaxed); margin: 0 0 var(--gg-spacing-md) 0; max-width: 500px; margin-left: auto; margin-right: auto; }}
.gg-neo-brutalist-page .gg-email-capture-row {{ display: flex; gap: 0; max-width: 420px; margin: 0 auto var(--gg-spacing-xs); }}
.gg-neo-brutalist-page .gg-email-capture-input {{ flex: 1; font-family: var(--gg-font-data); font-size: 13px; padding: 12px 14px; border: 2px solid var(--gg-color-tan); border-right: none; background: var(--gg-color-white); color: var(--gg-color-dark-brown); min-width: 0; }}
.gg-neo-brutalist-page .gg-email-capture-input:focus {{ outline: none; border-color: var(--gg-color-teal); }}
.gg-neo-brutalist-page .gg-email-capture-btn {{ font-family: var(--gg-font-data); font-size: 11px; font-weight: 700; text-transform: uppercase; letter-spacing: 2px; padding: 12px 18px; background: var(--gg-color-teal); color: var(--gg-color-white); border: 2px solid var(--gg-color-teal); cursor: pointer; white-space: nowrap; transition: background 0.2s; }}
.gg-neo-brutalist-page .gg-email-capture-btn:hover {{ background: var(--gg-color-light-teal); }}
.gg-neo-brutalist-page .gg-email-capture-fine {{ font-family: var(--gg-font-data); font-size: 10px; color: var(--gg-color-warm-brown); letter-spacing: 1px; margin: 0; }}
.gg-neo-brutalist-page .gg-email-capture-success {{ padding: var(--gg-spacing-sm) 0; }}
.gg-neo-brutalist-page .gg-email-capture-check {{ font-family: var(--gg-font-data); font-size: 14px; font-weight: 700; color: var(--gg-color-light-teal); margin: 0 0 var(--gg-spacing-xs); }}
.gg-neo-brutalist-page .gg-email-capture-link {{ display: inline-block; font-family: var(--gg-font-data); font-size: 13px; font-weight: 700; text-transform: uppercase; letter-spacing: 2px; color: var(--gg-color-white); background: var(--gg-color-teal); padding: 10px 20px; text-decoration: none; border: 2px solid var(--gg-color-teal); transition: background 0.2s; }}
.gg-neo-brutalist-page .gg-email-capture-link:hover {{ background: var(--gg-color-light-teal); }}
.gg-neo-brutalist-page .gg-date-reminder-opt-in {{ display: block; margin: 12px auto 0; padding: 8px 12px; border: 1px solid var(--gg-color-gold); background: transparent; color: var(--gg-color-dark-brown); cursor: pointer; font-family: var(--gg-font-data); font-size: 10px; font-weight: 700; letter-spacing: var(--gg-letter-spacing-wider); }}
.gg-neo-brutalist-page .gg-date-reminder-opt-in:disabled {{ border-color: var(--gg-color-tan); color: var(--gg-color-teal); cursor: default; }}

/* Date reminder */
.gg-neo-brutalist-page .gg-date-reminder {{ padding: 16px 20px; border: 1px solid var(--gg-color-muted-tan); margin: 16px 0; }}
.gg-neo-brutalist-page .gg-date-reminder-text {{ font-family: var(--gg-font-editorial); font-size: 13px; color: var(--gg-color-secondary-brown); margin: 0 0 10px; line-height: 1.5; }}
.gg-neo-brutalist-page .gg-date-reminder-icon {{ margin-right: 6px; }}
.gg-neo-brutalist-page .gg-date-reminder-form {{ display: flex; gap: 8px; }}
.gg-neo-brutalist-page .gg-date-reminder-input {{ flex: 1; padding: 8px 12px; border: 2px solid var(--gg-color-muted-tan); font-family: var(--gg-font-data); font-size: 12px; background: var(--gg-color-white); color: var(--gg-color-dark-brown); }}
.gg-neo-brutalist-page .gg-date-reminder-input:focus {{ outline: none; border-color: var(--gg-color-gold); }}
.gg-neo-brutalist-page .gg-date-reminder-btn {{ padding: 8px 16px; border: 2px solid var(--gg-color-gold); background: var(--gg-color-gold); color: var(--gg-color-dark-brown); font-family: var(--gg-font-data); font-size: 10px; font-weight: 700; letter-spacing: 1.5px; cursor: pointer; }}
@media (max-width: 480px) {{ .gg-neo-brutalist-page .gg-date-reminder-form {{ flex-direction: column; }} }}

/* Plan ladder — SITE-SYNC S2 */
.gg-neo-brutalist-page .gg-plan-ladder-table {{ display: flex; flex-direction: column; }}
.gg-neo-brutalist-page .gg-plan-ladder-row {{ display: flex; align-items: center; justify-content: space-between; gap: 16px; flex-wrap: wrap; padding: 14px 0; border-bottom: 1px solid var(--gg-color-tan); }}
.gg-neo-brutalist-page .gg-plan-ladder-row:last-child {{ border-bottom: none; }}
.gg-neo-brutalist-page .gg-plan-ladder-info {{ display: flex; align-items: baseline; gap: 8px; font-family: var(--gg-font-data); }}
.gg-neo-brutalist-page .gg-plan-ladder-tier {{ font-size: 13px; font-weight: 700; letter-spacing: 1px; text-transform: uppercase; color: var(--gg-color-dark-brown); }}
.gg-neo-brutalist-page .gg-plan-ladder-sep {{ color: var(--gg-color-tan); }}
.gg-neo-brutalist-page .gg-plan-ladder-length {{ font-size: 12px; color: var(--gg-color-secondary-brown); }}
.gg-neo-brutalist-page .gg-plan-ladder-price {{ font-size: 13px; font-weight: 700; color: var(--gg-color-teal); }}
.gg-neo-brutalist-page .gg-plan-ladder-cta {{ background: var(--gg-color-teal); color: var(--gg-color-white); border-color: var(--gg-color-teal); }}
.gg-neo-brutalist-page .gg-plan-ladder-cta:hover {{ background: var(--gg-color-light-teal); }}
.gg-neo-brutalist-page .gg-plan-ladder-form {{ display: flex; gap: 0; }}
.gg-neo-brutalist-page .gg-plan-ladder-input {{ flex: 1; font-family: var(--gg-font-data); font-size: 12px; padding: 8px 12px; border: 2px solid var(--gg-color-tan); border-right: none; background: var(--gg-color-white); color: var(--gg-color-dark-brown); min-width: 0; }}
.gg-neo-brutalist-page .gg-plan-ladder-input:focus {{ outline: none; border-color: var(--gg-color-teal); }}
.gg-neo-brutalist-page .gg-plan-ladder-btn {{ font-family: var(--gg-font-data); font-size: 10px; font-weight: 700; text-transform: uppercase; letter-spacing: 1.5px; padding: 8px 14px; background: var(--gg-color-gold); color: var(--gg-color-dark-brown); border: 2px solid var(--gg-color-gold); cursor: pointer; white-space: nowrap; }}
.gg-neo-brutalist-page .gg-plan-ladder-btn:hover {{ background: var(--gg-color-warm-paper); }}
.gg-neo-brutalist-page .gg-plan-ladder-success {{ font-family: var(--gg-font-data); font-size: 12px; font-weight: 700; color: var(--gg-color-teal); margin: 0; }}
@media (max-width: 480px) {{
  .gg-neo-brutalist-page .gg-plan-ladder-row {{ flex-direction: column; align-items: flex-start; }}
  .gg-neo-brutalist-page .gg-plan-ladder-form {{ width: 100%; }}
}}

/* Countdown */
.gg-neo-brutalist-page .gg-countdown {{ border: 1px solid var(--gg-color-teal); background: var(--gg-color-warm-paper); color: var(--gg-color-dark-brown); padding: var(--gg-spacing-md); text-align: center; font-family: var(--gg-font-data); font-size: 12px; font-weight: 700; letter-spacing: var(--gg-letter-spacing-ultra-wide); margin-bottom: 20px; }}
.gg-neo-brutalist-page .gg-countdown-num {{ font-size: 32px; color: var(--gg-color-teal); display: block; line-height: 1.2; }}

/* FAQ accordion */
.gg-neo-brutalist-page .gg-faq-item {{ border-bottom: 1px solid var(--gg-color-sand); }}
.gg-neo-brutalist-page .gg-faq-item:last-child {{ border-bottom: none; }}
.gg-neo-brutalist-page .gg-faq-question {{ display: flex; align-items: center; justify-content: space-between; cursor: pointer; padding: 16px 0; gap: 12px; }}
.gg-neo-brutalist-page .gg-faq-question h3 {{ font-family: var(--gg-font-editorial); font-size: var(--gg-font-size-xs); font-weight: 700; color: var(--gg-color-dark-brown); margin: 0; text-transform: none; letter-spacing: 0; }}
.gg-neo-brutalist-page .gg-faq-toggle {{ font-size: 20px; font-weight: 700; color: var(--gg-color-primary-brown); transition: transform 0.3s; flex-shrink: 0; }}
.gg-neo-brutalist-page .gg-faq-item.open .gg-faq-toggle {{ transform: rotate(45deg); }}
.gg-neo-brutalist-page .gg-faq-answer {{ max-height: 0; overflow: hidden; transition: max-height 0.3s ease; }}
.gg-neo-brutalist-page .gg-faq-answer p {{ font-family: var(--gg-font-editorial); font-size: var(--gg-font-size-sm); color: var(--gg-color-secondary-brown); line-height: var(--gg-line-height-prose); margin: 0; }}
.gg-neo-brutalist-page .gg-faq-item.open .gg-faq-answer {{ max-height: 500px; padding-bottom: 16px; }}

/* Similar races */
.gg-neo-brutalist-page .gg-similar-grid {{ display: grid; grid-template-columns: repeat(3, 1fr); gap: 12px; }}
.gg-neo-brutalist-page .gg-similar-explore {{ margin: 16px 0 0; font-size: 14px; line-height: 1.7; }}
.gg-neo-brutalist-page .gg-similar-card {{ display: block; border: var(--gg-border-subtle); padding: 16px; background: var(--gg-color-warm-paper); text-decoration: none; color: var(--gg-color-dark-brown); transition: border-color 0.15s, background 0.15s; }}
.gg-neo-brutalist-page .gg-similar-card:hover {{ border-color: var(--gg-color-gold); background: var(--gg-color-sand); }}
.gg-neo-brutalist-page .gg-similar-tier {{ font-family: var(--gg-font-data); display: inline-block; background: var(--gg-color-gold); color: var(--gg-color-dark-brown); padding: 2px 8px; font-size: 10px; font-weight: 700; letter-spacing: var(--gg-letter-spacing-wider); margin-bottom: 6px; }}
.gg-neo-brutalist-page .gg-similar-name {{ font-family: var(--gg-font-editorial); display: block; font-size: var(--gg-font-size-base); font-weight: var(--gg-font-weight-semibold); letter-spacing: 0; margin-bottom: 4px; }}
.gg-neo-brutalist-page .gg-similar-meta {{ display: block; font-size: var(--gg-font-size-2xs); color: var(--gg-color-secondary-brown); letter-spacing: 0.5px; }}

{get_site_header_css()}
.gg-breadcrumb {{ font-family: var(--gg-font-data); font-size: 11px; padding: 8px 24px; background: var(--gg-color-sand); }}
.gg-breadcrumb a {{ color: var(--gg-color-warm-brown); text-decoration: none; }}
.gg-breadcrumb a:hover {{ color: var(--gg-color-gold); }}
.gg-breadcrumb-sep {{ color: var(--gg-color-secondary-brown); margin: 0 4px; }}
.gg-breadcrumb-current {{ color: var(--gg-color-dark-brown); }}

/* Citations */
.gg-neo-brutalist-page .gg-citations-intro {{ font-size: var(--gg-font-size-xs); color: var(--gg-color-secondary-brown); margin-bottom: var(--gg-spacing-md); line-height: var(--gg-line-height-relaxed); }}
.gg-neo-brutalist-page .gg-citations-list {{ list-style: decimal; padding-left: 24px; margin: 0; }}
.gg-neo-brutalist-page .gg-citation-item {{ font-size: var(--gg-font-size-2xs); line-height: 1.8; border-bottom: 1px solid var(--gg-color-cream); padding: 4px 0; }}
.gg-neo-brutalist-page .gg-citation-item:last-child {{ border-bottom: none; }}
.gg-neo-brutalist-page .gg-citation-cat {{ display: inline-block; background: var(--gg-color-dark-brown); color: var(--gg-color-warm-paper); font-size: 10px; font-weight: 700; letter-spacing: var(--gg-letter-spacing-wider); text-transform: uppercase; padding: 1px 6px; margin-right: 6px; }}
.gg-neo-brutalist-page .gg-citation-link {{ color: var(--gg-color-dark-teal); text-decoration: none; font-weight: 600; }}
.gg-neo-brutalist-page .gg-citation-link:hover {{ color: var(--gg-color-teal); text-decoration: underline; }}
.gg-neo-brutalist-page .gg-citation-url {{ display: block; color: var(--gg-color-secondary-brown); font-size: 10px; word-break: break-all; }}

/* Footer — last-updated line (mega-footer CSS is appended separately) */
.gg-neo-brutalist-page .gg-footer-updated {{ color: var(--gg-color-secondary-brown); font-size: var(--gg-font-size-2xs); margin: var(--gg-spacing-xs) 0 0 0; letter-spacing: 1px; text-transform: uppercase; text-align: center; }}

/* Racer reviews section */
.gg-neo-brutalist-page .gg-racer-reviews {{ margin-bottom: 32px; border: var(--gg-border-standard); background: var(--gg-color-warm-paper); }}
.gg-neo-brutalist-page .gg-racer-stars {{ display: flex; align-items: center; gap: 8px; margin-bottom: var(--gg-spacing-md); font-family: var(--gg-font-data); font-size: var(--gg-font-size-sm); }}
.gg-neo-brutalist-page .gg-racer-stars-icons {{ color: var(--gg-color-gold); font-size: var(--gg-font-size-md); }}
.gg-neo-brutalist-page .gg-racer-stars-avg {{ font-weight: var(--gg-font-weight-bold); color: var(--gg-color-dark-brown); }}
.gg-neo-brutalist-page .gg-racer-stars-sep {{ color: var(--gg-color-warm-brown); }}
.gg-neo-brutalist-page .gg-racer-stars-count {{ color: var(--gg-color-secondary-brown); }}
.gg-neo-brutalist-page .gg-review-item {{ border-bottom: 1px solid var(--gg-color-sand); padding: var(--gg-spacing-sm) 0; }}
.gg-neo-brutalist-page .gg-review-item:last-of-type {{ border-bottom: none; }}
.gg-neo-brutalist-page .gg-review-text {{ font-family: var(--gg-font-editorial); font-size: var(--gg-font-size-sm); font-style: italic; line-height: var(--gg-line-height-relaxed); color: var(--gg-color-dark-brown); }}
.gg-neo-brutalist-page .gg-review-meta {{ font-family: var(--gg-font-data); font-size: var(--gg-font-size-2xs); color: var(--gg-color-gold); margin-top: 4px; }}
.gg-neo-brutalist-page .gg-review-finish {{ display: inline-block; background: var(--gg-color-sand); color: var(--gg-color-secondary-brown); padding: 1px 6px; font-size: 10px; font-weight: var(--gg-font-weight-bold); letter-spacing: var(--gg-letter-spacing-wider); text-transform: uppercase; margin-left: 8px; }}
.gg-neo-brutalist-page .gg-btn--rate {{ display: inline-block; margin-top: var(--gg-spacing-md); padding: 10px 24px; background: var(--gg-color-teal); color: var(--gg-color-white); font-family: var(--gg-font-data); font-size: var(--gg-font-size-xs); font-weight: var(--gg-font-weight-bold); text-transform: uppercase; letter-spacing: var(--gg-letter-spacing-wider); text-decoration: none; border: var(--gg-border-standard); cursor: pointer; }}
.gg-neo-brutalist-page .gg-btn--rate:hover {{ background: #14695F; }}
.gg-neo-brutalist-page .gg-racer-empty, .gg-neo-brutalist-page .gg-racer-pending {{ background: var(--gg-color-sand); padding: var(--gg-spacing-md); text-align: center; }}
.gg-neo-brutalist-page .gg-review-expand-btn {{ margin-top: 8px; }}
.gg-neo-brutalist-page .gg-review-expandable {{ margin-top: var(--gg-spacing-md); }}
.gg-neo-brutalist-page .gg-racer-empty-text, .gg-neo-brutalist-page .gg-racer-pending-text {{ font-family: var(--gg-font-data); font-size: var(--gg-font-size-sm); color: var(--gg-color-secondary-brown); letter-spacing: var(--gg-letter-spacing-wider); text-transform: uppercase; margin-bottom: var(--gg-spacing-sm); }}

/* Inline review form */
.gg-neo-brutalist-page .gg-review-form-wrap {{ border-top: 2px solid var(--gg-color-tan); padding-top: var(--gg-spacing-lg); margin-top: var(--gg-spacing-lg); }}
.gg-neo-brutalist-page .gg-review-form-title {{ font-family: var(--gg-font-data); font-size: var(--gg-font-size-sm); font-weight: 700; text-transform: uppercase; letter-spacing: var(--gg-letter-spacing-ultra-wide); color: var(--gg-color-dark-brown); margin: 0 0 var(--gg-spacing-md); }}
.gg-neo-brutalist-page .gg-review-form-row {{ display: grid; grid-template-columns: 1fr 1fr; gap: 12px; margin-bottom: 12px; }}
.gg-neo-brutalist-page .gg-review-field {{ display: flex; flex-direction: column; gap: 4px; }}
.gg-neo-brutalist-page .gg-review-field--full {{ grid-column: 1 / -1; margin-bottom: 12px; }}
.gg-neo-brutalist-page .gg-review-field label {{ font-family: var(--gg-font-data); font-size: 11px; font-weight: 700; text-transform: uppercase; letter-spacing: 1px; color: var(--gg-color-dark-brown); }}
.gg-neo-brutalist-page .gg-review-input, .gg-neo-brutalist-page .gg-review-select, .gg-neo-brutalist-page .gg-review-textarea {{ font-family: var(--gg-font-data); font-size: 13px; padding: 8px 10px; border: 2px solid var(--gg-color-tan); background: var(--gg-color-white); color: var(--gg-color-dark-brown); width: 100%; box-sizing: border-box; }}
.gg-neo-brutalist-page .gg-review-input:focus, .gg-neo-brutalist-page .gg-review-textarea:focus {{ outline: none; border-color: var(--gg-color-teal); }}
.gg-neo-brutalist-page .gg-review-textarea {{ resize: vertical; min-height: 48px; }}
.gg-neo-brutalist-page .gg-review-charcount {{ display: block; font-family: var(--gg-font-data); font-size: 10px; color: var(--gg-color-secondary-brown); text-align: right; margin-top: 2px; letter-spacing: 0.5px; }}
.gg-neo-brutalist-page .gg-review-star-row {{ display: flex; gap: 4px; margin-bottom: 12px; }}
.gg-neo-brutalist-page .gg-review-star-btn {{ background: none; border: none; font-size: 28px; color: var(--gg-color-tan); cursor: pointer; padding: 0 2px; transition: color 0.15s; }}
.gg-neo-brutalist-page .gg-review-star-btn:hover, .gg-neo-brutalist-page .gg-review-star-btn.is-active {{ color: var(--gg-color-gold); }}
.gg-neo-brutalist-page .gg-review-field-label {{ font-family: var(--gg-font-data); font-size: 11px; font-weight: 700; text-transform: uppercase; letter-spacing: 1px; color: var(--gg-color-dark-brown); margin-bottom: 4px; }}
.gg-neo-brutalist-page .gg-review-success {{ text-align: center; padding: var(--gg-spacing-lg); }}
.gg-neo-brutalist-page .gg-review-success-icon {{ font-size: 36px; color: var(--gg-color-teal); margin-bottom: var(--gg-spacing-xs); }}
.gg-neo-brutalist-page .gg-review-success-text {{ font-family: var(--gg-font-data); font-size: 13px; color: var(--gg-color-primary-brown); }}

/* From the Field — rider quotes + video embeds */
.gg-neo-brutalist-page .gg-field-quote {{ border-left: 3px solid var(--gg-color-teal); padding: 12px 16px; margin: 0 0 16px 0; background: var(--gg-color-sand); }}
.gg-neo-brutalist-page .gg-field-quote-text {{ font-family: var(--gg-font-editorial); font-size: var(--gg-font-size-base); font-style: italic; line-height: var(--gg-line-height-prose); color: var(--gg-color-primary-brown); margin: 0 0 6px 0; }}
.gg-neo-brutalist-page .gg-field-quote-cite {{ display: block; font-family: var(--gg-font-data); font-size: 11px; font-style: normal; font-weight: 700; letter-spacing: var(--gg-letter-spacing-wider); text-transform: uppercase; color: var(--gg-color-secondary-brown); }}
.gg-neo-brutalist-page .gg-film-list {{ list-style: none; margin: 20px 0 0; padding: 0; border-top: 1px solid var(--gg-color-tan); }}
.gg-neo-brutalist-page .gg-film {{ border-bottom: 1px solid var(--gg-color-tan); }}
.gg-neo-brutalist-page .gg-film-play {{ display: grid; grid-template-columns: 40px minmax(0, 1fr); column-gap: 14px; align-items: center; width: 100%; padding: 14px 0; border: 0; background: none; color: var(--gg-color-dark-brown); text-align: left; cursor: pointer; font: inherit; }}
.gg-neo-brutalist-page .gg-film-mark {{ grid-row: 1 / span 2; width: 40px; height: 40px; background: var(--gg-color-dark-brown); clip-path: polygon(0 0, calc(100% - 8px) 0, 100% 8px, 100% 100%, 8px 100%, 0 calc(100% - 8px)); position: relative; }}
.gg-neo-brutalist-page .gg-film-mark::after {{ content: ''; position: absolute; left: 15px; top: 12px; border-style: solid; border-width: 8px 0 8px 13px; border-color: transparent transparent transparent var(--gg-color-warm-paper); }}
.gg-neo-brutalist-page .gg-film-play[aria-expanded="true"] .gg-film-mark::after {{ left: 13px; top: 13px; width: 14px; height: 14px; border: 0; background: var(--gg-color-warm-paper); }}
.gg-neo-brutalist-page .gg-film-play:hover .gg-film-title {{ text-decoration: underline; text-underline-offset: 3px; }}
.gg-neo-brutalist-page .gg-film-title {{ font-family: var(--gg-font-editorial); font-size: var(--gg-font-size-base); font-weight: 700; line-height: 1.3; overflow-wrap: anywhere; }}
.gg-neo-brutalist-page .gg-film-meta {{ font-family: var(--gg-font-data); font-size: 11px; letter-spacing: 0.5px; color: var(--gg-color-secondary-brown); margin-top: 3px; }}
.gg-neo-brutalist-page .gg-film-player {{ aspect-ratio: 16 / 9; margin: 0 0 16px; background: var(--gg-color-near-black); }}
.gg-neo-brutalist-page .gg-film-player[hidden] {{ display: none; }}
.gg-neo-brutalist-page .gg-film-player iframe {{ display: block; width: 100%; height: 100%; border: 0; }}

/* Responsive — tablet */
@media (max-width: 1024px) {{
  .gg-neo-brutalist-page .gg-breakdown-grid {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
  .gg-neo-brutalist-page .gg-breakdown-tile:nth-child(4n) {{ border-right: 1px solid var(--gg-color-tan); }}
  .gg-neo-brutalist-page .gg-breakdown-tile:nth-child(2n) {{ border-right: none; }}
  .gg-neo-brutalist-page .gg-similar-grid {{ grid-template-columns: 1fr 1fr; }}  /* 2-col on tablet */
  .gg-neo-brutalist-page .gg-stat-grid {{ grid-template-columns: repeat(3, 1fr); gap: 10px; }}
  .gg-neo-brutalist-page .gg-news-ticker {{ display: none; }}
}}

/* Responsive — mobile */
@media (max-width: 768px) {{
  .gg-neo-brutalist-page .gg-hero {{ flex-direction: column; align-items: flex-start; padding: 32px 20px; gap: 20px; }}
  .gg-neo-brutalist-page .gg-hero h1 {{ font-size: 28px; }}
  .gg-neo-brutalist-page .gg-hero-score {{ display: flex; align-items: baseline; gap: 10px; }}
  .gg-neo-brutalist-page .gg-hero-score-number {{ font-size: 48px; }}
  .gg-neo-brutalist-page .gg-hero-score-label {{ margin-top: 0; }}
  .gg-neo-brutalist-page .gg-stat-grid {{ grid-template-columns: repeat(2, 1fr); }}
  .gg-neo-brutalist-page .gg-verdict-grid {{ grid-template-columns: 1fr; }}
  .gg-neo-brutalist-page .gg-logistics-grid {{ grid-template-columns: 1fr; }}
  .gg-neo-brutalist-page .gg-results-table th, .gg-neo-brutalist-page .gg-results-table td {{ padding: 8px; }}
  .gg-neo-brutalist-page .gg-results-year {{ white-space: normal; }}
  .gg-neo-brutalist-page .gg-rating-panel {{ grid-template-columns: 1fr; grid-template-areas: 'summary' 'radar' 'tiles' 'detail'; }}
  .gg-neo-brutalist-page .gg-training-secondary {{ flex-direction: column; text-align: center; }}
  .gg-neo-brutalist-page .gg-pack-demand-label {{ font-size: 11px; }}
  .gg-neo-brutalist-page .gg-pack-workout-header {{ flex-wrap: wrap; }}
  .gg-neo-brutalist-page .gg-pack-wo-field {{ flex-direction: column; gap: 4px; }}
  .gg-neo-brutalist-page .gg-pack-wo-label {{ min-width: unset; }}
  .gg-neo-brutalist-page .gg-pack-viz-label {{ font-size: 9px; }}
  .gg-neo-brutalist-page .gg-cfg-inputs {{ flex-direction: column; }}
  .gg-neo-brutalist-page .gg-cfg-bar {{ padding: 16px; }}
  .gg-neo-brutalist-page .gg-cfg-summary {{ padding: 16px; }}
  .gg-neo-brutalist-page .gg-cfg-timeline {{ font-size: 11px; }}
  .gg-sticky-cta-name {{ display: none; }}
  .gg-sticky-cta .gg-btn {{ width: 100%; text-align: center; }}
  .gg-neo-brutalist-page .gg-toc {{ flex-direction: column; gap: 6px; }}
  .gg-neo-brutalist-page .gg-map-embed iframe {{ height: 350px; }}
  .gg-neo-brutalist-page .gg-pullquote {{ padding: var(--gg-spacing-lg); }}
  .gg-neo-brutalist-page .gg-pullquote-text {{ font-size: var(--gg-font-size-base); }}
  .gg-neo-brutalist-page .gg-pullquote-text::before {{ position: static; display: block; margin-bottom: -10px; }}
  .gg-neo-brutalist-page .gg-pullquote-text::after {{ display: none; }}
  .gg-neo-brutalist-page .gg-news-ticker-label {{ font-size: 11px; padding: 0 10px; letter-spacing: 1px; }}
  .gg-neo-brutalist-page .gg-email-capture-row {{ flex-direction: column; gap: 8px; }}
  .gg-neo-brutalist-page .gg-email-capture-input {{ border-right: 2px solid var(--gg-color-tan); }}
  .gg-neo-brutalist-page .gg-similar-grid {{ grid-template-columns: 1fr; }}
  .gg-neo-brutalist-page .gg-review-form-row {{ grid-template-columns: 1fr; }}
  .gg-neo-brutalist-page .gg-countdown-num {{ font-size: 24px; }}
  /* 44px minimum touch targets on mobile */
  .gg-neo-brutalist-page .gg-btn {{ min-height: 44px; padding-top: 12px; padding-bottom: 12px; }}
  .gg-neo-brutalist-page .gg-rating-tablist button, .gg-neo-brutalist-page .gg-rating-tile {{ min-height: 44px; }}
  .gg-neo-brutalist-page .gg-faq-question {{ min-height: 44px; }}
  .gg-neo-brutalist-page .gg-toc-toggle {{ min-height: 44px; }}
  .gg-neo-brutalist-page .gg-toc a {{ min-height: 44px; display: flex; align-items: center; }}
  .gg-sticky-dismiss {{ min-width: 44px; min-height: 44px; display: flex; align-items: center; justify-content: center; }}
  .gg-back-to-top {{ min-width: 44px; min-height: 44px; }}
  .gg-neo-brutalist-page .gg-email-capture-btn {{ min-height: 44px; }}
  .gg-neo-brutalist-page .gg-date-reminder-btn {{ min-height: 44px; }}
  .gg-neo-brutalist-page .gg-plan-ladder-btn {{ min-height: 44px; }}
  .gg-neo-brutalist-page .gg-btn--rate {{ min-height: 44px; }}
  .gg-neo-brutalist-page .gg-cfg-select,
  .gg-neo-brutalist-page .gg-cfg-input {{ min-height: 44px; }}
  .gg-neo-brutalist-page .gg-review-star-btn {{ min-width: 44px; min-height: 44px; }}
  .gg-neo-brutalist-page .gg-pack-toggle-btn {{ min-height: 44px; }}
  .gg-neo-brutalist-page .gg-section-header[role="button"] {{ min-height: 44px; }}
}}

/* Responsive — large phones (600px) */
@media (max-width: 600px) {{
  .gg-neo-brutalist-page .gg-hero {{ padding: 24px 16px; gap: 16px; }}
  .gg-neo-brutalist-page .gg-hero h1 {{ font-size: 24px; }}
  .gg-neo-brutalist-page .gg-hero-score-number {{ font-size: 40px; }}
  .gg-neo-brutalist-page .gg-hero-vitals {{ font-size: 11px; }}
  .gg-neo-brutalist-page .gg-stat-grid {{ grid-template-columns: 1fr; }}
  .gg-neo-brutalist-page .gg-breakdown-grid {{ grid-template-columns: 1fr; }}
  .gg-neo-brutalist-page .gg-breakdown-tile, .gg-neo-brutalist-page .gg-breakdown-tile:nth-child(2n), .gg-neo-brutalist-page .gg-breakdown-tile:nth-child(4n) {{ border-right: none; }}
  .gg-neo-brutalist-page .gg-breakdown-head {{ align-items: flex-start; flex-direction: column; gap: 4px; }}
  .gg-neo-brutalist-page .gg-rating-breakdown {{ grid-template-columns: 1fr; }}
  .gg-neo-brutalist-page .gg-training-primary {{ padding: 20px; }}
  .gg-neo-brutalist-page .gg-training-secondary {{ padding: 16px; }}
  .gg-neo-brutalist-page .gg-photo-grid {{ grid-template-columns: 1fr; }}
  .gg-neo-brutalist-page .gg-cfg-bar {{ padding: 14px; }}
  .gg-neo-brutalist-page .gg-cfg-summary {{ padding: 14px; }}
  .gg-neo-brutalist-page .gg-email-capture-inner {{ padding: var(--gg-spacing-md); }}
  .gg-neo-brutalist-page .gg-section-body {{ padding: 20px 16px; }}
  .gg-neo-brutalist-page .gg-map-embed iframe {{ height: 300px; }}
  .gg-neo-brutalist-page .gg-field-quote {{ padding: 10px 12px; }}
}}

/* Responsive — small phones */
@media (max-width: 480px) {{
  .gg-neo-brutalist-page {{ padding: 0 12px; }}
  .gg-neo-brutalist-page .gg-hero {{ padding: var(--gg-spacing-xl) var(--gg-spacing-md); }}
  .gg-neo-brutalist-page .gg-hero h1 {{ font-size: var(--gg-font-size-xl); }}
  .gg-neo-brutalist-page .gg-hero-score-number {{ font-size: var(--gg-font-size-3xl); }}
  .gg-neo-brutalist-page .gg-section-header {{ flex-wrap: wrap; gap: 4px 12px; padding: 12px 16px; }}
  .gg-neo-brutalist-page .gg-section-kicker {{ white-space: normal; }}
  .gg-neo-brutalist-page .gg-section-body {{ padding: 16px 12px; }}
  .gg-neo-brutalist-page .gg-suffering-mile {{ min-width: 60px; padding: 8px; }}
  .gg-neo-brutalist-page .gg-suffering-mile-num {{ font-size: var(--gg-font-size-md); }}
  .gg-neo-brutalist-page .gg-suffering-content {{ padding: 8px 12px; }}
  .gg-neo-brutalist-page .gg-breadcrumb {{ font-size: 10px; }}
  .gg-sticky-cta {{ padding: 10px 12px; }}
  .gg-back-to-top {{ bottom: 60px; right: 12px; width: 36px; height: 36px; }}
}}
''' + get_mega_footer_css() + '''
</style>'''


# ── Shared Assets ─────────────────────────────────────────────

APPROVED_TOP_CSS = '''<style>
.gg-neo-brutalist-page .gg-approved-section { max-width: var(--gg-max-width); margin: 0 auto var(--gg-spacing-xl); background: var(--gg-color-warm-paper); }
.gg-neo-brutalist-page .gg-approved-inner { padding: clamp(24px, 3vw, 44px); }
.gg-neo-brutalist-page .gg-approved-kicker { display: block; margin-bottom: var(--gg-spacing-sm); font-family: var(--gg-font-data); font-size: var(--gg-font-size-2xs); font-weight: 800; letter-spacing: var(--gg-letter-spacing-wider); text-transform: uppercase; color: var(--gg-color-teal); }
.gg-neo-brutalist-page .gg-approved-section h2 { font-family: var(--gg-font-editorial); color: var(--gg-color-dark-brown); }
.gg-neo-brutalist-page .gg-offer { display: grid; grid-template-columns: minmax(0, 1fr) minmax(250px, 390px); gap: clamp(24px, 5vw, 72px); align-items: center; border: var(--gg-border-standard); border-top: 5px solid var(--gg-color-teal); }
.gg-neo-brutalist-page .gg-offer h2 { margin: 0 0 var(--gg-spacing-sm); font-size: clamp(1.8rem, 3vw, 3rem); line-height: 1.05; }
.gg-neo-brutalist-page .gg-offer p { max-width: 780px; margin: 0; font-family: var(--gg-font-editorial); font-size: clamp(1.05rem, 1.55vw, 1.3rem); line-height: 1.55; color: var(--gg-color-secondary-brown); }
.gg-neo-brutalist-page .gg-offer-action { display: grid; min-width: min(100%, 290px); gap: var(--gg-spacing-xs); }
.gg-neo-brutalist-page .gg-offer-price { font-family: var(--gg-font-data); font-size: var(--gg-font-size-xs); font-weight: 800; letter-spacing: var(--gg-letter-spacing-wide); text-align: center; color: var(--gg-color-secondary-brown); }
.gg-neo-brutalist-page .gg-endure-link { justify-self: center; padding: 14px 4px; font-family: var(--gg-font-data); font-size: var(--gg-font-size-xs); font-weight: 700; letter-spacing: var(--gg-letter-spacing-wide); text-align: center; color: var(--gg-color-secondary-brown); text-decoration: underline; text-underline-offset: 3px; }
.gg-neo-brutalist-page .gg-endure-link:hover, .gg-neo-brutalist-page .gg-endure-link:focus-visible { color: var(--gg-color-dark-brown); }
.gg-neo-brutalist-page .gg-plan-cta { display: block; padding: 18px 22px; border: 3px solid var(--gg-color-dark-brown); background: var(--gg-color-gold); color: var(--gg-color-dark-brown); font-family: var(--gg-font-data); font-size: clamp(.82rem, 1.2vw, 1rem); font-weight: 900; letter-spacing: var(--gg-letter-spacing-wide); text-align: center; text-decoration: none; text-transform: uppercase; }
.gg-neo-brutalist-page .gg-plan-cta:hover, .gg-neo-brutalist-page .gg-plan-cta:focus-visible { background: var(--gg-color-dark-brown); color: var(--gg-color-warm-paper); }
.gg-neo-brutalist-page .gg-coaching-note { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: var(--gg-spacing-lg); align-items: center; max-width: var(--gg-max-width); margin: calc(var(--gg-spacing-xl) * -0.35) auto var(--gg-spacing-2xl); padding: clamp(20px, 3vw, 30px); border: 1px solid var(--gg-color-tan); border-left: 5px solid var(--gg-color-teal); background: var(--gg-color-sand); }
.gg-neo-brutalist-page .gg-coaching-note h2 { margin: 0 0 5px; font-family: var(--gg-font-editorial); font-size: clamp(1.25rem, 2vw, 1.75rem); line-height: 1.15; }
.gg-neo-brutalist-page .gg-coaching-note p { margin: 0; font-family: var(--gg-font-editorial); font-size: 1rem; line-height: 1.45; color: var(--gg-color-secondary-brown); }
.gg-neo-brutalist-page .gg-coaching-link { font-family: var(--gg-font-data); font-size: .78rem; font-weight: 900; letter-spacing: var(--gg-letter-spacing-wide); color: var(--gg-color-teal); text-transform: uppercase; white-space: nowrap; }
.gg-neo-brutalist-page .gg-goal-card { max-width: var(--gg-max-width); margin: 0 auto var(--gg-spacing-xl); padding: clamp(20px, 3vw, 32px) clamp(20px, 3vw, 44px); border: var(--gg-border-standard); border-top: 5px solid var(--gg-color-teal); background: var(--gg-color-warm-paper); }
.gg-neo-brutalist-page .gg-goal-card-headline { margin: 0; font-family: var(--gg-font-editorial); font-size: clamp(1.3rem, 2.4vw, 1.9rem); line-height: 1.2; color: var(--gg-color-dark-brown); }
.gg-neo-brutalist-page .gg-goal-card-sub { margin: var(--gg-spacing-2xs) 0 0; font-family: var(--gg-font-editorial); font-style: italic; font-size: var(--gg-font-size-base); color: var(--gg-color-secondary-brown); }
.gg-neo-brutalist-page .gg-goal-card-buttons { display: flex; flex-wrap: wrap; gap: var(--gg-spacing-sm); margin-top: var(--gg-spacing-md); }
.gg-neo-brutalist-page .gg-goal-card-btn { padding: 10px 20px; border: 2px solid var(--gg-color-dark-brown); background: var(--gg-color-warm-paper); color: var(--gg-color-dark-brown); font-family: var(--gg-font-data); font-size: var(--gg-font-size-2xs); font-weight: 800; letter-spacing: var(--gg-letter-spacing-wide); text-transform: uppercase; cursor: pointer; }
.gg-neo-brutalist-page .gg-goal-card-btn:hover, .gg-neo-brutalist-page .gg-goal-card-btn:focus-visible { background: var(--gg-color-dark-brown); color: var(--gg-color-warm-paper); }
.gg-neo-brutalist-page .gg-goal-card-prep-link { display: inline-block; margin-top: var(--gg-spacing-md); font-family: var(--gg-font-data); font-size: .82rem; font-weight: 700; color: var(--gg-color-teal); text-decoration: underline; text-underline-offset: 3px; }
.gg-neo-brutalist-page .gg-goal-card-poster-wrap { margin-top: var(--gg-spacing-lg); }
.gg-neo-brutalist-page .gg-goal-card-poster-canvas { display: block; width: 100%; max-width: 640px; height: auto; border: var(--gg-border-standard); }
.gg-neo-brutalist-page .gg-goal-card-poster-cta { display: inline-block; margin-top: var(--gg-spacing-sm); font-family: var(--gg-font-data); font-size: .82rem; font-weight: 800; letter-spacing: var(--gg-letter-spacing-wide); text-transform: uppercase; color: var(--gg-color-teal); text-decoration: none; }
.gg-neo-brutalist-page .gg-goal-card-poster-cta:hover { text-decoration: underline; }
.gg-neo-brutalist-page .gg-goal-card-freshness { margin: var(--gg-spacing-md) 0 0; font-family: var(--gg-font-data); font-size: var(--gg-font-size-2xs); color: var(--gg-color-secondary-brown); }
/* display: flex/inline-block above would otherwise beat the UA [hidden]
   rule (an author "display" declaration always wins over the default
   stylesheet) and show these with an empty/stale state — a real bug the
   goal-card screenshots caught: the far state's prep-kit link stayed
   visible even though buttons.hidden/prepLink.hidden were set true. */
.gg-neo-brutalist-page .gg-goal-card-buttons[hidden], .gg-neo-brutalist-page .gg-goal-card-prep-link[hidden] { display: none; }
@media (max-width: 820px) {
  .gg-neo-brutalist-page .gg-offer { grid-template-columns: 1fr; }
  .gg-neo-brutalist-page .gg-offer-action { min-width: 0; }
  .gg-neo-brutalist-page .gg-coaching-note { grid-template-columns: 1fr; }
}
@media (max-width: 480px) {
  .gg-neo-brutalist-page .gg-goal-card-buttons { flex-direction: column; align-items: stretch; }
}
</style>'''


# GG×Glyph across the race page: action = chamfer, real buttons only (see
# glyph_chamfer). The Course Dossier already follows it; this carries it to the
# action buttons below. The finish-time planner chamfers its own buttons in
# race_planner's stylesheet, which ships only with planner pages. Disclosure
# toggles, unit switches, rating stars and text links are not actions and stay
# square. Scoped to .gg-cd-page (race pages only): other pages link the same
# shared stylesheet and style their own .gg-btn.
GLYPH_ACTION_SELECTORS = (
    '.gg-cd-page .gg-btn',
    '.gg-sticky-cta .gg-btn',
    '.gg-cd-page .gg-cal-btn',
    '.gg-cd-page .gg-email-capture-btn',
    '.gg-cd-page .gg-email-capture-link',
    '.gg-cd-page .gg-date-reminder-opt-in',
)


def _glyph_actions_css() -> str:
    from glyph_chamfer import chamfer_css
    return ('<style>' + chamfer_css(GLYPH_ACTION_SELECTORS)
            # Stroke colour = each button's border colour.
            + '.gg-cd-page .gg-btn--outline,.gg-cd-page .gg-pack-cta .gg-btn{--gg-chc:var(--gg-color-teal)}'
            '.gg-cd-page .gg-training-primary .gg-btn{--gg-chc:var(--gg-color-gold)}'
            '.gg-cd-page .gg-training-secondary .gg-btn{--gg-chc:var(--gg-color-primary-brown)}'
            '.gg-sticky-cta .gg-btn{--gg-chb:var(--gg-border-width-subtle);--gg-chc:var(--gg-color-teal)}'
            '.gg-sticky-cta .gg-btn:hover{--gg-chc:var(--gg-color-dark-teal)}'
            '.gg-cd-page .gg-cal-btn{--gg-chb:2px;--gg-chc:var(--gg-color-dark-brown)}'
            '.gg-cd-page .gg-email-capture-btn,.gg-cd-page .gg-email-capture-link{--gg-chb:2px;--gg-chc:var(--gg-color-teal)}'
            '.gg-cd-page .gg-date-reminder-opt-in{--gg-chb:1px;--gg-chc:var(--gg-color-gold)}'
            '.gg-cd-page .gg-date-reminder-opt-in:disabled{--gg-chc:var(--gg-color-tan)}'
            '</style>')

def _race_page_style_tags() -> str:
    """One assembly path for inline pages and hashed shared stylesheets."""
    return (get_page_css() + APPROVED_TOP_CSS + '<style>' + get_race_calculator_css() + '</style>'
            + '<style>' + course_dossier.get_css() + '</style>'
            + _glyph_actions_css())


def _extract_css_content() -> str:
    """Extract assembled race-page CSS (strip <style> tags)."""
    raw = _race_page_style_tags()
    return raw.replace('<style>', '').replace('</style>', '').strip()


def _extract_js_content() -> str:
    """Extract raw JS from build_inline_js() (strip <script> tags)."""
    raw = build_inline_js()
    return raw.replace('<script>', '').replace('</script>', '').strip()


def write_shared_assets(output_dir: Path) -> dict:
    """Write shared CSS/JS to external files with content hash. Returns asset info."""
    assets_dir = output_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)

    # Copy self-hosted font files (clean stale files first)
    fonts_dir = assets_dir / "fonts"
    fonts_dir.mkdir(parents=True, exist_ok=True)
    wanted = set(FONT_FILES)
    for old in fonts_dir.glob("*.woff2"):
        if old.name not in wanted:
            old.unlink()
    local_fonts_dir = Path(__file__).resolve().parent.parent / 'mission_control' / 'static' / 'fonts'
    copied_fonts = 0
    for font_file in FONT_FILES:
        brand_src = BRAND_FONTS_DIR / font_file
        local_src = local_fonts_dir / font_file
        src = brand_src if brand_src.exists() else local_src
        dst = fonts_dir / font_file
        if src.exists():
            shutil.copy2(src, dst)
            copied_fonts += 1
        else:
            print(f"  WARNING: Font file not found in brand or local bundle: {font_file}")
    print(f"  Copied {copied_fonts}/{len(FONT_FILES)} font files to {fonts_dir}/")

    css_content = _extract_css_content()
    js_content = _extract_js_content()

    css_hash = hashlib.md5(css_content.encode()).hexdigest()[:8]
    js_hash = hashlib.md5(js_content.encode()).hexdigest()[:8]

    css_file = f"gg-styles.{css_hash}.css"
    js_file = f"gg-scripts.{js_hash}.js"

    # Clean up stale hashed assets before writing new ones
    for old in assets_dir.glob("gg-styles.*.css"):
        if old.name != css_file:
            old.unlink()
    for old in assets_dir.glob("gg-scripts.*.js"):
        if old.name != js_file:
            old.unlink()

    (assets_dir / css_file).write_text(css_content, encoding='utf-8')
    (assets_dir / js_file).write_text(js_content, encoding='utf-8')

    print(f"  Wrote {assets_dir / css_file} ({len(css_content):,} bytes)")
    print(f"  Wrote {assets_dir / js_file} ({len(js_content):,} bytes)")

    return {
        "css_tag": f'<link rel="stylesheet" href="/race/assets/{css_file}">',
        "js_tag": f'<script src="/race/assets/{js_file}"></script>',
    }


# ── Page Assembly ──────────────────────────────────────────────

def generate_page(rd: dict, race_index: list = None, external_assets: dict = None,
                  race_intel: dict | None = None) -> str:
    """Generate complete HTML page from normalized race data.

    If external_assets is provided, references external CSS/JS files instead of inlining.
    """
    race_index = race_index or []
    canonical_url = f"{SITE_BASE_URL}/race/{rd['slug']}/"

    # JSON-LD
    jsonld_parts = []
    sports_event = build_sports_event_jsonld(rd)
    if sports_event is not None:
        jsonld_parts.append(_safe_json_for_script(sports_event, ensure_ascii=False, separators=(',', ':')))
    faq = build_faq_jsonld(rd)
    if faq:
        jsonld_parts.append(_safe_json_for_script(faq, ensure_ascii=False, separators=(',', ':')))
    if race_index:
        breadcrumb = build_breadcrumb_jsonld(rd, race_index)
        jsonld_parts.append(_safe_json_for_script(breadcrumb, ensure_ascii=False, separators=(',', ':')))

    webpage = build_webpage_jsonld(rd)
    jsonld_parts.append(_safe_json_for_script(webpage, ensure_ascii=False, separators=(',', ':')))

    jsonld_html = '\n'.join(
        f'<script type="application/ld+json">{j}</script>'
        for j in jsonld_parts
    )

    # Build sections
    nav_header = build_nav_header(rd, race_index)
    race_plan_eligible = rd.get('race_plan_eligible', True)
    suppress_plan_marketing = _is_suppressed(rd) or not race_plan_eligible

    # Course Dossier (mock 6, issue #675): stored route drawing and elevation
    # of the RideWithGPS route the race still lists; nothing when missing.
    cd = course_dossier
    elev = cd.load_elevation(rd)
    geo = cd.load_geometry(rd)
    total_mi = (elev['distance_km'][-1] * 1000 / cd.M_PER_MI) if elev else None
    marks = cd.course_marks(rd, total_mi) if elev else []
    discipline = rd.get('discipline', 'gravel')

    # Finish-time planner: only for a race whose imported planner status is
    # eligible or flagged (data/planner/status.json). It replaces the Endure
    # Labs calculator handoff on that page; every other page is unchanged.
    race_planner = build_race_planner(rd, show_offer=not suppress_plan_marketing)
    race_calculator = '' if race_planner else build_race_calculator(rd)
    planner_cfg = planner_config(rd, not suppress_plan_marketing) if race_planner else None

    # Numbered sources after the race's own: planner research, the stored
    # route (unless the race already cites it), then race-day weather.
    n_sources = len(rd.get('citations') or [])
    planner_items = planner_citation_items(rd) if race_planner else []
    route_n, route_item = cd.route_citation(rd, elev, n_sources + len(planner_items) + 1)
    hours = cd.race_day_hours(rd['slug']) if race_planner else None
    weather_n = (n_sources + len(planner_items) + (1 if route_item else 0) + 1) if hours else None

    finish_outlook = build_finish_outlook(planner_cfg)
    hero = cd.build_hero(rd, race_index, elev, marks, _hero_rider_cell(rd), RATED_BY_NAME,
                         DISCIPLINE_LABELS.get(discipline, discipline.upper()) if discipline != 'gravel' else '',
                         route_cite=route_n, finish_outlook=finish_outlook)

    endure_href = (
        (endure_plan_url(rd, campaign="endure_plan")
         or endure_signup_url(medium="race-page", campaign="endure_plan", race=rd['slug']))
        if not suppress_plan_marketing else None
    )
    plan_href = endure_href
    fallback_href = (endure_signup_url(medium="race-page-fallback", campaign="endure_plan")
                     if suppress_plan_marketing else None)
    coaching_href = None if suppress_plan_marketing else f"{COACHING_URL}?race={rd['slug']}"
    target = cd.plan_target(rd)
    fold = cd.build_fold([
        cd.build_why_card(rd, COURSE_DIMS, OPINION_DIMS, DIM_LABELS, _parse_score),
        cd.build_course_card(rd, geo, elev, route_n),
        cd.build_yours_card(rd, planner_route=planner_cfg['edition_short'] if planner_cfg else None,
                            plan_href=plan_href, coaching_href=coaching_href, target=target,
                            endure=bool(endure_href), fallback_href=fallback_href),
    ])

    ratings = cd.build_ratings(rd, COURSE_DIMS, OPINION_DIMS, DIM_LABELS, _parse_score, n_sources)
    course_overview = build_course_overview(
        rd, race_index, figure_html=cd.build_course_figure(rd, geo, elev, marks, route_n))
    course_route = build_course_route(rd)
    race_day = cd.build_race_day(hours, weather_n)
    alternatives = rd['final_verdict'].get('alternatives') or ''
    should = cd.build_should(rd, linkify_alternatives(alternatives, race_index) if alternatives else '')
    logistics_sec = build_logistics_section(rd)
    history = build_history_card(rd)
    editions_sec = build_editions(rd)
    results_sec = build_results(rd)
    pickem_cta = build_pickem_cta(rd)
    from_the_field = build_from_the_field(rd)
    racer_reviews = build_racer_reviews(rd) if race_plan_eligible else ''
    email_capture = '' if suppress_plan_marketing else build_email_capture(rd)
    visible_faq = build_visible_faq(rd)
    news = build_news_section(rd)
    training = build_training_intelligence(rd)
    train_for_race = '' if suppress_plan_marketing else build_train_for_race(
        rd, email_capture, include_commerce=False)
    tire_picks = build_tire_picks(rd)
    similar = build_similar_races(rd, race_index)
    # The planner's research sources join the page's one numbered list, after
    # the race's own citations, so its [n] markers resolve on this page.
    extra_sources = (planner_items + ([route_item] if route_item else [])
                     + ([cd.weather_citation_item(weather_n)] if race_day else []))
    citations_sec = build_citations_section(rd, extra_items=extra_sources or None)
    footer = build_footer(rd)
    sticky_endure_href = (endure_plan_url(rd, medium="sticky-bar", campaign="endure_plan")
                          if not suppress_plan_marketing else None)
    sticky_cta = (build_sticky_cta(rd['name'], rd['slug'], endure_href=sticky_endure_href, discipline=discipline)
                  if sticky_endure_href else '')
    latest = build_latest_sidebar(rd, (race_intel or {}).get(rd['slug'], []))

    # Race day, Should you, Logistics and History pair up two to a row on
    # desktop; an odd one out runs full width.
    pairs = [sec for sec in (race_day, should, logistics_sec, history) if sec]
    half = pairs[:len(pairs) - len(pairs) % 2]

    def _cell(section: str) -> str:
        if section in half:
            return section.replace('class="gg-section', 'class="gg-section gg-cd-half', 1)
        return section

    deep_sections = [ratings, course_overview, course_route, race_planner,
                     race_day, should, logistics_sec, history,
                     editions_sec, results_sec, pickem_cta, from_the_field,
                     racer_reviews, training, train_for_race, race_calculator,
                     tire_picks, latest, news, similar, visible_faq, citations_sec]
    deep_content = '\n\n  '.join(_cell(sec) for sec in deep_sections if sec)

    # Route bar: one stop per section card on the page, with its count.
    n_videos = len(rd.get('youtube_videos') or [])
    filled_logistics = sum(1 for k in ('airport', 'lodging_strategy', 'food', 'packet_pickup', 'parking')
                           if rd['logistics'].get(k))
    stops = [('ratings', 'Ratings', '14')]
    stops.append(('course', 'Course', f'{len(marks)} marks' if marks else ''))
    if race_planner:
        stops.append(('finish-time', 'Finish time', ''))
    if race_day:
        stops.append(('race-day', 'Race day', f'{race_day.count("<i ")} h'))
    if should:
        stops.append(('should', 'Should you?', ''))
    if logistics_sec:
        stops.append(('logistics', 'Logistics', str(filled_logistics) if filled_logistics else ''))
    if history:
        founded = str(rd['history'].get('founded') or '')
        stops.append(('history', 'History', f'since {founded[:4]}' if re.match(r'(19|20)\d{2}\b', founded) else ''))
    if from_the_field:
        stops.append(('from-the-field', 'Films', str(n_videos) if n_videos else ''))
    if citations_sec:
        n_cited = n_sources + len(extra_sources)
        stops.append(('citations', 'Sources', str(n_cited)))
    route_bar = cd.build_route_bar(stops, None if suppress_plan_marketing else rd['name'])

    deep_body = f'''{route_bar}
  <div class="gg-deep-dive gg-cd-grid" id="deep-dive" data-measure-section="deep-dive">
  {deep_content}
  </div>'''

    # Use external assets if provided, otherwise inline
    if external_assets:
        # Inline @font-face so browser discovers fonts immediately and downloads
        # them in parallel with the external CSS (instead of sequentially).
        # External CSS stays render-blocking (prevents CLS from late style loads).
        fonts_inline = get_font_face_css("/race/assets/fonts")
        critical_css = f'<style>{fonts_inline}</style>'
        css = critical_css + '\n  ' + external_assets['css_tag']
        inline_js = external_assets['js_tag']
    else:
        css = _race_page_style_tags()
        inline_js = build_inline_js()

    # SEO-optimized title and description
    seo_title = build_seo_title(rd)
    seo_description = build_seo_description(rd)

    # Open Graph meta tags
    og_image_url = f"{SITE_BASE_URL}/og/{rd['slug']}.jpg"
    og_tags = f'''<meta property="og:title" content="{esc(seo_title)}">
  <meta property="og:description" content="{esc(seo_description)}">
  <meta property="og:type" content="article">
  <meta property="og:url" content="{esc(canonical_url)}">
  <meta property="og:image" content="{esc(og_image_url)}">
  <meta property="og:image:width" content="1200">
  <meta property="og:image:height" content="630">
  <meta property="og:site_name" content="Gravel God Cycling">
  <meta name="twitter:card" content="summary_large_image">
  <meta name="twitter:title" content="{esc(seo_title)}">
  <meta name="twitter:description" content="{esc(seo_description)}">
  <meta name="twitter:image" content="{esc(og_image_url)}">'''

    preload = get_preload_hints()
    planner_head = ('\n  ' + planner_head_tags(inline=not external_assets)) if race_planner else ''
    planner_js = ('\n' + planner_script_tag()) if race_planner else ''
    if finish_outlook:
        planner_head += outlook_head_tags(inline=not external_assets)

    return f'''<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{esc(seo_title)}</title>
  <meta name="description" content="{esc(seo_description)}">
  <meta name="robots" content="index, follow">
  <link rel="canonical" href="{esc(canonical_url)}">
  <link rel="alternate" type="text/markdown" href="{esc(SITE_BASE_URL)}/race/{esc(rd['slug'])}.md">
  {get_favicon_head_snippet()}
  <link rel="preconnect" href="https://www.googletagmanager.com" crossorigin>
  <link rel="dns-prefetch" href="https://ridewithgps.com">
  <link rel="dns-prefetch" href="https://api.rss2json.com">
  {preload}
  {og_tags}
  {jsonld_html}
  {css}{planner_head}
  {get_ga4_head_snippet()}
  {get_ab_head_snippet()}
</head>
<body>

<a href="#deep-dive" class="gg-skip-link">Skip to content</a>
<div class="gg-neo-brutalist-page gg-cd-page" data-race-slug="{esc(rd['slug'])}" data-page-format="course-dossier" data-plan-marketing="{'suppressed' if suppress_plan_marketing else 'enabled'}">
  {nav_header}

  {hero}
  {fold}

  {deep_body}

  {footer}
</div>

{sticky_cta}
<button class="gg-back-to-top" id="gg-back-to-top" aria-label="Back to top">&uarr;</button>
{inline_js}{planner_js}

{get_consent_banner_html()}
</body>
</html>'''


# ── Data Loading ───────────────────────────────────────────────

def find_data_file(slug: str, data_dirs: list) -> Optional[Path]:
    """Find a race data file by slug, searching multiple directories."""
    for d in data_dirs:
        d = Path(d)
        # New format: {slug}.json
        candidate = d / f"{slug}.json"
        if candidate.exists():
            return candidate
        # Old format: {slug}-data.json
        candidate = d / f"{slug}-data.json"
        if candidate.exists():
            return candidate
    return None


def load_race_data(filepath: Path) -> dict:
    """Load and normalize race data from a JSON file."""
    with open(filepath, 'r', encoding='utf-8') as f:
        raw = json.load(f)
    rd = normalize_race_data(raw)
    # One updated date for the footer, JSON-LD and sitemap (page_dates.py).
    # It used to be the file mtime, i.e. the build time.
    race = raw.get('race', raw)
    rd['_updated_date'] = race_updated_date(race, filepath)
    for issue in check_race(race, filepath.stem.replace('-data', '')):
        logger.warning("[%s] fact contradiction: %s", rd['slug'], issue)
    return rd


# SITE-SYNC S3 (docs/specs/SITE_SYNC_SPEC.md): fabricated race pages removed
# 2026-07, 301-redirected to state/region best-of hubs. profiles DELETED 2026-07-22
# (research-dumps + git history are the audit trail); tombstones are canonical
# in config/tombstones.json and must never regenerate a page.
REMOVED_FABRICATED_SLUGS = frozenset(
    t["slug"] for t in __import__("json").loads(
        (Path(__file__).resolve().parent.parent / "config" / "tombstones.json")
        .read_text())["tombstones"])


def main():
    parser = argparse.ArgumentParser(
        description="Generate neo-brutalist landing page HTML for gravel race profiles."
    )
    parser.add_argument('slug', nargs='?', help='Race slug (e.g., unbound-200)')
    parser.add_argument('--all', action='store_true', help='Generate pages for all races')
    parser.add_argument('--data-dir', help='Primary data directory (default: auto-detect)')
    parser.add_argument('--output-dir', default=None, help='Output directory (default: wordpress/output/)')
    parser.add_argument(
        '--plans-db',
        type=Path,
        help='Explicit gravel-god-training-plans db/plans.json path',
    )
    args = parser.parse_args()

    if not args.slug and not args.all:
        parser.error("Provide a race slug or use --all")

    if args.plans_db:
        if not args.plans_db.is_file():
            parser.error(f"Plan database not found: {args.plans_db}")
        configure_plans_db(args.plans_db)

    # Resolve data directories
    script_dir = Path(__file__).parent
    project_root = script_dir.parent

    data_dirs = []
    if args.data_dir:
        data_dirs.append(Path(args.data_dir))
    data_dirs.append(project_root / 'race-data')
    data_dirs.append(project_root / 'data')

    # Output directory
    if args.output_dir:
        output_dir = Path(args.output_dir)
    else:
        output_dir = script_dir / 'output'
    output_dir.mkdir(parents=True, exist_ok=True)

    # Load race index for internal linking + breadcrumbs
    index_path = project_root / 'web' / 'race-index.json'
    race_index = []
    if index_path.exists():
        with open(index_path, 'r', encoding='utf-8') as f:
            race_index = json.load(f)
        print(f"Loaded race index: {len(race_index)} races")

    race_intel = load_race_intel()
    if race_intel:
        print(f"Loaded race intel: {len(race_intel)} races")

    if args.all:
        # Generate for all races in the primary data directory
        primary = None
        for d in data_dirs:
            d = Path(d)
            if d.exists() and list(d.glob('*.json')):
                primary = d
                break
        if not primary:
            print("ERROR: No data directory found with JSON files.", file=sys.stderr)
            sys.exit(1)

        files = [f for f in sorted(primary.glob('*.json')) if f.stem not in REMOVED_FABRICATED_SLUGS]
        total = len(files)
        success = 0
        errors = []

        # Write shared CSS/JS assets
        assets = write_shared_assets(output_dir)
        planner_files = write_planner_assets(output_dir, [f.stem.replace('-data', '') for f in files])
        if planner_files:
            print(f"  Wrote {len(planner_files)} finish-time planner files to {output_dir / 'assets' / 'planner'}/")

        for i, f in enumerate(files, 1):
            slug = f.stem.replace('-data', '')
            try:
                rd = load_race_data(f)
                write_finish_outlook_embed(output_dir, rd)
                page_html = generate_page(
                    rd, race_index, external_assets=assets, race_intel=race_intel
                )
                out = output_dir / f"{slug}.html"
                out.write_text(page_html, encoding='utf-8')
                success += 1
                if i % 50 == 0 or i == total:
                    print(f"  [{i}/{total}] Generated {slug}.html")
            except Exception as e:
                errors.append((slug, str(e)))
                print(f"  ERROR: {slug}: {e}", file=sys.stderr)

        print(f"\nDone. {success}/{total} pages generated in {output_dir}/")
        if errors:
            print(f"\n{len(errors)} errors:")
            for slug, err in errors:
                print(f"  {slug}: {err}")
    else:
        # Single race
        filepath = find_data_file(args.slug, data_dirs)
        if not filepath:
            print(f"ERROR: No data file found for slug '{args.slug}'", file=sys.stderr)
            print(f"  Searched: {', '.join(str(d) for d in data_dirs)}", file=sys.stderr)
            sys.exit(1)

        assets = write_shared_assets(output_dir)
        write_planner_assets(output_dir, [args.slug])
        rd = load_race_data(filepath)
        write_finish_outlook_embed(output_dir, rd)
        page_html = generate_page(
            rd, race_index, external_assets=assets, race_intel=race_intel
        )
        out = output_dir / f"{args.slug}.html"
        out.write_text(page_html, encoding='utf-8')
        print(f"Generated: {out}")
        print(f"  Race: {rd['name']}")
        print(f"  Tier: {rd['tier_label']} (Score: {rd['overall_score']})")
        print(f"  Sections: Course Overview, History, Course, Ratings, Verdict, FAQ, Training, Logistics, Similar Races")


if __name__ == '__main__':
    main()

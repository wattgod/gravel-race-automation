#!/usr/bin/env python3
"""
Generate a standalone race finder quiz page.

Creates /race/quiz/index.html with a multi-step questionnaire that
recommends matching gravel races based on user preferences. Results
are email-gated for lead capture.

Targets queries like "which gravel race should I do", "best gravel
race for beginners", "gravel race finder", "find a gravel race".

Features:
  - 5-step quiz: difficulty, distance, terrain, location, timing
  - Client-side scoring against all races in race-index.json
  - Email-gated results (top 5 matches)
  - Sharable results URL (?results=slug1,slug2,slug3,slug4,slug5)
  - JSON-LD BreadcrumbList
  - GA4 event tracking per step + completion

Usage:
    python wordpress/generate_quiz.py
"""

import html as html_mod
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
sys.path.append(str(Path(__file__).parent.parent / "scripts"))
from race_facts import is_ranked  # noqa: E402
from brand_tokens import COLORS, get_font_face_css, get_ga4_head_snippet, get_tokens_css, SITE_BASE_URL
from cookie_consent import get_consent_banner_html

PROJECT_ROOT = Path(__file__).resolve().parent.parent
OUTPUT_DIR = Path(__file__).parent / "output" / "quiz"

FUELING_WORKER_URL = "https://fueling-lead-intake.gravelgodcoaching.workers.dev"


def esc(text) -> str:
    return html_mod.escape(str(text)) if text else ""


def load_race_index() -> list:
    """Load the race index JSON."""
    path = PROJECT_ROOT / "web" / "race-index.json"
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return data.get("races", data) if isinstance(data, dict) else data


def _num(value, default=0):
    """Coerce an index value to a JS-safe number.

    These fields are interpolated straight into a JS object literal. The index
    is mostly numeric, but a profile occasionally carries a range or thousands
    separators — "4,500-9,116" for elevation_ft. Emitted raw that becomes
    `"ef":4,500-9,116`, which is a syntax error that invalidates the ENTIRE
    race array, so the quiz script never executes and the quiz is dead.
    Take the first number present (low end of a range) and fall back to
    `default` when there is none.
    """
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        if isinstance(value, float) and (value != value or abs(value) == float("inf")):
            return default
        return value
    if value is None:
        return default
    if isinstance(value, float) and value != value:  # NaN
        return default
    m = re.search(r"-?(?:\d+(?:\.\d+)?|\.\d+)", str(value).replace(",", ""))
    if not m:
        return default
    text = m.group()
    if "." not in text:
        return int(text)
    number = float(text)
    # inf/-inf/nan are not valid JS object-literal numbers
    return number if number == number and abs(number) != float("inf") else default


_MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july",
     "august", "september", "october", "november", "december"], start=1)}


def _month_num(value):
    """race-index.json stores month as a name ("July"), not a number."""
    return _MONTHS.get(str(value or "").strip().lower(), 0)


_US_STATES = {
    "alabama", "alaska", "arizona", "arkansas", "california", "colorado",
    "connecticut", "delaware", "florida", "georgia", "hawaii", "idaho",
    "illinois", "indiana", "iowa", "kansas", "kentucky", "louisiana", "maine",
    "maryland", "massachusetts", "michigan", "minnesota", "mississippi",
    "missouri", "montana", "nebraska", "nevada", "new hampshire", "new jersey",
    "new mexico", "new york", "north carolina", "north dakota", "ohio",
    "oklahoma", "oregon", "pennsylvania", "rhode island", "south carolina",
    "south dakota", "tennessee", "texas", "utah", "vermont", "virginia",
    "washington", "west virginia", "wisconsin", "wyoming",
    "district of columbia",
}


def _state_from_location(location):
    """US state from a "Emporia, Kansas" style location, or "".

    The quiz decides west/central/east with a SUBSTRING match against state
    names, so emitting anything non-US here is actively wrong: "Western
    Australia" contains "west", and "New South Wales" contains "south", which
    would file Australian races under the US regions. Only emit a value that is
    an actual state.
    """
    for part in reversed([p.strip() for p in str(location or "").split(",") if p.strip()]):
        if part.lower() in _US_STATES:
            return part
    return ""


def build_quiz_page(races: list) -> str:
    """Build the complete quiz HTML page."""

    # Pre-compute race data JS array (only fields needed for scoring).
    # The quiz recommends races to enter; never recommend one not running.
    race_js_items = []
    for r in (r for r in races if is_ranked(r)):
        slug = r.get("slug", "")
        name = r.get("name", "")
        tier = _num(r.get("tier", 4), 4)
        score = _num(r.get("overall_score", r.get("final_score", 0)))
        location = r.get("location", "")
        state = r.get("state") or _state_from_location(r.get("location", ""))
        region = r.get("region", "")
        country = r.get("country", "US")
        distance_mi = _num(r.get("distance_mi"))
        elevation_ft = _num(r.get("elevation_ft"))
        month_num = _num(r.get("month_num")) or _month_num(r.get("month"))
        difficulty = float(_num(r.get("difficulty_composite")))
        technicality = _num(r.get("technicality") or (r.get("scores") or {}).get("technicality"))
        terrain = r.get("terrain_primary", "")
        discipline = r.get("discipline", "gravel")

        race_js_items.append(
            f'{{"s":"{esc(slug)}","n":"{esc(name)}","t":{tier},'
            f'"sc":{score},"loc":"{esc(location)}","st":"{esc(state)}",'
            f'"rg":"{esc(region)}","co":"{esc(country)}",'
            f'"dm":{distance_mi},"ef":{elevation_ft},'
            f'"mn":{month_num},"df":{difficulty:.1f},'
            f'"tc":{technicality},"tp":"{esc(terrain)}",'
            f'"di":"{esc(discipline)}"}}'
        )

    races_json = "[" + ",\n".join(race_js_items) + "]"

    tokens_css = get_tokens_css()
    font_css = get_font_face_css("/race/assets/fonts")

    breadcrumb_jsonld = json.dumps({
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": "Home", "item": SITE_BASE_URL},
            {"@type": "ListItem", "position": 2, "name": "Gravel Races", "item": f"{SITE_BASE_URL}/gravel-races/"},
            {"@type": "ListItem", "position": 3, "name": "Race Finder Quiz", "item": f"{SITE_BASE_URL}/race/quiz/"},
        ]
    })

    race_count = len(races)            # the whole catalog (browse links)
    quiz_count = len(race_js_items)    # races the quiz scores (running only)
    faq_jsonld = json.dumps({
        "@context": "https://schema.org",
        "@type": "FAQPage",
        "mainEntity": [
            {
                "@type": "Question",
                "name": "How does the Gravel God race finder quiz work?",
                "acceptedAnswer": {
                    "@type": "Answer",
                    "text": f"The quiz asks 5 questions about your fitness level, preferred distance, terrain type, location, and timing. It then scores all {quiz_count} running gravel races in our database and recommends your top 5 matches."
                }
            },
            {
                "@type": "Question",
                "name": "How many gravel races are in the database?",
                "acceptedAnswer": {
                    "@type": "Answer",
                    "text": f"The Gravel God database includes {race_count} races worldwide, each rated on 14 criteria plus a cultural-impact bonus, including difficulty, technicality, elevation, logistics, and more."
                }
            },
            {
                "@type": "Question",
                "name": "What gravel race should a beginner do?",
                "acceptedAnswer": {
                    "@type": "Answer",
                    "text": "Select 'Easy Going' for difficulty and 'Short' for distance in our quiz. The algorithm will match you with beginner-friendly events under 60 miles with manageable terrain and elevation."
                }
            },
            {
                "@type": "Question",
                "name": "What is the hardest gravel race?",
                "acceptedAnswer": {
                    "@type": "Answer",
                    "text": "Select 'Brutal' difficulty in the quiz to find the hardest gravel races. Top results typically include Unbound Gravel 200, SBT GRVL, and Mid South 100 — all Tier 1 events with extreme difficulty ratings."
                }
            }
        ]
    })

    return f'''<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Race Finder Quiz — Which Gravel Race Should You Do? | Gravel God</title>
  <meta name="description" content="Answer 5 questions to find your perfect gravel race. Personalized recommendations from {quiz_count} races ranked by the Gravel God rating system.">
  <link rel="canonical" href="{SITE_BASE_URL}/race/quiz/">
  <meta property="og:title" content="Race Finder Quiz — Which Gravel Race Should You Do?">
  <meta property="og:description" content="Answer 5 questions to find your perfect gravel race from {quiz_count} options.">
  <meta property="og:url" content="{SITE_BASE_URL}/race/quiz/">
  <meta property="og:type" content="website">
  <meta property="og:site_name" content="Gravel God Cycling">
  <script type="application/ld+json">{breadcrumb_jsonld}</script>
  <script type="application/ld+json">{faq_jsonld}</script>
  <style>
{font_css}
{tokens_css}
{build_quiz_css()}
  </style>
  {get_ga4_head_snippet()}
</head>
<body>
<div class="gg-quiz-page">
  <header class="gg-quiz-header">
    <a href="/gravel-races/" class="gg-quiz-back">&larr; All Races</a>
    <div class="gg-quiz-badge">RACE FINDER</div>
    <h1 class="gg-quiz-title">Which Gravel Race<br>Should You Do?</h1>
    <p class="gg-quiz-subtitle">5 questions. {quiz_count} races. Your perfect match.</p>
  </header>

  <div class="gg-quiz-progress" id="gg-quiz-progress">
    <div class="gg-quiz-progress-bar" id="gg-quiz-progress-bar" style="width:0%"></div>
  </div>

  <!-- Step 1: Difficulty -->
  <div class="gg-quiz-step" data-step="1">
    <div class="gg-quiz-step-num">01</div>
    <h2 class="gg-quiz-question">How hard do you want it?</h2>
    <p class="gg-quiz-hint">Think about your fitness level and how much you want to suffer.</p>
    <div class="gg-quiz-options">
      <button class="gg-quiz-option" data-field="difficulty" data-value="easy">
        <span class="gg-quiz-option-label">EASY GOING</span>
        <span class="gg-quiz-option-desc">Under 60 miles, manageable climbing. Great for first-timers.</span>
      </button>
      <button class="gg-quiz-option" data-field="difficulty" data-value="moderate">
        <span class="gg-quiz-option-label">MODERATE</span>
        <span class="gg-quiz-option-desc">60-100 miles, solid climbing. You train regularly.</span>
      </button>
      <button class="gg-quiz-option" data-field="difficulty" data-value="hard">
        <span class="gg-quiz-option-label">HARD</span>
        <span class="gg-quiz-option-desc">100+ miles or serious elevation. You&rsquo;re fit and motivated.</span>
      </button>
      <button class="gg-quiz-option" data-field="difficulty" data-value="brutal">
        <span class="gg-quiz-option-label">BRUTAL</span>
        <span class="gg-quiz-option-desc">The hardest races on earth. You live for Type 2 fun.</span>
      </button>
    </div>
  </div>

  <!-- Step 2: Distance -->
  <div class="gg-quiz-step" data-step="2" style="display:none">
    <div class="gg-quiz-step-num">02</div>
    <h2 class="gg-quiz-question">How far do you want to ride?</h2>
    <p class="gg-quiz-hint">Approximate race distance.</p>
    <div class="gg-quiz-options">
      <button class="gg-quiz-option" data-field="distance" data-value="short">
        <span class="gg-quiz-option-label">SHORT</span>
        <span class="gg-quiz-option-desc">Under 60 miles — a hard day, not an epic.</span>
      </button>
      <button class="gg-quiz-option" data-field="distance" data-value="medium">
        <span class="gg-quiz-option-label">MEDIUM</span>
        <span class="gg-quiz-option-desc">60-100 miles — the classic gravel distance.</span>
      </button>
      <button class="gg-quiz-option" data-field="distance" data-value="long">
        <span class="gg-quiz-option-label">LONG</span>
        <span class="gg-quiz-option-desc">100-150 miles — a proper endurance event.</span>
      </button>
      <button class="gg-quiz-option" data-field="distance" data-value="ultra">
        <span class="gg-quiz-option-label">ULTRA</span>
        <span class="gg-quiz-option-desc">150+ miles — multi-day or dawn-to-dark.</span>
      </button>
    </div>
  </div>

  <!-- Step 3: Terrain -->
  <div class="gg-quiz-step" data-step="3" style="display:none">
    <div class="gg-quiz-step-num">03</div>
    <h2 class="gg-quiz-question">What kind of terrain?</h2>
    <p class="gg-quiz-hint">Your surface preference.</p>
    <div class="gg-quiz-options">
      <button class="gg-quiz-option" data-field="terrain" data-value="smooth">
        <span class="gg-quiz-option-label">SMOOTH GRAVEL</span>
        <span class="gg-quiz-option-desc">Hardpack dirt roads. Road bike with wide tires works.</span>
      </button>
      <button class="gg-quiz-option" data-field="terrain" data-value="mixed">
        <span class="gg-quiz-option-label">MIXED SURFACE</span>
        <span class="gg-quiz-option-desc">Gravel, pavement, maybe some singletrack. Versatile bike.</span>
      </button>
      <button class="gg-quiz-option" data-field="terrain" data-value="technical">
        <span class="gg-quiz-option-label">TECHNICAL</span>
        <span class="gg-quiz-option-desc">Rough gravel, sand, rocks. Proper gravel or MTB bike.</span>
      </button>
      <button class="gg-quiz-option" data-field="terrain" data-value="any">
        <span class="gg-quiz-option-label">ANYTHING</span>
        <span class="gg-quiz-option-desc">Surprise me. I&rsquo;ll ride whatever&rsquo;s under my tires.</span>
      </button>
    </div>
  </div>

  <!-- Step 4: Location -->
  <div class="gg-quiz-step" data-step="4" style="display:none">
    <div class="gg-quiz-step-num">04</div>
    <h2 class="gg-quiz-question">Where do you want to race?</h2>
    <p class="gg-quiz-hint">Region preference. Races can be worth traveling for.</p>
    <div class="gg-quiz-options">
      <button class="gg-quiz-option" data-field="region" data-value="west">
        <span class="gg-quiz-option-label">WESTERN US</span>
        <span class="gg-quiz-option-desc">California, Colorado, Oregon, Utah, and more.</span>
      </button>
      <button class="gg-quiz-option" data-field="region" data-value="central">
        <span class="gg-quiz-option-label">CENTRAL US</span>
        <span class="gg-quiz-option-desc">Kansas, Iowa, Texas, and the Midwest heartland.</span>
      </button>
      <button class="gg-quiz-option" data-field="region" data-value="east">
        <span class="gg-quiz-option-label">EASTERN US</span>
        <span class="gg-quiz-option-desc">Vermont, Virginia, North Carolina, and the Northeast.</span>
      </button>
      <button class="gg-quiz-option" data-field="region" data-value="any">
        <span class="gg-quiz-option-label">ANYWHERE</span>
        <span class="gg-quiz-option-desc">Show me the best races regardless of location.</span>
      </button>
    </div>
  </div>

  <!-- Step 5: Timing -->
  <div class="gg-quiz-step" data-step="5" style="display:none">
    <div class="gg-quiz-step-num">05</div>
    <h2 class="gg-quiz-question">When do you want to race?</h2>
    <p class="gg-quiz-hint">Preferred time of year.</p>
    <div class="gg-quiz-options">
      <button class="gg-quiz-option" data-field="timing" data-value="spring">
        <span class="gg-quiz-option-label">SPRING</span>
        <span class="gg-quiz-option-desc">March - May. Early season fitness builder.</span>
      </button>
      <button class="gg-quiz-option" data-field="timing" data-value="summer">
        <span class="gg-quiz-option-label">SUMMER</span>
        <span class="gg-quiz-option-desc">June - August. Peak season, longest days.</span>
      </button>
      <button class="gg-quiz-option" data-field="timing" data-value="fall">
        <span class="gg-quiz-option-label">FALL</span>
        <span class="gg-quiz-option-desc">September - November. Cool weather, peak fitness.</span>
      </button>
      <button class="gg-quiz-option" data-field="timing" data-value="any">
        <span class="gg-quiz-option-label">ANYTIME</span>
        <span class="gg-quiz-option-desc">I&rsquo;ll train for whenever the best race is.</span>
      </button>
    </div>
  </div>

  <!-- Email Gate -->
  <div class="gg-quiz-gate" id="gg-quiz-gate" style="display:none">
    <div class="gg-quiz-gate-badge">YOUR MATCHES ARE READY</div>
    <h2 class="gg-quiz-gate-title">Enter your email to see your top 5 races</h2>
    <p class="gg-quiz-gate-text">We&rsquo;ll also send you the free prep kit for your top match.</p>
    <form class="gg-quiz-gate-form" id="gg-quiz-gate-form" autocomplete="off">
      <input type="hidden" name="source" value="race_quiz">
      <input type="hidden" name="website" value="">
      <div class="gg-quiz-gate-row">
        <input type="email" name="email" required placeholder="your@email.com" class="gg-quiz-gate-input" aria-label="Email">
        <button type="submit" class="gg-quiz-gate-btn">SEE MY RACES</button>
      </div>
    </form>
    <p class="gg-quiz-gate-fine">No spam. Unsubscribe anytime.</p>
  </div>

  <!-- Results -->
  <div class="gg-quiz-results" id="gg-quiz-results" style="display:none">
    <div class="gg-quiz-results-badge">YOUR TOP 5 MATCHES</div>
    <div class="gg-quiz-results-list" id="gg-quiz-results-list"></div>
    <div class="gg-quiz-results-cta">
      <a href="/gravel-races/" class="gg-quiz-btn gg-quiz-btn--secondary">BROWSE ALL {race_count} RACES</a>
      <button class="gg-quiz-btn" id="gg-quiz-restart">TAKE QUIZ AGAIN</button>
    </div>
  </div>

  <footer class="gg-quiz-footer">
    <p>Powered by the <a href="/gravel-races/">Gravel God</a> rating system &mdash; {race_count} races, 14 criteria, zero BS.</p>
  </footer>
</div>

<script>
var RACES={races_json};
var WORKER_URL='{FUELING_WORKER_URL}';
{build_quiz_js()}
</script>
{get_consent_banner_html()}
</body>
</html>'''


def build_quiz_css() -> str:
    """Build CSS for the quiz page."""
    return """
.gg-quiz-page{max-width:640px;margin:0 auto;padding:24px 20px;background:var(--gg-color-warm-paper);color:var(--gg-color-near-black);font-family:var(--gg-font-editorial);min-height:100vh}

/* Header */
.gg-quiz-header{text-align:center;padding:32px 0 24px;margin-bottom:24px}
.gg-quiz-back{font-family:var(--gg-font-data);font-size:12px;color:var(--gg-color-teal);text-decoration:none;letter-spacing:1px;text-transform:uppercase}
.gg-quiz-back:hover{text-decoration:underline}
.gg-quiz-badge{display:inline-block;font-family:var(--gg-font-data);font-size:11px;font-weight:700;letter-spacing:3px;text-transform:uppercase;background:var(--gg-color-near-black);color:var(--gg-color-warm-paper);padding:4px 12px;margin:16px 0 12px}
.gg-quiz-title{font-family:var(--gg-font-data);font-size:28px;font-weight:700;text-transform:uppercase;letter-spacing:1px;margin:0 0 8px;color:var(--gg-color-near-black);line-height:1.2}
.gg-quiz-subtitle{font-family:var(--gg-font-data);font-size:13px;color:var(--gg-color-secondary-brown);margin:0;letter-spacing:1px}

/* Progress */
.gg-quiz-progress{height:4px;background:var(--gg-color-tan);margin-bottom:32px}
.gg-quiz-progress-bar{height:100%;background:var(--gg-color-teal);transition:width 0.4s ease}

/* Steps */
.gg-quiz-step{margin-bottom:32px;animation:gg-quiz-slide-in 0.3s ease}
.gg-quiz-step-num{font-family:var(--gg-font-data);font-size:13px;font-weight:700;color:var(--gg-color-teal);letter-spacing:2px;margin-bottom:8px}
.gg-quiz-question{font-family:var(--gg-font-data);font-size:20px;font-weight:700;text-transform:uppercase;letter-spacing:1px;margin:0 0 8px;color:var(--gg-color-near-black)}
.gg-quiz-hint{font-family:var(--gg-font-editorial);font-size:13px;color:var(--gg-color-secondary-brown);margin:0 0 20px;line-height:1.5}

/* Options */
.gg-quiz-options{display:flex;flex-direction:column;gap:10px}
.gg-quiz-option{display:block;width:100%;text-align:left;padding:16px 20px;border:3px solid var(--gg-color-near-black);background:var(--gg-color-white);cursor:pointer;transition:all 0.15s;font-family:inherit}
.gg-quiz-option:hover{background:var(--gg-color-sand);border-color:var(--gg-color-teal)}
.gg-quiz-option.is-selected{background:var(--gg-color-near-black);border-color:var(--gg-color-near-black);color:var(--gg-color-warm-paper)}
.gg-quiz-option.is-selected .gg-quiz-option-desc{color:var(--gg-color-tan)}
.gg-quiz-option-label{display:block;font-family:var(--gg-font-data);font-size:14px;font-weight:700;text-transform:uppercase;letter-spacing:2px;margin-bottom:4px}
.gg-quiz-option-desc{display:block;font-family:var(--gg-font-editorial);font-size:12px;color:var(--gg-color-secondary-brown);line-height:1.4}

/* Email gate */
.gg-quiz-gate{text-align:center;padding:40px 20px;border:3px solid var(--gg-color-near-black);background:var(--gg-color-white);margin-bottom:32px;animation:gg-quiz-slide-in 0.3s ease}
.gg-quiz-gate-badge{display:inline-block;font-family:var(--gg-font-data);font-size:11px;font-weight:700;letter-spacing:3px;text-transform:uppercase;background:var(--gg-color-teal);color:var(--gg-color-white);padding:4px 12px;margin-bottom:16px}
.gg-quiz-gate-title{font-family:var(--gg-font-data);font-size:18px;font-weight:700;text-transform:uppercase;letter-spacing:1px;margin:0 0 8px;color:var(--gg-color-near-black)}
.gg-quiz-gate-text{font-family:var(--gg-font-editorial);font-size:13px;color:var(--gg-color-secondary-brown);margin:0 0 20px;line-height:1.5}
.gg-quiz-gate-row{display:flex;gap:0;max-width:400px;margin:0 auto 10px}
.gg-quiz-gate-input{flex:1;font-family:var(--gg-font-data);font-size:13px;padding:12px 14px;border:3px solid var(--gg-color-near-black);border-right:none;background:var(--gg-color-warm-paper);color:var(--gg-color-near-black);min-width:0}
.gg-quiz-gate-input:focus{outline:none;border-color:var(--gg-color-teal)}
.gg-quiz-gate-btn{font-family:var(--gg-font-data);font-size:12px;font-weight:700;text-transform:uppercase;letter-spacing:2px;padding:12px 18px;background:var(--gg-color-near-black);color:var(--gg-color-warm-paper);border:3px solid var(--gg-color-near-black);cursor:pointer;white-space:nowrap;transition:background 0.2s}
.gg-quiz-gate-btn:hover{background:var(--gg-color-teal);border-color:var(--gg-color-teal)}
.gg-quiz-gate-fine{font-family:var(--gg-font-data);font-size:10px;color:var(--gg-color-secondary-brown);letter-spacing:1px;margin:0}

/* Results */
.gg-quiz-results{margin-bottom:32px;animation:gg-quiz-slide-in 0.3s ease}
.gg-quiz-results-badge{display:inline-block;font-family:var(--gg-font-data);font-size:11px;font-weight:700;letter-spacing:3px;text-transform:uppercase;background:var(--gg-color-teal);color:var(--gg-color-white);padding:4px 12px;margin-bottom:20px}
.gg-quiz-result-card{display:flex;align-items:center;gap:16px;padding:16px 20px;border:3px solid var(--gg-color-near-black);background:var(--gg-color-white);margin-bottom:10px;text-decoration:none;color:inherit;transition:background 0.15s}
.gg-quiz-result-card:hover{background:var(--gg-color-sand)}
.gg-quiz-result-rank{font-family:var(--gg-font-data);font-size:28px;font-weight:700;color:var(--gg-color-teal);min-width:36px;text-align:center}
.gg-quiz-result-info{flex:1}
.gg-quiz-result-name{font-family:var(--gg-font-data);font-size:14px;font-weight:700;text-transform:uppercase;letter-spacing:1px;color:var(--gg-color-near-black);margin:0 0 4px}
.gg-quiz-result-meta{font-family:var(--gg-font-data);font-size:11px;color:var(--gg-color-secondary-brown);letter-spacing:1px}
.gg-quiz-result-score{font-family:var(--gg-font-data);font-size:11px;font-weight:700;color:var(--gg-color-primary-brown);letter-spacing:1px;text-transform:uppercase}
.gg-quiz-result-arrow{font-size:18px;color:var(--gg-color-teal)}

/* Buttons */
.gg-quiz-results-cta{display:flex;gap:10px;margin-top:24px}
.gg-quiz-btn{display:inline-block;font-family:var(--gg-font-data);font-size:12px;font-weight:700;text-transform:uppercase;letter-spacing:2px;padding:12px 24px;background:var(--gg-color-near-black);color:var(--gg-color-warm-paper);border:3px solid var(--gg-color-near-black);cursor:pointer;text-decoration:none;text-align:center;transition:background 0.2s;flex:1}
.gg-quiz-btn:hover{background:var(--gg-color-teal);border-color:var(--gg-color-teal)}
.gg-quiz-btn--secondary{background:transparent;color:var(--gg-color-near-black)}
.gg-quiz-btn--secondary:hover{background:var(--gg-color-near-black);color:var(--gg-color-warm-paper)}

/* Footer */
.gg-quiz-footer{text-align:center;padding:24px 0;border-top:2px solid var(--gg-color-tan);margin-top:40px}
.gg-quiz-footer p{font-family:var(--gg-font-data);font-size:11px;color:var(--gg-color-secondary-brown);letter-spacing:1px;margin:0}
.gg-quiz-footer a{color:var(--gg-color-teal);text-decoration:underline}

/* Animation */
@keyframes gg-quiz-slide-in{from{opacity:0;transform:translateY(16px)}to{opacity:1;transform:translateY(0)}}

/* Responsive */
@media (max-width:600px){
  .gg-quiz-title{font-size:22px}
  .gg-quiz-gate-row{flex-direction:column;gap:8px}
  .gg-quiz-gate-input{border-right:3px solid var(--gg-color-near-black)}
  .gg-quiz-results-cta{flex-direction:column}
  .gg-quiz-result-card{gap:12px;padding:12px 16px}
}
"""


def build_quiz_js() -> str:
    """Build JS for the quiz interactions."""
    return """
(function(){
  var answers={};
  var currentStep=1;
  var totalSteps=5;

  /* Score a race against user answers */
  function scoreRace(r,ans){
    var s=0;
    /* Only score gravel races */
    if(r.di!=='gravel') return -999;

    /* Difficulty match */
    if(ans.difficulty){
      var df=r.df||2.5;
      if(ans.difficulty==='easy') s+=(df<=2)?20:(df<=3)?10:0;
      else if(ans.difficulty==='moderate') s+=(df>2&&df<=3.5)?20:(df>1.5&&df<=4)?10:0;
      else if(ans.difficulty==='hard') s+=(df>3&&df<=4.5)?20:(df>2.5)?10:0;
      else if(ans.difficulty==='brutal') s+=(df>4)?20:(df>3.5)?10:0;
    }

    /* Distance match */
    if(ans.distance){
      var dm=r.dm||0;
      if(ans.distance==='short') s+=(dm>0&&dm<60)?15:(dm<80)?8:0;
      else if(ans.distance==='medium') s+=(dm>=60&&dm<=100)?15:(dm>=40&&dm<=120)?8:0;
      else if(ans.distance==='long') s+=(dm>100&&dm<=150)?15:(dm>80&&dm<=180)?8:0;
      else if(ans.distance==='ultra') s+=(dm>150)?15:(dm>120)?8:0;
    }

    /* Terrain match */
    if(ans.terrain&&ans.terrain!=='any'){
      var tc=r.tc||2;
      if(ans.terrain==='smooth') s+=(tc<=2)?12:(tc<=3)?6:0;
      else if(ans.terrain==='mixed') s+=(tc>=2&&tc<=3)?12:(tc>=1&&tc<=4)?6:0;
      else if(ans.terrain==='technical') s+=(tc>=4)?12:(tc>=3)?6:0;
    } else if(ans.terrain==='any') s+=6;

    /* Region match */
    if(ans.region&&ans.region!=='any'){
      var rg=(r.rg||'').toLowerCase();
      var st=(r.st||'').toLowerCase();
      var west=['west','california','colorado','oregon','utah','washington','montana','idaho','arizona','nevada','wyoming','new mexico'];
      var central=['midwest','south','kansas','iowa','texas','arkansas','oklahoma','nebraska','missouri','minnesota','wisconsin','illinois','indiana','ohio','michigan','tennessee','alabama','georgia','mississippi','louisiana','kentucky'];
      var east=['northeast','virginia','north carolina','vermont','new york','pennsylvania','maryland','connecticut','massachusetts','maine','new hampshire','south carolina','florida','new jersey','delaware','west virginia'];
      if(ans.region==='west') s+=(west.some(function(w){return rg.indexOf(w)>=0||st.indexOf(w)>=0}))?10:0;
      else if(ans.region==='central') s+=(central.some(function(w){return rg.indexOf(w)>=0||st.indexOf(w)>=0}))?10:0;
      else if(ans.region==='east') s+=(east.some(function(w){return rg.indexOf(w)>=0||st.indexOf(w)>=0}))?10:0;
    } else if(ans.region==='any') s+=5;

    /* Timing match */
    if(ans.timing&&ans.timing!=='any'){
      var mn=r.mn||0;
      if(ans.timing==='spring') s+=(mn>=3&&mn<=5)?10:(mn===2||mn===6)?5:0;
      else if(ans.timing==='summer') s+=(mn>=6&&mn<=8)?10:(mn===5||mn===9)?5:0;
      else if(ans.timing==='fall') s+=(mn>=9&&mn<=11)?10:(mn===8||mn===12)?5:0;
    } else if(ans.timing==='any') s+=5;

    /* Bonus for higher-tier races */
    if(r.t===1) s+=5;
    else if(r.t===2) s+=3;

    /* Tiebreaker: overall score */
    s+=r.sc/20;

    return s;
  }

  function showStep(n){
    document.querySelectorAll('.gg-quiz-step').forEach(function(el){
      el.style.display=(parseInt(el.getAttribute('data-step'))===n)?'block':'none';
    });
    var pct=((n-1)/totalSteps)*100;
    document.getElementById('gg-quiz-progress-bar').style.width=pct+'%';
    if(typeof gtag==='function') gtag('event','quiz_step',{step:n});
  }

  function showResults(top5){
    document.getElementById('gg-quiz-gate').style.display='none';
    document.getElementById('gg-quiz-results').style.display='block';
    document.getElementById('gg-quiz-progress-bar').style.width='100%';
    var list=document.getElementById('gg-quiz-results-list');
    list.textContent='';
    top5.forEach(function(r,i){
      var tier=['','ELITE','CONTENDER','SOLID','ROSTER'][r.t]||'';
      var card=document.createElement('a');
      card.href='/race/'+encodeURIComponent(r.s)+'/';
      card.className='gg-quiz-result-card';
      var rank=document.createElement('span');
      rank.className='gg-quiz-result-rank';
      rank.textContent=String(i+1);
      var info=document.createElement('div');
      info.className='gg-quiz-result-info';
      var nameEl=document.createElement('div');
      nameEl.className='gg-quiz-result-name';
      nameEl.textContent=r.n||'';
      var metaEl=document.createElement('div');
      metaEl.className='gg-quiz-result-meta';
      metaEl.textContent=(r.loc||'')+(r.dm?' \u00b7 '+r.dm+' mi':'');
      info.appendChild(nameEl);
      info.appendChild(metaEl);
      var scoreEl=document.createElement('span');
      scoreEl.className='gg-quiz-result-score';
      scoreEl.textContent=tier;
      var arrowEl=document.createElement('span');
      arrowEl.className='gg-quiz-result-arrow';
      arrowEl.textContent='\u2192';
      card.appendChild(rank);
      card.appendChild(info);
      card.appendChild(scoreEl);
      card.appendChild(arrowEl);
      list.appendChild(card);
    });

    /* Update URL for sharing */
    var slugs=top5.map(function(r){return r.s;}).join(',');
    history.replaceState(null,'',window.location.pathname+'?results='+slugs);

    if(typeof gtag==='function') gtag('event','quiz_complete',{top_race:top5[0]?top5[0].s:''});
  }

  function computeAndGate(){
    /* Score all races */
    var scored=RACES.map(function(r){return{race:r,score:scoreRace(r,answers)};});
    scored.sort(function(a,b){return b.score-a.score;});
    var top5=scored.slice(0,5).map(function(s){return s.race;});

    /* Check if already has email cached */
    var LS_KEY='gg-pk-fueling';
    try{
      var cached=JSON.parse(localStorage.getItem(LS_KEY)||'null');
      if(cached&&cached.email&&cached.exp>Date.now()){
        showResults(top5);
        return;
      }
    }catch(e){}

    /* Show email gate */
    document.querySelectorAll('.gg-quiz-step').forEach(function(el){el.style.display='none';});
    document.getElementById('gg-quiz-gate').style.display='block';
    document.getElementById('gg-quiz-progress-bar').style.width='100%';

    var gateForm=document.getElementById('gg-quiz-gate-form');
    gateForm.addEventListener('submit',function(ev){
      ev.preventDefault();
      var email=gateForm.email.value.trim();
      if(!email||!/^[^\\s@]+@[^\\s@]+\\.[^\\s@]+$/.test(email)){alert('Please enter a valid email.');return;}
      if(gateForm.website&&gateForm.website.value) return;
      var payload={email:email,source:'race_quiz',race_slug:top5[0]?top5[0].s:'',race_name:top5[0]?top5[0].n:'',website:gateForm.website.value};
      /* Show the results they earned regardless — but the gate also promises a
         prep kit by email, so a failed capture must not pass silently or the
         promise breaks with nobody knowing. */
      showResults(top5);
      fetch(WORKER_URL,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload),signal:(typeof AbortSignal!=='undefined'&&AbortSignal.timeout)?AbortSignal.timeout(10000):undefined})
      .then(function(resp){
        if(!resp.ok) throw new Error('bad status');
        try{localStorage.setItem(LS_KEY,JSON.stringify({email:email,exp:Date.now()+90*86400000}));}catch(ex){}
        if(typeof gtag==='function') gtag('event','email_capture',{source:'race_quiz'});
      })
      .catch(function(){
        var res=document.getElementById('gg-quiz-results');
        if(!res||document.getElementById('gg-quiz-capture-err')) return;
        var n=document.createElement('p');
        n.id='gg-quiz-capture-err';
        n.textContent='We could not save your email, so the prep kit will not arrive. Reload and try again.';
        res.insertBefore(n,res.firstChild);
      });
    });
  }

  /* Option click handlers */
  document.querySelectorAll('.gg-quiz-option').forEach(function(btn){
    btn.addEventListener('click',function(){
      var step=this.closest('.gg-quiz-step');
      var field=this.getAttribute('data-field');
      var value=this.getAttribute('data-value');
      answers[field]=value;

      /* Visual selection */
      step.querySelectorAll('.gg-quiz-option').forEach(function(o){o.classList.remove('is-selected');});
      this.classList.add('is-selected');

      /* Advance after brief delay */
      setTimeout(function(){
        currentStep++;
        if(currentStep>totalSteps){
          computeAndGate();
        }else{
          showStep(currentStep);
        }
      },300);
    });
  });

  /* Restart */
  document.getElementById('gg-quiz-restart').addEventListener('click',function(){
    answers={};
    currentStep=1;
    document.getElementById('gg-quiz-results').style.display='none';
    document.getElementById('gg-quiz-gate').style.display='none';
    document.querySelectorAll('.gg-quiz-option').forEach(function(o){o.classList.remove('is-selected');});
    showStep(1);
    history.replaceState(null,'',window.location.pathname);
  });

  /* Check for shared results URL — still requires email gate */
  var params=new URLSearchParams(window.location.search);
  var resultSlugs=params.get('results');
  if(resultSlugs){
    var slugArr=resultSlugs.split(',');
    var matched=[];
    slugArr.forEach(function(slug){
      var found=RACES.find(function(r){return r.s===slug;});
      if(found) matched.push(found);
    });
    if(matched.length>0){
      /* Check if email is cached — if yes, show results directly */
      var hasCachedEmail=false;
      try{
        var cached=JSON.parse(localStorage.getItem('gg-pk-fueling')||'null');
        if(cached&&cached.email&&cached.exp>Date.now()) hasCachedEmail=true;
      }catch(e){}
      document.querySelectorAll('.gg-quiz-step').forEach(function(el){el.style.display='none';});
      document.querySelector('.gg-quiz-header .gg-quiz-subtitle').textContent='Shared results';
      if(hasCachedEmail){
        showResults(matched);
      }else{
        /* Show email gate for shared results too */
        document.getElementById('gg-quiz-gate').style.display='block';
        document.getElementById('gg-quiz-progress-bar').style.width='100%';
        var gateForm=document.getElementById('gg-quiz-gate-form');
        gateForm.addEventListener('submit',function(ev){
          ev.preventDefault();
          var email=gateForm.email.value.trim();
          if(!email||!/^[^\\s@]+@[^\\s@]+\\.[^\\s@]+$/.test(email)){alert('Please enter a valid email.');return;}
          if(gateForm.website&&gateForm.website.value) return;
          var payload={email:email,source:'quiz_shared',race_slug:matched[0]?matched[0].s:'',race_name:matched[0]?matched[0].n:'',website:gateForm.website.value};
          /* Show the results they earned regardless — but the gate also promises a
             prep kit by email, so a failed capture must not pass silently or the
             promise breaks with nobody knowing. */
          showResults(matched);
          fetch(WORKER_URL,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload),signal:(typeof AbortSignal!=='undefined'&&AbortSignal.timeout)?AbortSignal.timeout(10000):undefined})
          .then(function(resp){
            if(!resp.ok) throw new Error('bad status');
            try{localStorage.setItem('gg-pk-fueling',JSON.stringify({email:email,exp:Date.now()+90*86400000}));}catch(ex){}
            if(typeof gtag==='function') gtag('event','email_capture',{source:'quiz_shared'});
          })
          .catch(function(){
            var res=document.getElementById('gg-quiz-results');
            if(!res||document.getElementById('gg-quiz-capture-err')) return;
            var n=document.createElement('p');
            n.id='gg-quiz-capture-err';
            n.textContent='We could not save your email, so the prep kit will not arrive. Reload and try again.';
            res.insertBefore(n,res.firstChild);
          });
        });
      }
    }
  }
})();
"""


def main():
    """Generate the quiz page."""
    races = load_race_index()
    print(f"Loaded {len(races)} races")

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    page_html = build_quiz_page(races)

    out_file = OUTPUT_DIR / "index.html"
    out_file.write_text(page_html, encoding="utf-8")
    print(f"Generated: {out_file}")
    print(f"URL: /race/quiz/")


if __name__ == "__main__":
    sys.exit(main())

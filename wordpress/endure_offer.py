"""Separate Endure subscription offer; plan and coaching purchases keep their terms."""
import re
from datetime import date, timedelta
from urllib.parse import urlencode

SIGNUP_URL = "https://endurelabs.app/sign-up?" + urlencode({
    "source": "ggc", "intent": "training", "interval": "year",
    "utm_source": "gravel-god", "utm_medium": "site-footer",
    "utm_campaign": "endure_plan", "utm_content": "site_footer",
})

RACE_GUIDES_URL = "https://endurelabs.app/race-guides?" + urlencode({
    "utm_source": "gravel-god", "utm_medium": "referral",
    "utm_campaign": "race_twin", "utm_content": "site_footer",
})

SECOND_OPINION_URL = "https://endurelabs.app/second-opinion?" + urlencode({
    "utm_source": "gravel-god", "utm_medium": "referral",
    "utm_campaign": "second_opinion", "utm_content": "site_footer",
})


def endure_race_guide_url(slug: str, *, content: str = "race_page") -> str:
    """Zero-friction interactive finish-time & fueling preview on Endure Labs."""
    clean_slug = re.sub(r"[^a-z0-9-]", "", str(slug or "").strip().lower())
    path = f"/race-guides/{clean_slug}" if clean_slug else "/race-guides"
    return f"https://endurelabs.app{path}?" + urlencode({
        "utm_source": "gravel-god",
        "utm_medium": "referral",
        "utm_campaign": "race_twin",
        "utm_content": content,
    })

def get_endure_offer_html() -> str:
    return f'''<aside class="endure-trial-offer" aria-label="Endure training app">
<style>
.endure-trial-offer {{max-width:960px;margin:0 auto;padding:24px;box-sizing:border-box;text-align:left;color:var(--gg-color-tan,#d4c5b9);background:var(--gg-color-dark-brown,#3a2e25);border-top:1px solid currentColor}}
.endure-trial-offer h4 {{color:inherit;font:700 14px var(--gg-font-data,monospace);letter-spacing:.08em;margin:0 0 8px}}
.endure-trial-offer p {{font:16px/1.5 var(--gg-font-editorial,Georgia,serif);margin:8px 0;max-width:66ch;color:inherit}}
.endure-trial-offer nav {{color:inherit;display:flex;flex-wrap:wrap;gap:12px}}
.endure-trial-offer a {{display:inline-flex;align-items:center;min-height:44px;padding:0 12px;color:inherit;font:700 13px var(--gg-font-data,monospace);text-decoration:underline}}
.endure-trial-offer a:focus-visible {{outline:2px solid currentColor;outline-offset:3px}}
.endure-trial-offer .endure-trial-terms {{font-size:14px}}
</style>
<h4>ENDURE</h4>
<p>Your training, in one place.</p>
<nav aria-label="Endure"><a href="{SIGNUP_URL.replace('&', '&amp;')}" data-ga="endure_plan_click" data-ga-surface="site-footer" data-ga-discipline="gravel">Try Endure for 14 days</a><a href="{RACE_GUIDES_URL.replace('&', '&amp;')}" data-ga="endure_race_guides_click" data-ga-label="site_footer">Race guides &amp; pacing preview</a><a href="{SECOND_OPINION_URL.replace('&', '&amp;')}" data-ga="endure_second_opinion_click" data-ga-label="site_footer">Free training second opinion</a><a href="https://endurelabs.app/help">Endure Help Center</a></nav>
<p class="endure-trial-terms">14 days free. Card required. Then your selected plan bills automatically unless you cancel. Cancel online before your trial ends to avoid a charge. Available to eligible new subscribers.</p>
</aside>'''


ENDURE_RACE_CTA = "Train for this race in Endure"

ENDURE_MONTHLY_AMOUNT = "$24"
ENDURE_PRICE_SHORT = "$24/mo"

ENDURE_PRICE_LINE = "$24/month"

ENDURE_ANNUAL_PRICE = "$199/yr"
ENDURE_ANNUAL_PER_MONTH = "$16.58/mo"

ENDURE_CTA_PRICE = "$24/MO"

ENDURE_TRIAL_NOTE = "Start free 14-day trial \u00b7 $24/month after 14 days free"

ENDURE_TERMS_SHORT = (
    "14-day free trial, then $24/mo (or $199/yr). Card required. "
    "Cancel before the trial ends to avoid a charge."
)

ENDURE_PLAN_COPY = "Or train in Endure: $24/month, 14 days free"

# Legacy beta allowlist kept exported for backwards-compatible imports.
# Eligibility is now computed dynamically by is_endure_primary() / endure_plan_url().
ENDURE_PLAN_RACES = frozenset({
    "unbound-100", "unbound-200", "mid-south", "ukiah-mendo-gravel-epic",
    "bootlegger-100", "the-gralloch", "low-gap-grasshopper", "huffmaster-grasshopper",
    "dirty-30", "bend-dirt-fest", "coast-to-coast", "sasquatch-duro",
    "oregon-coast-gravel-epic", "barry-roubaix", "hungry-bear-100",
})
ENDURE_PRIMARY_RACES = ENDURE_PLAN_RACES


def endure_signup_url(
    *,
    medium: str = "referral",
    campaign: str = "endure_plan",
    content: "str | None" = None,
    race: "str | None" = None,
    interval: str = "year",
) -> str:
    """Generic Endure sign-up link for non-race surfaces and fallbacks."""
    params = {
        "source": "ggc",
        "intent": "training",
        "interval": interval,
        "utm_source": "gravel-god",
        "utm_medium": medium,
        "utm_campaign": campaign,
    }
    if content:
        params["utm_content"] = content
    if race:
        clean_slug = re.sub(r"[^a-z0-9-]", "", str(race).strip().lower())
        if clean_slug:
            params["race"] = clean_slug
    return "https://endurelabs.app/sign-up?" + urlencode(params)

_MONTHS = {m: i for i, m in enumerate(
    ["January", "February", "March", "April", "May", "June", "July", "August",
     "September", "October", "November", "December"], 1)}
# "2027: June 5 ..." but not a range ("March 13-20"), and not a guess.
_DATE_RE = re.compile(r"^(\d{4}): ([A-Z][a-z]+) (\d{1,2})(?![\d\u2013-])")
_UNSURE_RE = re.compile(r"PATTERN|ESTIMATE|TBD|DROPPED|CANCEL|tentative", re.I)
_MAX_DAYS_AHEAD = 730  # Endure drops dates past 2 years


def _race_date(vitals: dict, today: date) -> "date | None":
    text = vitals.get("date_specific") or ""
    match = _DATE_RE.match(text)
    if not match or _UNSURE_RE.search(text):
        return None
    month = _MONTHS.get(match.group(2))
    if not month:
        return None
    try:
        when = date(int(match.group(1)), month, int(match.group(3)))
    except ValueError:
        return None
    return when if today < when <= today + timedelta(days=_MAX_DAYS_AHEAD) else None


def _number(value) -> "str | None":
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return None
    return f"{value:g}"


def _climbing_ft(vitals: dict) -> "str | None":
    raw = _number(vitals.get("elevation_ft"))
    if raw:
        return raw
    # Page data carries climbing pre-formatted, e.g. "11,000 ft".
    match = re.fullmatch(r"([\d,]+(?:\.\d+)?) ft", str(vitals.get("elevation") or "").strip())
    return _number(float(match.group(1).replace(",", ""))) if match else None


def _is_suppressed(race: dict) -> bool:
    """True when a race is cancelled, taking a break, inactive, or source-blocked."""
    vitals = race.get("vitals") or {}
    if vitals.get("course_status") == "source_blocked":
        return True
    if race.get("taking_a_break"):
        return True
    if race.get("race_plan_eligible") is False:
        return True
    elig = race.get("eligibility") or {}
    if isinstance(elig, dict):
        if elig.get("race_plan_eligible") is False:
            return True
        elig_status = str(elig.get("status") or "").strip().lower()
        if elig_status and elig_status != "active":
            return True
    status = str(race.get("status") or "").strip().lower()
    if status and status != "active":
        return True
    return False


def _discipline(race: dict) -> str:
    raw = race.get("discipline")
    if not raw:
        rating = race.get("gravel_god_rating") or {}
        if isinstance(rating, dict):
            raw = rating.get("discipline")
    clean = str(raw or "gravel").strip().lower()
    return clean if clean else "gravel"


def endure_plan_url(
    race: dict,
    today: "date | None" = None,
    *,
    medium: str = "race-page",
    campaign: str = "endure_plan",
) -> "str | None":
    """Endure sign-up link carrying the race facts (read by Endure's race hand-off).

    Dynamically eligible for any active, non-suppressed race with a confirmed
    future date (within 2 years), valid distance, and climbing figure.
    """
    slug = str(race.get("slug") or "").strip()
    if not slug or _is_suppressed(race):
        return None
    vitals = race.get("vitals") or {}
    when = _race_date(vitals, today or date.today())
    distance = _number(vitals.get("distance_mi"))
    climbing = _climbing_ft(vitals)
    name = race.get("name")
    if not (when and distance and climbing and isinstance(name, str) and name.strip()):
        return None
    return "https://endurelabs.app/sign-up?" + urlencode({
        "race": slug,
        "race_name": name.strip(),
        "race_date": when.isoformat(),
        "distance_mi": distance,
        "elevation_ft": climbing,
        "discipline": _discipline(race),
        "utm_source": "gravel-god",
        "utm_medium": medium,
        "utm_campaign": campaign,
    })


def is_endure_primary(race: dict, today: "date | None" = None) -> bool:
    """True when an active, non-suppressed race qualifies for Endure-primary CTA."""
    return bool(endure_plan_url(race, today))

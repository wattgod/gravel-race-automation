"""Webhooks — receives intake from Cloudflare Worker + automation triggers."""

import hmac
import json
import logging
import re
import secrets
import time
from collections import defaultdict

from fastapi import APIRouter, BackgroundTasks, HTTPException, Header, Request

from mission_control.config import BRAND_SITE_URLS, MC_PUBLIC_URL, WEBHOOK_SECRET
from mission_control import supabase_client as db
from mission_control.sequences import get_sequences_for_trigger
from mission_control.services.athlete_exit import exit_source_data, next_actions
from mission_control.services import plan_debrief, planner_result
from mission_control.services.sequence_engine import enroll, record_event, resend_first_step

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/webhooks")

# Basic email validation — intentionally permissive
_EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,255}$")
# race_slug arrives from page JS and is interpolated into email hrefs.
_ANSWER_KEY_RE = re.compile(r"^[a-z0-9_]{1,40}$")
_MAX_GOAL_ANSWER_KEYS = 64
_MAX_GOAL_ANSWER_LEN = 4000
# Fits the longest capped form (the exit survey and the race debrief: every
# text answer at 4000). The worker's MAX_ANSWERS_TOTAL is the same number.
_MAX_GOAL_ANSWERS_TOTAL = 40000
# Sources whose questionnaire answers ride along as goal_answers.
_ANSWER_SOURCES = ("goal_2027", "athlete_review", "athlete_exit", "plan_debrief", "plan_intake")
# Neither a goal nor a lead: a leaving athlete and a plan buyer's debrief.
# Their record is built from scratch and a resubmission replaces it.
_NOT_LEAD_SOURCES = ("athlete_exit", "plan_debrief")
# Leads that get no automated email BY DESIGN: a skier asking for a custom plan
# (xcskilabs.com/questionnaire/, source=plan_intake). Matti replies to each one
# personally, so nothing is enrolled, and that is not an [UNROUTED] miss. The
# whole submission is stored in gg_audit_log (action plan_intake_received) and
# Matti gets an inbox-visible alert with every answer.
_NO_SEQUENCE_SOURCES = ("plan_intake",)
_SUPPORTED_BRANDS = ("gravelgod", "roadielabs", "xcskilabs")
# Every subscriber must name a supported brand: 400 otherwise, never a
# gravelgod default. A Roadie or XC lead filed as Gravel God gets the wrong
# sequence and a [GG] alert. Both callers always send one: the lead worker
# (workers/fueling-lead-intake, brand taken from the page's Origin) and the
# pick'em worker (always gravelgod).
# A pick'em entry's racing answer (workers/pickem-intake: "xl", "200",
# "lottery", "no", ...). The worker sends race_slug only for a distance.
_PICKEM_ANSWER_RE = re.compile(r"^[a-z0-9_]{1,24}$")
_PICKEM_RACE_KEYS = ("race_slug", "race_name", "prep_kit_url", "pickem_race_slug")
# Subject for the resent first email after a rider corrects their answers.
_REVISED_SUBJECTS = {"goal_2027": "your 2027 goal, revised"}
# XC Ski Labs' goal_2027 day-0 subject reads "your season, on paper" (a ski
# season spans a winter, e.g. "2026-27" — there is no bare "2027" to revise).
# Brand-specific overrides fall back to _REVISED_SUBJECTS when absent, so
# every other brand keeps its existing subject unchanged.
_REVISED_SUBJECTS_BY_BRAND = {"xcskilabs": {"goal_2027": "your season, revised"}}
# The /goals/ form's optional last question (season_review_variants.s_help).
# The alert shows it as "Help", and the morning reply drafter pitches from it.
HELP_MOST_LABELS = {"plan": "A plan", "coaching": "Coaching", "tips": "Just tips"}
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,80}$")
_MAX_NAME_LEN = 200
_MAX_SOURCE_LEN = 100
_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)

# Gravel guide chapter title -> URL slug. Mirrors the "id" field of each chapter
# in guide/gravel-guide-content.json, which generate_guide_cluster.py uses as the
# directory name under /guide/. Kept as a literal rather than imported so
# Mission Control does not take a runtime dependency on the wordpress/ package;
# if a chapter is renamed there, update this map or the link is silently dropped.
GRAVEL_GUIDE_CHAPTER_SLUGS = {
    "what is gravel racing?": "what-is-gravel-racing",
    "race selection": "race-selection",
    "training fundamentals": "training-fundamentals",
    "workout execution": "workout-execution",
    "nutrition & fueling": "nutrition-fueling",
    "mental training & race tactics": "mental-training-race-tactics",
    "race week protocol": "race-week",
    "post-race & beyond": "post-race",
}

# In-memory rate limiter: {ip: [timestamp, ...]}
_rate_buckets: dict[str, list[float]] = defaultdict(list)
_RATE_LIMIT = 30       # max requests per window
_RATE_WINDOW = 60      # window in seconds
_MAX_TRACKED_IPS = 10_000
_last_cleanup = 0.0
_SVIX_TOLERANCE_SECONDS = 300


def _client_ip(request: Request) -> str:
    """Extract caller IP safely behind Cloudflare / Railway proxies."""
    cf_ip = (request.headers.get("cf-connecting-ip") or "").strip()
    if cf_ip:
        return cf_ip[:64]
    xff = (request.headers.get("x-forwarded-for") or "").strip()
    if xff:
        first_hop = xff.split(",", 1)[0].strip()
        if first_hop:
            return first_hop[:64]
    return request.client.host if request.client else "unknown"


def _check_rate_limit(request: Request) -> None:
    """Raise 429 if IP exceeds rate limit. Simple sliding window."""
    global _last_cleanup
    ip = _client_ip(request)
    now = time.monotonic()
    cutoff = now - _RATE_WINDOW
    if now - _last_cleanup > _RATE_WINDOW * 2 or len(_rate_buckets) >= _MAX_TRACKED_IPS:
        _last_cleanup = now
        stale = [k for k, v in _rate_buckets.items() if not v or v[-1] <= cutoff]
        for k in stale:
            del _rate_buckets[k]
    if ip not in _rate_buckets and len(_rate_buckets) >= _MAX_TRACKED_IPS:
        raise HTTPException(status_code=429, detail="Rate limit exceeded")
    bucket = [t for t in _rate_buckets[ip] if t > cutoff]
    _rate_buckets[ip] = bucket
    if len(bucket) >= _RATE_LIMIT:
        raise HTTPException(status_code=429, detail="Rate limit exceeded")
    bucket.append(now)


def _validate_email(email: str) -> str:
    """Validate and normalize email. Raises HTTPException on invalid."""
    email = email.strip().lower()
    if not email or not _EMAIL_RE.match(email):
        raise HTTPException(status_code=400, detail="Invalid email format")
    return email


def _cap_goal_answers(answers) -> dict[str, str]:
    """Questionnaire answers, capped. The worker caps them too; cap again
    here, because this router trusts nothing it did not build itself."""
    if not isinstance(answers, dict):
        return {}
    kept: dict[str, str] = {}
    budget = _MAX_GOAL_ANSWERS_TOTAL
    for key, value in answers.items():
        if len(kept) >= _MAX_GOAL_ANSWER_KEYS:
            break
        if not _ANSWER_KEY_RE.match(str(key)):
            continue
        if not isinstance(value, (str, int, float)):
            continue
        text = str(value).strip()[:_MAX_GOAL_ANSWER_LEN]
        if not text or len(text) > budget:
            continue
        budget -= len(text)
        kept[str(key)] = text
    return kept


def _truncate(value: str, max_len: int) -> str:
    """Truncate string to max length."""
    return value[:max_len] if value else ""


def _require_webhook_secret(authorization: str) -> None:
    if not WEBHOOK_SECRET or not hmac.compare_digest(
        authorization.encode(), f"Bearer {WEBHOOK_SECRET}".encode()
    ):
        raise HTTPException(status_code=401, detail="Invalid webhook secret")


async def _send_enrollment_alert(
    email: str, name: str, brand: str, source: str,
    source_data: dict, enrolled: list[str], unrouted: bool = False,
    updated: bool = False,
) -> None:
    """Email the coach when someone new enrolls, with everything needed to
    open the conversation: who, from where, and their race/chapter/trail
    context. Recipient: ENROLLMENT_ALERT_EMAIL env, default REPLY_TO_EMAIL."""
    import asyncio
    import os
    from html import escape
    from mission_control.config import REPLY_TO_EMAIL
    from mission_control.services.sequence_engine import _send_email_sync

    to = os.environ.get("ENROLLMENT_ALERT_EMAIL", REPLY_TO_EMAIL)
    context = (
        source_data.get("wb_guide") and f"guide chapter: {source_data['wb_guide']}"
        or source_data.get("wb_trail") and f"viewed: {source_data['wb_trail']}"
        or source_data.get("race_name") and f"race: {source_data['race_name']}"
        or "no context"
    )
    # A coached athlete's season review is not a lead, and it must not be
    # filed away unseen: Matti's Gmail sends "new lead ·" alerts (and every
    # FormSubmit email) straight to Domain/Coaching, skipping the inbox. A
    # different subject is what keeps this one in front of him.
    if source == "athlete_review":
        who = source_data.get("athlete") or name or email
        subject = f"[GG] Season review filed · {who}"
    elif source == "athlete_exit":
        # The backup to the worker's exit alert: two emails per exit is fine,
        # none is not. A leaving athlete is not a "new lead", and that subject
        # would be filtered out of the inbox. A resubmission says "updated".
        who = name or source_data.get("athlete") or email
        subject = (f"[{plan_debrief.brand_tag(brand)}] Exit survey "
                   f"{'updated' if updated else 'filed'} · {who}")
    elif source == "plan_debrief":
        # Same reasoning as the exit: the backup to the worker's alert.
        _plan = plan_debrief.plan_label(source_data.get("plan_id", ""), source_data.get("ref", ""))
        subject = (f"[{plan_debrief.brand_tag(brand)}] Race debrief {'updated' if updated else 'filed'}"
                   f" · {name or email} · {_plan}")
    elif source == "goal_2027":
        subject = (f"[{plan_debrief.brand_tag(brand)}] Goal review "
                   f"{'updated' if updated else 'filed'} · {name or email}")
    elif source == "plan_intake":
        # Never "new lead ·": that subject is filtered past the inbox.
        subject = f"[{plan_debrief.brand_tag(brand)}] Plan questionnaire filed · {name or email}"
    else:
        subject = f"new lead · {name or email} · {context} [{brand}]"
    if unrouted:
        # No sequence exists for this brand/source: nothing was enrolled and
        # no email will go to the lead. The answers are in gg_audit_log
        # (action lead_unrouted).
        subject = f"[UNROUTED] {subject} · no sequence for {source}"
    race = source_data.get("race_name", "")
    # draft_race_reply.py knows gravel + road race data only; no hint for XC.
    drafter = (
        f"<p style='color:#666'>reply-drafter: <code>python3 scripts/draft_race_reply.py "
        f"\"{escape(race)}\"{' --brand road' if brand == 'roadielabs' else ''}</code></p>"
        if race and brand in ("gravelgod", "roadielabs") else ""
    )
    answers = source_data.get("goal_answers") or {}
    if source == "goal_2027" and answers:
        labels = (
            ("a_race", "Race"), ("a_race_date", "Date"),
            ("outcome_goal", "Goal"), ("inner_obstacle", "Obstacle"),
            ("habit", "Habit"), ("habit_when", "When"), ("help_most", "Help"),
        )
        shown = dict(answers)
        if shown.get("help_most"):
            shown["help_most"] = HELP_MOST_LABELS.get(shown["help_most"], shown["help_most"])
        rows = "".join(
            f"<tr><th style='text-align:left;vertical-align:top;padding:3px 12px 3px 0'>"
            f"{escape(label)}</th><td style='padding:3px 0'>{escape(str(shown[key]))}</td></tr>"
            for key, label in labels if shown.get(key)
        )
        pitch = " Pitch what they said would help most." if shown.get("help_most") else ""
        html = (
            f"<p><b>{escape(name) or '(no name)'}</b> &lt;{escape(email)}&gt;"
            f" · {escape(brand)}</p>"
            f"<table style='border-collapse:collapse'>{rows}</table>"
            f"<p>Reply personally using their stated goal and obstacle.{pitch} "
            f"Ask what their first week will look like. No automatic reply was sent from this alert.</p>"
            f"<p>Entry: {escape(str(source_data.get('entry_src') or 'unknown'))}"
            f" · Offer: {escape(str(source_data.get('offer_variant') or 'unknown'))}</p>"
        )
        await asyncio.to_thread(_send_email_sync, to, subject, html, brand)
        return
    if source == "plan_intake":
        rows = "".join(
            f"<tr><td style='padding:3px 12px 3px 0;color:#7d695d;vertical-align:top;"
            f"font-family:monospace;font-size:12px'>{escape(k)}</td>"
            f"<td style='padding:3px 0'>{escape(str(v))}</td></tr>"
            for k, v in answers.items()
        )
        race = source_data.get("race_name") or answers.get("target_race") or "no race given"
        html = (
            f"<p><b>{escape(name) or '(no name)'}</b> &lt;{escape(email)}&gt;"
            f" &middot; {escape(race)}</p>"
            f"<p style='font-family:monospace;font-size:12px'>NEXT ACTIONS</p>"
            f"<ul><li>Reply personally. No automatic email went to them.</li></ul>"
            f"<table style='border-collapse:collapse;font-family:Georgia,serif;font-size:15px'>{rows}</table>"
        )
        await asyncio.to_thread(_send_email_sync, to, subject, html, brand)
        return
    if source in ("athlete_review", "athlete_exit", "plan_debrief") and answers:
        rows = "".join(
            f"<tr><td style='padding:3px 12px 3px 0;color:#7d695d;vertical-align:top;"
            f"font-family:monospace;font-size:12px'>{escape(k)}</td>"
            f"<td style='padding:3px 0'>{escape(str(v))}</td></tr>"
            for k, v in list(answers.items())[:45]
        )
        tag = source_data.get("athlete") or "no athlete tag"
        if source in _NOT_LEAD_SOURCES:
            if source == "plan_debrief":
                _plan, _ref = source_data.get("plan_id", ""), source_data.get("ref", "")
                actions = plan_debrief.next_actions(answers, _plan, _ref, brand)
                tag = plan_debrief.plan_label(_plan, _ref) + (f" (ref {_ref})" if _ref else "")
            else:
                actions = next_actions(answers, brand=brand)
            head = ("<p style='font-family:monospace;font-size:12px'>NEXT ACTIONS</p>"
                    + ("<ul>" + "".join(f"<li>{escape(a)}</li>" for a in actions) + "</ul>"
                       if actions else "<p>None.</p>"))
            tail = ""
        else:
            head = ""
            tail = (f"<p style='color:#666;font-family:monospace;font-size:12px'>file it: "
                    f"python3 scripts/file_athlete_review.py --email {escape(email)}</p>")
        html = (
            f"<p><b>{escape(name) or '(no name)'}</b> &lt;{escape(email)}&gt;"
            f" &middot; {escape(tag)}</p>"
            f"{head}"
            f"<table style='border-collapse:collapse;font-family:Georgia,serif;font-size:15px'>{rows}</table>"
            f"{tail}"
        )
        await asyncio.to_thread(_send_email_sync, to, subject, html, brand)
        return

    html = (
        f"<p><b>{escape(name) or '(no name)'}</b> &lt;{escape(email)}&gt;</p>"
        f"<ul>"
        f"<li>brand: {escape(brand)}</li>"
        f"<li>source: {escape(source)}</li>"
        f"<li>context: {escape(context)}</li>"
        f"<li>enrolled: {escape(', '.join(enrolled))}</li>"
        f"</ul>{drafter}"
    )
    await asyncio.to_thread(_send_email_sync, to, subject, html, brand)


@router.post("/subscriber")
async def subscriber_webhook(
    request: Request,
    authorization: str = Header(""),
):
    """Receive new subscriber from Cloudflare Worker.

    Payload: { email, name?, source, race_slug?, race_name? }
    Enrolls in appropriate sequences based on source.
    """
    _check_rate_limit(request)
    _require_webhook_secret(authorization)

    body = await request.json()
    email = _validate_email(body.get("email", ""))
    name = _truncate(body.get("name", "").strip(), _MAX_NAME_LEN)
    source = _truncate(body.get("source", "unknown"), _MAX_SOURCE_LEN)

    # Brand routing: the caller names the brand. No default (see
    # _SUPPORTED_BRANDS): a missing or unknown brand is refused.
    raw_brand = body.get("brand")
    if not isinstance(raw_brand, str) or raw_brand.lower() not in _SUPPORTED_BRANDS:
        raise HTTPException(status_code=400, detail="Unknown brand")
    brand = raw_brand.lower()

    source_data = {"brand": brand}
    if body.get("race_slug"):
        source_data["race_slug"] = body["race_slug"]
        # The race quiz promises "we'll also send you the free prep kit for your
        # top match" and nothing ever sent it — the quiz emails linked only the
        # homepage. The kit page already exists per race, so hand the templates
        # a ready URL. race_slug arrives unsanitised from the page, and this
        # value lands in an href, so only a well-formed slug builds a link.
        _slug = str(body["race_slug"]).strip().lower()
        if _SLUG_RE.match(_slug) and brand in BRAND_SITE_URLS:
            source_data["prep_kit_url"] = f"{BRAND_SITE_URLS[brand]}/race/{_slug}/prep-kit/"
    if body.get("race_name"):
        source_data["race_name"] = body["race_name"]
    # Friend-register context (docs/specs/friend-first-sequences.md §4).
    # Welcome day-0 renders exactly ONE opener branch via the wb_* keys —
    # priority: guide chapter > browsing trail > race page. Mustache blocks
    # render independently, so exclusivity MUST be enforced here, not in the
    # template. race_name itself stays in source_data regardless (countdown
    # and quiz sequences depend on it).
    _chapter = str(body.get("guide_chapter", "")).strip()[:80]
    _viewed = body.get("viewed_races")
    if _chapter:
        source_data["guide_chapter"] = _chapter
        source_data["wb_guide"] = _chapter
        # Welcome day-0 asks how a chapter landed; without a link back there is
        # nowhere for the reader to go, which reads as a promised-but-missing
        # attachment. Titles do not slugify reliably ("Race Week Protocol" ->
        # race-week), so map explicitly and emit nothing when unrecognised
        # rather than linking a 404. Gravel only — road/xc welcome templates
        # do not render wb_guide_url.
        _slug = GRAVEL_GUIDE_CHAPTER_SLUGS.get(_chapter.casefold())
        if _slug and brand == "gravelgod":
            source_data["wb_guide_url"] = f"https://gravelgodcycling.com/guide/{_slug}/?unlocked=1"
    elif isinstance(_viewed, list) and _viewed:
        # short human-readable list for the template: "Unbound, SBT GRVL"
        names = [str(v).strip()[:60] for v in _viewed if str(v).strip()][:5]
        if names:
            source_data["viewed_races"] = ", ".join(names)
            source_data["wb_trail"] = source_data["viewed_races"]
    elif source_data.get("race_name"):
        source_data["wb_race"] = source_data["race_name"]
    if source == "pickem":
        # A pick'em entry is not a page visit, so welcome's "saw you on the
        # <race> page" opener would be wrong. race_name stays: the countdown
        # and debrief emails name the race from it.
        source_data.pop("wb_race", None)
        _answer = str(body.get("racing", "")).strip().lower()
        if _PICKEM_ANSWER_RE.match(_answer):
            source_data["pickem_racing"] = _answer
        _game = str(body.get("game", "")).strip().lower()
        if _SLUG_RE.match(_game):
            source_data["pickem_game"] = _game
        if source_data.get("race_slug"):
            # Remembered so a later "No" can take back only the race the
            # pick'em gave, never one the rider told us somewhere else.
            source_data["pickem_race_slug"] = source_data["race_slug"]
    if any(source_data.get(k) for k in ("wb_guide", "wb_trail", "wb_race")):
        source_data["any_context"] = "1"
    # Seasonal sensitivity — PER BRAND, the calendars are inverted:
    # gravel/road offseason = Nov-Jan; XC ski offseason = Apr-Oct (Nov-Mar
    # is their race season). Welcome's anonymous branch swaps its opener.
    from datetime import datetime, timezone
    _month = datetime.now(timezone.utc).month
    _offseason_months = {
        "gravelgod": (11, 12, 1),
        "roadielabs": (11, 12, 1),
        "xcskilabs": (4, 5, 6, 7, 8, 9, 10),
    }
    if _month in _offseason_months.get(brand, (11, 12, 1)):
        source_data["offseason"] = "1"
    # plan_weeks (sent by a purchase payload) drives completion-relative review
    # timing in post_purchase (sequence_engine._step_delay_days). Accept a
    # positive number; silently ignore junk so a bad value never blocks enrollment.
    _pw = body.get("plan_weeks")
    try:
        if _pw is not None and float(_pw) > 0:
            source_data["plan_weeks"] = int(float(_pw))
    except (TypeError, ValueError):
        pass

    # Questionnaires: the 2027 goal page (docs/specs/goals-2027-funnel-spec.md),
    # the season review and the exit survey. The answers are the deliverable:
    # they render the poster and give Matti the read. The worker caps them;
    # cap again here (_cap_goal_answers).
    if source == "athlete_exit":
        # Built from scratch: a leaving athlete's record carries the answers,
        # the athlete tag, the receipt's flat keys and the consent record,
        # and none of the lead context above (race_slug would put them in the
        # countdown and debrief jobs; no poster token, so nothing to prefill).
        source_data = exit_source_data(
            brand, _cap_goal_answers(body.get("goal_answers")),
            athlete=str(body.get("athlete") or "").strip()[:80],
        )
    elif source == "plan_debrief":
        # Built from scratch like an exit, plus the plan from the link in the
        # plan's notes: a whole-value match or nothing (checked here again).
        source_data = plan_debrief.debrief_source_data(
            brand, _cap_goal_answers(body.get("goal_answers")),
            plan=body.get("plan"), ref=body.get("ref"),
        )
    elif source == "plan_intake":
        # A lead: the race context above stays. The answers ride along capped.
        kept = _cap_goal_answers(body.get("goal_answers"))
        if kept:
            source_data["goal_answers"] = kept
    elif source in ("goal_2027", "athlete_review"):
        kept = _cap_goal_answers(body.get("goal_answers"))
        if kept:
            source_data["goal_answers"] = kept
        if source == "athlete_review" and body.get("athlete"):
            source_data["athlete"] = str(body["athlete"]).strip()[:80]
        variant = str(body.get("offer_variant", "")).strip().upper()
        if variant in ("A", "B", "C"):
            source_data["offer_variant"] = variant
        # Which surface sent this visitor to /goals/: 'home' (poster wall) or
        # 'race' (race-page goal strip). The worker validates it too; cap
        # again here for the same reason goal_answers is capped again above.
        _entry_src = str(body.get("entry_src", "")).strip().lower()
        if re.match(r"^[a-z_]{1,24}$", _entry_src):
            source_data["entry_src"] = _entry_src
        # Which goal the visitor tapped on the race-page goal card
        # (generate_neo_brutalist.py build_goal_card) before landing here.
        # Fixed set only — same reasoning as entry_src above.
        _goal_type = str(body.get("goal_type", "")).strip().lower()
        if re.match(r"^(finish|beat_time|race_it|same|bigger)$", _goal_type):
            source_data["goal_type"] = _goal_type
        # The poster is served from an unguessable token rather than a signed
        # payload: no key to rotate, and revoking one lead's poster is a row
        # edit. The token is the only thing in the results email that needs
        # to survive; it is stored with the answers it renders.
        # Template-facing copies: the results email renders these directly,
        # and templates read flat keys, not nested answer bags.
        _answers = source_data.get("goal_answers") or {}
        if _answers.get("outcome_goal"):
            source_data["goal_line"] = _answers["outcome_goal"]
        if _answers.get("inner_obstacle"):
            source_data["inner_obstacle"] = _answers["inner_obstacle"]
        source_data["poster_token"] = secrets.token_urlsafe(24)
        if MC_PUBLIC_URL:
            source_data["poster_url"] = (
                f"{MC_PUBLIC_URL.rstrip('/')}/poster/{source_data['poster_token']}.png"
            )
        if source == "athlete_review":
            # A coached athlete is not a lead either: their record keeps the
            # review and none of the lead context above. A ?race= on their
            # review link would store a race_slug, and the countdown and
            # debrief jobs enroll anyone whose record carries one.
            source_data = {k: v for k, v in source_data.items() if k in (
                "brand", "goal_answers", "athlete", "goal_line", "inner_obstacle",
                "poster_token", "poster_url")}

    # Map capture source to sequence trigger
    trigger_map = {
        "exit_intent": "new_subscriber",
        "race_profile": "new_subscriber",
        "prep_kit_gate": "prep_kit_download",
        "race_quiz": "quiz_completed",
        "quiz_shared": "quiz_completed",
        "fueling_calculator": "new_subscriber",
        "training_guide": "new_subscriber",
        "bikepacking_guide": "new_subscriber",
        "race_watch": "race_watch",
        # A pick'em opt-in is a lead: welcome, plus the countdown and debrief
        # when they said they're racing (race_slug). Nothing for plan buyers.
        "pickem": "new_subscriber",
        # A brand newsletter sign-up (roadielabs.com homepage and footer,
        # RL-16): that brand's welcome (road_welcome_v1 for roadielabs).
        # Brand is required for every subscriber, so it never lands on GG.
        "newsletter_subscribe": "new_subscriber",
        "goal_2027": "goal_2027",
        # A coached athlete filing their season review is not a lead: the only
        # email they get is the receipt, and they never enter nurture.
        "athlete_review": "athlete_review",
        # Nor is an athlete who is leaving: a receipt, then nothing.
        "athlete_exit": "athlete_exit",
        # Nor a plan buyer's race debrief. Not the race_debrief trigger, which
        # is the post-race marketing email to leads.
        "plan_debrief": "plan_debrief",
        # A custom-plan questionnaire: no sequence by design (_NO_SEQUENCE_SOURCES).
        # Mapped explicitly so it can never fall through to new_subscriber.
        "plan_intake": "plan_intake",
        # Plan purchases (Stripe / WooCommerce / own-site) -> post-purchase
        # onboarding + review flywheel. The payment webhook must POST a source in
        # this set, with brand + plan_weeks (+ race_slug). Until that POST exists
        # the post_purchase sequence never enrolls anyone. See PIECE 2 in
        # gravel-god-training-plans/docs/E01_REVIEW_FLYWHEEL.md.
        "plan_purchased": "plan_purchased",
        "plan_purchase": "plan_purchased",
        "stripe_plan": "plan_purchased",
        "woocommerce": "plan_purchased",
    }
    trigger = trigger_map.get(source, "new_subscriber")

    # A season review can be redone: the athlete edits an answer, or comes
    # back next season. enroll() refuses a second enrollment per sequence, so
    # without this the newer answers are silently discarded and the filing
    # script would keep handing Matti the stale ones.
    updated_in_place = False
    no_sequence = source in _NO_SEQUENCE_SOURCES
    if no_sequence:
        # Stored before anything else happens: if this write fails the request
        # fails, the worker answers 503, and the page keeps the skier's draft.
        # Not truncated: the answers are already capped (_cap_goal_answers).
        db.log_action(
            "plan_intake_received", "webhook", email,
            json.dumps({"name": name, "brand": brand, "source": source,
                        "source_data": source_data}, default=str),
        )
    if source in _ANSWER_SOURCES and source_data.get("goal_answers") and not no_sequence:
        for seq in get_sequences_for_trigger(trigger, brand):
            existing = db.select_one(
                "gg_sequence_enrollments",
                match={"sequence_id": seq["id"], "contact_email": email},
            )
            if not existing:
                continue
            # An exit or debrief resubmission replaces the record outright.
            # Merging would keep a sharing tier, a need or a consent record
            # the rider has since taken back. A debrief for a different plan
            # keeps the one before under `earlier`.
            if source == "plan_debrief":
                merged = plan_debrief.replace_record(existing.get("source_data") or {}, source_data)
            elif source == "athlete_exit":
                merged = dict(source_data)
            else:
                merged = {**(existing.get("source_data") or {}), **source_data}
            # ...except an opt-out, which a resubmission never takes back.
            if (existing.get("source_data") or {}).get("opted_out_at"):
                merged["opted_out_at"] = existing["source_data"]["opted_out_at"]
            # keep the poster token they may already have been emailed; the
            # new link carries a version so a mail client that cached the old
            # poster (the route allows a day) fetches the corrected one
            if (existing.get("source_data") or {}).get("poster_token"):
                preserved_token = existing["source_data"]["poster_token"]
                merged["poster_token"] = preserved_token
                # Always rebuild poster_url from the PRESERVED token, not
                # only when the existing row already had one — sol review
                # round 2: the earlier version left merged["poster_url"]
                # as whatever this submission's spread set it to (built
                # from the fresh, discarded token) whenever the existing
                # row had no poster_url yet (e.g. MC_PUBLIC_URL was unset
                # at that athlete's first submission), producing a
                # token/URL mismatch.
                if MC_PUBLIC_URL:
                    existing_url = existing["source_data"].get("poster_url")
                    base = existing_url.split("?")[0] if existing_url else \
                        f"{MC_PUBLIC_URL.rstrip('/')}/poster/{preserved_token}.png"
                    merged["poster_url"] = f"{base}?v={int(time.time())}"
                elif "poster_url" in merged:
                    del merged["poster_url"]
                # sol review: `merged` is a copy — without this, the fresh
                # (never-persisted) token minted above kept riding in
                # source_data and out through this function's own return
                # value, so a resubmission's /season-plan/ CTA carried a
                # token the prefill route could never find. Keep the two in
                # sync with what was actually written to the database.
                source_data["poster_token"] = merged["poster_token"]
                if merged.get("poster_url"):
                    source_data["poster_url"] = merged["poster_url"]
                elif "poster_url" in source_data:
                    del source_data["poster_url"]
            db.update("gg_sequence_enrollments", {"source_data": merged},
                      match={"id": existing["id"]})
            logger.info("season review updated in place (source=%s)", source)
            updated_in_place = True
            # The page promises a copy of what they just wrote, so send the
            # first email again with the corrected answers (bounded in
            # resend_first_step). The poster link renders from the stored
            # answers, so the same token now draws the new poster.
            try:
                await resend_first_step(
                    {**existing, "source_data": merged},
                    subject=(_REVISED_SUBJECTS_BY_BRAND.get(brand, {}).get(source)
                             or _REVISED_SUBJECTS.get(source)),
                )
            except Exception:
                logger.exception("resubmitted review resend failed for %s", email)

    # A pick'em entry from someone already on the list (or a changed answer)
    # would otherwise be refused by enroll() and the racing answer lost, or a
    # stale "200" would keep the countdown coming after they said "No".
    if source == "pickem":
        for seq in get_sequences_for_trigger(trigger, brand):
            existing = db.select_one(
                "gg_sequence_enrollments",
                match={"sequence_id": seq["id"], "contact_email": email},
            )
            if existing:
                db.update("gg_sequence_enrollments",
                          {"source_data": _pickem_merge(existing.get("source_data") or {}, source_data)},
                          match={"id": existing["id"]})

    # A brand newsletter sign-up is a standing opt-in to that brand's weekly
    # broadcast (scripts/send_xc_weekly.py reads newsletter_opt_in_at). A
    # contact already in the brand's welcome sequence from another source
    # would otherwise be refused by enroll() and the opt-in lost, so it is
    # merged onto that record. An earlier opt-out is never taken back.
    if source == "newsletter_subscribe":
        from datetime import datetime, timezone
        opted_in_at = datetime.now(timezone.utc).isoformat()
        source_data["newsletter_opt_in_at"] = opted_in_at
        for seq in get_sequences_for_trigger(trigger, brand):
            existing = db.select_one(
                "gg_sequence_enrollments",
                match={"sequence_id": seq["id"], "contact_email": email},
            )
            if existing and not (existing.get("source_data") or {}).get("newsletter_opt_in_at"):
                db.update("gg_sequence_enrollments",
                          {"source_data": {**(existing.get("source_data") or {}),
                                           "newsletter_opt_in_at": opted_in_at}},
                          match={"id": existing["id"]})

    # Enroll in matching sequences (brand-scoped)
    enrolled = []
    matching = [] if no_sequence else get_sequences_for_trigger(trigger, brand=brand)
    for seq in matching:
        result = enroll(email, name, seq["id"], source=source, source_data=source_data)
        if result:
            enrolled.append(seq["id"])

    # Delivery is deliberately its own sequence. Adding a new day-0 step to
    # nurture_v1 would reinterpret current_step=0 for legacy enrollments that
    # are still waiting on the established day-2 check-in. Only a fresh kit
    # gate submission gets this second, independently deduped enrollment.
    if source == "prep_kit_gate":
        for seq in get_sequences_for_trigger("prep_kit_delivery", brand=brand):
            result = enroll(email, name, seq["id"], source=source, source_data=source_data)
            if result:
                enrolled.append(seq["id"])

    # WS-E (friend-first spec §4.1): no double-enrollment. Quiz and prep-kit
    # leads get ONLY their source sequence — it is their opener track. The old
    # "also enroll in welcome" behavior stacked overlapping opener tracks on
    # one subscriber (verified live, Jul 2026) and made any per-track promise
    # false. Deliberately removed; do not reintroduce.

    # A lead with no sequence for its brand/source used to vanish: the page
    # showed success, nothing was stored, nobody was told (found Sep 28 when
    # XC goals leads had no XC sequence yet). Keep the whole lead in the audit
    # log and alert Matti, loudly, so a missing route costs a fix, not a lead.
    unrouted = not matching and not no_sequence
    if unrouted:
        db.log_action(
            "lead_unrouted", "webhook", email,
            json.dumps({"name": name, "brand": brand, "source": source, "trigger": trigger,
                        "source_data": source_data}, default=str)[:20000],
        )
    elif not no_sequence:
        db.log_action(
            "subscriber_received", "webhook", email,
            f"Brand: {brand}, source: {source}, enrolled in: "
            f"{', '.join(enrolled) or 'none (already enrolled or unsubscribed)'}",
        )

    # Coach alert: every NEW enrollment is a conversation opportunity (the
    # friend-register model converts in replies), so Matti hears about it
    # immediately. Loud to coach, invisible to customer — alert failure must
    # never affect the enrollment (order-killer rule).
    # A resubmitted exit or debrief is updated in place, so nothing new
    # enrolls; its backup alert still goes, or a failed worker alert would
    # mean none.
    exit_updated = (source in _NOT_LEAD_SOURCES or source == "goal_2027") and updated_in_place and not enrolled
    if no_sequence:
        # The alert IS the delivery: nobody reads the audit log, and nothing
        # else tells Matti a skier asked for a plan. If it fails, say so; the
        # worker answers 503 and the page keeps the draft for a retry. A retry
        # stores a second row, which costs nothing.
        try:
            await _send_enrollment_alert(email, name, brand, source, source_data, enrolled)
        except Exception:
            logger.exception("plan_intake alert failed (answers are stored in gg_audit_log)")
            db.log_action("plan_intake_alert_failed", "webhook", email, f"brand: {brand}")
            raise HTTPException(status_code=502, detail="Stored, but the alert to Matti failed")
    elif enrolled or unrouted or exit_updated:
        try:
            await _send_enrollment_alert(email, name, brand, source, source_data, enrolled,
                                         unrouted=unrouted, updated=exit_updated)
        except Exception:
            logger.exception("enrollment alert failed (enrollment itself succeeded)")

    response: dict = {"status": "ok", "enrolled": enrolled}
    # The goal_2027 results page needs its own poster_token back so the
    # Season Plan CTA can link to /season-plan/?t=<token> (D9) — the token
    # that lets the new form read this lead's saved answers back. Nothing
    # else reads this; a race-plan-only submission never sets it.
    if source_data.get("poster_token"):
        response["poster_token"] = source_data["poster_token"]
    return response


@router.post("/planner-result")
async def planner_result_webhook(
    request: Request, background: BackgroundTasks, authorization: str = Header(""),
):
    """Email a visitor the race-planner result on their screen, now.

    Payload: { email, brand, race_slug, planner_result, request_id }
    (docs/specs/planner-result-email.md). Only 200 means the email was accepted
    for delivery. The same request_id again never sends a second one.
    """
    _check_rate_limit(request)
    _require_webhook_secret(authorization)

    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Invalid payload")
    email = _validate_email(str(body.get("email") or ""))
    brand = body.get("brand")
    if not isinstance(brand, str) or brand.lower() not in _SUPPORTED_BRANDS:
        raise HTTPException(status_code=400, detail="Unknown brand")
    brand = brand.lower()

    try:
        sent = await planner_result.deliver(
            email, brand, body.get("race_slug"), body.get("planner_result"), body.get("request_id"))
    except planner_result.BadResult as e:
        logger.warning("planner result refused (%s): %s", brand, e)
        raise HTTPException(status_code=400, detail=f"Invalid planner result: {e}")
    except planner_result.NotSent as e:
        logger.warning("planner result not sent (%s): %s", brand, e)
        raise HTTPException(status_code=e.status, detail=str(e))

    background.add_task(_after_planner_result, email, brand, sent)
    return {"status": "ok", "sent": True}


async def _after_planner_result(email: str, brand: str, sent: dict) -> None:
    """The lead records and Matti's alert, once the visitor has their answer."""
    try:
        db.log_action("subscriber_received", "webhook", email,
                      f"Brand: {brand}, source: planner_result, result sent")
        if sent["is_new"] and not planner_result.is_own_mailbox(email, brand):
            planner_result.open_deal(email, brand, sent["source_data"])
            await _send_enrollment_alert(email, "", brand, "planner_result", sent["source_data"],
                                         [sent["sequence_id"]])
    except Exception:
        logger.exception("planner result sent; the follow-on record or alert failed")


def _pickem_merge(existing: dict, new: dict) -> dict:
    """An existing record with a pick'em entry's answer folded in.

    Only pick'em keys and the race change, and the race only when the pick'em
    set it (or none is stored). A race the rider gave on another form (a prep
    kit, a race watch) keeps its countdown; the pick'em just records its answer.
    """
    merged = dict(existing)
    for key in ("pickem_game", "pickem_racing"):
        if new.get(key):
            merged[key] = new[key]
    if existing.get("race_slug") and existing.get("race_slug") != existing.get("pickem_race_slug"):
        return merged
    if new.get("race_slug"):
        for key in _PICKEM_RACE_KEYS:
            if new.get(key):
                merged[key] = new[key]
            else:
                merged.pop(key, None)
    else:
        if existing.get("race_slug") and existing.get("race_slug") == existing.get("pickem_race_slug"):
            for key in _PICKEM_RACE_KEYS:
                merged.pop(key, None)
        merged.pop("pickem_race_slug", None)
    return merged


def _verify_svix_signature(raw_body: bytes, headers) -> bool:
    """Verify a Svix-signed webhook (Resend's signing scheme).

    Signature = base64(HMAC-SHA256(base64decode(secret), "{id}.{ts}.{body}"))
    The svix-signature header holds space-separated "v1,<sig>" candidates.
    """
    import base64
    import hashlib
    import hmac as hmac_mod

    from mission_control.config import RESEND_WEBHOOK_SECRET

    msg_id = headers.get("svix-id", "")
    timestamp = headers.get("svix-timestamp", "")
    signatures = headers.get("svix-signature", "")
    if not (msg_id and timestamp and signatures and RESEND_WEBHOOK_SECRET):
        return False

    try:
        ts_int = int(timestamp)
    except (TypeError, ValueError):
        return False
    if abs(time.time() - ts_int) > _SVIX_TOLERANCE_SECONDS:
        return False

    secret = RESEND_WEBHOOK_SECRET.removeprefix("whsec_")
    try:
        key = base64.b64decode(secret + "=" * (-len(secret) % 4))
    except Exception:
        return False
    signed = f"{msg_id}.{timestamp}.".encode() + raw_body
    expected = base64.b64encode(
        hmac_mod.new(key, signed, hashlib.sha256).digest()).decode()
    for candidate in signatures.split(" "):
        sig = candidate.split(",", 1)[-1]
        if hmac_mod.compare_digest(expected, sig):
            return True
    return False


@router.post("/resend")
async def resend_webhook(
    request: Request,
    authorization: str = Header(""),
):
    """Receive Resend email event webhooks (opens, clicks, bounces)."""
    _check_rate_limit(request)
    raw_body = await request.body()

    # Real Resend events are Svix-signed; the Bearer path remains for
    # internal callers and tests.
    svix_ok = _verify_svix_signature(raw_body, request.headers)
    # With no WEBHOOK_SECRET the Bearer path is simply unavailable; an
    # unsigned request is refused either way.
    bearer_ok = bool(WEBHOOK_SECRET) and hmac.compare_digest(
        authorization.encode(), f"Bearer {WEBHOOK_SECRET}".encode()
    )
    if not (svix_ok or bearer_ok):
        raise HTTPException(status_code=401, detail="Invalid webhook signature")

    body = await request.json()

    event_type = body.get("type", "")
    data = body.get("data", {})

    # Resend sends email_id in data
    resend_id = data.get("email_id", "")
    if not resend_id:
        return {"status": "ignored", "reason": "no email_id"}

    if event_type in ("email.opened", "email.clicked", "email.bounced", "email.complained"):
        success = record_event(resend_id, event_type)
        if not success:
            # Either a duplicate (already recorded) or no gg_sequence_sends
            # row has this resend_id. Logged so a brand whose events never
            # match is visible in Railway logs instead of silently dropped.
            logger.info("resend webhook %s for %s matched no new send",
                        event_type, resend_id)
        return {"status": "recorded" if success else "not_found"}

    return {"status": "ignored", "reason": f"unhandled event: {event_type}"}


@router.post("/resend-inbound")
async def resend_inbound_webhook(
    request: Request,
    authorization: str = Header(""),
):
    """Receive inbound email replies via Resend."""
    _check_rate_limit(request)
    _require_webhook_secret(authorization)

    body = await request.json()
    data = body.get("data", {})

    from_email = data.get("from", "")
    subject = data.get("subject", "")
    text_body = data.get("text", "")

    if not from_email:
        return {"status": "ignored"}

    # Try to match to an athlete by email
    athletes = db.select("gg_athletes", match={"email": from_email}, limit=1)
    if athletes:
        athlete = athletes[0]
        db.log_communication(
            athlete_id=athlete["id"],
            comm_type="inbound",
            subject=subject,
            recipient=from_email,
            status="received",
        )
        db.log_action(
            "inbound_email", "athlete", athlete["slug"],
            f"Reply from {from_email}: {subject}",
        )
        return {"status": "recorded", "athlete_slug": athlete["slug"]}

    # Log even if no matching athlete
    db.log_action("inbound_email", "contact", from_email, f"Reply (no athlete match): {subject}")
    return {"status": "recorded", "athlete_slug": None}


# ---------------------------------------------------------------------------
# TrainingPeaks store sales — Apps Script relay -> post_purchase enrollment.
# OFF unless TP_BUYER_INGEST_ENABLED (services/tp_store_sales.py).
# ---------------------------------------------------------------------------

@router.get("/tp-store-sales/config")
async def tp_store_sales_config(
    request: Request,
    authorization: str = Header(""),
):
    """Tells the Apps Script whether to read Gmail at all. While the flag is
    off the script searches nothing and sends nothing."""
    _check_rate_limit(request)
    _require_webhook_secret(authorization)
    from mission_control.config import tp_buyer_ingest_enabled
    from mission_control.services.tp_store_sales import TP_SALE_SENDER, TP_SALE_SUBJECT

    return {"enabled": tp_buyer_ingest_enabled(), "sender": TP_SALE_SENDER,
            "subject": TP_SALE_SUBJECT}


@router.post("/tp-store-sales")
async def tp_store_sales(
    request: Request,
    authorization: str = Header(""),
):
    _check_rate_limit(request)
    _require_webhook_secret(authorization)
    payload = await request.json()
    if not isinstance(payload, dict) or not isinstance(payload.get("messages", []), list):
        raise HTTPException(status_code=400, detail="messages must be a list")
    from mission_control.services.tp_store_sales import ingest_tp_sale_messages

    return ingest_tp_sale_messages(payload.get("messages") or [],
                                   dry_run=payload.get("dry_run") is True)


# ---------------------------------------------------------------------------
# Gmail lead bridge — Apps Script relay, approval-only drafts, never sends
# Gated by LEAD_REPLY_SYNC_ENABLED / LEAD_REPLY_GMAIL_DRAFTS_ENABLED (both off
# by default). The draft receipt stays open: it only records a draft the
# bridge already made, so a flag flipped mid-run cannot hide a real draft.
# ---------------------------------------------------------------------------

@router.get("/gmail-sync/candidates")
async def gmail_sync_candidates(
    request: Request,
    authorization: str = Header(""),
):
    _check_rate_limit(request)
    _require_webhook_secret(authorization)
    from mission_control.services.lead_nurture import get_sync_candidates, reply_sync_enabled

    # Off by default (LEAD_REPLY_SYNC_ENABLED). An empty list makes the
    # bridge return before it searches Gmail, so it reads no lead threads.
    if not reply_sync_enabled():
        return {"candidates": [], "enabled": False}
    return {"candidates": get_sync_candidates(), "enabled": True}


@router.post("/gmail-sync")
async def gmail_sync(
    request: Request,
    authorization: str = Header(""),
):
    _check_rate_limit(request)
    _require_webhook_secret(authorization)
    from mission_control.services.lead_nurture import ingest_gmail_sync, reply_sync_enabled

    if not reply_sync_enabled():
        # Never read or store lead mail while the loop is switched off.
        return {
            "status": "disabled", "threads": 0, "recorded": 0,
            "messages": 0, "paused": 0, "ignored": 0,
        }
    payload = await request.json()
    if not isinstance(payload, dict) or not isinstance(payload.get("threads", []), list):
        raise HTTPException(status_code=400, detail="threads must be a list")
    return ingest_gmail_sync(payload)


@router.get("/gmail-sync/drafts/ready")
async def gmail_sync_ready_drafts(
    request: Request,
    authorization: str = Header(""),
):
    _check_rate_limit(request)
    _require_webhook_secret(authorization)
    from mission_control.services.lead_nurture import get_approved_drafts, gmail_drafts_enabled

    # Off by default (LEAD_REPLY_GMAIL_DRAFTS_ENABLED + sync flag). With no
    # drafts handed over the bridge creates nothing; Matti sends by hand.
    if not gmail_drafts_enabled():
        return {"drafts": [], "enabled": False}
    return {"drafts": get_approved_drafts(), "enabled": True}


@router.post("/gmail-sync/drafts/{suggestion_id}/receipt")
async def gmail_sync_draft_receipt(
    suggestion_id: str,
    request: Request,
    authorization: str = Header(""),
):
    _check_rate_limit(request)
    _require_webhook_secret(authorization)
    if not _UUID_RE.match(suggestion_id):
        raise HTTPException(status_code=400, detail="Invalid suggestion ID")
    payload = await request.json()
    from mission_control.services.lead_nurture import record_draft_receipt

    result = record_draft_receipt(suggestion_id, payload if isinstance(payload, dict) else {})
    if not result:
        raise HTTPException(status_code=409, detail="Suggestion is not ready for a Gmail draft")
    return result

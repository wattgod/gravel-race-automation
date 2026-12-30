"""Sequence engine — enrollment, scheduling, sending, A/B assignment."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import random
import json
import re
import secrets
import urllib.parse
from html import escape as html_escape
from datetime import datetime, timedelta, timezone
from email.utils import formataddr, parseaddr

from mission_control import supabase_client as db
from mission_control.services.contact_suppression import is_suppressed
from mission_control.config import (
    BRAND_FOOTER_NAMES,
    SENDER_POSTAL_ADDRESS,
    PUBLIC_URL, RESEND_API_KEY, UNSUBSCRIBE_SECRET, UNSUBSCRIBE_SECRET_PREVIOUS,
    WEB_TEMPLATES_DIR,
)
from mission_control.sequences import get_sequence, SEQUENCES
from mission_control.services.pricing import (
    PLAN_PRICE_LINE,
)

# Triggers that are post-purchase — should NOT be suppressed for customers
# Transactional triggers: exempt from the customer-suppression gate, the
# unsubscribe guard and the sales-pipeline deal. A coached athlete filing a
# season review is not being marketed to — and every one of those guards
# would otherwise drop the review on the floor (they have bought a plan,
# they may have unsubscribed years ago, and they are not a new deal). The
# same holds for an athlete's exit survey and a plan buyer's race debrief,
# which must also never open a deal.
_POST_PURCHASE_TRIGGERS = {"plan_purchased", "athlete_review", "athlete_exit", "plan_debrief"}

# One-email receipts for something the contact just submitted (a season
# review, an exit survey). An unsubscribe never cancels one still pending:
# it is the reply to their own form, not a mailing. plan_purchased is not
# here on purpose: its onboarding runs for weeks, and an unsubscribe must
# stop it.
_RECEIPT_TRIGGERS = {"athlete_review", "athlete_exit", "plan_debrief"}

# One email per person per day. Leads who signed up through two surfaces
# (prep kit + fueling calculator, say) sat in two or three sequences at once
# and got two emails the same day; the Feb-Jun cadence (about 5 emails in a
# lead's first two weeks) lost 9% of leads to unsubscribes against 3.5% at
# about 3 (Nov 2026 read of gg_audit_log). A due step that would be the
# person's second email inside the window waits until the window closes.
# Exempt: the prep kit itself (they asked for it this minute), receipts for
# a form they just filed, and plan onboarding.
_DAILY_CAP_EXEMPT_TRIGGERS = _RECEIPT_TRIGGERS | {"prep_kit_delivery", "plan_purchased"}
_DAILY_CAP_HOURS = 24

_RESERVED_RECIPIENT_DOMAINS = ("example.com", "example.net", "example.org")

# Fallback plan length (weeks) for completion-relative steps when the
# enrollment's source_data carries no usable plan_weeks AND the step has no
# static delay_days fallback of its own. 12 weeks matches our most common
# tier-2 plan length. See _step_delay_days().
_DEFAULT_PLAN_WEEKS = 12

logger = logging.getLogger(__name__)


def _step_delay_days(step: dict, source_data: dict | None) -> int:
    """Resolve a step's cumulative delay-from-enrollment, in days.

    Steps normally carry a static `delay_days` — CUMULATIVE from enrollment,
    exactly as before. This function returns that value unchanged for such
    steps (full backward compatibility).

    A step may instead (additionally) carry `delay_from_completion_days: N`,
    which schedules it relative to plan *completion* rather than a fixed
    calendar day: `(plan_weeks * 7) + N` days from enrollment, where
    `plan_weeks` comes from the enrollment's `source_data`.

    Fallback order when `delay_from_completion_days` is present:
      1. `source_data["plan_weeks"]` is a valid positive number -> use it.
      2. else, if the step also has a static `delay_days` -> use that as-is
         (documented fallback; lets a step degrade gracefully to a fixed day
         when plan length isn't known yet).
      3. else -> assume _DEFAULT_PLAN_WEEKS (12) weeks.
    """
    completion_delay = step.get("delay_from_completion_days")
    if completion_delay is None:
        return step["delay_days"]

    plan_weeks = (source_data or {}).get("plan_weeks")
    try:
        plan_weeks = float(plan_weeks)
        if plan_weeks <= 0:
            raise ValueError
    except (TypeError, ValueError):
        plan_weeks = None

    if plan_weeks is not None:
        return int(plan_weeks * 7) + completion_delay
    if "delay_days" in step:
        return step["delay_days"]
    return _DEFAULT_PLAN_WEEKS * 7 + completion_delay

# Keys a step's source_overrides entry may replace. Timing is deliberately
# not among them: delays are computed from the raw steps in several places
# (enroll, the next-send delta), and an override that moved one of them
# would desynchronise the schedule. race_premise is overridable because a
# source's own copy can drop the race claim the base step makes (tp_nps never
# asks whether a race happened), so it must not inherit the base premise.
_OVERRIDABLE_STEP_KEYS = ("template", "subject", "question_type", "race_premise")


def _resolve_step(step: dict, enrollment: dict) -> dict:
    """The step as this enrollment should receive it.

    A step may carry `source_overrides: {<enrollment source>: {template,
    subject, question_type}}` so one sequence serves buyers whose premise
    differs at that step — e.g. a TrainingPeaks store buyer already has the
    plan, so post_purchase day 0 must not say "got your questionnaire".
    Steps without an entry for this source are returned unchanged.
    """
    override = (step.get("source_overrides") or {}).get(enrollment.get("source") or "")
    if not override:
        return step
    return {**step, **{k: override[k] for k in _OVERRIDABLE_STEP_KEYS if k in override}}


# Lock to prevent concurrent process_due_sends() from sending duplicate emails
_processing_lock = asyncio.Lock()


def enroll(
    email: str,
    name: str,
    sequence_id: str,
    source: str = "",
    source_data: dict | None = None,
) -> dict | None:
    """Enroll a contact in a sequence. Assigns variant by weight.

    Returns the enrollment record, or None if already enrolled or sequence not found.
    """
    seq = get_sequence(sequence_id)
    if not seq or not seq.get("active"):
        return None

    # Check for existing enrollment
    existing = db.select_one(
        "gg_sequence_enrollments",
        match={"sequence_id": sequence_id, "contact_email": email},
    )
    if existing:
        return None

    # Do-not-email list (coached athletes). Only a receipt for a form the
    # person just filed gets through.
    if seq.get("trigger") not in _RECEIPT_TRIGGERS and is_suppressed(email):
        logger.info("enroll blocked (do-not-email list): %s", sequence_id)
        return None

    # Contact-level unsubscribe guard. unsubscribe() only pauses the
    # enrollments that are active at that moment — without this check any
    # later job (countdown, debrief, win-back) would re-enroll an
    # unsubscribed contact into a fresh marketing sequence. Post-purchase
    # triggers stay exempt (transactional).
    if seq.get("trigger") not in _POST_PURCHASE_TRIGGERS:
        unsubbed = db.select_one(
            "gg_sequence_enrollments",
            match={"contact_email": email, "status": "unsubscribed"},
        )
        if unsubbed or _opted_out(email):
            logger.info("enroll blocked (unsubscribed contact): %s", sequence_id)
            return None

    # Assign variant by weight
    variant = _pick_variant(seq["variants"])
    steps = seq["variants"][variant]["steps"]

    # Calculate first send time (honors delay_from_completion_days if set)
    first_delay = _step_delay_days(steps[0], source_data) if steps else 0
    now = datetime.now(timezone.utc)
    next_send = now + timedelta(days=first_delay)

    enrollment = db.insert("gg_sequence_enrollments", {
        "sequence_id": sequence_id,
        "variant": variant,
        "contact_email": email,
        "contact_name": name,
        "source": source,
        "source_data": source_data or {},
        "current_step": 0,
        "status": "active",
        "next_send_at": next_send.isoformat(),
    })

    db.log_action(
        "sequence_enrolled",
        "sequence",
        sequence_id,
        f"{email} enrolled in {seq['name']} variant {variant}",
    )

    # Auto-create deal for marketing sequences (not post-purchase)
    if seq.get("trigger") not in _POST_PURCHASE_TRIGGERS:
        existing_deal = db.select_one("gg_deals", match={"contact_email": email})
        if not existing_deal:
            from mission_control.services.deals import create_deal
            sd = source_data or {}
            create_deal(
                email=email,
                name=name,
                race_name=sd.get("race_name", ""),
                race_slug=sd.get("race_slug", ""),
                source=source,
                value=249.00,
            )

    return enrollment


def _pick_variant(variants: dict) -> str:
    """Pick a variant based on weights.

    Raises ValueError if variants is empty or all weights are zero.
    """
    if not variants:
        raise ValueError("No variants defined")
    keys = list(variants.keys())
    weights = [variants[k]["weight"] for k in keys]
    if not any(w > 0 for w in weights):
        raise ValueError(f"All variant weights are zero: {keys}")
    return random.choices(keys, weights=weights, k=1)[0]


def _sign_unsubscribe(secret: str, email: str) -> str:
    return hmac.new(secret.encode(), email.lower().encode(), hashlib.sha256).hexdigest()[:32]


def generate_unsubscribe_token(email: str) -> str:
    """Generate an HMAC token for unsubscribe URL verification.

    Raises when no signing key is configured rather than signing with a
    public string.
    """
    if not UNSUBSCRIBE_SECRET:
        raise RuntimeError(
            "No unsubscribe signing key: set UNSUBSCRIBE_SECRET or WEBHOOK_SECRET"
        )
    return _sign_unsubscribe(UNSUBSCRIBE_SECRET, email)


def verify_unsubscribe_token(email: str, token: str) -> bool:
    """Verify an unsubscribe token against the current key, then each previous one."""
    supplied = (token or "").encode()
    for secret in (UNSUBSCRIBE_SECRET, *UNSUBSCRIBE_SECRET_PREVIOUS):
        if secret and hmac.compare_digest(_sign_unsubscribe(secret, email).encode(), supplied):
            return True
    return False


def build_unsubscribe_url(email: str, brand: str = "gravelgod") -> str:
    """Build the full unsubscribe URL for an email address."""
    token = generate_unsubscribe_token(email)
    params = urllib.parse.urlencode({"email": email, "token": token, "brand": brand})
    return f"{PUBLIC_URL}/unsubscribe?{params}"


async def process_due_sends() -> dict:
    """Process all enrollments with due sends. Called by scheduler.

    Uses an async lock to prevent concurrent invocations from sending
    duplicate emails (e.g. if scheduler fires twice in quick succession).

    Returns dict with counts: {processed, sent, errors, skipped}.
    """
    if _processing_lock.locked():
        logger.info("process_due_sends already running, skipping")
        return {"processed": 0, "sent": 0, "errors": 0, "skipped": True}

    async with _processing_lock:
        now = datetime.now(timezone.utc).isoformat()

        # Query enrollments where status=active and next_send_at <= now
        q = db._table("gg_sequence_enrollments").select("*")
        q = q.eq("status", "active").lte("next_send_at", now)
        result = q.execute()
        enrollments = result.data or []

        processed = 0
        sent = 0
        errors = 0

        for enrollment in enrollments:
            processed += 1
            try:
                domain = enrollment["contact_email"].rpartition("@")[2].strip().lower().rstrip(".")
                if any(domain == base or domain.endswith("." + base)
                       for base in _RESERVED_RECIPIENT_DOMAINS):
                    db.update(
                        "gg_sequence_enrollments",
                        {"status": "paused"},
                        {"id": enrollment["id"], "status": "active"},
                    )
                    db.log_action(
                        "sequence_paused", "enrollment", str(enrollment["id"]),
                        "Reserved example recipient domain",
                    )
                    # Quarantined test rows are neither deliveries nor failures.
                    processed -= 1
                    continue
                success = await _send_next_step(enrollment)
                if success:
                    sent += 1
                else:
                    errors += 1
            except Exception as e:
                errors += 1
                logger.exception("Error sending step for enrollment %s", enrollment["id"])
                db.log_action(
                    "sequence_send_error",
                    "enrollment",
                    str(enrollment["id"]),
                    str(e),
                )

        return {"processed": processed, "sent": sent, "errors": errors, "skipped": False}


async def _send_next_step(enrollment: dict) -> bool:
    """Send the current step for an enrollment and advance to next."""
    seq = get_sequence(enrollment["sequence_id"])
    if not seq:
        return False

    # A planner result is built from numbers we never store, so only
    # planner_result.deliver() can send one. Close a row that a dashboard
    # reset or resume put back in the queue.
    if seq.get("trigger") == "planner_result":
        db.update("gg_sequence_enrollments", {"status": "completed", "next_send_at": None},
                  {"id": enrollment["id"], "status": "active"})  # never over an opt-out made since
        return True

    # Do-not-email list (coached athletes): close the enrollment unsent.
    if seq.get("trigger") not in _RECEIPT_TRIGGERS and is_suppressed(enrollment["contact_email"]):
        db.update("gg_sequence_enrollments", {
            "status": "completed",
            "completed_at": datetime.now(timezone.utc).isoformat(),
        }, {"id": enrollment["id"]})
        db.log_action(
            "sequence_suppressed", "enrollment", str(enrollment["id"]),
            "Do-not-email list: coached athlete, nothing sent",
        )
        return True

    # Customer suppression — don't send marketing emails to existing customers
    if seq.get("trigger") not in _POST_PURCHASE_TRIGGERS:
        customer = db.select_one(
            "gg_athletes",
            columns="plan_status",
            match={"email": enrollment["contact_email"]},
        )
        if customer and customer.get("plan_status") in (
            "delivered", "approved", "audit_passed",
        ):
            db.update("gg_sequence_enrollments", {
                "status": "completed",
                "completed_at": datetime.now(timezone.utc).isoformat(),
            }, {"id": enrollment["id"]})
            db.log_action(
                "sequence_suppressed", "enrollment", str(enrollment["id"]),
                f"Customer suppression: {enrollment['contact_email']} "
                f"has plan_status={customer['plan_status']}",
            )
            return True

    variant_key = enrollment["variant"]
    variant = seq["variants"].get(variant_key)
    if not variant:
        return False

    steps = variant["steps"]
    step_index = enrollment["current_step"]

    if step_index >= len(steps):
        # Sequence complete
        db.update("gg_sequence_enrollments", {
            "status": "completed",
            "completed_at": datetime.now(timezone.utc).isoformat(),
        }, {"id": enrollment["id"]})
        return True

    step = _resolve_step(steps[step_index], enrollment)
    brand = seq.get("brand", "gravelgod")

    # Freshness: a step whose copy only holds while its race is upcoming (or
    # has passed) is re-checked against the race's current date right before
    # it goes. A step that fails is not sent; the sequence moves on as if it
    # had been, and the audit log says why.
    # A step that requires a server-built token (the Endure link) is skipped
    # the same way when the token cannot be built for this lead.
    premise_failure = (_race_premise_failure(step, enrollment, brand)
                       or _step_requirement_failure(step, enrollment, brand))
    if premise_failure:
        db.log_action(
            "sequence_step_skipped", "enrollment", str(enrollment["id"]),
            f"{enrollment['sequence_id']} step {step_index} ({step['template']}) "
            f"not sent: {premise_failure}"[:500],
        )
        _advance(enrollment, steps, step_index, step)
        return True

    # One email per person per day (see _DAILY_CAP_HOURS).
    if seq.get("trigger") not in _DAILY_CAP_EXEMPT_TRIGGERS:
        last_sent = _last_send_within_cap(enrollment["contact_email"])
        if last_sent:
            resume_at = last_sent + timedelta(hours=_DAILY_CAP_HOURS)
            db.update("gg_sequence_enrollments", {
                "next_send_at": resume_at.isoformat(),
            }, {"id": enrollment["id"]})
            enrollment["next_send_at"] = resume_at.isoformat()
            db.log_action(
                "sequence_step_deferred", "enrollment", str(enrollment["id"]),
                f"{enrollment['sequence_id']} step {step_index} ({step['template']}) "
                f"held to {resume_at.isoformat()}: one email per day",
            )
            return True

    # Render subject with source_data substitutions
    subject = _render_subject(step["subject"], enrollment.get("source_data") or {})

    # Render email template, inject UTM tracking, and inject unsubscribe link
    html = _render_template(step["template"], enrollment, brand=brand)
    html = _inject_utm_params(
        html,
        sequence_id=enrollment["sequence_id"],
        variant=enrollment["variant"],
        step_index=step_index,
        brand=brand,
    )
    html = _inject_unsubscribe(html, enrollment["contact_email"], brand)

    # Send via Resend (in thread to avoid blocking event loop)
    if not RESEND_API_KEY:
        logger.warning("RESEND_API_KEY not set — skipping send for %s step %d",
                        enrollment["contact_email"], step_index)
        return False

    try:
        reply_token = secrets.token_hex(16)
        resend_id = await asyncio.to_thread(
            _send_email_sync,
            enrollment["contact_email"],
            subject,
            html,
            brand,
            reply_token,
        )
    except Exception as e:
        db.log_action(
            "sequence_send_error",
            "enrollment",
            str(enrollment["id"]),
            f"Resend error on step {step_index}: {e}",
        )
        return False

    # Record send
    from mission_control.services.lead_nurture import classify_question

    db.insert("gg_sequence_sends", {
        "enrollment_id": enrollment["id"],
        "step_index": step_index,
        "template": step["template"],
        "subject": subject,
        "resend_id": resend_id,
        "status": "sent",
        "reply_token": reply_token,
        "question_type": step.get("question_type") or classify_question(html),
    })

    _advance(enrollment, steps, step_index, step)
    return True


def _last_send_within_cap(email: str) -> datetime | None:
    """Latest email sent to this person inside the daily-cap window, or None.

    Looks across every sequence the person is enrolled in, so two sequences
    can't each send on the same day.
    """
    if not email:
        return None
    rows = db.select("gg_sequence_enrollments", columns="id",
                     match={"contact_email": email})
    ids = [r["id"] for r in rows if r.get("id")]
    if not ids:
        return None
    cutoff = datetime.now(timezone.utc) - timedelta(hours=_DAILY_CAP_HOURS)
    result = (db._table("gg_sequence_sends").select("sent_at")
              .in_("enrollment_id", ids).gte("sent_at", cutoff.isoformat())
              .execute())
    latest = None
    for row in result.data or []:
        raw = row.get("sent_at")
        if not raw:
            continue
        try:
            sent = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        except ValueError:
            continue
        if sent.tzinfo is None:
            sent = sent.replace(tzinfo=timezone.utc)
        if sent >= cutoff and (latest is None or sent > latest):
            latest = sent
    return latest


def _advance(enrollment: dict, steps: list[dict], step_index: int, step: dict) -> None:
    """Move an enrollment past step_index: schedule the next step, or
    complete the sequence after the last one."""
    next_step = step_index + 1
    now = datetime.now(timezone.utc)

    if next_step >= len(steps):
        # Sequence complete after this step
        db.update("gg_sequence_enrollments", {
            "current_step": next_step,
            "status": "completed",
            "completed_at": now.isoformat(),
            "next_send_at": None,
        }, {"id": enrollment["id"]})
    else:
        # Schedule next send.
        # delay_days is CUMULATIVE from enrollment (day 0, 3, 7 = gaps of 3, 4).
        # Delta = next step's delay minus current step's delay.
        # min 1 day gap to prevent same-day sends from config errors.
        # _step_delay_days() also resolves delay_from_completion_days steps
        # (plan_weeks*7 + N) — see that function for fallback semantics.
        source_data = enrollment.get("source_data") or {}
        next_delay = _step_delay_days(steps[next_step], source_data)
        current_delay = _step_delay_days(step, source_data)
        delta_days = next_delay - current_delay
        next_send = now + timedelta(days=max(delta_days, 1))

        db.update("gg_sequence_enrollments", {
            "current_step": next_step,
            "next_send_at": next_send.isoformat(),
        }, {"id": enrollment["id"]})


# Race premises a step may declare (`race_premise` on the step, next to its
# copy): "upcoming" when the copy only holds before the race (a countdown, a
# plan pitch), "passed" when it only holds after (a debrief, "did X happen?").
# A countdown step also states the weeks-out its copy names
# (`race_weeks_out`), which must still be within _WEEKS_OUT_TOLERANCE weeks
# of true. Steps without race_premise are not checked.
_RACE_PREMISES = ("upcoming", "passed")
_WEEKS_OUT_TOLERANCE = 1.0
# A published date this many days or more after the one the enrollment
# recorded is the race's next edition (the catalog rolled forward), not a
# postponement of the edition the email is about.
_NEXT_EDITION_DAYS = 300


def _previous_edition(race_date):
    """Same day one year earlier (Feb 29 -> Feb 28), as race_debrief infers."""
    try:
        return race_date.replace(year=race_date.year - 1)
    except ValueError:
        return race_date.replace(year=race_date.year - 1, day=28)


def _race_premise_failure(step: dict, enrollment: dict, brand: str,
                          today=None) -> str | None:
    """Why a step's race premise no longer holds, or None when it holds or
    the step declares none.

    The race's date is its CURRENT published date (the race-dates.json maps
    the countdown and debrief jobs enroll from), not the one recorded at
    enrollment, so a send that was delayed, or a race that moved, is caught.
    Default-safe: an unknown premise, or a date that cannot be found, fails.
    """
    premise = step.get("race_premise")
    if not premise:
        return None
    if premise not in _RACE_PREMISES:
        return f"unknown race_premise {premise!r}"
    from mission_control.services.race_countdown import parse_race_date, published_race_date

    source_data = enrollment.get("source_data") or {}
    today = today or datetime.now(timezone.utc).date()
    race_date, why = published_race_date(brand, source_data.get("race_slug"))
    if race_date is None:
        return f"race date unknown: {why}"

    if premise == "upcoming":
        if race_date <= today:
            return f"race date {race_date} is not in the future"
        weeks = step.get("race_weeks_out")
        if weeks is not None:
            if not _is_real_number(weeks):
                return f"race_weeks_out {weeks!r} is not a number"
            true_weeks = (race_date - today).days / 7
            if abs(true_weeks - weeks) > _WEEKS_OUT_TOLERANCE:
                return (f"copy says {weeks} weeks out, race is {true_weeks:.1f} "
                        f"weeks out ({race_date})")
        return None

    # premise == "passed"
    if race_date < today:
        return None
    # The published date can have rolled forward to the next edition. The
    # email still holds when it is about the previous one: the debrief job
    # dated it on that edition (date_inferred), or the date recorded at
    # enrollment has passed and the published one is a year on, not a
    # postponement.
    if str(source_data.get("date_inferred") or "").lower() == "true":
        if _previous_edition(race_date) < today:
            return None
    else:
        recorded = parse_race_date(source_data.get("race_date"))
        if (recorded and recorded < today
                and (race_date - recorded).days >= _NEXT_EDITION_DAYS):
            return None
    return f"race date {race_date} has not passed"


# A resubmitted season review re-sends its first email so the rider gets the
# poster they just corrected. Capped, because the form is public and the
# address is whatever was typed.
MAX_RESENDS = 3


async def resend_first_step(enrollment: dict, subject: str | None = None) -> bool:
    """Send step 0 of an enrollment again without moving the sequence on.

    Sends nothing when the enrollment is unsubscribed, paused or bounced, when
    step 0 has not gone out yet (the scheduled send will already carry the
    corrected answers), when MAX_RESENDS is used up, or when step 0's race
    premise no longer holds (see _race_premise_failure).
    """
    if enrollment.get("status") not in ("active", "completed"):
        return False
    seq = get_sequence(enrollment["sequence_id"])
    if (seq or {}).get("trigger") == "planner_result":
        return False  # only planner_result.deliver() can build one
    if (seq or {}).get("trigger") not in _RECEIPT_TRIGGERS and is_suppressed(enrollment.get("contact_email")):
        return False
    variant = (seq or {}).get("variants", {}).get(enrollment.get("variant"))
    if not variant or not variant.get("steps"):
        return False

    def _firsts() -> list[dict]:
        return [s for s in db.select("gg_sequence_sends", match={"enrollment_id": enrollment["id"]})
                if s.get("step_index") == 0]

    firsts = _firsts()
    if not firsts or len(firsts) > MAX_RESENDS:  # the original plus MAX_RESENDS corrections
        return False
    if not RESEND_API_KEY:
        return False

    step = _resolve_step(variant["steps"][0], enrollment)
    brand = seq.get("brand", "gravelgod")
    premise_failure = (_race_premise_failure(step, enrollment, brand)
                       or _step_requirement_failure(step, enrollment, brand))
    if premise_failure:
        db.log_action("sequence_step_skipped", "enrollment", str(enrollment["id"]),
                      f"{enrollment['sequence_id']} step 0 ({step['template']}) "
                      f"not resent: {premise_failure}"[:500])
        return False
    subject = subject or _render_subject(step["subject"], enrollment.get("source_data") or {})

    # Claim a slot before sending, then count. Every concurrent caller counts
    # at least every claim made before its own, so however many arrive at
    # once, no more than MAX_RESENDS of them get past this line.
    claim = db.insert("gg_sequence_sends", {
        "enrollment_id": enrollment["id"], "step_index": 0,
        "template": step["template"], "subject": subject, "status": "sending",
    })
    if len(_firsts()) > MAX_RESENDS + 1:
        db.delete("gg_sequence_sends", {"id": claim["id"]})
        return False

    # From here on the claim is removed unless the email went and the row
    # says so, so a failure never leaves a slot used or a phantom "send".
    done = False
    try:
        html = _render_template(step["template"], enrollment, brand=brand)
        html = _inject_utm_params(html, sequence_id=enrollment["sequence_id"],
                                  variant=enrollment["variant"], step_index=0, brand=brand)
        html = _inject_unsubscribe(html, enrollment["contact_email"], brand)
        reply_token = secrets.token_hex(16)
        resend_id = await asyncio.to_thread(
            _send_email_sync, enrollment["contact_email"], subject, html, brand, reply_token)

        from mission_control.services.lead_nurture import classify_question
        db.update("gg_sequence_sends", {
            "resend_id": resend_id,
            "status": "sent",
            "reply_token": reply_token,
            "question_type": step.get("question_type") or classify_question(html),
        }, {"id": claim["id"]})
        done = True
    except Exception as e:
        db.log_action("sequence_send_error", "enrollment", str(enrollment["id"]),
                      f"Resend error on resubmitted step 0: {e}")
        return False
    finally:
        if not done:
            try:
                db.delete("gg_sequence_sends", {"id": claim["id"]})
            except Exception:
                logger.exception("could not remove resend claim %s", claim.get("id"))
    return True


def _render_subject(subject: str, source_data: dict) -> str:
    """Replace {placeholders} in subject with source_data values."""
    for key, val in source_data.items():
        if val is not None:
            subject = subject.replace(f"{{{key}}}", str(val))
    # race_name is not guaranteed in source_data — never leak the placeholder
    # or produce "your your race" for subjects shaped "your {race_name}".
    subject = subject.replace("your {race_name}", "your race")
    return subject.replace("{race_name}", "your race")


_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def _race_facts(race_slug) -> dict:
    """Server-derived, verified race facts for race-aware templates.

    Templates may only state numbers that exist in race-data/<slug>.json
    (product-facts rule). Returns {} when the slug is missing, malformed,
    unknown, or the profile lacks distance + elevation — the template's
    {{#race_facts}} block then simply does not render. Values are escaped
    later with everything else in source_data.
    """
    slug = str(race_slug or "").strip().lower()
    if not slug or not _SLUG_RE.match(slug):
        return {}
    try:
        from mission_control.services.race_data import RACE_DATA_DIR
        path = RACE_DATA_DIR / f"{slug}.json"
        if not path.is_file():
            return {}
        race = json.loads(path.read_text()).get("race") or {}
    except Exception:
        return {}
    try:
        vitals = race.get("vitals") if isinstance(race, dict) else None
        if not isinstance(vitals, dict):
            return {}
        distance = vitals.get("distance_mi")
        elevation = vitals.get("elevation_ft")
        if not _is_real_number(distance) or not _is_real_number(elevation):
            return {}
        if distance <= 0 or elevation < 0:
            return {}
        rating = race.get("gravel_god_rating")
        terrain = vitals.get("terrain_types")
        facts = {
            "race_facts": "1",
            "race_distance_mi": f"{int(round(distance)):,}",
            "race_elevation_ft": f"{int(round(elevation)):,}",
            "race_location": str(vitals.get("location") or "")[:80],
            "race_terrain": str(terrain[0])[:60] if isinstance(terrain, list) and terrain else "",
            "race_when": str(vitals.get("date") or "")[:60],
        }
        score = rating.get("overall_score") if isinstance(rating, dict) else None
        if _is_real_number(score):
            facts["race_score"] = str(int(score))
        return facts
    except Exception:
        return {}


_RACE_FACT_KEYS = ("race_facts", "race_distance_mi", "race_elevation_ft",
                   "race_location", "race_terrain", "race_when", "race_score")

# Endure offer tokens: server-derived only, reserved like the race facts.
_ENDURE_TOKEN_KEYS = ("endure_plan_url", "endure_trial_terms")
_MAX_ENDURE_RACE_NAME = 120


def _gravel_race(slug: str) -> dict | None:
    """The Gravel God race-data profile's "race" object, or None."""
    try:
        from mission_control.services.race_data import RACE_DATA_DIR
        path = RACE_DATA_DIR / f"{slug}.json"
        if not path.is_file():
            return None
        race = json.loads(path.read_text()).get("race")
    except Exception:
        return None
    return race if isinstance(race, dict) else None


def _endure_number(value) -> str | None:
    """A positive race fact as a plain number: at most 2 decimals, no
    thousands separators, no trailing zeros ("200", "62.14")."""
    if not _is_real_number(value) or value <= 0:
        return None
    text = f"{round(float(value), 2):.2f}".rstrip("0").rstrip(".")
    return text or None


def _endure_plan_url(brand: str, race_slug, race_name, today=None) -> str | None:
    """Endure sign-up link that opens onboarding with the lead's race filled
    in (the kit emails' {endure_plan_url}), or None when there is none.

    None unless the brand has the offer (Gravel God, Roadie Labs, XC Ski Labs),
    the slug is canonical and the race has a name. Gravel God also
    needs the race's own race-data profile and a discipline Endure builds
    (gravel, mtb, road; bikepacking gets no link). The discipline follows the
    race page's rule (generate_neo_brutalist: rating, then vitals, else
    gravel). XC Ski Labs maps to discipline=xc_ski; Roadie Labs maps to road.
    race_date comes only from the published date and only when it is
    ahead and within two years; distance and climbing only from Gravel God
    race data. Every value is URL-encoded by urlencode; the template escapes
    the whole link again for the href.
    """
    from mission_control.services.endure_offer import (
        ENDURE_DISCIPLINES, ENDURE_KIT_CAMPAIGN, ENDURE_MAX_DAYS_AHEAD,
        ENDURE_SIGNUP_URL, ENDURE_UTM_SOURCES,
    )

    utm_source = ENDURE_UTM_SOURCES.get(brand)
    if not utm_source:
        return None
    slug = str(race_slug or "").strip().lower()
    if not slug or not _SLUG_RE.match(slug):
        return None
    name = " ".join(str(race_name or "").split())[:_MAX_ENDURE_RACE_NAME].strip()
    if not name:
        return None

    distance = elevation = None
    if brand == "gravelgod":
        race = _gravel_race(slug)
        if race is None:
            return None
        vitals = race.get("vitals") if isinstance(race.get("vitals"), dict) else {}
        rating = race.get("gravel_god_rating") if isinstance(race.get("gravel_god_rating"), dict) else {}
        raw = rating.get("discipline") or vitals.get("discipline") or "gravel"
        discipline = ENDURE_DISCIPLINES.get(str(raw).strip().lower())
        if not discipline:
            return None
        distance = _endure_number(vitals.get("distance_mi"))
        elevation = _endure_number(vitals.get("elevation_ft"))
    elif brand == "xcskilabs":
        discipline = "xc_ski"
    else:
        discipline = "road"

    params = {"race": slug, "race_name": name}
    from mission_control.services.race_countdown import published_race_date
    today = today or datetime.now(timezone.utc).date()
    race_date, _why = published_race_date(brand, slug)
    if race_date and today < race_date <= today + timedelta(days=ENDURE_MAX_DAYS_AHEAD):
        params["race_date"] = race_date.isoformat()
    if distance:
        params["distance_mi"] = distance
    if elevation:
        params["elevation_ft"] = elevation
    params.update({
        "discipline": discipline,
        "utm_source": utm_source,
        "utm_medium": "email",
        "utm_campaign": ENDURE_KIT_CAMPAIGN,
    })
    return f"{ENDURE_SIGNUP_URL}?{urllib.parse.urlencode(params)}"


def _endure_tokens(brand: str | None, source_data: dict) -> dict:
    from mission_control.services.endure_offer import ENDURE_TRIAL_TERMS
    tokens = {"endure_trial_terms": ENDURE_TRIAL_TERMS}
    url = _endure_plan_url(brand or "", source_data.get("race_slug"), source_data.get("race_name"))
    if url:
        tokens["endure_plan_url"] = url
    return tokens


# Server-built tokens a step may require (`requires` on the step). A step
# whose token cannot be built for this enrollment is not sent: the sequence
# moves on exactly as for a failed race premise, and the audit log says why.
_STEP_REQUIREMENTS = ("endure_plan_url",)


def _step_requirement_failure(step: dict, enrollment: dict, brand: str) -> str | None:
    need = step.get("requires")
    if not need:
        return None
    if need not in _STEP_REQUIREMENTS:
        return f"unknown requirement {need!r}"
    source_data = enrollment.get("source_data") or {}
    if not _endure_plan_url(brand, source_data.get("race_slug"), source_data.get("race_name")):
        return "no Endure plan link for this lead (race slug, race name, brand or discipline)"
    return None

# Server-derived pricing tokens for sequence copy — data/pricing.json is the
# only place these numbers live (docs/specs/goals-2027-funnel-spec.md D18).
# Reserved the same way race_facts are: popped from source_data before this
# runs, so a caller-supplied "price_12wk" can never override the real one.
# One token, the 4-weekly rate, on every brand (Matti, 2026-11-17): offer
# copy never states a total, payment count or per-race sum.
_PRICING_TOKEN_KEYS = ("plan_price",)


def _pricing_tokens() -> dict:
    return {"plan_price": PLAN_PRICE_LINE}


def _is_real_number(value) -> bool:
    import math
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value))


def _apply_conditionals(html: str, data: dict) -> str:
    """Mustache-style conditional blocks for optional personalization.

    {{#key}}...{{/key}}  kept only when data[key] is truthy
    {{^key}}...{{/key}}  kept only when data[key] is missing/empty

    Lets one template serve both known-race signups (race_profile /
    prep_kit captures carry race_name) and anonymous ones (exit_intent)
    — the friend-opener rule: talk about THEM when you know anything
    about them, and never leak an empty placeholder when you don't.

    Blocks may nest (e.g. {{^any_context}} wrapping {{^offseason}}/
    {{#offseason}} in welcome_value) — a single regex pass only resolves
    the outermost block and leaves inner tags raw inside its kept body,
    so this re-applies to a fixed point (repeats until a pass makes no
    further change) to resolve arbitrary nesting depth.
    """
    import re as _re

    def _repl(m):
        inverse, key, body = m.group(1) == "^", m.group(2), m.group(3)
        has = bool(data.get(key))
        return body if has != inverse else ""

    pattern = _re.compile(r"\{\{([#^])(\w+)\}\}(.*?)\{\{/\2\}\}", _re.S)
    prev = None
    while prev != html:
        prev = html
        html = pattern.sub(_repl, html)
    return html


def _render_template(template_name: str, enrollment: dict, brand: str | None = None) -> str:
    """Render a sequence email template.

    brand selects brand-scoped server tokens ({endure_plan_url}); when not
    given it is the enrollment's sequence's brand, and with neither the
    token is simply absent.
    """
    template_path = WEB_TEMPLATES_DIR / "emails" / "sequences" / f"{template_name}.html"

    if not template_path.exists():
        raise FileNotFoundError(f"Sequence email template '{template_name}' not found at {template_path}")

    html = template_path.read_text()

    # Replace placeholders with enrollment data
    source_data = dict(enrollment.get("source_data") or {})
    # race_slug lands in hrefs (/race/{race_slug}/...): keep it only when it
    # is a canonical slug, otherwise drop it so {{#race_slug}} blocks vanish.
    slug = str(source_data.get("race_slug") or "").strip().lower()
    if slug and _SLUG_RE.match(slug):
        source_data["race_slug"] = slug
    else:
        source_data.pop("race_slug", None)
    # Race facts are server-derived only: caller-supplied fact keys never win.
    for key in _RACE_FACT_KEYS:
        source_data.pop(key, None)
    source_data.update(_race_facts(source_data.get("race_slug")))
    # Pricing tokens are server-derived only, same rule as race facts —
    # data/pricing.json is the one place these numbers live (D18).
    for key in _PRICING_TOKEN_KEYS:
        source_data.pop(key, None)
    source_data.update(_pricing_tokens())
    # Endure offer tokens: server-built only, same rule again.
    for key in _ENDURE_TOKEN_KEYS:
        source_data.pop(key, None)
    if "endure_" in html:
        if brand is None:
            seq = get_sequence(enrollment.get("sequence_id") or "")
            brand = seq.get("brand", "gravelgod") if seq else None
        source_data.update(_endure_tokens(brand, source_data))
    html = _apply_conditionals(html, source_data)
    # Most templates open with a bare address ("Roberto —"). A missing name used
    # to fall through to the "there" fallback and render "there —", which reads
    # like a broken merge field. {greeting} carries the dash so the nameless case
    # degrades to "Hey —" instead. {first_name} keeps the old fallback for the
    # one template that addresses inline ("Hi {first_name},").
    _first = enrollment.get("contact_name", "").split()[0] if enrollment.get("contact_name") else ""

    # source_data is attacker-adjacent (it originates from the intake worker
    # payload), so it is applied FIRST and the identity fields overwrite it.
    # Otherwise a source_data key named "greeting" or "contact_email" would
    # silently redefine who the email is addressed to.
    # Every substituted value is DATA, not markup, and most of it originates
    # from page JS (race_name, wb_guide, viewed_races) which the intake worker
    # only length-truncates. Without escaping, a crafted race_name closes the
    # paragraph and injects arbitrary HTML — including an <a> to another domain
    # — into an email sent from our own sending domain. Escape on the way in.
    replacements = {}
    for key, val in source_data.items():
        if val is not None:
            replacements[f"{{{key}}}"] = html_escape(str(val), quote=True)
    replacements.update({
        "{contact_name}": html_escape(enrollment.get("contact_name", ""), quote=True),
        "{contact_email}": html_escape(enrollment.get("contact_email", ""), quote=True),
        "{first_name}": html_escape(_first or "there", quote=True),
        "{greeting}": html_escape(f"{_first} —" if _first else "Hey —", quote=True),
    })

    for placeholder, value in replacements.items():
        html = html.replace(placeholder, value)

    # race_name is not guaranteed in source_data — never leak the placeholder
    return html.replace("{race_name}", "your race")


_ENTRY_SURFACE_RE = re.compile(r"^[a-z_]{1,32}$")  # mirrors training-plans-form.js


def entry_surface_for_sequence(sequence_id: str) -> str:
    """Map a sequence id to the questionnaire's `src=` entry surface.

    The questionnaire (web/training-plans-form.js) stamps `entry_surface` on
    every GA4 event it sends but only accepts /^[a-z_]{1,32}$/, so the raw
    sequence id (`nurture_v1`, digits) would be rejected and email arrivals
    would read as 'external'. Strip brand prefix and version so all brands'
    nurture tracks share one surface: email_nurture, email_welcome,
    email_kit, email_countdown, email_debrief, email_winback, email_watch,
    email_purchase, email_quiz.
    """
    base = re.sub(r"_v\d+$", "", sequence_id or "")
    base = re.sub(r"^(road|xc)_", "", base)
    aliases = {
        "kit_delivery": "kit", "race_countdown_8": "countdown",
        "race_countdown_16": "countdown", "race_debrief": "debrief",
        "win_back": "winback", "race_watch": "watch",
        "post_purchase": "purchase", "race_specific": "quiz",
    }
    surface = "email_" + aliases.get(base, base or "other")
    surface = re.sub(r"[^a-z_]", "_", surface)[:32]
    return surface if _ENTRY_SURFACE_RE.match(surface) else "email_other"


def _inject_utm_params(
    html: str, sequence_id: str, variant: str, step_index: int,
    brand: str = "gravelgod",
) -> str:
    """Append UTM tracking params to all brand-site links in HTML.

    Questionnaire links additionally get `src=<entry surface>` (unless the
    template already set one) so the plan funnel attributes arrivals to
    email instead of 'external'. Fragments are preserved.
    """
    from mission_control.config import BRAND_SEQUENCE_SENDERS

    sender = BRAND_SEQUENCE_SENDERS.get(brand, BRAND_SEQUENCE_SENDERS["gravelgod"])
    utm = urllib.parse.urlencode({
        "utm_source": sender["utm_source"],
        "utm_medium": "email",
        "utm_campaign": sequence_id,
        "utm_content": f"{variant}_{step_index}",
    })
    surface = entry_surface_for_sequence(sequence_id)

    def _add_utm(match: re.Match) -> str:
        url = match.group(1)
        base, frag = (url.split("#", 1) + [""])[:2]
        params = utm
        parts = urllib.parse.urlsplit(base)
        is_questionnaire = parts.path.rstrip("/") == "/questionnaire"
        has_src = "src" in urllib.parse.parse_qs(parts.query, keep_blank_values=True)
        if is_questionnaire and not has_src:
            params = f"src={surface}&{utm}"
        sep = "&" if "?" in base else "?"
        return f'href="{base}{sep}{params}{"#" + frag if frag else ""}"'

    return re.sub(
        r'href="(https://(?:gravelgodcycling|roadielabs|xcskilabs)\.com[^"]*)"',
        _add_utm,
        html,
    )


def _send_email_sync(
    to_email: str, subject: str, html: str, brand: str = "gravelgod",
    reply_token: str = "", idempotency_key: str = "",
) -> str:
    """Send an email via Resend. Runs in a thread (called via asyncio.to_thread).

    Resend answers a repeat of the same idempotency_key and the same email
    within 24 hours with the first id, and sends nothing."""
    import resend
    from mission_control.config import BRAND_SEQUENCE_SENDERS

    if not resend.api_key:
        resend.api_key = RESEND_API_KEY

    sender = BRAND_SEQUENCE_SENDERS.get(brand, BRAND_SEQUENCE_SENDERS["gravelgod"])
    options = {"options": {"idempotency_key": idempotency_key}} if idempotency_key else {}
    result = resend.Emails.send({
        "from": f"{sender['from_name']} <{sender['from_email']}>",
        "reply_to": _tagged_reply_to(sender["reply_to"], reply_token),
        "to": [to_email],
        "subject": subject,
        "html": html,
    }, **options)
    return result.get("id", "")


def _tagged_reply_to(reply_to: str, token: str) -> str:
    """Add a Gmail plus-token for exact reply-to-send attribution."""
    if not token:
        return reply_to
    display_name, address = parseaddr(reply_to)
    if "@" not in address:
        return reply_to
    local, domain = address.rsplit("@", 1)
    if domain.casefold() not in {"gmail.com", "googlemail.com"}:
        return reply_to
    # Preserve any existing plus alias while adding our stable lead token.
    local = local.split("+", 1)[0]
    tagged = f"{local}+lead.{token}@{domain}"
    return formataddr((display_name, tagged)) if display_name else tagged


def _inject_unsubscribe(html: str, email: str, brand: str = "gravelgod") -> str:
    """Inject the unsubscribe link and the sender's postal address (CAN-SPAM)
    into email HTML before closing </body> or at end."""
    unsub_url = build_unsubscribe_url(email, brand)
    footer_name = BRAND_FOOTER_NAMES[brand]
    unsub_block = (
        '<div style="text-align:center;padding:16px 32px;font-family:\'Courier New\',monospace;'
        'font-size:11px;color:#8c7568;border-top:1px solid #d4c5b9">'
        f'<a href="{unsub_url}" style="color:#8c7568;text-decoration:underline">'
        'Unsubscribe</a> from future emails'
        f'<br>{footer_name} · {SENDER_POSTAL_ADDRESS}'
        '</div>'
    )

    if '</body>' in html:
        html = html.replace('</body>', f'{unsub_block}</body>')
    elif '</html>' in html:
        html = html.replace('</html>', f'{unsub_block}</html>')
    else:
        html += unsub_block

    return html


def record_event(resend_id: str, event_type: str) -> bool:
    """Record an email event (open, click, bounce) from Resend webhook."""
    send = db.select_one("gg_sequence_sends", match={"resend_id": resend_id})
    if not send:
        return False

    now = datetime.now(timezone.utc).isoformat()
    updates = {}

    if event_type == "email.opened" and not send.get("opened_at"):
        updates["opened_at"] = now
        updates["status"] = "opened"
    elif event_type == "email.clicked" and not send.get("clicked_at"):
        updates["clicked_at"] = now
        updates["status"] = "clicked"
    elif event_type == "email.bounced":
        updates["status"] = "bounced"
        # Pause enrollment on bounce
        enrollment = db.select_one(
            "gg_sequence_enrollments", match={"id": send["enrollment_id"]}
        )
        # An opt-out outlives a bounce: "paused" can be resumed.
        if enrollment and enrollment.get("status") != "unsubscribed":
            db.update("gg_sequence_enrollments", {"status": "paused"}, {"id": enrollment["id"]})
    elif event_type == "email.complained":
        updates["status"] = "complained"
        updates["complained_at"] = now
        enrollment = db.select_one(
            "gg_sequence_enrollments", match={"id": send["enrollment_id"]}
        )
        if enrollment:
            db.update(
                "gg_sequence_enrollments",
                {"status": "unsubscribed"},
                {"id": enrollment["id"]},
            )

    if updates:
        db.update("gg_sequence_sends", updates, {"id": send["id"]})
        return True

    return False


def get_sequence_stats(sequence_id: str) -> dict:
    """Get aggregate stats for a sequence."""
    enrollments = db.select("gg_sequence_enrollments", match={"sequence_id": sequence_id})

    def _is_completed(e: dict) -> bool:
        # A completed enrollment that later became the contact's unsubscribe
        # marker (see unsubscribe()) still completed its sequence.
        return e["status"] == "completed" or (
            e["status"] == "unsubscribed" and bool(e.get("completed_at")))

    total = len(enrollments)
    active = sum(1 for e in enrollments if e["status"] == "active")
    completed = sum(1 for e in enrollments if _is_completed(e))
    paused = sum(1 for e in enrollments if e["status"] == "paused")

    # Per-variant stats
    variant_stats = {}
    for e in enrollments:
        v = e["variant"]
        if v not in variant_stats:
            variant_stats[v] = {"total": 0, "completed": 0, "active": 0}
        variant_stats[v]["total"] += 1
        if _is_completed(e):
            variant_stats[v]["completed"] += 1
        elif e["status"] == "active":
            variant_stats[v]["active"] += 1

    # Send stats per variant — only fetch sends for this sequence's enrollments
    enrollment_ids = {e["id"] for e in enrollments}
    sends = []
    for eid in enrollment_ids:
        sends.extend(db.select("gg_sequence_sends", match={"enrollment_id": eid}))
    enrollment_map = {e["id"]: e for e in enrollments}

    for v in variant_stats:
        v_sends = [
            s for s in sends
            if s["enrollment_id"] in enrollment_map
            and enrollment_map[s["enrollment_id"]]["variant"] == v
        ]
        total_sends = len(v_sends)
        opens = sum(1 for s in v_sends if s.get("opened_at"))
        clicks = sum(1 for s in v_sends if s.get("clicked_at"))
        variant_stats[v]["sends"] = total_sends
        variant_stats[v]["opens"] = opens
        variant_stats[v]["clicks"] = clicks
        variant_stats[v]["open_rate"] = round(opens / total_sends * 100, 1) if total_sends else 0
        variant_stats[v]["click_rate"] = round(clicks / total_sends * 100, 1) if total_sends else 0

    return {
        "total": total,
        "active": active,
        "completed": completed,
        "paused": paused,
        "completion_rate": round(completed / total * 100, 1) if total else 0,
        "variants": variant_stats,
    }


def pause_enrollment(enrollment_id: str) -> bool:
    """Pause an active enrollment."""
    enrollment = db.select_one("gg_sequence_enrollments", match={"id": enrollment_id})
    if not enrollment or enrollment["status"] != "active":
        return False
    db.update("gg_sequence_enrollments", {"status": "paused"}, {"id": enrollment_id})
    db.log_action("sequence_paused", "enrollment", enrollment_id)
    return True


def resume_enrollment(enrollment_id: str) -> bool:
    """Resume a paused enrollment."""
    enrollment = db.select_one("gg_sequence_enrollments", match={"id": enrollment_id})
    if not enrollment or enrollment["status"] != "paused":
        return False

    # Recalculate next_send_at based on current step
    seq = get_sequence(enrollment["sequence_id"])
    if not seq:
        return False

    variant = seq["variants"].get(enrollment["variant"])
    if not variant:
        return False

    steps = variant["steps"]
    step_index = enrollment["current_step"]

    if step_index < len(steps):
        next_send = datetime.now(timezone.utc) + timedelta(hours=1)
        db.update("gg_sequence_enrollments", {
            "status": "active",
            "next_send_at": next_send.isoformat(),
        }, {"id": enrollment_id})
    else:
        db.update("gg_sequence_enrollments", {
            "status": "completed",
            "completed_at": datetime.now(timezone.utc).isoformat(),
        }, {"id": enrollment_id})

    db.log_action("sequence_resumed", "enrollment", enrollment_id)
    return True


def reset_enrollment(enrollment_id: str) -> bool:
    """Reset an enrollment back to step 0 and clear stale sends.

    Used to recover from sends recorded without an actual email delivery
    (e.g. RESEND_API_KEY was not set when the scheduler ran).
    """
    enrollment = db.select_one("gg_sequence_enrollments", match={"id": enrollment_id})
    if not enrollment:
        return False

    # Delete stale send records (no resend_id = never actually sent)
    stale_sends = db.select("gg_sequence_sends", match={"enrollment_id": enrollment_id})
    for send in stale_sends:
        if not send.get("resend_id"):
            db.delete("gg_sequence_sends", {"id": send["id"]})

    # Reset enrollment to step 0, active, send now
    db.update("gg_sequence_enrollments", {
        "current_step": 0,
        "status": "active",
        "completed_at": None,
        "next_send_at": datetime.now(timezone.utc).isoformat(),
    }, {"id": enrollment_id})

    db.log_action("enrollment_reset", "enrollment", enrollment_id,
                  f"Reset to step 0: {enrollment['contact_email']}")
    return True


# A contact whose rows are all transactional, with at least one receipt, has
# no marketing row to mark 'unsubscribed', and a receipt must not be
# cancelled. The opt-out then rides on their newest receipt as
# source_data["opted_out_at"], which the enroll-time guard honours too.
# (A plan-onboarding-only contact is left as before: see
# test_post_purchase_only_contact_is_not_marked.)
OPT_OUT_FLAG = "opted_out_at"


def _opted_out(email: str) -> bool:
    rows = db.select("gg_sequence_enrollments", match={"contact_email": email})
    return any(r.get("contact_email") == email and (r.get("source_data") or {}).get(OPT_OUT_FLAG)
               for r in rows)


def unsubscribe(email: str) -> int:
    """Unsubscribe a contact from all marketing sequences. Returns the
    number of enrollments changed.

    Active enrollments become 'unsubscribed'. If the contact has NO active
    enrollment (every sequence already completed or paused), one existing
    marketing enrollment is still marked 'unsubscribed' so the enroll-time
    guard (`status == unsubscribed`) keeps suppressing later lifecycle
    enrollments (countdown, debrief, win-back). Before this, a
    completed-only contact who clicked unsubscribe left no record and could
    be re-enrolled — while the page told them they were unsubscribed.
    """
    enrollments = db.select(
        "gg_sequence_enrollments",
        match={"contact_email": email},
    )
    count = 0
    for e in enrollments:
        if e["status"] != "active":
            continue
        if (get_sequence(e.get("sequence_id") or "") or {}).get("trigger") in _RECEIPT_TRIGGERS:
            continue  # a pending receipt still goes (see _RECEIPT_TRIGGERS)
        db.update("gg_sequence_enrollments", {"status": "unsubscribed"}, {"id": e["id"]})
        count += 1
    if count:
        db.log_action("sequence_unsubscribed", "contact", email, f"Paused {count} enrollments")
        return count
    if any(e.get("status") == "unsubscribed" or (e.get("source_data") or {}).get(OPT_OUT_FLAG)
           for e in enrollments):
        return 0  # already suppressed
    marketing = [
        e for e in enrollments
        if (get_sequence(e.get("sequence_id") or "") or {}).get("trigger")
        not in _POST_PURCHASE_TRIGGERS
    ]
    marketing.sort(key=lambda e: str(e.get("enrolled_at") or ""), reverse=True)
    if not marketing:
        receipts = [
            e for e in enrollments
            if (get_sequence(e.get("sequence_id") or "") or {}).get("trigger") in _RECEIPT_TRIGGERS
        ]
        if not receipts:
            return 0
        # Flag the newest receipt; its status, and so its send, are untouched.
        carrier = sorted(receipts, key=lambda e: str(e.get("enrolled_at") or ""), reverse=True)[0]
        flagged = {**(carrier.get("source_data") or {}),
                   OPT_OUT_FLAG: datetime.now(timezone.utc).isoformat()}
        db.update("gg_sequence_enrollments", {"source_data": flagged}, {"id": carrier["id"]})
        db.log_action(
            "sequence_unsubscribed", "contact", email,
            f"No marketing enrollment; flagged receipt {carrier.get('sequence_id')} "
            f"(status {carrier.get('status')}, unchanged) as the suppression record")
        return 1
    marker = marketing[0]
    db.update("gg_sequence_enrollments", {"status": "unsubscribed"}, {"id": marker["id"]})
    db.log_action(
        "sequence_unsubscribed", "contact", email,
        f"No active enrollment; marked {marker.get('sequence_id')} "
        f"(was {marker.get('status')}) as the suppression record")
    return 1

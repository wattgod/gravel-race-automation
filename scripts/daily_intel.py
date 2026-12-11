#!/usr/bin/env python3
"""Morning Intel — daily report for both brands.

Collects GA4, checkout health, Mission Control activity + errors, and
workflow statuses; renders the factual core deterministically; asks Claude
only for the subject hook, TOP LINE, and DO TODAY; emails
gravelgodcoaching@gmail.com; snapshots everything to data/intel-snapshots/ so
trends compound. Spec: docs/specs/daily-intel-report.md.

Every collector is fail-soft: a broken source becomes a BROKEN line in the
report — the email always sends (order-killer lesson: failures loud to the
coach, never silent).

Usage:
    python3 scripts/daily_intel.py                # collect + interpret + send + snapshot
    python3 scripts/daily_intel.py --dry-run      # everything except the send
    python3 scripts/daily_intel.py --no-llm       # skip interpretation (plain digest)

Env (see .github/workflows/daily-intel.yml):
    GA4_CREDENTIALS, GG_GA4_PROPERTY_ID, RL_GA4_PROPERTY_ID,
    SUPABASE_URL, SUPABASE_SERVICE_KEY, RESEND_API_KEY, ANTHROPIC_API_KEY,
    INTEL_MODEL (default claude-sonnet-5), INTEL_TO, CHECKOUT_WEBHOOK_URL
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SNAPSHOT_DIR = PROJECT_ROOT / "data" / "intel-snapshots"
DEFAULT_AEO_DIR = PROJECT_ROOT / "data" / "aeo"
AEO_DIR = DEFAULT_AEO_DIR
DEFAULT_SEO_DIR = PROJECT_ROOT / "data" / "seo"
SEO_DIR = DEFAULT_SEO_DIR

sys.path.insert(0, str(PROJECT_ROOT / "wordpress"))
from pricing import PLAN_PRICE_LINE, PRICE_PER_WEEK  # data/pricing.json (D18)

try:
    from scripts.monitoring_snapshot_history import load_snapshot, refresh_history, snapshot_names
except ImportError:
    from monitoring_snapshot_history import load_snapshot, refresh_history, snapshot_names

try:
    from dotenv import load_dotenv
    load_dotenv(PROJECT_ROOT / ".env")
except ImportError:
    pass

WEBHOOK = (os.environ.get("CHECKOUT_WEBHOOK_URL")
           or "https://athlete-custom-training-plan-pipeline-production.up.railway.app").rstrip("/")
INTEL_TO = os.environ.get("INTEL_TO", "gravelgodcoaching@gmail.com")
INTEL_MODEL = os.environ.get("INTEL_MODEL", "claude-sonnet-5")

BRANDS = {
    "gravelgod": {
        "label": "Gravel God",
        "origin": "https://gravelgodcycling.com",
        "property_env": "GG_GA4_PROPERTY_ID",
        "monitor_email": "checkout-monitor@gravelgodcycling.com",
    },
    "roadielabs": {
        "label": "Roadie Labs",
        "origin": "https://roadielabs.com",
        "property_env": "RL_GA4_PROPERTY_ID",
        "monitor_email": "checkout-monitor@roadielabs.com",
    },
    "xcski": {
        "label": "XC Ski Labs",
        "origin": "https://xcskilabs.com",
        "property_env": "XC_GA4_PROPERTY_ID",
        "monitor_email": "checkout-monitor@xcskilabs.com",
    },
}

# The deployed gravel form JS predates the tp_* rename — both generations
# fire in the wild, so each stage counts the union (Jul 2026 investigation:
# June was form_start 33 / form_submit 20 / purchase 2, invisible to tp_*-only queries).
# form_start/form_submit are ALSO GA4 Enhanced Measurement auto-events fired by
# every <form> on the site — chiefly the homepage race search (Sep 9 2026: 46 of
# 49 form_submit over 28d were on "/"; tp_form_submit 2 = begin_checkout 2).
# Counting them property-wide fabricates a "submits die before checkout" signal,
# so the legacy pair is scoped to the questionnaire page (same rule as
# funnel_report.py and the native funnel in mission_control/services/ga4.py).
# Questionnaire entry CTAs (data-cta values). Everything else on a race page
# that fires cta_click — rate-it anchor, coaching, prep kit, official site,
# tire guide — is not a plan-funnel step.
PLAN_CTA_NAMES = {"approved_custom_plan", "tpp_hero_build", "tpp_preview_build",
                  "tpp_footer_build", "hero_build", "pricing_build", "sticky_mobile",
                  "build_plan", "personalized_plan"}
LEGACY_FORM_EVENTS = ["form_start", "form_submit"]
LEGACY_FORM_PATH_PREFIX = "/questionnaire/"
FUNNEL_STAGES = {
    "cta_click": ["cta_click"],
    "form_start": ["form_start", "tp_form_start"],
    "form_submit": ["form_submit", "tp_form_submit"],
    "begin_checkout": ["begin_checkout"],
    "purchase": ["purchase"],
    "refund": ["refund"],
}
FUNNEL_EVENTS = [e for evs in FUNNEL_STAGES.values() for e in evs]

MEASUREMENT_EPOCHS = [
    {
        "date": "2026-07-26",
        "scope": "sessions",
        "label": (
            "consent geo-gate deployed (f52d2722): non-EEA analytics default granted; "
            "sessions before this date captured only opted-in visitors and are not comparable"
        ),
    },
]
CTA_CLICK_COVERAGE_DEPLOY_DATE = "2026-07-29"
if CTA_CLICK_COVERAGE_DEPLOY_DATE:
    MEASUREMENT_EPOCHS.append({
        "date": CTA_CLICK_COVERAGE_DEPLOY_DATE,
        "scope": "funnel",
        "label": (
            "cta_click coverage expanded to all plan-intent CTAs; "
            "top-of-funnel counts before this date are not comparable"
        ),
    })

MEASUREMENT_WARNING = (
    "⚠ measurement regime change {date} — comparison not like-for-like"
)


def measurement_epochs_in_window(
        start: str | date, end: str | date,
        epochs: list[dict] | None = None) -> list[dict]:
    """Return measurement epochs contained in the inclusive date window."""
    window_start = date.fromisoformat(start) if isinstance(start, str) else start
    window_end = date.fromisoformat(end) if isinstance(end, str) else end
    candidates = MEASUREMENT_EPOCHS if epochs is None else epochs
    return [
        epoch for epoch in candidates
        if window_start <= date.fromisoformat(epoch["date"]) <= window_end
    ]


def measurement_epochs_for_report(report_date: str) -> list[dict]:
    """Return epochs straddled by any comparison in a daily report."""
    current = date.fromisoformat(report_date)
    yesterday = current - timedelta(days=1)
    return measurement_epochs_in_window(current - timedelta(days=28), yesterday)


def _measurement_warnings(collected: dict, days: int) -> list[str]:
    """Render warnings for persisted epochs that affect a comparison window."""
    if not collected.get("date") or not collected.get("measurement_epochs"):
        return []
    report_date = date.fromisoformat(collected["date"])
    yesterday = report_date - timedelta(days=1)
    epochs = measurement_epochs_in_window(
        report_date - timedelta(days=days), yesterday,
        collected.get("measurement_epochs") or [],
    )
    return [MEASUREMENT_WARNING.format(date=epoch["date"]) for epoch in epochs]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, new_url):
        return None


def _http(url: str, data: dict | None = None, headers: dict | None = None,
          timeout: int = 25) -> tuple[int, str]:
    try:
        endpoint = urlsplit(url)
    except ValueError:
        return 0, "Invalid HTTPS provider URL."
    if (endpoint.scheme != "https" or not endpoint.hostname
            or endpoint.username is not None or endpoint.password is not None):
        return 0, "Invalid HTTPS provider URL."

    req = urllib.request.Request(
        url,
        data=json.dumps(data).encode() if data is not None else None,
        headers={"Content-Type": "application/json",
                 "User-Agent": "morning-intel/1.0 (gravel-race-automation)",
                 **(headers or {})},
        method="POST" if data is not None else "GET",
    )
    # These calls carry provider credentials that must stay on the first request.
    opener = urllib.request.build_opener(_NoRedirect())
    try:
        with opener.open(req, timeout=timeout) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as error:
        with error:
            if 300 <= error.code < 400:
                return error.code, "Provider redirected the request."
            return error.code, error.read(2048).decode("utf-8", "replace")[:500]
    except Exception as error:
        return 0, f"Provider request failed ({type(error).__name__})."


def _safe(fn):
    """Run a collector; on any exception return {'ok': False, 'error': ...}."""
    try:
        out = fn()
        out.setdefault("ok", True)
        return out
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"[:400]}


# ── Collectors ──────────────────────────────────────────────────────────

SOCIAL_SOURCE_ALIASES = {
    "x": {"x", "t.co", "twitter", "twitter.com", "x.com", "mobile.twitter.com"},
    "instagram": {"instagram", "ig", "l.instagram.com", "m.instagram.com", "instagram.com"},
    "substack_notes": {"substack_notes", "substack", "substack.com"},
    "other_social": {"facebook", "l.facebook.com", "m.facebook.com", "reddit", "reddit.com", "linkedin", "linkedin.com", "youtube", "youtube.com", "threads", "bluesky", "bsky.app"},
}
SOCIAL_KILL_GATE_PCT = 10.0


def summarize_social_sessions(sources_28d: dict[str, int], total_sessions_28d: int) -> dict:
    """Summarize 28-day social-driven sessions by canonical source & 10% kill gate."""
    by_source = {"x": 0, "instagram": 0, "substack_notes": 0, "other_social": 0}
    for raw_src, count in (sources_28d or {}).items():
        s = str(raw_src or "").strip().lower()
        n = int(count or 0)
        if n <= 0:
            continue
        for bucket, aliases in SOCIAL_SOURCE_ALIASES.items():
            if s in aliases or any(s.endswith("." + a) for a in aliases if "." in a):
                by_source[bucket] += n
                break
    social_total = sum(by_source.values())
    share_pct = round((social_total / total_sessions_28d) * 100, 2) if total_sessions_28d > 0 else 0.0
    return {
        "sessions_28d": social_total,
        "total_sessions_28d": int(total_sessions_28d),
        "share_pct": share_pct,
        "by_source": by_source,
        "kill_gate_pct": SOCIAL_KILL_GATE_PCT,
        "kill_gate_met": share_pct >= SOCIAL_KILL_GATE_PCT,
    }


def collect_endure_social_ga4() -> dict:
    """Collect 28-day GA4 social sessions for endurelabs.app when ENDURE_GA4_PROPERTY_ID is set."""
    prop = os.environ.get("ENDURE_GA4_PROPERTY_ID", "").strip()
    if not prop:
        return {"ok": False, "error": "ENDURE_GA4_PROPERTY_ID not set"}
    creds = os.environ.get("GA4_CREDENTIALS", str(PROJECT_ROOT / "ga4-credentials.json"))
    if not Path(creds).exists():
        return {"ok": False, "error": f"GA4 credentials not found at {creds}"}
    from google.analytics.data_v1beta import BetaAnalyticsDataClient
    from google.analytics.data_v1beta.types import DateRange, Dimension, Metric, RunReportRequest

    client = BetaAnalyticsDataClient.from_service_account_json(creds)
    y = (date.today() - timedelta(days=1)).isoformat()
    m_ago = (date.today() - timedelta(days=28)).isoformat()
    tot_resp = client.run_report(RunReportRequest(
        property=f"properties/{prop}",
        date_ranges=[DateRange(start_date=m_ago, end_date=y)],
        metrics=[Metric(name="sessions")],
    ))
    total_28d = int(tot_resp.rows[0].metric_values[0].value) if tot_resp.rows else 0
    src_resp = client.run_report(RunReportRequest(
        property=f"properties/{prop}",
        date_ranges=[DateRange(start_date=m_ago, end_date=y)],
        metrics=[Metric(name="sessions")],
        dimensions=[Dimension(name="sessionSource")],
        limit=100,
    ))
    sources = {r.dimension_values[0].value: int(r.metric_values[0].value) for r in src_resp.rows}
    out = summarize_social_sessions(sources, total_28d)
    out["ok"] = True
    return out


def collect_ga4(brand: str) -> dict:
    from google.analytics.data_v1beta import BetaAnalyticsDataClient
    from google.analytics.data_v1beta.types import (
        DateRange, Dimension, Filter, FilterExpression, FilterExpressionList,
        Metric, RunReportRequest, RunRealtimeReportRequest,
    )

    creds = os.environ.get("GA4_CREDENTIALS", str(PROJECT_ROOT / "ga4-credentials.json"))
    os.environ.setdefault("GOOGLE_APPLICATION_CREDENTIALS", creds)
    prop = os.environ.get(BRANDS[brand]["property_env"], "")
    if not prop and brand == "gravelgod":
        prop = os.environ.get("GA4_PROPERTY_ID", "")  # legacy .env name
    prop = prop.strip().removeprefix("properties/")  # .env stores the full resource name
    if not prop:
        return {"ok": False, "error": f"{BRANDS[brand]['property_env']} not set"}
    client = BetaAnalyticsDataClient()
    y = (date.today() - timedelta(days=1)).isoformat()
    week_ago = (date.today() - timedelta(days=7)).isoformat()  # 7 full days ending yesterday

    def run(metrics, dimensions=None, date_from=y, date_to=y, limit=100,
            dimension_filter=None):
        request_args = dict(
            property=f"properties/{prop}",
            date_ranges=[DateRange(start_date=date_from, end_date=date_to)],
            metrics=[Metric(name=m) for m in metrics],
            dimensions=[Dimension(name=d) for d in (dimensions or [])],
            limit=limit,
        )
        if dimension_filter is not None:
            request_args["dimension_filter"] = dimension_filter
        request = RunReportRequest(**request_args)
        # One retry on a transient GA4 Data API error (DeadlineExceeded,
        # ServiceUnavailable, ResourceExhausted): collect_ga4 makes ~15-20
        # sequential calls per brand, and any single one of these raising
        # mid-run previously lost the entire day's GA4 collection for that
        # brand (2026-11-13: gravelgod + roadielabs both blanked by one 504).
        # A real bug (bad request, missing dimension) still raises on the
        # first try, unchanged.
        try:
            return client.run_report(request)
        except Exception as e:
            if any(s in type(e).__name__ for s in
                   ("Deadline", "Unavailable", "ResourceExhausted", "InternalServerError")):
                time.sleep(2)
                return client.run_report(request)
            raise

    # Two event queries per window: custom events property-wide, and the
    # legacy Enhanced-Measurement pair restricted to the questionnaire page.
    custom_events = sorted(set(FUNNEL_EVENTS) - set(LEGACY_FORM_EVENTS))
    event_filter = FilterExpression(filter=Filter(
        field_name="eventName",
        in_list_filter=Filter.InListFilter(values=custom_events),
    ))
    legacy_filter = FilterExpression(and_group=FilterExpressionList(expressions=[
        FilterExpression(filter=Filter(
            field_name="eventName",
            in_list_filter=Filter.InListFilter(values=sorted(LEGACY_FORM_EVENTS)),
        )),
        FilterExpression(filter=Filter(
            field_name="pagePath",
            string_filter=Filter.StringFilter(
                value=LEGACY_FORM_PATH_PREFIX,
                match_type=Filter.StringFilter.MatchType.BEGINS_WITH,
            ),
        )),
    ]))

    def event_counts(date_from, date_to):
        counts = {}
        for dim_filter in (event_filter, legacy_filter):
            report = run(["eventCount"], ["eventName"], date_from=date_from,
                         date_to=date_to, dimension_filter=dim_filter)
            for r in report.rows:
                name = r.dimension_values[0].value
                counts[name] = counts.get(name, 0) + int(r.metric_values[0].value)
        return counts

    totals = run(["sessions", "totalUsers", "screenPageViews"])
    t = totals.rows[0].metric_values if totals.rows else None
    week = run(["sessions"], date_from=week_ago, date_to=y)
    week_sessions = int(week.rows[0].metric_values[0].value) if week.rows else 0

    # GA4 completeness guard. This job runs at 12:00 UTC; GA4 often has not
    # finished processing yesterday's late hours yet, so "yesterday" reads as
    # a collapse (Aug 31: 9 sessions, Sep 11: 6 sessions — both revised to
    # ~120 within hours). If the hourly rows stop before 21:00 property time
    # the day is PROVISIONAL: completeness unknown. Hourly rows alone cannot
    # separate late processing from an outage, so a realtime probe is
    # attached: active users in the last 30 minutes means the tag is live and
    # late processing is the likely cause; zero means investigate. The next
    # run re-reads the same date (see `revisions`) so the figure is closed.
    yesterday_last_hour = None
    yesterday_provisional = None
    try:
        hours = run(["sessions"], ["dateHour"], limit=48)
        populated = []
        for r in hours.rows:
            try:
                if int(r.metric_values[0].value) > 0:
                    populated.append(int(r.dimension_values[0].value[-2:]))
            except (TypeError, ValueError):
                continue
        yesterday_last_hour = max(populated) if populated else None
        yesterday_provisional = yesterday_last_hour is None or yesterday_last_hour < 21
    except Exception as e:  # never let the guard discard the rest of GA4
        hourly_error = f"{type(e).__name__}: {e}"
    else:
        hourly_error = None
    realtime_active_users = None
    if yesterday_provisional:
        try:
            rt = client.run_realtime_report(RunRealtimeReportRequest(
                property=f"properties/{prop}", metrics=[Metric(name="activeUsers")]))
            realtime_active_users = int(rt.rows[0].metric_values[0].value) if rt.rows else 0
        except Exception:
            realtime_active_users = None
    # The day before yesterday, re-read: closes yesterday's provisional figure
    # in the next report (rendered as a revision when it moved).
    d2 = (date.fromisoformat(y) - timedelta(days=1)).isoformat()  # same clock as y
    try:
        d2_report = run(["sessions"], date_from=d2, date_to=d2)
        sessions_d2 = int(d2_report.rows[0].metric_values[0].value) if d2_report.rows else 0
    except Exception:
        sessions_d2 = None

    ev = event_counts(y, y)

    pages = run(["screenPageViews"], ["pagePath"], limit=8)
    top_pages = [{"path": r.dimension_values[0].value,
                  "views": int(r.metric_values[0].value)} for r in pages.rows]

    # 28-day event totals for measurement context. They remain independent
    # aggregates and cannot identify a causal bottleneck.
    m_ago = (date.today() - timedelta(days=28)).isoformat()
    agg = run(["sessions"], date_from=m_ago, date_to=y)
    sessions_28d = int(agg.rows[0].metric_values[0].value) if agg.rows else 0
    ev28d = event_counts(m_ago, y)
    funnel_28d = {stage: sum(ev28d.get(e, 0) for e in evs)
                  for stage, evs in FUNNEL_STAGES.items()}

    channels = run(["sessions"], ["sessionDefaultChannelGroup"], limit=8)
    channel_mix = {r.dimension_values[0].value: int(r.metric_values[0].value)
                   for r in channels.rows}

    try:
        src_28d_resp = run(["sessions"], ["sessionSource"], date_from=m_ago, date_to=y, limit=100)
        sources_28d = {r.dimension_values[0].value: int(r.metric_values[0].value)
                       for r in src_28d_resp.rows}
        social_28d = summarize_social_sessions(sources_28d, sessions_28d)
    except Exception:
        social_28d = summarize_social_sessions({}, sessions_28d)

    landing = run(["sessions"], ["landingPagePlusQueryString"], limit=6)
    top_landing = [{"path": r.dimension_values[0].value.split("?")[0],
                    "sessions": int(r.metric_values[0].value)} for r in landing.rows]

    # Plan funnel on the dimensions registered 2026-09-11 (unique users). This
    # replaces cta_click-as-a-stage: cta_click fires for every tracked link on
    # a race page, so "164 clicks → 13 starts" was never one funnel step.
    def plan_funnel(date_from, date_to):
        EXACT = Filter.StringFilter.MatchType.EXACT
        BEGINS = Filter.StringFilter.MatchType.BEGINS_WITH

        def f_eq(field, value):
            return FilterExpression(filter=Filter(
                field_name=field, string_filter=Filter.StringFilter(value=value, match_type=EXACT)))

        def f_and(*exprs):
            return FilterExpression(and_group=FilterExpressionList(expressions=list(exprs)))

        # tp_page_view also fires on /products/training-plans/ (training-plans.js);
        # only the questionnaire page counts as an arrival.
        on_questionnaire = FilterExpression(filter=Filter(
            field_name="pagePath", string_filter=Filter.StringFilter(
                value=LEGACY_FORM_PATH_PREFIX, match_type=BEGINS)))

        def users_by(dim, expr):
            report = run(["totalUsers"], [dim], date_from=date_from, date_to=date_to,
                         limit=50, dimension_filter=expr)
            return {r.dimension_values[0].value: int(r.metric_values[0].value) for r in report.rows}

        def users(expr):
            report = run(["totalUsers"], [], date_from=date_from, date_to=date_to,
                         dimension_filter=expr)
            return int(report.rows[0].metric_values[0].value) if report.rows else 0

        by_cta = users_by("customEvent:cta_name", f_eq("eventName", "cta_click"))
        # One count of unique users across ALL plan CTA names (a user who
        # clicked two of them is one person, not two).
        plan_cta_users = users(f_and(f_eq("eventName", "cta_click"), FilterExpression(filter=Filter(
            field_name="customEvent:cta_name",
            in_list_filter=Filter.InListFilter(values=sorted(PLAN_CTA_NAMES))))))
        offer_seen = users_by("customEvent:section_name",
                              f_eq("eventName", "race_section_view")).get("custom-plan", 0)
        q_view = f_and(f_eq("eventName", "tp_page_view"), on_questionnaire)
        return {
            "race_offer_seen_users": offer_seen,
            "plan_cta_users": plan_cta_users,
            "cta_unlabelled_users": sum(v for k, v in by_cta.items() if k in ("", "(not set)")),
            "questionnaire_users_by_surface": users_by("customEvent:entry_surface", q_view),
            "questionnaire_users": users(q_view),
            "form_start_users": users(f_eq("eventName", "tp_form_start")),
            "form_submit_users": users(f_eq("eventName", "tp_form_submit")),
            "checkout_users": users(f_eq("eventName", "begin_checkout")),
            "plan_purchase_users": users(f_and(f_eq("eventName", "purchase"),
                                               f_eq("itemCategory", "training_plan"))),
        }

    plan = {"available": False, "error": None}
    if brand == "gravelgod":
        try:
            plan = {"available": True, "error": None,
                    "yesterday": plan_funnel(y, y), "28d": plan_funnel(m_ago, y)}
        except Exception as e:  # dims not registered / API change: never sink the collector
            plan = {"available": False, "error": f"{type(e).__name__}: {str(e)[:160]}"}

    return {
        "sessions": int(t[0].value) if t else 0,
        "users": int(t[1].value) if t else 0,
        "pageviews": int(t[2].value) if t else 0,
        "sessions_7d_avg": round(week_sessions / 7, 1),
        "yesterday_last_hour": yesterday_last_hour,
        "yesterday_provisional": yesterday_provisional,
        "hourly_error": hourly_error,
        "realtime_active_users": realtime_active_users,
        "sessions_d2": sessions_d2,
        "sessions_d2_date": d2,
        "funnel": {stage: sum(ev.get(e, 0) for e in evs)
                   for stage, evs in FUNNEL_STAGES.items()},
        "top_pages": top_pages,
        "channel_mix": channel_mix,
        "top_landing": top_landing,
        "sessions_28d": sessions_28d,
        "funnel_28d": funnel_28d,
        "social_28d": social_28d,
        "plan_funnel": plan,
    }


def collect_checkout(brand: str) -> dict:
    code, _ = _http(f"{WEBHOOK}/health")
    health_ok = code == 200
    race_date = (date.today() + timedelta(weeks=12)).isoformat()
    ccode, body = _http(f"{WEBHOOK}/api/create-checkout", data={
        "email": BRANDS[brand]["monitor_email"],
        "name": "Morning Intel Probe",
        "races": [{"priority": "A", "name": "Synthetic Monitor Race",
                   "date": race_date}],
    }, headers={"Origin": BRANDS[brand]["origin"]})
    stripe_ok = ccode == 200 and "checkout.stripe.com" in body
    # A 400 from the brand gate (training_plan_generation_enabled: false in
    # brands.yaml) is an intentional product state, not breakage — keep probing
    # so monitoring flips back on its own if the gate ever opens.
    if ccode == 400 and "does not support training-plan generation" in body:
        return {"health_ok": health_ok, "stripe_checkout_ok": True,
                "ok": health_ok, "plans_gated": True,
                "error": "" if health_ok else f"health={code}"}
    return {"health_ok": health_ok, "stripe_checkout_ok": stripe_ok,
            "ok": health_ok and stripe_ok,
            "error": "" if (health_ok and stripe_ok) else f"health={code} checkout={ccode}"}


def collect_commerce_ledger() -> dict:
    """Local processing records from /api/intel-stats (Railway volume logs).

    These records expose processing attempts and failures for operations. They
    are not provider payment receipts or proof of customer fulfillment.
    """
    secret = os.environ.get("CRON_SECRET", "")
    if not secret:
        return {"ok": False, "error": "CRON_SECRET not set"}
    code, body = _http(f"{WEBHOOK}/api/intel-stats",
                       headers={"X-Cron-Secret": secret})
    if code != 200:
        return {"ok": False, "error": f"intel-stats HTTP {code}: {body[:120]}"}
    return json.loads(body)


def compute_constraint(ga4_gravel: dict) -> dict:
    """Describe why aggregate GA4 totals cannot identify a causal bottleneck."""
    if not ga4_gravel.get("ok"):
        return {"ok": False, "error": "no GA4 data"}
    s28 = ga4_gravel.get("sessions_28d") or 0
    totals = ga4_gravel.get("funnel_28d") or {}
    out = {
        "ok": True,
        "assessment": "data_insufficient",
        "reason": "independent event totals do not establish a causal bottleneck",
        "sessions_28d": s28,
        "event_totals_28d": {
            stage: int(totals.get(stage, 0) or 0)
            for stage in FUNNEL_STAGES
        },
    }
    plan = ga4_gravel.get("plan_funnel") or {}
    if plan.get("available") and isinstance(plan.get("28d"), dict):
        # Unique users through named steps is a real readout; still no
        # causal claim, and no rates on small counts.
        out["assessment"] = "plan_funnel"
        out["reason"] = ("unique users through the named plan steps (28d); "
                         "counts, not rates — n is small")
        out["plan_funnel_28d"] = plan["28d"]
    return out


# A coached athlete's season review, a leaving athlete's exit survey
# (/coaching/exit/) and a plan buyer's race debrief (/race-debrief/) are not
# leads, and this snapshot is committed to a public repo: they must never
# count as a new lead or be named as a hot one.
NOT_LEAD_SEQUENCES = frozenset({"athlete_review_v1", "athlete_exit_v1",
                                "road_athlete_exit_v1", "xc_athlete_exit_v1",
                                "plan_debrief_v1", "road_plan_debrief_v1"})


def collect_mission_control() -> dict:
    sys.path.insert(0, str(PROJECT_ROOT))
    from mission_control import supabase_client as db

    cutoff = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()

    def recent(rows, field="created_at"):
        return [r for r in rows if (r.get(field) or "") >= cutoff]

    # Every capped select below MUST be newest-first. db.select() defaults to
    # ascending, so `order=..., limit=1000` returned the OLDEST 1000 rows —
    # once gg_sequence_sends passed 1000 rows (2026-08-26) every send in the
    # 24h window fell outside the page and the report read "0 emails sent"
    # for a pipeline that was sending daily.
    enrollments = [e for e in db.select("gg_sequence_enrollments",
                                        columns="sequence_id,source,source_data,enrolled_at,status",
                                        order="enrolled_at", order_desc=True, limit=1000)
                   if e.get("sequence_id") not in NOT_LEAD_SEQUENCES]
    new_enr = recent(enrollments, field="enrolled_at")
    by_brand = {"gravelgod": 0, "roadielabs": 0}
    countdown = 0
    for e in new_enr:
        sd = e.get("source_data") or {}
        by_brand[sd.get("brand", "gravelgod")] = by_brand.get(sd.get("brand", "gravelgod"), 0) + 1
        if "countdown" in (e.get("sequence_id") or ""):
            countdown += 1

    sends = db.select("gg_sequence_sends",
                      columns="template,status,sent_at,opened_at,clicked_at",
                      order="sent_at", order_desc=True, limit=1000)
    new_sends = recent(sends, field="sent_at")
    opened = sum(1 for s in sends if (s.get("opened_at") or "") >= cutoff)
    clicked = sum(1 for s in sends if (s.get("clicked_at") or "") >= cutoff)
    bounced = sum(1 for s in new_sends if s.get("status") == "bounced")

    audit = db.get_audit_log(limit=200)
    errors = [
        {"action": a.get("action"), "details": (a.get("details") or "")[:160]}
        for a in recent(audit)
        if "error" in (a.get("action") or "").lower()
           or "fail" in (a.get("action") or "").lower()
    ]

    # Hot leads: recent enrollments with race context + engagement, so the
    # report can NAME people instead of counting them. Cap 8.
    two_weeks = (datetime.now(timezone.utc) - timedelta(days=14)).isoformat()
    recent_enr = [e for e in enrollments if (e.get("enrolled_at") or "") >= two_weeks]
    recent_ids = {e.get("id") for e in db.select(
        "gg_sequence_enrollments", columns="id,contact_email,enrolled_at",
        order="enrolled_at", order_desc=True, limit=1000) if (e.get("enrolled_at") or "") >= two_weeks}
    id_sends = [x for x in db.select(
        "gg_sequence_sends", columns="enrollment_id,sent_at,opened_at,clicked_at,template",
        order="sent_at", order_desc=True, limit=1000) if x.get("enrollment_id") in recent_ids]
    eng = {}
    for x in id_sends:
        d = eng.setdefault(x["enrollment_id"], {"opens": 0, "clicks": 0, "last_template": None})
        if x.get("opened_at"): d["opens"] += 1
        if x.get("clicked_at"): d["clicks"] += 1
        d["last_template"] = x.get("template")
    full_enr = [e for e in db.select("gg_sequence_enrollments",
                                     columns="id,contact_email,contact_name,sequence_id,current_step,status,enrolled_at,source_data",
                                     order="enrolled_at", order_desc=True, limit=1000)
                if e.get("sequence_id") not in NOT_LEAD_SEQUENCES]
    hot_leads = []
    seen_emails = set()
    for e in sorted(full_enr, key=lambda x: x.get("enrolled_at") or "", reverse=True):
        if (e.get("enrolled_at") or "") < two_weeks or e["contact_email"] in seen_emails:
            continue
        seen_emails.add(e["contact_email"])
        sd = e.get("source_data") or {}
        g = eng.get(e.get("id"), {})
        hot_leads.append({
            "email": e["contact_email"], "name": e.get("contact_name") or "",
            "race": sd.get("race_name") or "(no race given)",
            "brand": sd.get("brand", "gravelgod"),
            "sequence": e.get("sequence_id"), "step": e.get("current_step"),
            "status": e.get("status"),
            "opens": g.get("opens", 0), "clicks": g.get("clicks", 0),
        })
        if len(hot_leads) >= 8:
            break

    return {
        "hot_leads_14d": hot_leads,
        "new_leads_24h": len(new_enr),
        "leads_by_brand": by_brand,
        "countdown_enrollments": countdown,
        "emails_sent_24h": len(new_sends),
        "opens_24h": opened, "clicks_24h": clicked, "bounces_24h": bounced,
        "errors_24h": errors[:10],
    }


def collect_social() -> dict:
    """Social engine status: yesterday's queue + published state. Platform
    metrics (impressions/engagement) join here in Phase 3 when accounts
    exist; social-driven SESSIONS already arrive via ga4.channel_mix."""
    qdir = PROJECT_ROOT / "data" / "social-queue"
    y = (date.today() - timedelta(days=1)).isoformat()
    t = date.today().isoformat()
    out = {"accounts_live": False,  # flip when X/IG/Notes publishing ships
           "queued_today": 0, "queued_yesterday": 0, "posts": []}
    for label, day in (("queued_today", t), ("queued_yesterday", y)):
        f = qdir / f"{day}.json"
        if f.exists():
            q = json.loads(f.read_text())
            out[label] = len(q)
            if label == "queued_today":
                out["posts"] = [{"brand": x["brand"], "race": x["race"],
                                 "kind": x["kind"]} for x in q[:10]]
    return out


HEALTH_WORKFLOWS = [("wattgod/gravel-race-automation", "link-check.yml"),
                    ("wattgod/road-race-automation", "link-check.yml"),
                    ("wattgod/road-race-automation", "checkout-monitor.yml"),
                    ("wattgod/gravel-race-automation", "regression-tests.yml"),
                    ("wattgod/gravel-race-automation", "aeo-weekly.yml"),
                    ("wattgod/gravel-race-automation", "seo-weekly.yml")]


def _age_hours(iso: str | None) -> float | None:
    if not iso:
        return None
    try:
        when = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return None
    return round((datetime.now(timezone.utc) - when).total_seconds() / 3600, 1)


def summarize_workflow_runs(runs: list[dict]) -> dict:
    """Newest run of ANY trigger, its age, and the last green run in the window.

    `latest` (a bare conclusion string) is kept for every existing consumer;
    the detail lets the report say "failure, scheduled run 3 days ago; last
    green 2026-09-11 (dispatch)" instead of just "failure" — the Sep 11
    console called link-check "chronic" while a dispatched run had been green
    for hours.
    """
    runs = [r for r in runs if isinstance(r, dict)]
    if not runs:
        return {"conclusion": "never-run"}
    newest = runs[0]
    green = next((r for r in runs if r.get("conclusion") == "success"), None)
    return {
        "conclusion": newest.get("conclusion") or "in-progress",
        "event": newest.get("event"),
        "updated_at": newest.get("updatedAt"),
        "age_hours": _age_hours(newest.get("updatedAt")),
        "last_success_at": green.get("updatedAt") if green else None,
        "last_success_event": green.get("event") if green else None,
    }


def collect_workflows() -> dict:
    """Latest conclusions of the health workflows (needs GITHUB_TOKEN or gh auth)."""
    import subprocess
    out = {}
    detail = {}
    for repo, wf in HEALTH_WORKFLOWS:
        key = f"{repo.split('/')[1]}/{wf}"
        try:
            r = subprocess.run(
                ["gh", "run", "list", "--repo", repo, "--workflow", wf,
                 "--limit", "8", "--json", "conclusion,updatedAt,event"],
                capture_output=True, text=True, timeout=30)
            summary = summarize_workflow_runs(json.loads(r.stdout or "[]"))
            out[key] = summary["conclusion"]
            detail[key] = summary
        except Exception as e:
            out[key] = f"unknown ({type(e).__name__})"
            detail[key] = {"conclusion": out[key]}
    return {"latest": out, "runs": detail}


REPO_SLUGS = ["wattgod/gravel-race-automation", "wattgod/road-race-automation"]
AUTO_PR_MARKERS = ("auto-authored by nightly-executor", "auto-authored by morning-intel-triage")


def collect_since_yesterday() -> dict:
    """What actually changed in the last 24h: merged PRs, closed issues, runs,
    plus the review queue of agent-authored draft PRs waiting on Matti.

    The narrator reads this BEFORE recommending anything, so DO TODAY cannot
    ask for work that landed yesterday (Sep 11: two of three items were
    already done) and the review queue becomes the to-do list.
    """
    import subprocess
    cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
    cutoff_iso = cutoff.isoformat()
    since_day = (cutoff - timedelta(days=1)).date().isoformat()

    def gh_json(args, timeout=30):
        r = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=timeout)
        if r.returncode != 0:
            raise RuntimeError(f"gh {' '.join(args[:2])} failed: {(r.stderr or '').strip()[:160]}")
        return json.loads(r.stdout or "[]")

    merged, closed, review_queue, runs = [], [], [], []
    for repo in REPO_SLUGS:
        short = repo.split("/")[1]
        for pr in gh_json(["pr", "list", "--repo", repo, "--state", "merged",
                           "--search", f"merged:>={since_day}", "--limit", "30",
                           "--json", "number,title,mergedAt,author"]):
            if (pr.get("mergedAt") or "") >= cutoff_iso:
                merged.append({"repo": short, "number": pr["number"], "title": pr["title"],
                               "merged_at": pr["mergedAt"]})
        for issue in gh_json(["issue", "list", "--repo", repo, "--state", "closed",
                              "--search", f"closed:>={since_day}", "--limit", "30",
                              "--json", "number,title,closedAt"]):
            if (issue.get("closedAt") or "") >= cutoff_iso:
                closed.append({"repo": short, "number": issue["number"], "title": issue["title"],
                               "closed_at": issue["closedAt"]})
        for pr in gh_json(["pr", "list", "--repo", repo, "--state", "open", "--limit", "50",
                           "--json", "number,title,isDraft,createdAt,body,headRefName"]):
            body = pr.get("body") or ""
            agent = next((m.split("by ")[-1] for m in AUTO_PR_MARKERS if m in body), None)
            if agent or str(pr.get("headRefName", "")).startswith(("exec/", "intel/")):
                age_h = _age_hours(pr.get("createdAt"))
                review_queue.append({
                    "repo": short, "number": pr["number"], "title": pr["title"],
                    "agent": agent or "agent", "draft": bool(pr.get("isDraft")),
                    "age_days": round(age_h / 24, 1) if age_h is not None else None,
                })
        for run in gh_json(["run", "list", "--repo", repo, "--limit", "40",
                            "--json", "name,conclusion,updatedAt,event"]):
            if (run.get("updatedAt") or "") >= cutoff_iso and run.get("conclusion"):
                runs.append({"repo": short, "name": run["name"], "conclusion": run["conclusion"],
                             "event": run.get("event")})
    review_queue.sort(key=lambda x: -(x["age_days"] or 0))
    run_summary = {}
    for run in runs:
        key = f"{run['repo']}/{run['name']}"
        run_summary.setdefault(key, {"success": 0, "failure": 0, "other": 0})
        bucket = run["conclusion"] if run["conclusion"] in ("success", "failure") else "other"
        run_summary[key][bucket] += 1
    return {"merged_prs": merged, "closed_issues": closed,
            "review_queue": review_queue, "runs_24h": run_summary}


AEO_BRANDS = {
    "gravelgod": "Gravel God",
    "roadie": "Roadie Labs",
    "xcski": "XC Ski Labs",
}


def _aeo_total_days(brand: dict, bucket: str) -> int:
    return sum(
        int(day.get(bucket, 0) or 0)
        for day in ((brand.get("logs") or {}).get("days") or {}).values()
        if isinstance(day, dict)
    )


def _aeo_ga4_total(brand: dict) -> int | None:
    ga4 = brand.get("ga4") or {}
    if ga4.get("status") != "ok":
        return None
    return sum(int(value or 0) for value in (ga4.get("current_window") or {}).values())


def _aeo_delta(current: int | None, prior: int | None) -> int | None:
    if current is None or prior is None:
        return None
    return current - prior


def _aeo_delta_text(delta: int | None) -> str:
    if delta is None:
        return "baseline — no prior artifact"
    if delta > 0:
        return f"+{delta} WoW"
    if delta < 0:
        return f"{delta} WoW"
    return "0 WoW"


def _load_aeo_artifact(path: Path, history_commit: str | None) -> dict:
    try:
        artifact = load_snapshot(path, history_commit)
    except Exception as exc:
        raise ValueError(f"{type(exc).__name__}: {exc}") from exc
    try:
        from scripts.aeo_weekly import validate_artifact
    except ImportError:
        from aeo_weekly import validate_artifact
    errors = validate_artifact(artifact, path=path)
    if errors:
        raise ValueError("; ".join(errors))
    return artifact


def _collect_aeo(today: date | None = None) -> dict:
    """Implementation for collect_aeo; the public collector is fully fail-soft."""
    directory = Path(os.environ.get("AEO_SNAPSHOT_DIR") or AEO_DIR)
    history_commit = (refresh_history("AEO_SNAPSHOT_DIR", state_branch="aeo-state")
                      if directory == DEFAULT_AEO_DIR else None)
    paths = sorted(directory / name for name in snapshot_names(directory, history_commit)
                   if name.startswith("aeo-weekly-"))
    if not paths:
        return {"state": "missing", "ok": True}
    latest_path = paths[-1]
    try:
        latest = _load_aeo_artifact(latest_path, history_commit)
    except Exception as exc:
        return {
            "state": "invalid",
            "ok": False,
            "error": f"AEO weekly artifact invalid: {str(exc)[:300]}",
        }
    generated_date = datetime.fromisoformat(
        latest["generated_at_utc"].replace("Z", "+00:00")).date()
    utc_today = today or datetime.now(timezone.utc).date()
    age_days = (utc_today - generated_date).days
    if age_days < 0:
        return {
            "state": "invalid",
            "ok": False,
            "error": "AEO weekly artifact invalid: generated date is in the future",
        }
    if age_days > 8:
        return {
            "state": "stale",
            "ok": False,
            "age_days": age_days,
            "error": f"AEO weekly artifact stale ({age_days} days)",
        }

    prior = None
    prior_path = None
    if len(paths) > 1:
        prior_path = paths[-2]
        try:
            prior = _load_aeo_artifact(prior_path, history_commit)
        except Exception:
            # A healthy current artifact remains useful; an unreadable historical
            # comparison degrades to a baseline instead of hiding the section.
            prior = None

    try:
        from scripts.aeo_weekly import public_llms_status
    except ImportError:
        from aeo_weekly import public_llms_status

    latest_brands = latest.get("brands") or {}
    prior_brands = (prior or {}).get("brands") or {}
    rendered_brands = {}
    for brand, label in AEO_BRANDS.items():
        current_brand = latest_brands.get(brand) or {}
        prior_brand = prior_brands.get(brand) or {}
        ga4_sessions = _aeo_ga4_total(current_brand)
        prior_ga4_sessions = _aeo_ga4_total(prior_brand) if prior else None
        user_fetch = _aeo_total_days(current_brand, "user_fetch")
        prior_user_fetch = (
            _aeo_total_days(prior_brand, "user_fetch") if prior else None)
        search_index = _aeo_total_days(current_brand, "search_index")
        training_crawl = _aeo_total_days(current_brand, "training_crawl")
        status_buckets = (current_brand.get("logs") or {}).get("status_buckets") or {}
        llms_2xx = int(status_buckets.get("2xx", 0) or 0)
        llms_non_2xx = sum(
            int(status_buckets.get(status, 0) or 0)
            for status in ("3xx", "4xx", "5xx")
        )
        ga4_delta = _aeo_delta(ga4_sessions, prior_ga4_sessions)
        user_fetch_delta = _aeo_delta(user_fetch, prior_user_fetch)
        llms_serving = current_brand.get("llms_serving") or {}
        rendered_brands[brand] = {
            "label": label,
            "ga4_status": (current_brand.get("ga4") or {}).get("status", "error"),
            "logs_status": (current_brand.get("logs") or {}).get("status", "error"),
            "llms_serving_status": public_llms_status(
                llms_serving.get("status", "unknown"), str(llms_serving.get("first_line", ""))),
            "llms_serving_verified_via": "ssh" if llms_serving.get("verified_via") == "ssh" else "http",
            "ai_referral_sessions": ga4_sessions,
            "ai_referral_delta": ga4_delta,
            "ai_referral_delta_text": _aeo_delta_text(ga4_delta),
            "user_fetch": user_fetch,
            "user_fetch_delta": user_fetch_delta,
            "user_fetch_delta_text": _aeo_delta_text(user_fetch_delta),
            "search_index": search_index,
            "training_crawl": training_crawl,
            "llms_2xx": llms_2xx,
            "llms_non_2xx": llms_non_2xx,
            "top_user_fetch_paths": [
                {
                    "path": str(item.get("path") or "(not set)"),
                    "hits": int(item.get("hits", 0) or 0),
                }
                for item in (current_brand.get("top_user_fetch_paths") or [])[:3]
                if isinstance(item, dict)
            ],
        }
    return {
        "state": "ok",
        "ok": True,
        "artifact": latest_path.name,
        "prior_artifact": prior_path.name if prior is not None and prior_path else None,
        "generated_at_utc": latest["generated_at_utc"],
        "current_window": latest["current_window"],
        "brands": rendered_brands,
        "unknown_agent_candidates": _mark_new_agents(
            latest.get("unknown_agent_candidates") or [],
            (prior or {}).get("unknown_agent_candidates") or []),
    }


def _mark_new_agents(current: list, prior: list) -> list:
    """Flag agents not seen in the prior weekly artifact; the render shows
    only those plus a count of recurring ones (the full list repeated weekly
    was a wall of text with nothing to act on)."""
    try:
        from scripts.aeo_agents import UNKNOWN_AGENT_LABEL, public_agent_candidates
    except ImportError:
        from aeo_agents import UNKNOWN_AGENT_LABEL, public_agent_candidates
    seen = {item["user_agent"].casefold() for item in public_agent_candidates(prior)}
    return [
        {**item, "new_this_week": (
            None if item["user_agent"] == UNKNOWN_AGENT_LABEL else item["user_agent"].casefold() not in seen)}
        for item in public_agent_candidates(current)
    ]


def collect_aeo(today: date | None = None) -> dict:
    """Load weekly AEO facts, returning an error state instead of ever raising."""
    try:
        return _collect_aeo(today=today)
    except Exception as exc:
        return {
            "state": "invalid",
            "ok": False,
            "error": (
                f"AEO weekly artifact invalid: "
                f"{type(exc).__name__}: {str(exc)[:260]}"
            ),
        }


def _load_seo_artifact(path: Path, history_commit: str | None) -> dict:
    try:
        artifact = load_snapshot(path, history_commit)
    except Exception as exc:
        raise ValueError(f"{type(exc).__name__}: {exc}") from exc
    try:
        from scripts.seo_weekly import validate_artifact
    except ImportError:
        from seo_weekly import validate_artifact
    errors = validate_artifact(artifact, path=path)
    if errors:
        raise ValueError("; ".join(errors))
    return artifact


def _collect_seo(today: date | None = None) -> dict:
    """Implementation for collect_seo; the public collector is fully fail-soft."""
    directory = Path(os.environ.get("SEO_SNAPSHOT_DIR") or SEO_DIR)
    history_commit = (refresh_history("SEO_SNAPSHOT_DIR", state_branch="seo-state")
                      if directory == DEFAULT_SEO_DIR else None)
    paths = sorted(directory / name for name in snapshot_names(directory, history_commit)
                   if name.startswith("seo-weekly-"))
    if not paths:
        return {"state": "missing", "ok": True}
    latest_path = paths[-1]
    try:
        latest = _load_seo_artifact(latest_path, history_commit)
    except Exception as exc:
        return {
            "state": "invalid",
            "ok": False,
            "error": f"SEO weekly artifact invalid: {str(exc)[:300]}",
        }
    generated_date = datetime.fromisoformat(
        latest["generated_at_utc"].replace("Z", "+00:00")).date()
    utc_today = today or datetime.now(timezone.utc).date()
    age_days = (utc_today - generated_date).days
    if age_days < 0:
        return {
            "state": "invalid",
            "ok": False,
            "error": "SEO weekly artifact invalid: generated date is in the future",
        }
    if age_days > 8:
        return {
            "state": "stale",
            "ok": False,
            "age_days": age_days,
            "error": f"SEO weekly artifact stale ({age_days} days)",
        }

    overall = latest.get("overall") or {}
    prior = overall.get("prior") or {}
    clicks_delta = _aeo_delta(overall.get("clicks"), prior.get("clicks"))
    impressions_delta = _aeo_delta(overall.get("impressions"), prior.get("impressions"))
    return {
        "state": "ok",
        "ok": True,
        "artifact": latest_path.name,
        "generated_at_utc": latest["generated_at_utc"],
        "current_window": latest["current_window"],
        "overall": {
            "clicks": overall.get("clicks"),
            "impressions": overall.get("impressions"),
            "ctr": overall.get("ctr"),
            "position": overall.get("position"),
            "clicks_delta": clicks_delta,
            "clicks_delta_text": _aeo_delta_text(clicks_delta),
            "impressions_delta": impressions_delta,
            "impressions_delta_text": _aeo_delta_text(impressions_delta),
        },
        "top_candidates": _annotate_seo_adjudications(latest.get("top_candidates") or []),
    }


# Keywords that mark a passage as actually discussing SEO performance, not
# just mentioning a path in passing (e.g. a curl/verification list). Used to
# gate _annotate_seo_adjudications matches — see intel issue #371.
_SEO_ADJUDICATION_CONTEXT = re.compile(
    r"declin|\bctr\b|impression|\bclicks?\b|ranking|seasonal|\bfell\b|position|"
    r"striking.distance|refresh content|search console|serp",
    re.IGNORECASE,
)


def _annotate_seo_adjudications(candidates: list) -> list:
    """Attach the open intel issue that already adjudicated a page, so the
    report stops re-listing 'refresh content' for pages triage ruled
    seasonal (ned-gravel: flagged Aug 18, Aug 22, Sep 11 with the same
    advice). Fail-soft: no gh, no annotation."""
    import subprocess
    out = [dict(c) for c in candidates if isinstance(c, dict)]
    try:
        r = subprocess.run(
            ["gh", "issue", "list", "--repo", "wattgod/gravel-race-automation",
             "--state", "open", "--label", "intel", "--limit", "100",
             "--json", "number,title,body"],
            capture_output=True, text=True, timeout=30)
        issues = json.loads(r.stdout or "[]")
    except Exception:
        return out
    for c in out:
        path = str(c.get("target_path") or "")
        if not path:
            continue
        # Whole-path match: '/race/ned-gravel/' must not be satisfied by a
        # mention of '/race/ned-gravel/tires/'.
        pattern = re.compile(r"(?<![/-])" + re.escape(path) + r"(?![\w-])")  # domain prefix OK
        for issue in issues:
            text = f"{issue.get('title', '')}\n{issue.get('body', '')}"
            for m in pattern.finditer(text):
                window = text[max(0, m.start() - 200):m.end() + 200]
                if _SEO_ADJUDICATION_CONTEXT.search(window):
                    c["adjudicated_issue"] = issue["number"]
                    c["adjudicated_title"] = issue.get("title", "")[:120]
                    break
            if c.get("adjudicated_issue"):
                break
    return out


def collect_seo(today: date | None = None) -> dict:
    """Load weekly SEO facts, returning an error state instead of ever raising."""
    try:
        return _collect_seo(today=today)
    except Exception as exc:
        return {
            "state": "invalid",
            "ok": False,
            "error": (
                f"SEO weekly artifact invalid: "
                f"{type(exc).__name__}: {str(exc)[:260]}"
            ),
        }


def load_trend(days: int = 7) -> list[dict]:
    """Prior snapshots (compact) for trend context in the interpretation."""
    trend = []
    for f in sorted(SNAPSHOT_DIR.glob("*.json"))[-days:]:
        try:
            snap = json.loads(f.read_text())
            compact = {"date": f.stem}
            for b in BRANDS:
                g = snap.get("ga4", {}).get(b, {})
                funnel = g.get("funnel") or {}
                available = g.get("ok") is True and isinstance(funnel, dict)
                compact[b] = {
                    "sessions": g.get("sessions") if available else None,
                    "purchase_events": (
                        funnel.get("purchase")
                        if available and "purchase" in funnel else None
                    ),
                    "refund_events": (
                        funnel.get("refund")
                        if available and "refund" in funnel else None
                    ),
                }
            mc = snap.get("mission_control", {})
            compact["leads"] = mc.get("new_leads_24h")
            for event in ("purchase", "refund"):
                values = [compact[b][f"{event}_events"] for b in BRANDS]
                if all(isinstance(value, int) and not isinstance(value, bool)
                       for value in values):
                    compact[f"{event}_events"] = sum(values)
                else:
                    compact[f"{event}_events"] = None
            ledger = snap.get("commerce_ledger") or {}
            if ledger.get("ok"):
                # Older snapshots stored person-level rows; new ones retain the count.
                compact["order_processing_records"] = ledger.get("order_processing_records")
                if type(compact["order_processing_records"]) is not int:
                    compact["order_processing_records"] = len(_public_rows(ledger.get("orders")))
            else:
                compact["order_processing_records"] = None
            trend.append(compact)
        except Exception:
            continue
    return trend


# ── Interpretation ──────────────────────────────────────────────────────

def _display(value, default="0") -> str:
    if value is None or value == "":
        return default
    return str(value)


def _path(value) -> str:
    if value is None or value == "":
        return "(not set)"
    return str(value)


def _event_totals_line(event_totals: dict) -> str:
    return (
        f"cta {_display(event_totals.get('cta_click'))}; "
        f"form_start {_display(event_totals.get('form_start'))}; "
        f"submit {_display(event_totals.get('form_submit'))}; "
        f"checkout {_display(event_totals.get('begin_checkout'))}; "
        f"purchase {_display(event_totals.get('purchase'))}; "
        f"refund {_display(event_totals.get('refund'))}"
    )


def _person(item: dict) -> str:
    name = (item.get("name") or "").strip()
    email = (item.get("email") or "").strip()
    if name and email:
        return f"{name} <{email}>"
    return name or email or "unknown customer"


# Pipeline fulfilment statuses that mean the customer has the plan. Anything
# else on a paid order (GENERATED, BLOCKED_REVIEW, APPROVED, APPLYING, APPLIED,
# APPLIED_ATTESTED) is paid but not delivered.
DELIVERED_FULFILLMENT_STATUSES = {"CONFIRMED", "FULFILLED_EXTERNALLY"}


def _fulfillment_note(order: dict) -> str:
    """Delivery truth for one processing record, from /api/intel-stats."""
    if "fulfillment_status" not in order:
        return ""  # older pipeline deploy: no delivery data on the row
    status = order.get("fulfillment_status")
    if not status:
        return "; fulfilment state missing"
    if status in DELIVERED_FULFILLMENT_STATUSES:
        return f"; delivered ({status})"
    if status == "CANCELLED":
        return "; cancelled"
    blockers = order.get("blocker_count")
    suffix = f", {blockers} blocker(s)" if blockers else ""
    return f"; NOT DELIVERED ({status}{suffix})"


def _open_paid_order_line(item: dict) -> str:
    label = ("**PAID ORDER OVERDUE:**" if item.get("stale")
             else "paid order awaiting delivery:")
    return (
        f"- {label} order {_display(item.get('order_ref'), '?')} — "
        f"{_display(item.get('status'), 'unknown status')}, "
        f"{_display(item.get('hours_since_payment'), '?')}h since payment, "
        f"{_display(item.get('blocker_count'))} blocker(s)."
    )


def _collector_failures(collected: dict) -> list[str]:
    broken = []
    for group in ("ga4", "checkout"):
        for brand, result in (collected.get(group) or {}).items():
            if not isinstance(result, dict) or result.get("ok") is not False:
                continue
            label = BRANDS.get(brand, {}).get("label", brand)
            error = _display(result.get("error"), "unknown error")
            if group == "checkout":
                broken.append(f"checkout {label} FAIL: {error}")
            else:
                broken.append(f"GA4 {label} collector failed: {error}")
    for key, label in (
        ("mission_control", "Mission Control"),
        ("commerce_ledger", "order processing records"),
        ("social", "social"),
        ("workflows", "workflows"),
    ):
        result = collected.get(key) or {}
        if not isinstance(result, dict) or result.get("ok") is not False:
            continue
        error = _display(result.get("error"), "unknown error")
        broken.append(f"{label} collector failed: {error}")
    constraint = collected.get("constraint") or {}
    if isinstance(constraint, dict) and constraint.get("ok") is False:
        error = _display(constraint.get("error"), "unknown error")
        broken.append(f"constraint unavailable: {error}")
    aeo = collected.get("aeo") or {}
    if (
            isinstance(aeo, dict)
            and aeo.get("state") in {"stale", "invalid"}
            and aeo.get("ok") is False):
        broken.append(_display(aeo.get("error"), "AEO weekly artifact unavailable"))
    if isinstance(aeo, dict) and aeo.get("state") == "ok":
        for brand, summary in (aeo.get("brands") or {}).items():
            if not isinstance(summary, dict):
                continue
            status = summary.get("llms_serving_status")
            first = summary.get("llms_serving_first_line") or "?"
            label = summary.get("label", brand)
            # Old weekly snapshots classified captcha responses as displaced.
            # Correct their interpretation without changing historical evidence.
            if status == "displaced" and "sgcaptcha" in first.lower():
                status = "challenged"
            if status == "challenged":
                broken.append(
                    f"{label} /llms.txt CAPTCHA-BLOCKED — the monitoring request "
                    "received a SiteGround challenge; file contents are unverified. "
                    "Check WAF rules and recheck from the host; an overwrite is not proven.")
            elif status == "displaced":
                broken.append(
                    f"{label} /llms.txt MARKER MISMATCH — response does not start "
                    "with our database marker; inspect the live file and response "
                    "before assigning a cause.")
            elif status == "error":
                broken.append(
                    f"{label} /llms.txt UNREACHABLE — verification failed. File contents are unverified.")
    seo = collected.get("seo") or {}
    if (
            isinstance(seo, dict)
            and seo.get("state") in {"stale", "invalid"}
            and seo.get("ok") is False):
        broken.append(_display(seo.get("error"), "SEO weekly artifact unavailable"))
    return broken


def render_report(collected: dict) -> str:
    """Render the factual report sections without network calls or inference."""
    lines = [
        "## NUMBERS",
        "| Brand | Sessions (vs 7d avg) | Independent event totals | Leads |",
        "|---|---:|---|---:|",
    ]
    ga4 = collected.get("ga4") or {}
    mc = collected.get("mission_control") or {}
    leads_by_brand = mc.get("leads_by_brand") or {}
    for brand, meta in BRANDS.items():
        g = ga4.get(brand) or {}
        if g.get("ok"):
            sessions = _display(g.get("sessions"))
            avg = _display(g.get("sessions_7d_avg"))
            session_cell = f"{sessions} (vs {avg})"
            if g.get("yesterday_provisional"):
                last_hour = g.get("yesterday_last_hour")
                ends = f"{int(last_hour):02d}:00" if isinstance(last_hour, int) else "no hourly rows"
                rt = g.get("realtime_active_users")
                if isinstance(rt, int) and rt > 0:
                    cause = (f"tag is live ({rt} active users in the last 30 min); "
                             "late processing is the usual cause")
                elif rt == 0:
                    cause = "realtime shows 0 active users — check tag and site, not only processing"
                else:
                    cause = "realtime probe unavailable; completeness unknown"
                session_cell += (
                    f" PROVISIONAL — GA4 hourly rows end at {ends}; {cause}; "
                    "this date is re-read tomorrow")
            revision = (collected.get("ga4_revisions") or {}).get(brand)
            if revision:
                session_cell += (
                    f" · {revision['date']} revised to {revision['now']} "
                    f"(reported {revision['reported']} yesterday)")
            event_totals = _event_totals_line(g.get("funnel") or {})
        else:
            session_cell = "unavailable"
            event_totals = "unavailable"
        if mc.get("ok"):
            leads = _display(leads_by_brand.get(brand), "unavailable")
        else:
            leads = "unavailable"
        lines.append(f"| {meta['label']} | {session_cell} | {event_totals} | {leads} |")
    lines.extend(
        f"- {warning}" for warning in _measurement_warnings(collected, 7)
    )
    lines.append("- GA4 event totals are independent; they do not form a joined funnel.")

    lines.extend(["", "## TRAFFIC"])
    for brand, meta in BRANDS.items():
        g = ga4.get(brand) or {}
        if not g.get("ok"):
            lines.append(f"- **{meta['label']}:** traffic unavailable.")
            continue
        sessions = g.get("sessions") or 0
        try:
            has_traffic = float(sessions) > 5
        except (TypeError, ValueError):
            has_traffic = False
        if not has_traffic:
            lines.append(f"- **{meta['label']}:** {sessions} sessions; near-zero traffic.")
            continue
        pages = ", ".join(
            f"{_path(p.get('path'))} ({_display(p.get('views'))} views)"
            for p in (g.get("top_pages") or [])[:5]
        ) or "none"
        channels = ", ".join(
            f"{name} {_display(count)}"
            for name, count in (g.get("channel_mix") or {}).items()
        ) or "none"
        landing = ", ".join(
            f"{_path(p.get('path'))} ({_display(p.get('sessions'))} sessions)"
            for p in (g.get("top_landing") or [])[:5]
        ) or "none"
        lines.extend([
            f"- **{meta['label']} top pages:** {pages}.",
            f"- **{meta['label']} channel mix:** {channels}.",
            f"- **{meta['label']} top landing:** {landing}.",
        ])

    endure_social = collected.get("endure_social_ga4") or {}
    has_social_data = bool(endure_social) or any(
        isinstance(((collected.get("ga4") or {}).get(b) or {}).get("social_28d"), dict)
        for b in BRANDS
    )
    if has_social_data:
        lines.extend(["", "## SOCIAL (28D — 4 COMPANIES, 10% KILL GATE)"])
        if endure_social.get("ok"):
            src = endure_social.get("by_source") or {}
            gate = "PASS" if endure_social.get("kill_gate_met") else "BELOW 10% GATE"
            lines.append(
                f"- **Endure Labs (`endurelabs.app`):** {endure_social.get('sessions_28d', 0)} social sessions / "
                f"{endure_social.get('total_sessions_28d', 0)} total ({endure_social.get('share_pct', 0)}%, {gate}) — "
                f"X {src.get('x', 0)}, IG {src.get('instagram', 0)}, Substack {src.get('substack_notes', 0)}."
            )
        else:
            lines.append("- **Endure Labs (`endurelabs.app`):** set `ENDURE_GA4_PROPERTY_ID` secret to enable GA4 social session tracking.")
        for brand, meta in BRANDS.items():
            g = (collected.get("ga4") or {}).get(brand) or {}
            s = g.get("social_28d")
            if not g.get("ok") or not isinstance(s, dict):
                lines.append(f"- **{meta['label']}:** social GA4 unavailable.")
                continue
            src = s.get("by_source") or {}
            gate = "PASS" if s.get("kill_gate_met") else "BELOW 10% GATE"
            lines.append(
                f"- **{meta['label']}:** {s.get('sessions_28d', 0)} social sessions / "
                f"{s.get('total_sessions_28d', 0)} total ({s.get('share_pct', 0)}%, {gate}) — "
                f"X {src.get('x', 0)}, IG {src.get('instagram', 0)}, Substack {src.get('substack_notes', 0)}."
            )

    lines.extend(["", "## ORDER PROCESSING (LOCAL RECORDS)"])
    ledger = collected.get("commerce_ledger") or {}
    if not ledger.get("ok"):
        lines.append("- order processing records unavailable.")
    else:
        orders = list(ledger.get("orders") or [])
        if not orders:
            orders = list(ledger.get("failed_orders") or [])
        failed_orders = [o for o in orders if o.get("success") is False]
        successful_orders = [o for o in orders if o.get("success") is not False]
        recoveries = list(ledger.get("recoveries") or [])
        starts = ledger.get("questionnaire_starts") or 0
        if not failed_orders and not successful_orders and not recoveries and not starts:
            lines.append(
                "- no processing attempts, cart recoveries, or questionnaire starts."
            )
        else:
            for order in failed_orders:
                product = order.get("product_type") or order.get("product") or "order"
                error = _display(order.get("error"), "unknown processing error")
                lines.append(
                    f"- **PROCESSING FAILURE:** {_person(order)} — {product}; "
                    f"processing FAILED: {error}."
                )
            for order in successful_orders:
                product = order.get("product_type") or order.get("product") or "order"
                outcome = (
                    "processing succeeded"
                    if order.get("success") is True else "processing outcome unknown"
                )
                lines.append(
                    f"- processing record: {_person(order)} — {product}; {outcome}"
                    f"{_fulfillment_note(order)}."
                )
            for recovery in recoveries:
                product = recovery.get("product") or recovery.get("product_type") or "order"
                lines.append(f"- cart recovery: {_person(recovery)} — {product}.")
            lines.append(f"- questionnaire starts: {starts}.")
        # Every paid order still owed a plan, whatever its age (hashed refs).
        if "open_paid_orders" in ledger:
            open_paid = list(ledger.get("open_paid_orders") or [])
            if not open_paid:
                lines.append("- paid orders awaiting delivery: none.")
            for item in open_paid:
                lines.append(_open_paid_order_line(item))

    lines.extend(["", "## CONSTRAINT"])
    constraint = collected.get("constraint") or {}
    if not constraint.get("ok"):
        lines.append("- constraint unavailable.")
    else:
        lines.append(
            "- causal bottleneck: data insufficient — independent GA4 event totals "
            "do not establish a shared cohort or event order."
        )
        totals = constraint.get("event_totals_28d") or {}
        lines.append(
            "- 28d observed totals: "
            f"sessions {_display(constraint.get('sessions_28d'))}; "
            f"cta {_display(totals.get('cta_click'))}; "
            f"form_start {_display(totals.get('form_start'))}; "
            f"submit {_display(totals.get('form_submit'))}; "
            f"checkout {_display(totals.get('begin_checkout'))}; "
            f"purchase {_display(totals.get('purchase'))}; "
            f"refund {_display(totals.get('refund'))}."
        )
        lines.extend(
            f"- {warning} (28d sessions and independent event totals)."
            for warning in _measurement_warnings(collected, 28)
        )

    plan = ((ga4.get("gravelgod") or {}).get("plan_funnel") or {})
    lines.extend(["", "## PLAN FUNNEL (Gravel God, unique users)"])
    if plan.get("available"):
        for label, key in (("yesterday", "yesterday"), ("28d", "28d")):
            f = plan.get(key) or {}
            surfaces = f.get("questionnaire_users_by_surface") or {}
            surface_text = ", ".join(f"{k or '(unset)'} {v}" for k, v in
                                     sorted(surfaces.items(), key=lambda kv: -kv[1])[:6]) or "none"
            lines.append(
                f"- {label}: offer seen {_display(f.get('race_offer_seen_users'))} → "
                f"plan CTA {_display(f.get('plan_cta_users'))} → questionnaire "
                f"{_display(f.get('questionnaire_users'))} ({surface_text}) → start "
                f"{_display(f.get('form_start_users'))} → submit {_display(f.get('form_submit_users'))} → "
                f"checkout {_display(f.get('checkout_users'))} → plan purchase "
                f"{_display(f.get('plan_purchase_users'))}."
            )
        f28 = plan.get("28d") or {}
        if not f28.get("plan_cta_users") and f28.get("cta_unlabelled_users"):
            lines.append(f"- CTA labels not populated yet ({_display(f28.get('cta_unlabelled_users'))} "
                         "unlabelled cta_click users in 28d): dimensions were registered 2026-09-11 and "
                         "GA4 backfills nothing before that; zeros above are absence of labels, not of clicks.")
        lines.append("- counts of unique users, not rates; dimensions registered 2026-09-11, "
                     "so 28d windows are partial until 2026-10-09.")
    else:
        lines.append(f"- unavailable: {_display(plan.get('error'), 'plan-funnel dimensions not queried')}.")

    since = collected.get("since_yesterday") or {}
    lines.extend(["", "## SINCE YESTERDAY (last 24h)"])
    if since.get("ok"):
        merged = since.get("merged_prs") or []
        closed = since.get("closed_issues") or []
        runs = since.get("runs_24h") or {}
        if not merged and not closed and not runs:
            lines.append("- nothing merged, closed, or run.")
        for pr in merged:
            lines.append(f"- merged {pr['repo']}#{pr['number']}: {pr['title']}")
        for issue in closed:
            lines.append(f"- closed {issue['repo']}#{issue['number']}: {issue['title']}")
        if runs:
            parts = [f"{name} {v['success']}✓/{v['failure']}✗" for name, v in sorted(runs.items())]
            lines.append("- runs: " + "; ".join(parts) + ".")
        lines.extend(["", "## REVIEW QUEUE (agent PRs waiting on Matti)"])
        queue = since.get("review_queue") or []
        if not queue:
            lines.append("- empty.")
        for pr in queue:
            age = pr.get("age_days")
            age_text = f"{age:.1f}d" if isinstance(age, (int, float)) else "age unknown"
            kind = "draft" if pr.get("draft") else "open"
            lines.append(f"- {pr['repo']}#{pr['number']} ({pr['agent']}, {kind}, {age_text}): {pr['title']}")
    else:
        lines.append(f"- unavailable: {_display(since.get('error'), 'gh unavailable')}.")

    lines.extend(["", "## LEADS (movement only)"])
    hot_leads = (mc.get("hot_leads_14d") or []) if mc.get("ok") else []
    moved, stalled, fresh = [], [], 0
    for lead in hot_leads:
        opens = int(lead.get("opens") or 0)
        clicks = int(lead.get("clicks") or 0)
        try:
            step = int(lead.get("step") or 0)
        except (TypeError, ValueError):
            step = 0
        if opens or clicks:
            moved.append(lead)
        elif step >= 2:
            stalled.append(lead)
        else:
            fresh += 1
    if not hot_leads:
        lines.append("- no leads in the last 14 days.")
    for lead in moved:
        lines.append(
            f"- MOVED {_person(lead)} — {lead.get('race') or '(no race given)'}; "
            f"{lead.get('sequence') or 'unknown sequence'} step {_display(lead.get('step'), 'unknown')}; "
            f"{_display(lead.get('opens'))} opens/{_display(lead.get('clicks'))} clicks.")
    for lead in stalled:
        lines.append(
            f"- STALLED {_person(lead)} — {lead.get('race') or '(no race given)'}; "
            f"{lead.get('sequence') or 'unknown sequence'} step {_display(lead.get('step'), 'unknown')}, "
            "no opens.")
    if fresh:
        lines.append(f"- {fresh} fresh lead(s) at step 1 with no signal yet (not listed).")

    social = collected.get("social") or {}
    if social.get("accounts_live"):
        lines.extend(["", "## SOCIAL"])
        queued_today = _display(social.get("queued_today"))
        queued_yesterday = _display(social.get("queued_yesterday"))
        lines.append(f"- queued: {queued_today} today; {queued_yesterday} yesterday.")
        for post in social.get("posts") or []:
            brand = post.get("brand") or "unknown brand"
            race = post.get("race") or "unknown race"
            kind = post.get("kind") or "post"
            lines.append(f"- {brand}: {race} — {kind}.")

    aeo = collected.get("aeo") or {}
    if aeo.get("state") == "ok":
        window = aeo.get("current_window") or {}
        lines.extend([
            "",
            "## AEO (WEEKLY)",
            (
                f"- completed window: {_display(window.get('start'), 'unknown')} "
                f"through {_display(window.get('end'), 'unknown')}; AI-referral "
                "sessions are a lower-bound click-through proxy, not proof of citation."
            ),
        ])
        for brand in AEO_BRANDS:
            facts = (aeo.get("brands") or {}).get(brand) or {}
            label = facts.get("label") or AEO_BRANDS[brand]
            if facts.get("ga4_status") == "not_configured":
                referral = "not configured"
            elif facts.get("ga4_status") != "ok":
                referral = "unavailable"
            else:
                referral = (
                    f"{_display(facts.get('ai_referral_sessions'))} "
                    f"({_display(facts.get('ai_referral_delta_text'))})"
                )
            if facts.get("logs_status") != "ok":
                log_facts = "log collector unavailable"
            else:
                log_facts = (
                    f"user_fetch {_display(facts.get('user_fetch'))} "
                    f"({_display(facts.get('user_fetch_delta_text'))}); "
                    f"search_index {_display(facts.get('search_index'))}; "
                    f"training_crawl {_display(facts.get('training_crawl'))}; "
                    f"llms.txt/.md 2xx {_display(facts.get('llms_2xx'))}"
                )
                if facts.get("llms_non_2xx", 0) > 0:
                    log_facts += (
                        f" ({_display(facts.get('llms_non_2xx'))} non-2xx)")
            lines.append(
                f"- **{label}:** AI-referral {referral}; {log_facts}.")
            paths = ", ".join(
                f"{_path(item.get('path'))} ({_display(item.get('hits'))})"
                for item in (facts.get("top_user_fetch_paths") or [])[:3]
            ) or "none"
            lines.append(f"- **{label} top fetched paths:** {paths}.")
        candidates = aeo.get("unknown_agent_candidates") or []
        unidentified = [c for c in candidates if isinstance(c, dict) and c.get("new_this_week", True) is None]
        for item in unidentified:
            lines.append(f"- **Unidentified agent requests:** {_display(item.get('count'))}.")
        recurring = [c for c in candidates if isinstance(c, dict) and c.get("new_this_week", True) is False]
        candidates = [c for c in candidates if isinstance(c, dict) and c.get("new_this_week", True) is True]
        if recurring:
            lines.append(f"- {len(recurring)} recurring unknown agent(s) unchanged from last week (not listed).")
        if candidates:
            rendered_candidates = []
            for item in candidates:
                brands = ", ".join(
                    f"{brand} {_display(count)}"
                    for brand, count in (item.get("brands") or {}).items()
                )
                detail = f"; {brands}" if brands else ""
                rendered_candidates.append(
                    f"{_display(item.get('user_agent'), 'unknown')} "
                    f"({_display(item.get('count'))}{detail})"
                )
            lines.append(
                "- **New unknown agent candidates this week (spoofable):** "
                + ", ".join(rendered_candidates) + ".")

    seo = collected.get("seo") or {}
    if seo.get("state") == "ok":
        seo_overall = seo.get("overall") or {}
        lines.extend([
            "",
            "## SEO (WEEKLY)",
            (
                f"- overall: {_display(seo_overall.get('clicks'))} clicks "
                f"({_display(seo_overall.get('clicks_delta_text'))}), "
                f"{_display(seo_overall.get('impressions'))} impressions "
                f"({_display(seo_overall.get('impressions_delta_text'))})."
            ),
        ])
        candidates = seo.get("top_candidates") or []
        if candidates:
            for candidate in candidates[:5]:
                target = _path(candidate.get("target_path"))
                bucket = candidate.get("bucket") or "unknown"
                query = candidate.get("query")
                query_part = f'"{query}" ' if query else ""
                ctr_value = candidate.get("ctr")
                ctr_text = (
                    f"{float(ctr_value) * 100:.1f}%"
                    if isinstance(ctr_value, (int, float)) else "n/a"
                )
                position_value = candidate.get("position")
                position_text = (
                    f"{float(position_value):.1f}"
                    if isinstance(position_value, (int, float)) else "n/a"
                )
                adjudicated = candidate.get("adjudicated_issue")
                tail = (f" — ADJUDICATED in #{adjudicated} ({candidate.get('adjudicated_title', '')}); "
                        "no new action unless the ruling changed") if adjudicated else ""
                lines.append(
                    f"- #{_display(candidate.get('rank'))} [{bucket}] {target} — "
                    f"{query_part}pos {position_text}, "
                    f"{_display(candidate.get('impressions'))} impr, CTR {ctr_text} "
                    f"— {_display(candidate.get('reason'), '')}{tail}"
                )
            unadjudicated = [c for c in candidates[:5] if not c.get("adjudicated_issue")]
            if unadjudicated:
                lines.append(f"- {len(unadjudicated)} candidate(s) without a ruling; draft refreshes for those only.")
        else:
            lines.append("- no qualifying candidates this week.")

    lines.extend(["", "## BROKEN"])
    broken = []
    processing_records = list(ledger.get("orders") or [])
    failed_for_broken = [
        order for order in processing_records if order.get("success") is False
    ]
    if not processing_records:
        failed_for_broken = list(ledger.get("failed_orders") or [])
    for order in failed_for_broken:
        error = _display(order.get("error"), "unknown processing error")
        broken.append(f"PROCESSING FAILURE: {_person(order)} — {error}")
    for item in ledger.get("open_paid_orders") or []:
        if item.get("stale"):
            broken.append(
                f"PAID ORDER OVERDUE: order {_display(item.get('order_ref'), '?')} — "
                f"{_display(item.get('status'), 'unknown status')}, "
                f"{_display(item.get('hours_since_payment'), '?')}h since payment "
                f"(customer was promised the plan within 24h)")
    broken.extend(_collector_failures(collected))
    if mc.get("ok"):
        for error in mc.get("errors_24h") or []:
            action = error.get("action") or "unknown action"
            details = error.get("details") or "no details"
            broken.append(f"Mission Control {action}: {details}")
    workflows = collected.get("workflows") or {}
    if workflows.get("ok"):
        details = workflows.get("runs") or {}
        for name, conclusion in (workflows.get("latest") or {}).items():
            if conclusion in ("success", "in-progress"):
                continue  # a run that has not concluded yet is not a failure
            d = details.get(name) or {}
            extra = ""
            if d.get("age_hours") is not None:
                extra += f" ({d.get('event') or 'run'} {d['age_hours']:.0f}h ago"
                last = d.get("last_success_at")
                extra += (f"; last green {str(last)[:10]} via {d.get('last_success_event') or 'run'})"
                          if last else "; no green run in the last 8)")
            broken.append(f"workflow {name}: {conclusion}{extra}")
    broken.extend(str(line) for line in (collected.get("report_issues") or []) if line)
    if broken:
        lines.extend(f"- {line}" for line in broken)
    else:
        lines.append("- nothing broken.")
    return "\n".join(lines)


def safe_render(collected: dict) -> str:
    """render_report, but a rendering crash can never cost the email.

    A collector that returns HTTP 200 with a drifted shape passes _safe's
    ok=True and would crash render_report — the one failure mode this script
    must never have (email always sends). Fall back to a minimal report that
    names the error instead.
    """
    try:
        return render_report(collected)
    except Exception as e:
        reason = f"{type(e).__name__}: {e}"[:300]
        lines = [f"## BROKEN", f"- report rendering crashed: {reason}",
                 "- full sections unavailable; raw snapshot has the data"]
        ga4 = collected.get("ga4") if isinstance(collected, dict) else {}
        for brand, meta in BRANDS.items():
            g = (ga4 or {}).get(brand)
            if isinstance(g, dict) and g.get("ok"):
                lines.append(f"- {meta['label']}: sessions {g.get('sessions')}")
        return "\n".join(lines)


def detect_tracking_regression(
        collected: dict, prior_snapshots: list[dict]) -> str | None:
    """Return a warning when healthy traffic has had zero CTA events for 3 days."""
    def is_zero_event_day(snapshot):
        g = ((snapshot.get("ga4") or {}).get("gravelgod") or {})
        funnel = g.get("funnel") or {}
        if g.get("ok") is not True or "cta_click" not in funnel:
            return False
        try:
            enough_sessions = float(g.get("sessions") or 0) >= 15
            zero_ctas = int(funnel["cta_click"]) == 0
        except (TypeError, ValueError):
            return False
        return enough_sessions and zero_ctas

    priors = list(prior_snapshots or [])
    if not is_zero_event_day(collected) or len(priors) < 2:
        return None
    if not all(is_zero_event_day(snapshot) for snapshot in priors[:2]):
        return None
    sessions = ((collected.get("ga4") or {}).get("gravelgod") or {}).get("sessions")
    return (
        f"possible GA4 event-tracking regression: {sessions} sessions but "
        "0 cta_click for 3+ consecutive days"
    )


def compute_ga4_revisions(collected: dict, prior_snapshots: list[dict]) -> dict:
    """Re-read of the day before yesterday vs what yesterday's report said.

    Yesterday's report showed D-2 as its "yesterday" (often provisional).
    Today's collector re-reads D-2. When the figure moved by more than 20%,
    surface the revision so a provisional collapse is closed on the record.
    """
    revisions = {}
    prior = prior_snapshots[0] if prior_snapshots else None
    if not isinstance(prior, dict):
        return revisions
    for brand, g in (collected.get("ga4") or {}).items():
        if not isinstance(g, dict) or g.get("ok") is not True:
            continue
        now = g.get("sessions_d2")
        pg = ((prior.get("ga4") or {}).get(brand) or {})
        reported = pg.get("sessions") if pg.get("ok") is True else None
        if not isinstance(now, int) or not isinstance(reported, int):
            continue
        if reported == 0 and now == 0:
            continue
        if abs(now - reported) > 0.2 * max(now, reported):
            revisions[brand] = {"date": g.get("sessions_d2_date"), "reported": reported, "now": now}
    return revisions


def load_prior_snapshots(today: str, days: int = 2) -> list[dict]:
    """Load exact preceding calendar days; a missing day breaks consecutiveness."""
    snapshots = []
    current = date.fromisoformat(today)
    for offset in range(1, days + 1):
        path = SNAPSHOT_DIR / f"{current - timedelta(days=offset)}.json"
        if not path.exists():
            break
        try:
            loaded = json.loads(path.read_text())
        except Exception:
            break
        if not isinstance(loaded, dict):
            break
        snapshots.append(loaded)
    return snapshots


def interpretation_failure_streak(today: str) -> int:
    """Count today's failure plus explicit failures on consecutive prior days."""
    streak = 1
    current = date.fromisoformat(today)
    offset = 1
    while True:
        path = SNAPSHOT_DIR / f"{current - timedelta(days=offset)}.json"
        if not path.exists():
            break
        try:
            status = json.loads(path.read_text()).get("interpretation_ok")
        except Exception:
            break
        if status is not False:
            break
        streak += 1
        offset += 1
    return streak


INTERPRET_PROMPT = """You are writing the Morning Intel report for Matti, who runs two \
honest-critic cycling race-database businesses (Gravel God Cycling, Roadie Labs) selling \
custom training plans (Gravel God: __GG_PLAN_PRICE_LINE__ until race week, since 2026-11-13; \
Roadie Labs: __GG_PRICE_PER_WEEK__/wk, paid once, no cap). Target: one plan sale per day. Baseline when \
this started (Jun 2026): ~35 users/day, ~1 sale/month.

Register: deadpan, terse, zero hype, zero filler. Like a good analyst who respects the \
reader's time. NEVER invent or extrapolate a number not present in the context below. \
GA4 purchase and refund counts are behavioral events, not orders; never use them as \
order counts or infer revenue from them. The `commerce_ledger` key is a legacy name \
for local order-processing log records. Those records may contain retries, duplicate \
attempts, failures, or synthetic traffic. A successful processing record does not \
establish payment or customer fulfillment. Delivery truth is each training-plan \
record's `fulfillment_status`: only CONFIRMED or FULFILLED_EXTERNALLY means the customer \
has the plan. Every entry in `open_paid_orders` is a paid order not yet delivered; name \
it as paid-but-undelivered with its status and hours since payment, never as a \
milestone or a win, and lead with it when `stale` is true. Provider payments, refunds, \
and distinct orders are unavailable without a separate provider reconciliation. \
The factual report is already \
rendered; do not repeat its sections or add new facts.

A session count marked PROVISIONAL means GA4's hourly rows for that day stop early, so \
completeness is unknown; do not compare it to the 7-day average or call it a drop. If the \
cell says the tag is live, late processing is the likely cause: say "provisional" and \
move on. If the cell says realtime shows 0 active users, that is the one case to \
recommend a tag/site check. A "revised to" note means yesterday's provisional figure has \
been re-read; report the revised number, not the old one.

SINCE YESTERDAY lists what merged, closed, and ran in the last 24h: never recommend \
something that appears there as done. REVIEW QUEUE lists agent-authored draft PRs \
waiting on Matti: if any is older than 2 days, the FIRST DO TODAY action is to review it \
(name the PR). PLAN FUNNEL is the only funnel that means anything: cta_click totals \
include every link on a race page and must not be read as plan intent. Leads marked \
MOVED opened or clicked; STALLED have not — fresh leads are not news. Tag each DO TODAY \
action verified (a number in the report supports it) or hypothesis.

Measurement epochs in DATA mark analytics collection changes, not demand changes. If a \
comparison straddles one, explicitly treat the apparent session jump and affected event \
totals as not like-for-like; do not report them as increased demand. Do not infer \
conversion rates or a causal bottleneck from independent GA4 event totals.

Write EXACTLY this structure (markdown):
Line 1: `SUBJECT: intel {date}: <hook under 60 chars — the single most important fact>`
Then:
## TOP LINE
- 3 bullets max. What actually happened yesterday. Numbers inline.
## DO TODAY
Max 3 one-line actions: the action, the why, expected impact. If the right move is \
"nothing — let it run", say that.

DATA (today):
{data}

TREND (last {n} days, compact):
{trend}

DETERMINISTIC FACTUAL REPORT:
{report}
"""


def interpret(collected: dict, trend: list[dict], report: str) -> tuple[str, str]:
    """Return (subject, narration) from Claude; raises on malformed output."""
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        raise RuntimeError("ANTHROPIC_API_KEY not set")
    prompt = INTERPRET_PROMPT.format(
        date=collected["date"], n=len(trend),
        data=json.dumps(collected, indent=1, default=str)[:24000],
        trend=json.dumps(trend, indent=0, default=str)[:6000],
        report=report,
    )
    # Pricing sentinels come from data/pricing.json, not literals (D18).
    prompt = (prompt
              .replace("__GG_PLAN_PRICE_LINE__", PLAN_PRICE_LINE)
              .replace("__GG_PRICE_PER_WEEK__", PRICE_PER_WEEK))
    code, body = _http(
        "https://api.anthropic.com/v1/messages",
        data={"model": INTEL_MODEL, "max_tokens": 4000,
              "thinking": {"type": "disabled"},
              "messages": [{"role": "user", "content": prompt}]},
        headers={"x-api-key": api_key, "anthropic-version": "2023-06-01"},
        timeout=120,
    )
    if code != 200:
        raise RuntimeError(f"Anthropic API {code}: {body[:200]}")
    # Claude 5 models may emit thinking blocks before text — take text blocks only
    blocks = json.loads(body)["content"]
    text = "\n".join(b.get("text", "") for b in blocks
                     if b.get("type") == "text").strip()
    if not text:
        raise RuntimeError("no text block in model response")
    if text.startswith("```"):  # tolerate a markdown fence around the response
        text = text.strip("`").removeprefix("markdown").strip()
    first, _, rest = text.partition("\n")
    if not first.startswith("SUBJECT:"):
        raise RuntimeError("model response missing SUBJECT line")
    subject = first.replace("SUBJECT:", "", 1).strip() or f"intel {collected['date']}"
    narration = rest.strip()
    top_index = narration.find("## TOP LINE")
    do_index = narration.find("## DO TODAY")
    if top_index != 0 or do_index <= top_index:
        raise RuntimeError("model response missing TOP LINE or DO TODAY")
    headers = [line for line in narration.splitlines() if line.startswith("## ")]
    if headers != ["## TOP LINE", "## DO TODAY"]:
        raise RuntimeError("model response included an unexpected section")
    return subject, narration


def combine_report(narration: str, deterministic_report: str) -> str:
    """Place deterministic facts between the model's two narrative sections."""
    top, marker, actions = narration.partition("## DO TODAY")
    if not marker:
        raise ValueError("narration missing DO TODAY")
    return f"{top.strip()}\n\n{deterministic_report}\n\n## DO TODAY{actions}".strip()


def plain_digest(collected: dict) -> tuple[str, str]:
    """Explicit no-LLM mode: deterministic sections and a raw-digest subject."""
    return f"intel {collected['date']}: raw digest", safe_render(collected)


# ── Delivery + snapshot ─────────────────────────────────────────────────

def _md_to_html(md: str) -> str:
    """Minimal markdown -> styled HTML for the report's known shapes:
    ## headers, - bullets, | tables |, **bold**. Deliberately dependency-free."""
    import html as h
    import re as _re

    def inline(t):
        t = h.escape(t)
        return _re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", t)

    out, i, lines = [], 0, md.splitlines()
    while i < len(lines):
        line = lines[i].rstrip()
        if line.startswith("## "):
            out.append(f'<h2 style="font-family:\'Courier New\',monospace;font-size:13px;'
                       f'letter-spacing:2px;color:#1a1a1a;border-bottom:2px solid #1a1a1a;'
                       f'padding-bottom:6px;margin:28px 0 12px">{inline(line[3:]).upper()}</h2>')
        elif line.startswith("|"):
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                if not all(set(c) <= set("-: ") for c in cells):  # skip separator row
                    rows.append(cells)
                i += 1
            i -= 1
            table = ['<table style="border-collapse:collapse;width:100%;margin:8px 0 16px;'
                     'font-size:14px">']
            for ri, row in enumerate(rows):
                tag = "th" if ri == 0 else "td"
                style = ("border:1px solid #d0d0c8;padding:7px 10px;text-align:left;" +
                         ("background:#1a1a1a;color:#f5f5f0;font-family:\'Courier New\',"
                          "monospace;font-size:12px" if ri == 0 else "background:#ffffff"))
                table.append("<tr>" + "".join(
                    f'<{tag} style="{style}">{inline(c)}</{tag}>' for c in row) + "</tr>")
            table.append("</table>")
            out.append("".join(table))
        elif line.startswith("- "):
            items = []
            while i < len(lines) and lines[i].startswith("- "):
                items.append(f'<li style="margin:0 0 8px">{inline(lines[i][2:])}</li>')
                i += 1
            i -= 1
            out.append('<ul style="margin:8px 0 16px;padding-left:22px">' + "".join(items) + "</ul>")
        elif _re.match(r"^\d+\. ", line):
            items = []
            while i < len(lines) and _re.match(r"^\d+\. ", lines[i]):
                item_text = inline(_re.sub(r"^\d+\. ", "", lines[i]))
                items.append(f'<li style="margin:0 0 10px">{item_text}</li>')
                i += 1
            i -= 1
            out.append('<ol style="margin:8px 0 16px;padding-left:22px">' + "".join(items) + "</ol>")
        elif line.strip():
            out.append(f'<p style="margin:0 0 12px">{inline(line)}</p>')
        i += 1
    return "".join(out)


def send_email(subject: str, markdown: str) -> str:
    body = _md_to_html(markdown)
    html = (
        '<div style="background:#f5f5f0;padding:24px 8px">'
        '<div style="max-width:640px;margin:0 auto;background:#ffffff;'
        'border:2px solid #1a1a1a;padding:28px 32px;font-family:Georgia,serif;'
        'color:#1a1a1a;line-height:1.6;font-size:15px">'
        '<div style="font-family:\'Courier New\',monospace;font-size:11px;'
        'letter-spacing:3px;color:#777777;margin-bottom:4px">MORNING INTEL</div>'
        f'{body}'
        '<div style="margin-top:28px;padding-top:12px;border-top:1px solid #d0d0c8;'
        'font-family:\'Courier New\',monospace;font-size:11px;color:#999">'
        'gravel-race-automation / daily_intel.py &middot; trend snapshots: '
        'data/intel-snapshots/</div></div></div>'
    )
    code, body_resp = _http("https://api.resend.com/emails", data={
        "from": "Morning Intel <matti@gravelgodcycling.com>",
        "to": [INTEL_TO],
        "subject": subject,
        "html": html,
    }, headers={"Authorization": f"Bearer {os.environ['RESEND_API_KEY']}"})
    if code != 200:
        raise RuntimeError(f"Resend {code}: {body_resp[:200]}")
    return json.loads(body_resp).get("id", "")


def _public_object(value):
    return value if isinstance(value, dict) else {}


def _public_metrics(value, fields):
    return {key: number for key, number in _public_object(value).items()
            if key in fields and (type(number) is int or
                                  (type(number) is float and math.isfinite(number)))}


def _public_rows(value):
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _public_timestamp(value):
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value).isoformat()
        except ValueError:
            pass
    return None


def build_public_snapshot(collected: dict, today: str) -> dict:
    """Publish allowlisted metrics, never collector text, narration or person rows."""
    today = date.fromisoformat(today).isoformat()
    traffic = {}
    plan_fields = (
        "race_offer_seen_users", "plan_cta_users", "cta_unlabelled_users",
        "questionnaire_users", "form_start_users", "form_submit_users",
        "checkout_users", "plan_purchase_users",
    )
    channels = (
        "Direct", "Organic Search", "Organic Social", "Referral", "Email",
        "Paid Search", "Paid Social", "Cross-network", "Display", "Unassigned",
        "Organic Video", "Organic Shopping", "Paid Shopping", "Paid Video",
        "Affiliates", "Audio", "Mobile Push Notifications", "SMS", "AI Assistant",
    )
    for brand in BRANDS:
        ga4 = _public_object(_public_object(collected.get("ga4")).get(brand))
        plan = _public_object(ga4.get("plan_funnel"))
        traffic[brand] = {
            "ok": ga4.get("ok") is True,
            **_public_metrics(ga4, ("sessions", "users", "pageviews", "sessions_7d_avg",
                "sessions_28d", "yesterday_last_hour", "realtime_active_users", "abandoned_submits")),
            "yesterday_provisional": (ga4.get("yesterday_provisional")
                if type(ga4.get("yesterday_provisional")) is bool else None),
            "funnel": _public_metrics(ga4.get("funnel"), FUNNEL_STAGES),
            "funnel_28d": _public_metrics(ga4.get("funnel_28d"), FUNNEL_STAGES),
            "channel_mix": _public_metrics(ga4.get("channel_mix"), channels),
            "plan_funnel": {
                "available": plan.get("available") is True,
                **{window: _public_metrics(plan.get(window), plan_fields)
                   for window in ("yesterday", "28d")},
            },
        }

    ledger = _public_object(collected.get("commerce_ledger"))
    commerce = {"ok": ledger.get("ok") is True}
    if commerce["ok"]:
        orders = _public_rows(ledger.get("orders"))
        failures = [order for order in orders if order.get("success") is False]
        commerce.update(
            order_processing_records=len(orders),
            failed_processing_records=len(failures or _public_rows(ledger.get("failed_orders"))),
            recovery_records=len(_public_rows(ledger.get("recoveries"))),
            **_public_metrics(ledger, ("questionnaire_starts",)),
        )
        if "open_paid_orders" in ledger:
            awaiting = _public_rows(ledger["open_paid_orders"])
            commerce["awaiting_delivery_records"] = len(awaiting)
            commerce["overdue_delivery_records"] = sum(item.get("stale") is True for item in awaiting)
    mission = _public_object(collected.get("mission_control"))
    mission_public = {
        "ok": mission.get("ok") is True,
        **_public_metrics(mission, ("new_leads_24h", "countdown_enrollments",
            "emails_sent_24h", "opens_24h", "clicks_24h", "bounces_24h")),
        "leads_by_brand": _public_metrics(mission.get("leads_by_brand"), BRANDS),
    }

    revisions = {}
    for brand in BRANDS:
        revision = _public_object(_public_object(collected.get("ga4_revisions")).get(brand))
        if revision:
            revisions[brand] = {
                "date": _public_timestamp(revision.get("date")),
                **_public_metrics(revision, ("reported", "now")),
            }
    aeo = _public_object(collected.get("aeo"))
    aeo_brands = _public_object(aeo.get("brands"))
    workflow_runs = _public_object(_public_object(collected.get("workflows")).get("runs"))
    runs = {}
    for repo, workflow in HEALTH_WORKFLOWS:
        key = f"{repo.split('/')[1]}/{workflow}"
        run = _public_object(workflow_runs.get(key))
        if not run:
            continue
        conclusion = run.get("conclusion")
        runs[key] = {
            "conclusion": conclusion if conclusion in ("success", "failure", "cancelled",
                "skipped", "neutral", "timed_out", "action_required", "in-progress",
                "never-run", "startup_failure", "stale") else "unknown",
            "last_success_at": _public_timestamp(run.get("last_success_at")),
            **_public_metrics(run, ("age_hours",)),
        }

    changes = _public_object(collected.get("since_yesterday"))
    run_totals = {state: 0 for state in ("success", "failure", "other")}
    for run in _public_object(changes.get("runs_24h")).values():
        for state, count in _public_metrics(run, run_totals).items():
            run_totals[state] += count
    interpretation_ok = collected.get("interpretation_ok")
    issues = []
    if collected.get("report_issues"):
        issues.append("One or more private report checks need attention.")
    checkout = {}
    checkout_results = _public_object(collected.get("checkout"))
    for brand, meta in BRANDS.items():
        probe = _public_object(checkout_results.get(brand))
        checkout[brand] = {field: probe[field] for field in
                          ("ok", "health_ok", "stripe_checkout_ok", "plans_gated")
                          if type(probe.get(field)) is bool}
        if probe.get("ok") is False:
            issues.append(f"{meta['label']}: checkout probe failed.")
    overdue = commerce.get("overdue_delivery_records")
    if overdue:
        issues.append(f"Paid orders overdue for delivery: {overdue}.")
    subject = f"Morning Intel {today}"
    lines = ["## TOP LINE"]
    for brand, metrics in traffic.items():
        sessions = metrics.get("sessions", "unavailable") if metrics["ok"] else "unavailable"
        lines.append(f"- {BRANDS[brand]['label']}: sessions {sessions}.")
    lines.extend(["", "## CHECKOUT"])
    for brand, probe in checkout.items():
        if probe.get("ok") is False:
            status = "failed"
        elif probe.get("ok") is True:
            status = "plan purchases intentionally gated" if probe.get("plans_gated") else "healthy"
        else:
            status = "unavailable"
        lines.append(f"- {BRANDS[brand]['label']}: {status}.")
    lines.extend(["", "## OPERATIONS",
        f"- New leads (24h): {mission_public.get('new_leads_24h', 'unavailable')}.",
        f"- Emails sent (24h): {mission_public.get('emails_sent_24h', 'unavailable')}.",
        f"- Order processing records: {commerce.get('order_processing_records', 'unavailable')}.",
        f"- Processing failures: {commerce.get('failed_processing_records', 'unavailable')}.",
        f"- Paid orders awaiting delivery: {commerce.get('awaiting_delivery_records', 'unavailable')}.",
    ])
    if issues:
        lines.extend(["", "## BROKEN", *(f"- {issue}" for issue in issues)])
    return {
        "date": today, "subject": subject, "report": "\n".join(lines),
        "measurement_epochs": measurement_epochs_for_report(today),
        "interpretation_ok": interpretation_ok if type(interpretation_ok) is bool else None,
        "ga4": traffic, "ga4_revisions": revisions, "checkout": checkout,
        "mission_control": mission_public, "commerce_ledger": commerce,
        "constraint": {"assessment": "plan_funnel" if traffic["gravelgod"]["plan_funnel"]["available"]
                       else "data_insufficient"},
        "aeo": {"ok": aeo.get("ok") is True, "brands": {
            brand: _public_metrics(aeo_brands.get(brand),
                ("ai_referral_sessions", "ai_referral_delta", "llms_2xx", "llms_non_2xx",
                 "training_crawl", "user_fetch", "user_fetch_delta"))
            for brand in AEO_BRANDS}},
        "workflows": {"runs": runs},
        "since_yesterday": {
            **{f"{key}_count": len(_public_rows(changes.get(key)))
               for key in ("merged_prs", "closed_issues", "review_queue")},
            "run_totals": run_totals,
        },
        "report_issues": issues,
    }


_PUBLIC_SENSITIVE_TEXT = re.compile(
    r"(?i)[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}"
    r"|AIza[0-9A-Za-z_-]{35}|sk-ant-[0-9A-Za-z_-]{30,}|sb_secret_[0-9A-Za-z_-]{20,}"
)
_PUBLIC_PERSON_FIELDS = frozenset({
    "email", "customer_email", "buyer_email", "lead_email", "customer_name",
    "first_name", "last_name", "customer_id", "order_id", "phone", "contact",
})


def _validate_public_snapshot(snapshot: dict) -> None:
    if _PUBLIC_SENSITIVE_TEXT.search(json.dumps(snapshot, default=str)):
        raise ValueError("Public snapshot contains a sensitive text pattern.")

    def check_fields(value, path=()):
        if isinstance(value, list):
            for item in value:
                check_fields(item, path)
        elif isinstance(value, dict):
            for field, item in value.items():
                email_channel = (
                    len(path) == 3 and path[0] == "ga4" and path[2] == "channel_mix"
                    and field == "Email" and type(item) in (int, float)
                )
                if field.lower() in _PUBLIC_PERSON_FIELDS and not email_channel:
                    raise ValueError("Public snapshot contains a person-level field.")
                check_fields(item, path + (field,))

    check_fields(snapshot)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="skip the email send")
    ap.add_argument("--no-llm", action="store_true", help="skip interpretation")
    ap.add_argument("--no-email", action="store_true",
                    help="write only the public aggregate snapshot for Morning Console")
    ap.add_argument("--github-output", type=Path,
                    help="append the completed snapshot date to the Actions step output")
    args = ap.parse_args()
    if args.github_output and (not args.no_email or args.dry_run):
        ap.error("--github-output requires --no-email without --dry-run")

    today = date.today().isoformat()
    collected = {
        "date": today,
        "measurement_epochs": measurement_epochs_for_report(today),
        "ga4": {b: _safe(lambda b=b: collect_ga4(b)) for b in BRANDS},
        "endure_social_ga4": _safe(collect_endure_social_ga4),
        "checkout": {b: _safe(lambda b=b: collect_checkout(b)) for b in BRANDS},
        "mission_control": _safe(collect_mission_control),
        "commerce_ledger": _safe(collect_commerce_ledger),
        "social": _safe(collect_social),
        "workflows": _safe(collect_workflows),
        "aeo": _safe(collect_aeo),
        "seo": _safe(collect_seo),
        "since_yesterday": _safe(collect_since_yesterday),
    }
    collected["constraint"] = compute_constraint(collected["ga4"].get("gravelgod", {}))
    try:
        tracking_issue = detect_tracking_regression(
            collected, load_prior_snapshots(today))
    except Exception as e:
        tracking_issue = f"tracking-regression check crashed: {type(e).__name__}: {e}"
    collected["report_issues"] = [tracking_issue] if tracking_issue else []
    collected["ga4_revisions"] = compute_ga4_revisions(collected, load_prior_snapshots(today, 1))
    trend = load_trend()
    deterministic_report = safe_render(collected)

    if args.no_llm or args.no_email:
        # deliberately skipped, not broken — must not extend the failure streak
        collected["interpretation_ok"] = None
        subject, report = plain_digest(collected)
    else:
        try:
            subject, narration = interpret(collected, trend, deterministic_report)
            report = combine_report(narration, deterministic_report)
            collected["interpretation_ok"] = True
        except Exception as e:
            reason = str(e).replace("\n", " ")[:300] or type(e).__name__
            collected["interpretation_ok"] = False
            collected["report_issues"].append(f"interpretation unavailable: {reason}")
            deterministic_report = safe_render(collected)
            try:
                streak = interpretation_failure_streak(today)
            except Exception:
                streak = 1
            subject = f"intel {today}: INTERPRETATION BROKEN — day {streak}"
            report = f"INTERPRETATION UNAVAILABLE: {reason}\n\n{deterministic_report}"

    # persistence must never cost the email — snapshot failures ride in the report
    snapshot_written = False
    try:
        SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
        snapshot = build_public_snapshot(collected, today)
        _validate_public_snapshot(snapshot)
        subject_on_disk = snapshot.pop("subject")
        (SNAPSHOT_DIR / f"{today}.json").write_text(
            json.dumps(snapshot, indent=1, default=str))
        (SNAPSHOT_DIR / f"{today}.md").write_text(
            f"# {subject_on_disk}\n\n{snapshot['report']}\n")
        if args.github_output:
            with args.github_output.open("a", encoding="utf-8") as output:
                output.write(f"snapshot_date={today}\n")
        snapshot_written = True
        print(f"snapshot: data/intel-snapshots/{today}.json")
    except Exception as e:
        report += f"\n- BROKEN: snapshot write failed: {type(e).__name__}: {e}"
    print(f"subject:  Morning Intel {today}")

    if args.dry_run:
        print("\n" + report)
        return 0
    if args.no_email:
        print("email:    skipped (--no-email); snapshot is the product")
        return 0 if snapshot_written else 1
    msg_id = send_email(subject, report)
    print(f"sent:     {msg_id} → {INTEL_TO}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Email a visitor the race-planner result they are looking at.

One request, one email, sent before the page is answered
(docs/specs/planner-result-email.md). deliver() returns only when Resend gave
back a message id; anything else raises NotSent, so the page never says "Sent"
about an email that did not go.

The page sends the exact text it shows. Every value must match its own pattern
in planner_result_contract.json; climb and course names are the only free words
and are cleaned here, and the race's name comes from the site's own race list.
The Origin check in the Worker can be faked outside a browser, so this is what
stops anyone sending their own words from our domain.
"""

import asyncio
import hashlib
import json
import logging
import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from html import escape
from pathlib import Path

from mission_control import supabase_client as db
from mission_control.config import BRAND_SEQUENCE_SENDERS, BRAND_SITE_URLS, RESEND_API_KEY
from mission_control.sequences.planner_result import BY_BRAND
from mission_control.services import race_countdown, sequence_engine as engine

logger = logging.getLogger(__name__)

SOURCE = "planner_result"
CONTRACT = json.loads(
    (Path(__file__).resolve().parent.parent / "planner_result_contract.json").read_text(encoding="utf-8"))
_PATTERNS = {name: re.compile(p, re.ASCII) for name, p in CONTRACT["patterns"].items()}

MAX_PER_ADDRESS = 5      # per 24 hours
MAX_ALL_BRANDS = 200     # per 24 hours, across every address
_WINDOW = timedelta(hours=24)
_MARKER = "<!--PLANNER_RESULT-->"
_send_lock = asyncio.Lock()


class BadResult(ValueError):
    """The page sent something it could not have been showing."""


class NotSent(Exception):
    """Nothing went out. `status` is what the Worker should tell the page."""

    def __init__(self, reason: str, status: int = 503):
        super().__init__(reason)
        self.status = status


# ---------- reading what the page sent ----------

def clean_name(value, fallback: str) -> str:
    """A climb or course name with nothing in it that could be a link or markup."""
    name = re.sub(r"\s+", " ", value).strip() if isinstance(value, str) else ""
    allowed = re.fullmatch(r"[\w '’()\[\].,:&/+·%!–—\-]{1,60}", name)
    linky = re.search(r"https?|www|//|\.[^\W\d_]", name, re.IGNORECASE)
    return name if allowed and not linky else fallback


def _value(pattern: str, value, key: str) -> str:
    text = str(value) if isinstance(value, int) and not isinstance(value, bool) else value
    if not isinstance(text, str) or not _PATTERNS[pattern].fullmatch(text):
        raise BadResult(f"{key} is not a planner value")
    return text


def read_result(raw, brand: str) -> dict:
    """The page's result, checked field by field. Unknown keys are dropped."""
    if not isinstance(raw, dict):
        raise BadResult("no result")
    kind = raw.get("kind")
    rules = CONTRACT["kinds"].get(kind) if isinstance(kind, str) else None
    if not rules or rules["brand"] != brand:
        raise BadResult("unknown kind of result")
    result = {"kind": kind}
    for key, pattern in rules["fields"].items():
        if raw.get(key) not in (None, ""):
            result[key] = _value(pattern, raw[key], key)
    for key in rules["names"]:
        name = clean_name(raw.get(key), "")
        if name:
            result[key] = name
    for key, table in rules["rows"].items():
        rows = raw.get(key)
        if not rows:
            continue
        if not isinstance(rows, list) or len(rows) > table["max"]:
            raise BadResult(f"{key} is not a planner table")
        kept = []
        for i, row in enumerate(rows, 1):
            if not isinstance(row, list) or len(row) != len(table["columns"]):
                raise BadResult(f"{key} is not a planner table")
            kept.append([
                clean_name(cell, f"Climb {i}") if column == "name" else _value(column, cell, key)
                for column, cell in zip(table["columns"], row)
            ])
        result[key] = kept
    missing = [key for key in rules["required"] if key not in result]
    if missing:
        raise BadResult(f"missing {', '.join(missing)}")
    return result


# ---------- the email ----------

_LOOK = {
    "gravelgod": {"accent": "#1A8A82", "ink": "#2b2b2b", "soft": "#8c7568", "line": "#d4c5b9", "panel": "#f5efe6"},
    "roadielabs": {"accent": "#b3302a", "ink": "#1a1a1a", "soft": "#666666", "line": "#d0d0c8", "panel": "#ffffff"},
    "xcskilabs": {"accent": "#d96b43", "ink": "#142a3c", "soft": "#5c6f78", "line": "#c8d2d6", "panel": "#ffffff"},
}
_ANCHOR = {"gravelgod": "finish-time", "roadielabs": "climb-pacing", "xcskilabs": "ski-simulator"}
_MONO = "font-family:'Courier New',monospace"


def _join(*parts) -> str:
    return ", ".join(p for p in parts if p)


def _summary(r: dict) -> tuple[str, str, list[tuple[str, str]], str]:
    """(headline label, headline, lines, what it was worked out from)."""
    kind = r["kind"]
    get = r.get
    stops = f"{r['stopped_min']} min stopped" if get("stopped_min") else ""
    fuel = _join(get("carbs_hr"), get("carbs_total") and f"{r['carbs_total']} in total")
    if kind == "gravel":
        climb = ""
        if all(get(k) for k in ("climb_start", "climb_length", "climb_grade", "climb_time")):
            climb = (f"starts at {r['climb_start']}, {r['climb_length']} at {r['climb_grade']}, {r['climb_time']}"
                     + (f" at {r['climb_w']} W" if get("climb_w") else ""))
        return "Riding time", r["riding_time"], [
            (f"Finish, with {stops}" if stops else "Finish", get("finish_time") or ""),
            ("Effort", _join(f"IF {r['effort_if']}", get("np_w") and f"{r['np_w']} W normalized")),
            ("Carbs an hour", get("carbs_hr") or ""),
            ("Carbs in total", get("carbs_total") or ""),
            ("Fluid an hour", get("fluid_hr") or ""),
            ("Sodium an hour", get("sodium_hr") or ""),
            ("Longest climb", climb),
        ], _join(get("ftp_w") and f"{r['ftp_w']} W FTP", get("weight"))
    if kind == "ski":
        return "Finish time", r["finish_time"], [
            ("Average speed", r["avg_speed"]),
            ("Pace", r["pace"]),
            ("Wave" if "Wave" in (get("wave") or "") else "Pace group", get("wave") or ""),
            ("Carbs", fuel),
        ], _join(get("course"), get("flat_speed") and f"{r['flat_speed']} on the flat", get("snow"), stops)
    rider = _join(get("course"), get("ftp_w") and f"{r['ftp_w']} W FTP", get("weight"),
                  get("bike") and f"{r['bike']} bike and gear", stops)
    climbing = [("Climb power", r["climb_power"]), ("Climbing rate at 7%", get("vam") or "")]
    if kind == "road":
        return "Finish time", r["finish_time"], [("Average speed", r["avg_speed"]), *climbing, ("Carbs", fuel)], rider
    if kind == "road_climbs":
        return "Time on the key climbs", r["climbs_total"], climbing, rider
    return "Climb power", r["climb_power"], climbing[1:], rider


def _table(look: dict, head: list[str], rows: list[list[str]]) -> str:
    cell = f"padding:7px 8px 7px 0;border-bottom:1px solid {look['line']};text-align:left;font-size:13px;vertical-align:top"
    th = "".join(f'<th style="{cell};{_MONO};font-size:11px;color:{look["soft"]};font-weight:normal">{escape(h)}</th>' for h in head)
    trs = "".join("<tr>" + "".join(f'<td style="{cell}">{escape(c)}</td>' for c in row) + "</tr>" for row in rows)
    return (f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse;margin:18px 0 0">'
            f"<tr>{th}</tr>{trs}</table>")


def result_html(r: dict, brand: str, race_slug: str) -> str:
    """The result as an email-safe block. Every value is escaped."""
    look = _LOOK[brand]
    label, headline, lines, inputs = _summary(r)
    rows = "".join(
        f'<tr><td style="padding:7px 12px 7px 0;border-top:1px solid {look["line"]};color:{look["soft"]};font-size:14px;vertical-align:top">{escape(k)}</td>'
        f'<td style="padding:7px 0;border-top:1px solid {look["line"]};font-size:15px;text-align:right">{escape(v)}</td></tr>'
        for k, v in lines if v)
    tables = ""
    if r.get("climbs"):
        tables += _table(look, ["Climb", "Length", "Grade", "Time", "Speed"], r["climbs"])
    if r.get("grades"):
        up = "Time per 328 ft up" if "mph" in r["grades"][0][1] else "Time per 100 m up"
        tables += _table(look, ["Grade", "Speed", up], r["grades"])
    if r.get("hours"):
        tables += _table(look, ["Riding hour", "Where", "Carbs so far"], r["hours"])
    site = BRAND_SITE_URLS[brand]
    links = ""
    if race_slug:
        a = f'style="color:{look["ink"]}"'
        links = (f'<p style="margin:16px 0 0;font-size:14px"><a {a} href="{site}/race/{race_slug}/#{_ANCHOR[brand]}">Change the numbers</a>'
                 f' &nbsp;&middot;&nbsp; <a {a} href="{site}/race/{race_slug}/prep-kit/">Open the prep kit</a></p>')
    based = (f'<p style="margin:14px 0 0;font-size:13px;color:{look["soft"]}">Worked out from {escape(inputs)}.</p>'
             if inputs else "")
    return (
        f'<div style="margin:0 0 22px;padding:18px 20px;background:{look["panel"]};border:1px solid {look["line"]};border-top:5px solid {look["accent"]}">'
        f'<p style="margin:0;{_MONO};font-size:12px;color:{look["soft"]}">{escape(label)}</p>'
        f'<p style="margin:4px 0 14px;font-size:32px;line-height:1.15;color:{look["accent"]}"><b>{escape(headline)}</b></p>'
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse">{rows}</table>'
        f"{tables}{based}{links}</div>")


def subject_for(r: dict, race_name: str) -> str:
    if r["kind"] == "road_climbs":
        return f"your {race_name} climbs: {r['climbs_total']}"
    if r["kind"] == "road_grades":
        return f"your {race_name} climbing numbers"
    return f"your {race_name} time: {r.get('finish_time') or r['riding_time']}"


def build_email(r: dict, brand: str, race_slug: str, race_name: str, email: str) -> tuple[str, str]:
    """(subject, html) exactly as sent."""
    seq = BY_BRAND[brand]
    step = seq["variants"]["A"]["steps"][0]
    html = engine._render_template(
        step["template"],
        {"contact_email": email, "contact_name": "", "sequence_id": seq["id"],
         "source_data": {"brand": brand, "race_name": race_name, "race_slug": race_slug}},
        brand=brand)
    if _MARKER not in html:
        raise RuntimeError(f"{step['template']} has no {_MARKER}")
    html = html.replace(_MARKER, result_html(r, brand, race_slug))
    html = engine._inject_utm_params(html, sequence_id=seq["id"], variant="A", step_index=0, brand=brand)
    return subject_for(r, race_name), engine._inject_unsubscribe(html, email, brand)


# ---------- the race ----------

_NAMES_TTL = 6 * 3600
_NAMES_RETRY = 600
_race_names: dict[str, dict[str, str]] = {}
_names_due: dict[str, float] = {}


def _names_for(brand: str) -> dict[str, str]:
    """{slug: name} from the brand site's own race list, last good copy kept.
    Empty only when the list has never loaded in this process."""
    if time.monotonic() >= _names_due.get(brand, 0):
        try:
            races = race_countdown._get_json(f"{BRAND_SITE_URLS[brand]}/race-dates.json")["races"]
            names = {r["slug"]: r["name"] for r in races if r.get("slug") and r.get("name")}
            if not names:
                raise ValueError("no races in it")
            _race_names[brand] = names
            _names_due[brand] = time.monotonic() + _NAMES_TTL
        except Exception as e:
            logger.warning("race names for %s did not load: %r", brand, e)
            _names_due[brand] = time.monotonic() + _NAMES_RETRY
    return _race_names.get(brand, {})


def race_for(brand: str, race_slug) -> tuple[str, str]:
    """(slug, name) of a race this brand really has a page for."""
    slug = race_slug.strip().lower() if isinstance(race_slug, str) else ""
    if not engine._SLUG_RE.match(slug) or len(slug) > 100:
        raise BadResult("no such race")
    names = _names_for(brand)
    if names and slug not in names:
        raise BadResult("no such race")
    return slug, names.get(slug) or slug.replace("-", " ").title()


# ---------- sending ----------

_REQUEST_ID = re.compile(r"[A-Za-z0-9-]{16,64}")


def is_own_mailbox(email: str, brand: str) -> bool:
    """Our shared mailbox, with or without a +tag: the only address that can
    receive one while the copy is unapproved. Never treated as a lead."""
    own_local, _, own_domain = BRAND_SEQUENCE_SENDERS[brand]["reply_to"].lower().rpartition("@")
    local, _, domain = email.lower().rpartition("@")
    return bool(own_local) and domain == own_domain and local.split("+", 1)[0] == own_local.split("+", 1)[0]


def _send_token(request_id, email: str, brand: str, slug: str, result: dict) -> str:
    """The same token for a retry of the same request, so it can neither send
    nor count twice. Random when the page gave no usable request id."""
    if not isinstance(request_id, str) or not _REQUEST_ID.fullmatch(request_id):
        return secrets.token_hex(16)
    same = json.dumps([request_id, email.lower(), brand, slug, result], sort_keys=True)
    return hashlib.sha256(same.encode()).hexdigest()[:32]


def _surely_not_sent(error: Exception) -> bool:
    """True when Resend answered and refused. A timeout, a 5xx or a 409 (the
    same request is still running) leaves it unknown."""
    code = str(getattr(error, "code", ""))
    return code.startswith("4") and code != "409"


def _recent_sends(match: dict | None = None) -> int:
    templates = [s["variants"]["A"]["steps"][0]["template"] for s in BY_BRAND.values()]
    cutoff = (datetime.now(timezone.utc) - _WINDOW).isoformat()
    q = db._table("gg_sequence_sends").select("id").in_("template", templates).gte("sent_at", cutoff)
    for key, val in (match or {}).items():
        q = q.eq(key, val)
    return len(q.execute().data or [])


def _row_for(email: str, brand: str) -> tuple[dict, bool]:
    """The person's one planner row for this brand, and whether it was just made.

    Written as completed with nothing due, so the 15-minute job never sends it.
    It names no race yet: a race on the row starts the race-date emails, and
    this person has not been sent anything (see _record_sent)."""
    seq_id = BY_BRAND[brand]["id"]
    existing = db.select_one("gg_sequence_enrollments", match={"sequence_id": seq_id, "contact_email": email})
    if existing:
        return existing, False
    return db.insert("gg_sequence_enrollments", {
        "sequence_id": seq_id, "variant": "A", "contact_email": email, "contact_name": "",
        "source": SOURCE, "source_data": {"brand": brand}, "current_step": 1, "status": "completed",
        "completed_at": datetime.now(timezone.utc).isoformat(), "next_send_at": None,
    }), True


def _record_sent(enrollment: dict, email: str, brand: str, slug: str, name: str, headline: str) -> dict:
    """Put the race and the headline time on the row, now that the email went.

    Weight and FTP are not kept. The status is never touched, and the row is
    read again so an opt-out made meanwhile survives. Our own test sends get no
    race, so they never start the race-date emails."""
    now = db.select_one("gg_sequence_enrollments", match={"id": enrollment["id"]}) or enrollment
    data = {**(now.get("source_data") or {}), "brand": brand, "race_name": name, "planner_time": headline}
    if not is_own_mailbox(email, brand):
        data["race_slug"] = slug
    db.update("gg_sequence_enrollments", {"source_data": data}, {"id": enrollment["id"]})
    return data


async def deliver(email: str, brand: str, race_slug, raw_result, request_id=None) -> dict:
    """Send the result now. Returns {"sequence_id", "source_data", "is_new"}.

    Raises BadResult for a request the page could not have made, NotSent when
    nothing went out or we cannot tell. Asking again with the same request_id
    is always safe."""
    result = read_result(raw_result, brand)
    headline = result[CONTRACT["kinds"][result["kind"]]["headline"]]

    domain = email.rpartition("@")[2].strip().lower().rstrip(".")
    if any(domain == base or domain.endswith("." + base) for base in engine._RESERVED_RECIPIENT_DOMAINS):
        raise NotSent("reserved example address")
    seq = BY_BRAND[brand]
    if not seq["active"] and not is_own_mailbox(email, brand):
        raise NotSent("not switched on yet")
    if not RESEND_API_KEY:
        raise NotSent("no Resend key")

    slug, name = await asyncio.to_thread(race_for, brand, race_slug)
    subject, html = build_email(result, brand, slug, name, email)
    template = seq["variants"]["A"]["steps"][0]["template"]
    token = _send_token(request_id, email, brand, slug, result)

    # One at a time while counting and claiming, so a burst cannot slip past a cap.
    async with _send_lock:
        claim = earlier = db.select_one("gg_sequence_sends", match={"reply_token": token})
        if not earlier and _recent_sends() >= MAX_ALL_BRANDS:
            db.log_action("planner_result_capped", "webhook", brand, f"{MAX_ALL_BRANDS} sent in 24 hours")
            raise NotSent("daily cap")
        enrollment, made_row = _row_for(email, brand)
        is_new = "planner_time" not in (enrollment.get("source_data") or {})
        if earlier and earlier.get("resend_id"):
            return {"sequence_id": seq["id"], "source_data": enrollment.get("source_data") or {}, "is_new": False}
        if not earlier:
            if _recent_sends({"enrollment_id": enrollment["id"]}) >= MAX_PER_ADDRESS:
                raise NotSent("address cap", status=429)
            claim = db.insert("gg_sequence_sends", {
                "enrollment_id": enrollment["id"], "step_index": 0, "template": template,
                "subject": subject, "status": "sending", "reply_token": token,
                "sent_at": datetime.now(timezone.utc).isoformat(),
            })

    try:
        resend_id = await asyncio.to_thread(
            engine._send_email_sync, email, subject, html, brand, token, f"planner-result/{token}")
        if not resend_id:
            raise RuntimeError("Resend returned no message id")
    except Exception as e:
        logger.exception("planner result not sent (%s)", brand)
        # Refused: leave no trace of an email that never was. Unknown: keep the
        # claim, so it counts towards the cap and a retry picks it up.
        if _surely_not_sent(e) and not earlier:
            db.delete("gg_sequence_sends", {"id": claim["id"]})
            if made_row:
                db.delete("gg_sequence_enrollments", {"id": enrollment["id"]})
        db.log_action("sequence_send_error", "enrollment", str(enrollment["id"]), f"planner result: {e}"[:500])
        raise NotSent("send failed") from e

    # It went. A failed bookkeeping write must not turn that into "not sent".
    source_data = enrollment.get("source_data") or {}
    try:
        from mission_control.services.lead_nurture import classify_question
        db.update("gg_sequence_sends", {
            "resend_id": resend_id, "status": "sent", "question_type": classify_question(html),
        }, {"id": claim["id"]})
        source_data = _record_sent(enrollment, email, brand, slug, name, headline)
    except Exception:
        logger.exception("planner result sent but not fully recorded (%s)", resend_id)
    return {"sequence_id": seq["id"], "source_data": source_data, "is_new": is_new}


def open_deal(email: str, brand: str, source_data: dict) -> None:
    """The same deal record any new lead gets, unless they have opted out."""
    if is_own_mailbox(email, brand) or engine._opted_out(email):
        return
    if db.select_one("gg_sequence_enrollments", match={"contact_email": email, "status": "unsubscribed"}):
        return
    if db.select_one("gg_deals", match={"contact_email": email}):
        return
    from mission_control.services.deals import create_deal
    create_deal(email=email, name="", race_name=source_data.get("race_name", ""),
                race_slug=source_data.get("race_slug", ""), source=SOURCE, value=249.00)

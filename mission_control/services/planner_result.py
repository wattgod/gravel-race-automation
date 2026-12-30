"""Email a visitor the race-planner result they are looking at.

One request, one email, sent before the page is answered
(docs/specs/planner-result-email.md). deliver() returns only when Resend gave
back a message id; anything else raises NotSent, so the page never says "Sent"
about an email that did not go.

The page sends the exact text it shows, and nothing it sends is free words.
Every value must match its own pattern in planner_result_contract.json; the
race's name comes from the site's own race list, and a climb or course name is
used only when the site's own page for that race shows it. The Origin check in
the Worker can be faked outside a browser, so this is what stops anyone sending
their own words from our domain.
"""

import asyncio
import hashlib
import json
import logging
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from html import escape
from pathlib import Path

import httpx

from mission_control import supabase_client as db
from mission_control.config import BRAND_SEQUENCE_SENDERS, BRAND_SITE_URLS, RESEND_API_KEY
from mission_control.sequences.planner_result import BY_BRAND, is_waiting
from mission_control.services import race_countdown, sequence_engine as engine

logger = logging.getLogger(__name__)

SOURCE = "planner_result"
CONTRACT = json.loads(
    (Path(__file__).resolve().parent.parent / "planner_result_contract.json").read_text(encoding="utf-8"))
_PATTERNS = {name: re.compile(p, re.ASCII) for name, p in CONTRACT["patterns"].items()}

MAX_PER_ADDRESS = 5      # per 24 hours
MAX_ALL_BRANDS = 200     # per 24 hours, across every address
_WINDOW = timedelta(hours=24)
_RETRY_FOR = timedelta(hours=23)  # Resend forgets an idempotency key after 24
_MARKER = "<!--PLANNER_RESULT-->"
_claim_lock = threading.Lock()


class BadResult(ValueError):
    """The page sent something it could not have been showing."""


class NotSent(Exception):
    """Nothing went out. `status` is what the Worker should tell the page."""

    def __init__(self, reason: str, status: int = 503):
        super().__init__(reason)
        self.status = status


# ---------- reading what the page sent ----------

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
        if isinstance(raw.get(key), str):
            result[key] = raw[key]  # checked against the race page in use_page_names
    for key, table in rules["rows"].items():
        rows = raw.get(key)
        if not rows:
            continue
        if not isinstance(rows, list) or len(rows) > table["max"]:
            raise BadResult(f"{key} is not a planner table")
        kept = []
        for row in rows:
            if not isinstance(row, list) or len(row) != len(table["columns"]):
                raise BadResult(f"{key} is not a planner table")
            kept.append([
                str(cell) if column == "name" else _value(column, cell, key)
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
    if r.get("finish_time"):
        return f"your {race_name} time: {r['finish_time']}"
    return f"your {race_name} riding time: {r['riding_time']}"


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


# ---------- the race, in the site's own words ----------

_KEEP = 6 * 3600
_FETCH_TIMEOUT = 5
_kept: dict[str, tuple[float, object]] = {}


def _fetch(url: str) -> str:
    resp = httpx.get(url, headers=race_countdown._fetch_headers(), timeout=_FETCH_TIMEOUT)
    resp.raise_for_status()
    return resp.text


def _from_site(url: str, read):
    """read(the text at url), kept 6 hours. When it cannot be had, the last
    good copy, or None if there never was one."""
    until, value = _kept.get(url, (0.0, None))
    if value is None or time.monotonic() >= until:
        try:
            value = read(_fetch(url))
            _kept[url] = (time.monotonic() + _KEEP, value)
        except Exception as e:
            logger.warning("%s could not be read: %r", url, e)
    return value


def _race_list(text: str) -> dict[str, str]:
    names = {r["slug"]: r["name"] for r in json.loads(text)["races"] if r.get("slug") and r.get("name")}
    if not names:
        raise ValueError("no races in it")
    return names


def _names_on_page(html: str) -> set[str]:
    """Every climb and course name in the Roadie planner's own settings."""
    cfg = json.loads(re.search(r'id="rl-explorer-config"[^>]*>(.*?)</script>', html, re.S).group(1))
    climbs = [(c["name"], c.get("category")) for c in cfg.get("climbs") or []]
    return ({name + (f" ({category})" if category else "") for name, category in climbs}
            | {v["label"] for v in cfg.get("variants") or []})


def race_for(brand: str, race_slug) -> tuple[str, str]:
    """(slug, name) of a race this brand has a page for."""
    slug = race_slug.strip().lower() if isinstance(race_slug, str) else ""
    names = _from_site(f"{BRAND_SITE_URLS[brand]}/race-dates.json", _race_list)
    if names is None:
        raise NotSent("the race list could not be read")
    if slug not in names:
        raise BadResult("no such race")
    return slug, names[slug]


def use_page_names(result: dict, brand: str, slug: str) -> dict:
    """The result with only names the race's own page shows. Any other climb
    becomes "Climb 1", "Climb 2"; any other course name is left out."""
    rules = CONTRACT["kinds"][result["kind"]]
    named = {key for key, table in rules["rows"].items() if table["columns"][0] == "name" and result.get(key)}
    given = [key for key in rules["names"] if key in result]
    if not named and not given:
        return result
    known = _from_site(f"{BRAND_SITE_URLS[brand]}/race/{slug}/", _names_on_page) or set()
    out = {k: v for k, v in result.items() if k not in given or v in known}
    for key in named:
        out[key] = [[row[0] if row[0] in known else f"Climb {i}", *row[1:]]
                    for i, row in enumerate(result[key], 1)]
    return out


# ---------- sending ----------

_REQUEST_ID = re.compile(r"[A-Za-z0-9-]{16,64}")


def is_own_mailbox(email: str, brand: str) -> bool:
    """Our shared mailbox, with or without a +tag: the only address that can
    receive one while the copy is unapproved. Never treated as a lead."""
    own_local, _, own_domain = BRAND_SEQUENCE_SENDERS[brand]["reply_to"].lower().rpartition("@")
    local, _, domain = email.lower().rpartition("@")
    return bool(own_local) and domain == own_domain and local.split("+", 1)[0] == own_local.split("+", 1)[0]


def _send_token(request_id: str, email: str, brand: str, slug: str, result: dict) -> str:
    """The same token for a retry of the same request, so it can neither send
    nor count twice."""
    same = json.dumps([request_id, email.lower(), brand, slug, result], sort_keys=True)
    return hashlib.sha256(same.encode()).hexdigest()[:32]


def _surely_not_sent(error: Exception) -> bool:
    """True when Resend answered and refused. A timeout, a 5xx or a 409 (this
    key is in use, or was used for a slightly different email) leaves it unknown."""
    code = str(getattr(error, "code", ""))
    return code.startswith("4") and code != "409"


def _recent_sends(enrollment_ids: list | None = None) -> int:
    templates = [s["variants"]["A"]["steps"][0]["template"] for s in BY_BRAND.values()]
    cutoff = (datetime.now(timezone.utc) - _WINDOW).isoformat()
    q = db._table("gg_sequence_sends").select("id").in_("template", templates).gte("sent_at", cutoff)
    if enrollment_ids is not None:
        q = q.in_("enrollment_id", enrollment_ids)
    return len(q.execute().data or [])


def _claim(email: str, brand: str, token: str, subject: str) -> tuple[dict, dict, bool]:
    """(the person's planner row, the send row, was that send row already here).

    The planner row starts "paused" with no race on it. Every other email job
    leaves it alone until _record says the email went. One claim at a time, so
    a burst cannot slip past a cap."""
    with _claim_lock:
        return _claim_one(email, brand, token, subject)


def _drop(row: dict, send: dict) -> None:
    """Resend refused, so there was no email. The person's row goes too when it
    was only waiting on this one; an opt-out made meanwhile changed its status,
    and then it stays."""
    db.delete("gg_sequence_sends", {"id": send["id"], "status": "sending"})
    if is_waiting(row) and not db.select("gg_sequence_sends", match={"enrollment_id": row["id"]}):
        db.delete("gg_sequence_enrollments", {"id": row["id"], "status": "paused"})


def _claim_one(email: str, brand: str, token: str, subject: str) -> tuple[dict, dict, bool]:
    seq = BY_BRAND[brand]
    send = db.select_one("gg_sequence_sends", match={"reply_token": token})
    if send:
        return db.select_one("gg_sequence_enrollments", match={"id": send["enrollment_id"]}), send, True

    if _recent_sends() >= MAX_ALL_BRANDS:
        db.log_action("planner_result_capped", "webhook", brand, f"{MAX_ALL_BRANDS} sent in 24 hours")
        raise NotSent("daily cap")
    ours = {s["id"] for s in BY_BRAND.values()}
    rows = [r for r in db.select("gg_sequence_enrollments", match={"contact_email": email})
            if r.get("sequence_id") in ours]
    if rows and _recent_sends([r["id"] for r in rows]) >= MAX_PER_ADDRESS:
        raise NotSent("address cap", status=429)

    now = datetime.now(timezone.utc).isoformat()
    row = next((r for r in rows if r["sequence_id"] == seq["id"]), None) or db.insert("gg_sequence_enrollments", {
        "sequence_id": seq["id"], "variant": "A", "contact_email": email, "contact_name": "",
        "source": SOURCE, "source_data": {"brand": brand}, "current_step": 1, "status": "paused",
        "next_send_at": None,
    })
    return row, db.insert("gg_sequence_sends", {
        "enrollment_id": row["id"], "step_index": 0, "subject": subject,
        "template": seq["variants"]["A"]["steps"][0]["template"],
        "status": "sending", "reply_token": token, "sent_at": now,
    }), False


def _record(row: dict, send: dict, resend_id: str, html: str, new_data: dict, own: bool) -> dict:
    """The email went: put the race and headline time on the person's row.

    Weight and FTP are not kept. The row is read again so an opt-out made
    meanwhile survives, and only a row still waiting on its first email changes
    status. Our own test sends keep no race or time and stay paused, so they
    start nothing else. The send is marked last: if any of this fails, asking
    again gets the same id from Resend and finishes the job."""
    from mission_control.services.lead_nurture import classify_question

    now = db.select_one("gg_sequence_enrollments", match={"id": row["id"]}) or row
    before = now.get("source_data") or {}
    data = {**before, **new_data}
    if own:
        data.pop("race_slug", None)
        data.pop("planner_time", None)
    elif "planner_time" not in before:
        open_deal(email=row["contact_email"], brand=new_data["brand"], source_data=data)
        db.update("gg_sequence_enrollments",
                  {"status": "completed", "completed_at": datetime.now(timezone.utc).isoformat()},
                  {"id": row["id"], "status": "paused"})
    db.update("gg_sequence_enrollments", {"source_data": data}, {"id": row["id"]})
    db.update("gg_sequence_sends",
              {"resend_id": resend_id, "status": "sent", "question_type": classify_question(html)},
              {"id": send["id"]})
    return data


async def deliver(email: str, brand: str, race_slug, raw_result, request_id) -> dict:
    """Send the result now. Returns {"sequence_id", "source_data", "is_new"}.

    Raises BadResult for a request the page could not have made, NotSent when
    nothing went out or we cannot tell. Asking again with the same request_id
    is always safe."""
    if not isinstance(request_id, str) or not _REQUEST_ID.fullmatch(request_id):
        raise BadResult("no request id")
    result = read_result(raw_result, brand)
    headline = result[CONTRACT["kinds"][result["kind"]]["headline"]]

    domain = email.rpartition("@")[2].strip().lower().rstrip(".")
    if any(domain == base or domain.endswith("." + base) for base in engine._RESERVED_RECIPIENT_DOMAINS):
        raise BadResult("reserved example address")
    seq = BY_BRAND[brand]
    own = is_own_mailbox(email, brand)
    if not seq["active"] and not own:
        raise NotSent("not switched on yet")
    if not RESEND_API_KEY:
        raise NotSent("no Resend key")

    slug, name = await asyncio.to_thread(race_for, brand, race_slug)
    token = _send_token(request_id, email, brand, slug, result)
    result = await asyncio.to_thread(use_page_names, result, brand, slug)
    subject, html = build_email(result, brand, slug, name, email)

    row, send, seen = await asyncio.to_thread(_claim, email, brand, token, subject)
    source_data = row.get("source_data") or {}
    if send.get("resend_id"):
        return {"sequence_id": seq["id"], "source_data": source_data, "is_new": False}
    if seen and datetime.fromisoformat(str(send["sent_at"]).replace("Z", "+00:00")) < datetime.now(timezone.utc) - _RETRY_FOR:
        raise NotSent("too late to try this one again")

    try:
        resend_id = await asyncio.to_thread(
            engine._send_email_sync, email, subject, html, brand, token, f"planner-result/{token}")
        if not resend_id:
            raise RuntimeError("Resend returned no message id")
    except Exception as e:
        logger.exception("planner result not sent (%s)", brand)
        # Refused: drop the claim, there was no email. Unknown: keep it, so it
        # counts towards the cap and a retry picks it up.
        if _surely_not_sent(e) and not seen:
            await asyncio.to_thread(_drop, row, send)
        await asyncio.to_thread(
            db.log_action, "sequence_send_error", "enrollment", str(row["id"]), f"planner result: {e}"[:500])
        raise NotSent("send failed") from e

    # It went. A failed bookkeeping write must not turn that into "not sent".
    is_new = not own and "planner_time" not in source_data
    # A grades-only page has no time: its headline is watts and W/kg, which
    # together give the rider's weight, so that is never stored.
    kept_time = "" if result["kind"] == "road_grades" else headline
    new_data = {"brand": brand, "race_name": name, "race_slug": slug, "planner_time": kept_time}
    for tries_left in (1, 0):
        try:
            source_data = await asyncio.to_thread(_record, row, send, resend_id, html, new_data, own)
            break
        except Exception:
            logger.exception("planner result sent but not fully recorded (%s), tries left %d", resend_id, tries_left)
            source_data = {**source_data, **new_data}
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

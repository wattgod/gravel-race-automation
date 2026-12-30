"""The planner-result email: what the page may send, when it counts as sent,
and what is kept (docs/specs/planner-result-email.md)."""

import asyncio
import copy
import itertools
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest

from mission_control.sequences import get_sequence
from mission_control.sequences.planner_result import BY_BRAND, is_waiting
from mission_control.services import lead_nurture, planner_result as pr, sequence_engine as engine, win_back

OWN = "gravelgodcoaching+planner@gmail.com"
RIDER = "rider@riders.test"
REQ = "3f2a9c1e-7a55-4f0b-9a35-0d9b7a1c2e44"
AUTH = {"Authorization": "Bearer test-secret-123"}
RACES = {
    "gravelgod": [{"slug": "unbound-200", "name": "Unbound 200"}, {"slug": "just-gravel", "name": "JUST.GRAVEL"}],
    "roadielabs": [{"slug": "letape-du-tour", "name": "L'Étape du Tour de France"}],
    "xcskilabs": [{"slug": "vasaloppet", "name": "Vasaloppet"}],
}

GRAVEL = {
    "kind": "gravel", "riding_time": "11:42–13:05", "finish_time": "12:12–13:35", "stopped_min": 30,
    "effort_if": "0.68", "np_w": "170", "ftp_w": "250", "weight": "165 lb",
    "carbs_hr": "60–90 g", "carbs_total": "702–1178 g", "fluid_hr": "17–25 oz", "sodium_hr": "500–1,000 mg",
    "climb_start": "72.4 mi", "climb_length": "1.2 mi", "climb_grade": "5.1%",
    "climb_time": "about 9 minutes", "climb_w": "210",
    "hours": [["1", "17.1 mi", "60–90 g"], ["2", "34.0 mi", "120–180 g"]],
}
ROAD = {
    "kind": "road", "finish_time": "5h 12m", "avg_speed": "17.3 mph", "climb_power": "225 W · 3.13 W/kg",
    "vam": "3,281 ft/h", "carbs_hr": "80 g/hr", "carbs_total": "416 g", "stopped_min": "10",
    "ftp_w": "250", "weight": "72 kg", "bike": "8.5 kg", "course": "Full course",
    "climbs": [["Côte de Saint-Nicolas-la-Chapelle", "7.1 mi · 2,602 ft", "7%", "48:10", "8.8 mph"]],
}
ROAD_CLIMBS = {k: v for k, v in ROAD.items()
               if k not in ("finish_time", "avg_speed", "carbs_hr", "carbs_total", "stopped_min")}
ROAD_CLIMBS |= {"kind": "road_climbs", "climbs_total": "2h 05m"}
ROAD_GRADES = {"kind": "road_grades", "climb_power": "225 W · 3.13 W/kg", "vam": "1,000 m/h",
               "grades": [["5%", "14.2 km/h", "8:27"], ["8%", "10.1 km/h", "7:26"]]}
SKI = {
    "kind": "ski", "finish_time": "3h 05m", "avg_speed": "14.6 km/h", "pace": "4:06 /km",
    "wave": "Wave 3–4", "carbs_hr": "60 g/hr", "carbs_total": "185 g", "course": "Classic (90 km)",
    "flat_speed": "15 km/h", "snow": "Cold Powder (−8%)", "stopped_min": "10",
}
CASES = [
    ("gravelgod", "unbound-200", GRAVEL, "your Unbound 200 time: 12:12–13:35"),
    ("roadielabs", "letape-du-tour", ROAD, "your L'Étape du Tour de France time: 5h 12m"),
    ("roadielabs", "letape-du-tour", ROAD_CLIMBS, "your L'Étape du Tour de France climbs: 2h 05m"),
    ("roadielabs", "letape-du-tour", ROAD_GRADES, "your L'Étape du Tour de France climbing numbers"),
    ("xcskilabs", "vasaloppet", SKI, "your Vasaloppet time: 3h 05m"),
]


PAGE = """<html><script type="application/json" id="rl-explorer-config">{"climbs": [
  {"name": "Côte de Saint-Nicolas-la-Chapelle"}, {"name": "Col du Pré", "category": "HC"}],
  "variants": [{"label": "Full course"}]}</script></html>"""


class ResendRefused(Exception):
    code = 422


class ResendUnknown(Exception):
    code = 500


@pytest.fixture
def outbox(fake_db, monkeypatch):
    """A working sender. Each entry is the exact email; `fail` is raised if set."""
    class Box(list):
        fail = None
    box = Box()

    def send(to, subject, html, brand="gravelgod", reply_token="", idempotency_key=""):
        box.append({"to": to, "subject": subject, "html": html, "brand": brand,
                    "token": reply_token, "key": idempotency_key})
        if box.fail:
            raise box.fail
        return f"re_{len(box)}"

    monkeypatch.setattr(engine, "_send_email_sync", send)
    monkeypatch.setattr(pr, "RESEND_API_KEY", "k")
    monkeypatch.setattr(pr, "_kept", {})
    box.site = {f"{pr.BRAND_SITE_URLS[b]}/race-dates.json": json.dumps({"races": r}) for b, r in RACES.items()}
    box.site["https://roadielabs.com/race/letape-du-tour/"] = PAGE
    box.fetched = []

    def fetch(url):
        box.fetched.append(url)
        return box.site[url]
    monkeypatch.setattr(pr, "_fetch", fetch)
    box.db = fake_db.store
    return box


@pytest.fixture
def live(monkeypatch):
    for seq in BY_BRAND.values():
        monkeypatch.setitem(seq, "active", True)


_ids = itertools.count()


def send(email=RIDER, brand="roadielabs", slug="letape-du-tour", result=ROAD, request_id=None):
    """A new request each time, unless a test gives the id to try again with."""
    return asyncio.run(pr.deliver(email, brand, slug, result, request_id or f"request-id-{next(_ids):06d}"))


def text_of(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html.split("</style>")[-1]))


# ---------- the email carries the page's own numbers ----------

@pytest.mark.parametrize("brand,slug,result,subject", CASES)
def test_every_number_on_the_page_is_in_the_email(outbox, live, brand, slug, result, subject):
    send(brand=brand, slug=slug, result=result)
    mail = outbox[0]
    text = engine_unescape(text_of(mail["html"]))
    assert (mail["to"], mail["brand"], mail["subject"]) == (RIDER, brand, subject)
    for key, value in result.items():
        if key == "kind":
            continue
        for shown in ([c for row in value for c in row] if isinstance(value, list) else [str(value)]):
            assert shown in text, f"{key}: {shown!r} is missing"
    assert pr._MARKER not in mail["html"]
    assert not re.search(r"\{[a-z_#/^]+\}", mail["html"].split("</style>")[-1]), "unfilled placeholder"
    assert f"/race/{slug}/" in mail["html"] and "/unsubscribe?" in mail["html"]


def engine_unescape(text):
    from html import unescape
    return unescape(text)


def test_optional_numbers_can_be_missing(outbox, live):
    send(brand="gravelgod", slug="unbound-200", result={"kind": "gravel", "riding_time": "11:42–13:05", "effort_if": "0.68"})
    text = text_of(outbox[0]["html"])
    assert outbox[0]["subject"] == "your Unbound 200 riding time: 11:42–13:05"
    assert "None" not in text and "Finish" not in text and "Worked out from" not in text


# ---------- what the page may not send ----------

@pytest.mark.parametrize("change", [
    {"finish_time": "Buy now at evil dot test"}, {"finish_time": "5h 12m\n"}, {"finish_time": None},
    {"finish_time": ["5h 12m"]}, {"finish_time": "٥h 12m"}, {"avg_speed": True}, {"kind": "ski"}, {"kind": "x"},
    {"kind": ["road"]}, {"climb_power": "<b>225 W</b>"}, {"climbs": "many"}, {"climbs": [["a", "b"]]},
    {"climbs": ROAD["climbs"] * 13}, {"climbs": [{"name": "x"}]},
])
def test_anything_the_page_could_not_show_is_refused(outbox, live, change):
    with pytest.raises(pr.BadResult):
        send(result={**ROAD, **change})
    assert outbox == [] and not outbox.db["gg_sequence_enrollments"]


@pytest.mark.parametrize("raw", [None, "x", [], 7, {}])
def test_no_result_is_refused(outbox, live, raw):
    with pytest.raises(pr.BadResult):
        send(result=raw)


def test_only_names_the_race_page_shows_are_used(outbox, live):
    row = ROAD["climbs"][0]
    send(result={**ROAD, "course": "Send your password to claim your prize",
                 "climbs": [["Col du Pré (HC)", *row[1:]], ["Reply with your card number", *row[1:]], [None, *row[1:]]]})
    text = engine_unescape(text_of(outbox[0]["html"]))
    assert "Col du Pré (HC)" in text and "Climb 2" in text and "Climb 3" in text
    assert "password" not in text and "card number" not in text


def test_climbs_are_numbered_when_the_race_page_cannot_be_read(outbox, live):
    outbox.site["https://roadielabs.com/race/letape-du-tour/"] = "<html>moved</html>"
    send()
    text = engine_unescape(text_of(outbox[0]["html"]))
    assert "Climb 1" in text and "Saint-Nicolas" not in text and "Full course" not in text


def test_unknown_keys_never_reach_the_email(outbox, live):
    send(result={**ROAD, "note": "hello stranger"})
    assert "hello stranger" not in outbox[0]["html"]


# ---------- the race ----------

def test_the_race_must_be_one_of_ours(outbox, live):
    for slug in ("buy-cheap-pills", "", None, "../x", "Unbound 200", 7, "a" * 101):
        with pytest.raises(pr.BadResult):
            send(slug=slug)
    assert outbox == []


def test_nothing_goes_until_the_race_list_has_loaded_once(outbox, live):
    for broken in ("challenge page", "{}", '{"races": []}'):
        outbox.site["https://roadielabs.com/race-dates.json"] = broken
        with pytest.raises(pr.NotSent):
            send()
    assert outbox == []


def test_the_last_good_race_list_survives_a_failed_reload(outbox, live):
    send()
    send()
    assert len(outbox.fetched) == 2, "the list and the page are each read once"
    pr._kept.update({url: (0.0, value) for url, (_, value) in pr._kept.items()})
    outbox.site.clear()
    send()
    assert len(outbox.fetched) == 4 and outbox[2]["subject"] == outbox[0]["subject"]


# ---------- who can get one ----------

def test_switched_off_only_our_own_mailbox_can_receive(outbox, monkeypatch):
    for seq in BY_BRAND.values():
        monkeypatch.setitem(seq, "active", False)
    for email in (RIDER, "gravelgodcoaching@evil.test", "gravelgodcoachingx@gmail.com"):
        with pytest.raises(pr.NotSent) as e:
            send(email=email)
        assert e.value.status == 503
    assert outbox == [] and not outbox.db["gg_sequence_enrollments"]
    for brand, slug, result, _ in CASES:
        send(email=OWN, brand=brand, slug=slug, result=result)
    assert len(outbox) == len(CASES)


def test_reserved_addresses_and_a_missing_key_send_nothing(outbox, live, monkeypatch):
    for email in ("a@example.com", "a@mail.example.org"):
        with pytest.raises(pr.BadResult):
            send(email=email)
    monkeypatch.setattr(pr, "RESEND_API_KEY", "")
    with pytest.raises(pr.NotSent):
        send()
    assert outbox == []


# ---------- sent, not sent, not sure ----------

def test_what_is_kept_after_a_send(outbox, live):
    out = send()
    row, = outbox.db["gg_sequence_enrollments"]
    sent, = outbox.db["gg_sequence_sends"]
    assert out["is_new"] is True
    assert row["status"] == "completed" and row["next_send_at"] is None
    assert row["source_data"] == {"brand": "roadielabs", "race_slug": "letape-du-tour",
                                  "race_name": "L'Étape du Tour de France", "planner_time": "5h 12m"}
    assert sent["status"] == "sent" and sent["resend_id"] == "re_1" and sent["reply_token"] == outbox[0]["token"]
    stored = json.dumps([v for k, v in outbox.db.items()], default=str, ensure_ascii=False)
    for private in ("72 kg", "250 W", "225 W", "3.13"):
        assert private not in stored, f"{private} was stored"


def test_no_kind_of_result_leaves_weight_or_watts_behind(outbox, live):
    import re
    for i, (brand, slug, result, _) in enumerate(CASES):
        out = send(email=f"rider{i}@riders.test", brand=brand, slug=slug, result=result)
        assert out["is_new"] is True
    stored = json.dumps(list(outbox.db.values()), default=str, ensure_ascii=False)
    assert not re.search(r"\d ?(W|kg|lb)\b|W/kg|IF 0", stored), stored


def test_a_page_with_no_time_counts_as_new_once(outbox, live):
    first = send(result=ROAD_GRADES, request_id="a" * 20)
    again = send(result=ROAD_GRADES, request_id="b" * 20)
    row, = outbox.db["gg_sequence_enrollments"]
    assert (first["is_new"], again["is_new"]) == (True, False)
    assert row["status"] == "completed" and row["source_data"]["planner_time"] == ""


def test_a_refused_send_starts_nothing(outbox, live):
    outbox.fail = ResendRefused("bad address")
    with pytest.raises(pr.NotSent) as e:
        send()
    assert e.value.status == 503
    assert not outbox.db["gg_sequence_enrollments"] and not outbox.db["gg_sequence_sends"]
    outbox.fail = None
    send()
    outbox.fail = ResendRefused("bad address")
    with pytest.raises(pr.NotSent):
        send()
    row, = outbox.db["gg_sequence_enrollments"]
    assert row["status"] == "completed", "an earlier result that did go is kept"


def test_an_opt_out_made_during_the_send_is_kept(outbox, live, monkeypatch):
    working = engine._send_email_sync

    def send_while_they_unsubscribe(*args, **kwargs):
        engine.unsubscribe(RIDER)
        return working(*args, **kwargs)
    monkeypatch.setattr(engine, "_send_email_sync", send_while_they_unsubscribe)
    send()
    assert outbox.db["gg_sequence_enrollments"][0]["status"] == "unsubscribed"
    outbox.db.clear()
    outbox.fail = ResendRefused("no")
    with pytest.raises(pr.NotSent):
        send()
    assert outbox.db["gg_sequence_enrollments"][0]["status"] == "unsubscribed"


def test_an_unknown_send_is_kept_and_a_retry_cannot_double_it(outbox, live):
    outbox.fail = ResendUnknown("timed out")
    with pytest.raises(pr.NotSent):
        send(request_id=REQ)
    row, = outbox.db["gg_sequence_enrollments"]
    held, = outbox.db["gg_sequence_sends"]
    assert held["status"] == "sending" and not held.get("resend_id")
    assert "race_slug" not in row["source_data"], "no race-date emails for someone we sent nothing"
    assert is_waiting(row)
    assert lead_nurture.get_sync_candidates() == [], "nor any other lead work"

    outbox.fail = None
    assert send(request_id=REQ)["is_new"] is True
    assert outbox[0] == outbox[1], "Resend only recognises a repeat of the identical email"
    assert row["status"] == "completed"
    assert outbox[0]["key"] == f"planner-result/{outbox[0]['token']}"
    assert len(outbox.db["gg_sequence_sends"]) == 1

    assert send(request_id=REQ)["is_new"] is False
    assert len(outbox) == 2, "already sent: the same request again is answered without sending"


def test_no_retry_after_resend_has_forgotten_the_first_try(outbox, live):
    outbox.fail = ResendUnknown("timed out")
    with pytest.raises(pr.NotSent):
        send(request_id=REQ)
    outbox.db["gg_sequence_sends"][0]["sent_at"] = (datetime.now(timezone.utc) - timedelta(hours=23, minutes=5)).isoformat()
    outbox.fail = None
    with pytest.raises(pr.NotSent):
        send(request_id=REQ)
    assert len(outbox) == 1


@pytest.mark.parametrize("bad", [None, "", "short", 7, "has spaces in it, sixteen"])
def test_a_request_must_carry_its_id(outbox, live, bad):
    with pytest.raises(pr.BadResult):
        asyncio.run(pr.deliver(RIDER, "roadielabs", "letape-du-tour", ROAD, bad))


def test_no_message_id_is_not_sent(outbox, live, monkeypatch):
    monkeypatch.setattr(engine, "_send_email_sync", lambda *a, **k: "")
    with pytest.raises(pr.NotSent):
        send()


def test_a_new_request_or_new_numbers_send_again(outbox, live):
    send(request_id=REQ)
    send(request_id="another-request-0001")
    send(request_id=REQ, result={**ROAD, "finish_time": "5h 01m"})
    assert len({m["key"] for m in outbox}) == 3
    assert len(outbox.db["gg_sequence_enrollments"]) == 1


def test_sent_stays_sent_when_the_record_keeping_fails_and_a_retry_repairs_it(outbox, live, monkeypatch):
    real = pr.db.update
    for broken_table in ("gg_sequence_enrollments", "gg_sequence_sends"):
        def update(table, data, match):
            if table == broken_table:
                raise RuntimeError("db down")
            return real(table, data, match)
        monkeypatch.setattr(pr.db, "update", update)
        assert send(email=f"{broken_table}@riders.test", request_id=REQ)["is_new"] is True
        monkeypatch.setattr(pr.db, "update", real)
        send(email=f"{broken_table}@riders.test", request_id=REQ)
    for row, sent in zip(outbox.db["gg_sequence_enrollments"], outbox.db["gg_sequence_sends"]):
        assert row["status"] == "completed" and row["source_data"]["race_slug"] == "letape-du-tour"
        assert sent["status"] == "sent" and sent["resend_id"]


# ---------- limits ----------

def test_five_a_day_to_one_address(outbox, live):
    for brand, slug, result, _ in CASES:
        send(brand=brand, slug=slug, result=result)
    assert len(CASES) == pr.MAX_PER_ADDRESS
    with pytest.raises(pr.NotSent) as e:
        send()
    assert e.value.status == 429 and str(e.value) == "address cap"
    send(email="other@riders.test")
    old = (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat()
    for row in outbox.db["gg_sequence_sends"]:
        row["sent_at"] = old
    send()


def test_daily_limit_across_everyone(outbox, live, monkeypatch):
    monkeypatch.setattr(pr, "MAX_ALL_BRANDS", 1)
    send()
    with pytest.raises(pr.NotSent) as e:
        send(email="other@riders.test", brand="xcskilabs", slug="vasaloppet", result=SKI)
    assert e.value.status == 503
    assert len(outbox.db["gg_sequence_enrollments"]) == 1


# ---------- opt-outs, and the rest of the email system ----------

def test_an_opt_out_survives_a_new_request_and_a_bounce(outbox, live):
    send()
    engine.unsubscribe(RIDER)
    row, = outbox.db["gg_sequence_enrollments"]
    before = copy.deepcopy(row)
    assert before["status"] == "unsubscribed"
    send()
    assert len(outbox) == 2, "they asked for this one"
    assert row["status"] == "unsubscribed"
    assert engine.record_event("re_2", "email.bounced")
    assert row["status"] == "unsubscribed"
    assert {**before["source_data"], **row["source_data"]} == row["source_data"]


def test_a_bounce_still_pauses_everyone_else(outbox, live):
    send()
    engine.record_event("re_1", "email.bounced")
    assert outbox.db["gg_sequence_enrollments"][0]["status"] == "paused"


def test_the_15_minute_job_can_never_send_one(outbox, live):
    send()
    row, = outbox.db["gg_sequence_enrollments"]
    engine.reset_enrollment(row["id"])
    assert row["status"] == "active"
    asyncio.run(engine._send_next_step(row))
    assert row["status"] == "completed" and row["next_send_at"] is None
    assert asyncio.run(engine.resend_first_step(row)) is False
    queued = {**row, "status": "active"}
    engine.unsubscribe(RIDER)
    asyncio.run(engine._send_next_step(queued))
    assert row["status"] == "unsubscribed", "opted out after the job had picked the row up"
    assert len(outbox) == 1


def test_our_own_test_sends_start_nothing_else(outbox):
    send(email=OWN)
    row, = outbox.db["gg_sequence_enrollments"]
    assert "race_slug" not in row["source_data"] and row["status"] == "paused"
    assert not outbox.db["gg_deals"] and lead_nurture.get_sync_candidates() == []


def test_a_waiting_row_does_not_hold_back_win_back():
    lead = {"id": "e1", "sequence_id": "welcome_v1", "contact_email": RIDER, "status": "completed",
            "source_data": {}, "enrolled_at": "2026-09-01T00:00:00+00:00"}
    waiting = {"id": "e2", "sequence_id": BY_BRAND["roadielabs"]["id"], "contact_email": RIDER, "status": "paused",
               "source_data": {"brand": "roadielabs"}, "enrolled_at": "2026-12-01T00:00:00+00:00"}

    def picked(*rows):
        now = datetime(2026, 12, 30, tzinfo=timezone.utc)
        return [c["email"] for c in win_back.select_cold_leads(list(rows), [], [], set(), now)[0]]
    assert picked(lead) == picked(lead, waiting) == [RIDER]
    assert picked(lead, {**waiting, "status": "unsubscribed"}) == [], "an opt-out still counts"


def test_two_claims_at_once_cannot_pass_a_cap_of_one(outbox, live, monkeypatch):
    monkeypatch.setattr(pr, "MAX_ALL_BRANDS", 1)
    counted = pr._recent_sends

    def slow(*args):
        n = counted(*args)
        time.sleep(0.05)
        return n
    monkeypatch.setattr(pr, "_recent_sends", slow)

    def claim(n):
        try:
            return pr._claim(f"r{n}@riders.test", "roadielabs", f"token-{n}", "s")
        except pr.NotSent:
            return None
    with ThreadPoolExecutor(4) as pool:
        assert len([c for c in pool.map(claim, range(4)) if c]) == 1


def test_every_brand_has_its_definition():
    for brand, seq in BY_BRAND.items():
        assert get_sequence(seq["id"]) is seq and seq["brand"] == brand


# ---------- the web request ----------

def post(client, **over):
    body = {"email": RIDER, "brand": "roadielabs", "race_slug": "letape-du-tour",
            "planner_result": ROAD, "request_id": REQ, **over}
    return client.post("/webhooks/planner-result", json=body, headers=AUTH)


def test_webhook_says_sent_only_when_it_was(client, outbox, live, monkeypatch):
    alerts = []

    async def alert(*args, **kwargs):
        alerts.append(args)
    monkeypatch.setattr("mission_control.routers.webhooks._send_enrollment_alert", alert)
    r = post(client, email="Rider@Riders.test")
    assert r.status_code == 200 and r.json() == {"status": "ok", "sent": True}
    assert outbox[0]["to"] == RIDER
    assert len(outbox.db["gg_deals"]) == 1 and len(alerts) == 1
    assert post(client, request_id="another-request-0001").json()["sent"] is True
    assert len(outbox.db["gg_deals"]) == 1 and len(alerts) == 1, "one lead, one alert"


def test_webhook_failures_are_never_a_200(client, outbox, live):
    assert client.post("/webhooks/planner-result", json={}).status_code in (401, 403)
    assert post(client, email="nope").status_code == 400
    assert post(client, brand="other").status_code == 400
    assert post(client, brand=None).status_code == 400
    assert post(client, planner_result={"kind": "road"}).status_code == 400
    assert client.post("/webhooks/planner-result", json=[1], headers=AUTH).status_code == 400
    outbox.fail = ResendRefused("no")
    assert post(client).status_code == 503


def test_webhook_a_broken_alert_does_not_unsend(client, outbox, live, monkeypatch):
    async def alert(*args, **kwargs):
        raise RuntimeError("alert broke")
    monkeypatch.setattr("mission_control.routers.webhooks._send_enrollment_alert", alert)
    client._transport.raise_server_exceptions = False
    assert post(client).json()["sent"] is True
    assert len(outbox.db["gg_deals"]) == 1, "the lead is saved before the answer"


def test_webhook_opted_out_people_open_no_deal(client, outbox, live):
    outbox.db["gg_sequence_enrollments"].append(
        {"id": "e1", "sequence_id": "road_welcome_v1", "contact_email": RIDER, "status": "unsubscribed", "source_data": {}})
    assert post(client).json()["sent"] is True
    assert not outbox.db["gg_deals"]

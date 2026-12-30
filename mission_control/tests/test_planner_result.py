"""The planner-result email: what the page may send, when it counts as sent,
and what is kept (docs/specs/planner-result-email.md)."""

import asyncio
import copy
import json
import re
from datetime import datetime, timedelta, timezone

import pytest

from mission_control.sequences import get_sequence
from mission_control.sequences.planner_result import BY_BRAND
from mission_control.services import planner_result as pr
from mission_control.services import sequence_engine as engine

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
    monkeypatch.setattr(pr, "_race_names", {})
    monkeypatch.setattr(pr, "_names_due", {})
    monkeypatch.setattr(pr.race_countdown, "_get_json", lambda url: {
        "races": next(r for b, r in RACES.items() if url == f"{pr.BRAND_SITE_URLS[b]}/race-dates.json")})
    box.db = fake_db.store
    return box


@pytest.fixture
def live(monkeypatch):
    for seq in BY_BRAND.values():
        monkeypatch.setitem(seq, "active", True)


def send(email=RIDER, brand="roadielabs", slug="letape-du-tour", result=ROAD, request_id=REQ):
    return asyncio.run(pr.deliver(email, brand, slug, result, request_id))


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
    assert outbox[0]["subject"] == "your Unbound 200 time: 11:42–13:05"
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


def test_climb_names_keep_accents_and_lose_links():
    for name in ("Côte de Saint-Nicolas-la-Chapelle", "Passo Pordoi (from Arabba)", "Mur de Huy", "Åre by"):
        assert pr.clean_name(name, "Climb 1") == name
    for name in ("visit www evil", "evil.test", "http://x", "a//b", "<b>x</b>", "x" * 61, "", None, 7, "win $500"):
        assert pr.clean_name(name, "Climb 1") == "Climb 1"


def test_unknown_keys_never_reach_the_email(outbox, live):
    send(result={**ROAD, "note": "hello stranger"})
    assert "hello stranger" not in outbox[0]["html"]


# ---------- the race ----------

def test_the_race_must_be_one_of_ours(outbox, live):
    for slug in ("buy-cheap-pills", "", None, "../x", "Unbound 200", 7, "a" * 101):
        with pytest.raises(pr.BadResult):
            send(slug=slug)
    assert outbox == []


def test_race_name_when_the_site_list_does_not_load(outbox, live, monkeypatch):
    calls = []

    def down(url):
        calls.append(url)
        raise ValueError("challenge page")
    monkeypatch.setattr(pr.race_countdown, "_get_json", down)
    send()
    send(request_id=None)
    assert outbox[0]["subject"] == "your Letape Du Tour time: 5h 12m"
    assert len(calls) == 1, "one failed load must not slow down every request after it"


def test_the_last_good_race_list_survives_a_failed_reload(outbox, live, monkeypatch):
    send()
    pr._names_due.clear()
    monkeypatch.setattr(pr.race_countdown, "_get_json", lambda url: {})
    send(request_id=None)
    assert outbox[1]["subject"] == outbox[0]["subject"]


# ---------- who can get one ----------

def test_until_approved_only_our_own_mailbox_can_receive(outbox):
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
        with pytest.raises(pr.NotSent):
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


def test_a_refused_send_leaves_nothing_behind(outbox, live):
    outbox.fail = ResendRefused("bad address")
    with pytest.raises(pr.NotSent) as e:
        send()
    assert e.value.status == 503
    assert not outbox.db["gg_sequence_enrollments"] and not outbox.db["gg_sequence_sends"]


def test_an_unknown_send_is_kept_and_a_retry_cannot_double_it(outbox, live):
    outbox.fail = ResendUnknown("timed out")
    with pytest.raises(pr.NotSent):
        send()
    row, = outbox.db["gg_sequence_enrollments"]
    held, = outbox.db["gg_sequence_sends"]
    assert held["status"] == "sending" and not held.get("resend_id")
    assert "race_slug" not in row["source_data"], "no race-date emails for someone we sent nothing"

    outbox.fail = None
    assert send()["is_new"] is True
    assert outbox[0] == outbox[1], "Resend only recognises a repeat of the identical email"
    assert outbox[0]["key"] == f"planner-result/{outbox[0]['token']}"
    assert len(outbox.db["gg_sequence_sends"]) == 1

    assert send()["is_new"] is False
    assert len(outbox) == 2, "already sent: the same request again is answered without sending"


def test_no_message_id_is_not_sent(outbox, live, monkeypatch):
    monkeypatch.setattr(engine, "_send_email_sync", lambda *a, **k: "")
    with pytest.raises(pr.NotSent):
        send()


def test_a_new_request_or_new_numbers_send_again(outbox, live):
    send()
    send(request_id="another-request-0001")
    send(result={**ROAD, "finish_time": "5h 01m"})
    send(request_id="short")
    send(request_id="short")
    assert len({m["key"] for m in outbox}) == 5
    assert len(outbox.db["gg_sequence_enrollments"]) == 1


def test_sent_stays_sent_when_the_record_keeping_fails(outbox, live, monkeypatch):
    monkeypatch.setattr(pr.db, "update", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("db down")))
    assert send()["is_new"] is True


# ---------- limits ----------

def test_five_a_day_to_one_address(outbox, live):
    for _ in range(pr.MAX_PER_ADDRESS):
        send(request_id=None)
    with pytest.raises(pr.NotSent) as e:
        send(request_id=None)
    assert e.value.status == 429 and str(e.value) == "address cap"
    send(email="other@riders.test", request_id=None)
    old = (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat()
    for row in outbox.db["gg_sequence_sends"]:
        row["sent_at"] = old
    send(request_id=None)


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
    send(request_id=None)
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
    assert len(outbox) == 1
    assert row["status"] == "completed" and row["next_send_at"] is None


def test_our_own_test_sends_start_nothing_else(outbox):
    send(email=OWN)
    row, = outbox.db["gg_sequence_enrollments"]
    assert "race_slug" not in row["source_data"]
    pr.open_deal(OWN, "roadielabs", row["source_data"])
    assert not outbox.db["gg_deals"]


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
    assert post(client).json()["sent"] is True


def test_webhook_opted_out_people_open_no_deal(client, outbox, live):
    outbox.db["gg_sequence_enrollments"].append(
        {"id": "e1", "sequence_id": "road_welcome_v1", "contact_email": RIDER, "status": "unsubscribed", "source_data": {}})
    assert post(client).json()["sent"] is True
    assert not outbox.db["gg_deals"]

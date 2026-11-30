"""Regression tests for Phase 1A security & funnel fixes.

Covers:
- Reflected DOM XSS fix in web/gravel-race-search.js (renderActivePills)
- Safe DOM construction in wordpress/generate_quiz.py and web/training-plans-form.js
- /questionnaire/ prefill (date + distance + updatePriceDisplay), UA beacon removal,
  and cache-busting version in wordpress/mu-plugins/gg-training-form.php
- Restored #prep-kit-capture on race pages without web/race-packs/{slug}.json
- Canonical slugs in wordpress/mu-plugins/gg-race-ctas.php
- Exact CORS matching in review-intake & training-plan-intake workers + HTML escaping
- Multi-v1 Stripe signature rotation, timestamp window, and bundle revenue split in course-access
- Constant-time auth comparison in course-nudge and Mission Control webhooks
- Svix replay-window enforcement and per-caller IP rate limiting in Mission Control webhooks
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "wordpress"))


# ── 1 & 2. Safe DOM Construction (No XSS / No Inline Handlers) ──────────────


def _extract_js_function(src: str, name: str) -> str:
    m = re.search(r"function\s+" + re.escape(name) + r"\s*\(", src)
    assert m is not None, f"Function {name} not found"
    i = src.index("{", m.end())
    depth = 0
    for j in range(i, len(src)):
        if src[j] == "{":
            depth += 1
        elif src[j] == "}":
            depth -= 1
            if depth == 0:
                return src[m.start():j + 1]
    raise AssertionError(f"Unclosed function {name}")


class TestSafeDomConstruction:
    def test_render_active_pills_uses_safe_dom_not_innerhtml(self):
        src = (ROOT / "web" / "gravel-race-search.js").read_text(encoding="utf-8")
        fn = _extract_js_function(src, "renderActivePills")
        assert "innerHTML" not in fn
        assert "onclick" not in fn
        assert "document.createElement" in fn
        assert "addEventListener" in fn
        assert "gg-filter-pill" in fn
        assert "gg-clear-all" in fn
        assert "toggleFavoritesFilter" in fn
        assert "activateNearMe" in fn
        assert "clearAllFilters" in fn

    def test_generate_quiz_has_no_innerhtml(self):
        src = (ROOT / "wordpress" / "generate_quiz.py").read_text(encoding="utf-8")
        assert "innerHTML" not in src
        assert "document.createElement" in src
        assert "textContent" in src

    def test_training_plans_form_no_innerhtml_or_inline_onclick(self):
        src = (ROOT / "web" / "training-plans-form.js").read_text(encoding="utf-8")
        assert "innerHTML" not in src
        assert "onclick" not in src
        assert "google-analytics.com/collect" not in src


# ── 3. Questionnaire Prefill & Cache-Busting ────────────────────────────────


class TestQuestionnairePrefillAndCaching:
    def test_prefill_populates_date_distance_and_updates_price(self):
        src = (ROOT / "web" / "training-plans-form.js").read_text(encoding="utf-8")
        assert "/wp-content/uploads/race-dates.json" in src
        assert 'input[name="race_0_date"]' in src
        assert 'select[name="race_0_distance"]' in src
        assert "mapDistanceOption" in src
        assert "parseFutureIsoDate" in src
        assert "updatePriceDisplay();" in src

    def test_gg_training_form_mu_plugin_uses_cache_busting_version(self):
        php = (ROOT / "wordpress" / "mu-plugins" / "gg-training-form.php").read_text(encoding="utf-8")
        assert "filemtime(" in php
        assert re.search(r"wp_enqueue_script\(\s*'gg-training-form'.*?\$version", php, re.S)
        # Ensure literal `null` version is gone from wp_enqueue_script
        enqueue_block = php[php.index("wp_enqueue_script"):]
        assert ",\n        null," not in enqueue_block


# ── 4. Restored #prep-kit-capture on Races Without Race-Pack JSON ──────────


class TestPrepKitCaptureRestored:
    def test_bwr_mexico_emits_prep_kit_capture_without_race_pack(self):
        import generate_neo_brutalist as gnb

        race_file = ROOT / "race-data" / "bwr-mexico.json"
        pack_file = ROOT / "web" / "race-packs" / "bwr-mexico.json"
        assert race_file.exists(), "Expected race-data/bwr-mexico.json to exist"
        assert not pack_file.exists(), "Test relies on bwr-mexico having no race-pack JSON"

        raw = json.loads(race_file.read_text(encoding="utf-8"))
        rd = gnb.normalize_race_data(raw)
        html = gnb.generate_page(rd, [])

        assert 'id="prep-kit-capture"' in html
        assert 'id="gg-email-capture-form"' in html
        assert 'id="train-for-race"' not in html
        assert "window.__GG_RACE_DATA__=" not in html

    def test_build_train_for_race_still_empty_when_no_prep_kit_passed(self):
        import generate_neo_brutalist as gnb

        raw = json.loads((ROOT / "race-data" / "bwr-mexico.json").read_text(encoding="utf-8"))
        rd = gnb.normalize_race_data(raw)
        assert gnb.build_train_for_race(rd) == ""


# ── 5. gg-race-ctas.php Canonical Slugs ─────────────────────────────────────


class TestRaceCtaSlugs:
    def test_all_race_cta_slugs_exist_in_race_data(self):
        php = (ROOT / "wordpress" / "mu-plugins" / "gg-race-ctas.php").read_text(encoding="utf-8")
        map_block = re.search(r"\$race_map\s*=\s*array\((.*?)\);", php, re.S)
        names_block = re.search(r"\$names\s*=\s*array\((.*?)\);", php, re.S)
        assert map_block and names_block

        map_slugs = set(re.findall(r"=>\s*'([a-z0-9-]+)'", map_block.group(1)))
        name_slugs = set(re.findall(r"'([a-z0-9-]+)'\s*=>", names_block.group(1)))
        assert map_slugs == name_slugs
        assert "bighorn-gravel" in map_slugs
        assert "big-horn-gravel" not in php
        assert "iron-horse-bicycle-classic" not in php
        assert "foco-fondo" not in php

        missing = [s for s in sorted(map_slugs) if not (ROOT / "race-data" / f"{s}.json").exists()]
        assert missing == [], f"Broken slugs in gg-race-ctas.php: {missing}"


# ── 6. Cloudflare Workers Security Hardening ────────────────────────────────


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
class TestWorkerSecurityHardening:
    def test_review_intake_exact_cors_rejects_prefix_spoof(self, tmp_path):
        shutil.copy(ROOT / "workers" / "review-intake" / "worker.js", tmp_path / "worker.mjs")
        script = r"""
import worker from './worker.mjs';
const env = {
  ALLOWED_ORIGINS: 'https://gravelgodcycling.com,https://roadielabs.com',
  RACE_REVIEWS: { async put() {} },
};
const evilPost = await worker.fetch(new Request('https://w.example/', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json', Origin: 'https://gravelgodcycling.com.evil.com' },
  body: JSON.stringify({ email: 'a@b.com', race_slug: 'unbound-200', stars: 5 }),
}), env);
const evilOpt = await worker.fetch(new Request('https://w.example/', {
  method: 'OPTIONS',
  headers: { Origin: 'https://gravelgodcycling.com.evil.com' },
}), env);
const goodOpt = await worker.fetch(new Request('https://w.example/', {
  method: 'OPTIONS',
  headers: { Origin: 'https://gravelgodcycling.com' },
}), env);
const missingOrigin = await worker.fetch(new Request('https://w.example/', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({ email: 'a@b.com', race_slug: 'unbound-200', stars: 5 }),
}), env);
console.log(JSON.stringify({
  evilPostStatus: evilPost.status,
  evilOptAcao: evilOpt.headers.get('Access-Control-Allow-Origin'),
  goodOptAcao: goodOpt.headers.get('Access-Control-Allow-Origin'),
  missingOriginStatus: missingOrigin.status,
}));
"""
        (tmp_path / "run.mjs").write_text(script)
        out = subprocess.run(["node", str(tmp_path / "run.mjs")], capture_output=True, text=True, timeout=30)
        assert out.returncode == 0, out.stderr
        res = json.loads(out.stdout.strip().splitlines()[-1])
        assert res["evilPostStatus"] == 403
        assert res["evilOptAcao"] == ""
        assert res["goodOptAcao"] == "https://gravelgodcycling.com"
        assert res["missingOriginStatus"] == 403

    def test_training_plan_intake_exact_cors_and_html_escaping(self, tmp_path):
        src = (ROOT / "workers" / "training-plan-intake" / "worker.js").read_text(encoding="utf-8")
        assert "allowedOrigins.includes(origin)" in src
        assert "startsWith" not in src
        assert "function esc(" in src
        assert "${esc(req.athlete.name)}" in src

    def test_course_access_stripe_sig_rotation_and_timestamp_window(self, tmp_path):
        shutil.copy(ROOT / "workers" / "course-access" / "worker.js", tmp_path / "worker.mjs")
        script = r"""
import { verifyStripeSignature } from './worker.mjs';
import crypto from 'node:crypto';

const secret = 'whsec_test_secret_123';
const payload = '{"id":"evt_1","type":"checkout.session.completed"}';
const now = Math.floor(Date.now() / 1000);

function sign(ts, sec = secret) {
  return crypto.createHmac('sha256', sec).update(`${ts}.${payload}`).digest('hex');
}

const validSig = sign(now);
const oldSecretSig = sign(now, 'whsec_previous_secret');

const multiV1SecondValid = await verifyStripeSignature(
  payload, `t=${now},v1=${oldSecretSig},v1=${validSig}`, secret
);
const multiV1FirstValid = await verifyStripeSignature(
  payload, `t=${now},v1=${validSig},v1=${oldSecretSig}`, secret
);
const expiredTs = now - 301;
const expiredRejected = await verifyStripeSignature(
  payload, `t=${expiredTs},v1=${sign(expiredTs)}`, secret
);
const futureTs = now + 301;
const futureRejected = await verifyStripeSignature(
  payload, `t=${futureTs},v1=${sign(futureTs)}`, secret
);
const nonNumericRejected = await verifyStripeSignature(
  payload, `t=notanumber,v1=${validSig}`, secret
);

console.log(JSON.stringify({
  multiV1SecondValid,
  multiV1FirstValid,
  expiredRejected,
  futureRejected,
  nonNumericRejected,
}));
"""
        (tmp_path / "run.mjs").write_text(script)
        out = subprocess.run(["node", str(tmp_path / "run.mjs")], capture_output=True, text=True, timeout=30)
        assert out.returncode == 0, out.stderr
        res = json.loads(out.stdout.strip().splitlines()[-1])
        assert res["multiV1SecondValid"] is True
        assert res["multiV1FirstValid"] is True
        assert res["expiredRejected"] is False
        assert res["futureRejected"] is False
        assert res["nonNumericRejected"] is False

    def test_course_access_bundle_splits_revenue_without_double_counting(self, tmp_path):
        shutil.copy(ROOT / "workers" / "course-access" / "worker.js", tmp_path / "worker.mjs")
        script = r"""
import worker from './worker.mjs';
import crypto from 'node:crypto';

const secret = 'whsec_bundle_test';
const inserted = [];
const db = {
  prepare(sql) {
    let args = [];
    return {
      bind(...a) { args = a; return this; },
      async first() {
        if (sql.includes('SELECT * FROM users')) return { id: 7, email: 'rider@example.com' };
        return null;
      },
      async run() {
        if (sql.includes('INSERT OR IGNORE INTO enrollments')) {
          inserted.push({ user_id: args[0], course_id: args[1], session_id: args[2], amount_cents: args[3] });
        }
        return { success: true };
      },
    };
  },
};

const event = {
  type: 'checkout.session.completed',
  data: {
    object: {
      id: 'cs_bundle_1',
      customer_email: 'rider@example.com',
      metadata: { course_id: 'course-a,course-b,course-c' },
      amount_total: 10000,
      currency: 'usd',
    },
  },
};
const payload = JSON.stringify(event);
const now = Math.floor(Date.now() / 1000);
const sig = crypto.createHmac('sha256', secret).update(`${now}.${payload}`).digest('hex');

const origLog = console.log;
console.log = () => {};
const resp = await worker.fetch(new Request('https://w.example/webhook', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json', 'stripe-signature': `t=${now},v1=${sig}` },
  body: payload,
}), { DB: db, STRIPE_WEBHOOK_SECRET: secret });
console.log = origLog;

console.log(JSON.stringify({ status: resp.status, inserted }));
"""
        (tmp_path / "run.mjs").write_text(script)
        out = subprocess.run(["node", str(tmp_path / "run.mjs")], capture_output=True, text=True, timeout=30)
        assert out.returncode == 0, out.stderr
        res = json.loads(out.stdout.strip().splitlines()[-1])
        assert res["status"] == 200
        assert [r["course_id"] for r in res["inserted"]] == ["course-a", "course-b", "course-c"]
        assert sum(r["amount_cents"] for r in res["inserted"]) == 10000

    def test_course_nudge_uses_timing_safe_admin_key_check(self, tmp_path):
        src = (ROOT / "workers" / "course-nudge" / "worker.js").read_text(encoding="utf-8")
        assert "timingSafeEqual(token, env.ADMIN_API_KEY)" in src
        assert "token !== env.ADMIN_API_KEY" not in src

        shutil.copy(ROOT / "workers" / "course-nudge" / "worker.js", tmp_path / "worker.mjs")
        script = r"""
import worker from './worker.mjs';
const db = {
  prepare() {
    return {
      bind() { return this; },
      async all() { return { results: [] }; },
    };
  },
};
const env = { ADMIN_API_KEY: 'super-secret-key', DB: db, DRY_RUN: 'true' };
const bad = await worker.fetch(new Request('https://w.example/', {
  method: 'POST',
  headers: { Authorization: 'Bearer wrong-key' },
}), env);
const good = await worker.fetch(new Request('https://w.example/', {
  method: 'POST',
  headers: { Authorization: 'Bearer super-secret-key' },
}), env);
console.log(JSON.stringify({ bad: bad.status, good: good.status }));
"""
        (tmp_path / "run.mjs").write_text(script)
        out = subprocess.run(["node", str(tmp_path / "run.mjs")], capture_output=True, text=True, timeout=30)
        assert out.returncode == 0, out.stderr
        res = json.loads(out.stdout.strip().splitlines()[-1])
        assert res["bad"] == 401
        assert res["good"] == 200


# ── 7. Mission Control Webhook Hardening ────────────────────────────────────


class TestMissionControlWebhookHardening:
    def _sign_svix(self, secret_b64: str, msg_id: str, ts: str, body: bytes) -> str:
        key = base64.b64decode(secret_b64 + "=" * (-len(secret_b64) % 4))
        signed = f"{msg_id}.{ts}.".encode() + body
        return base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest()).decode()

    def test_svix_enforces_replay_window(self, monkeypatch):
        from mission_control.routers.webhooks import _verify_svix_signature

        secret = base64.b64encode(b"phase1-svix-secret").decode()
        monkeypatch.setattr("mission_control.config.RESEND_WEBHOOK_SECRET", f"whsec_{secret}")
        body = b'{"type":"email.opened"}'
        now = int(time.time())

        fresh_ts = str(now)
        assert _verify_svix_signature(body, {
            "svix-id": "msg_1",
            "svix-timestamp": fresh_ts,
            "svix-signature": f"v1,{self._sign_svix(secret, 'msg_1', fresh_ts, body)}",
        }) is True

        stale_ts = str(now - 301)
        assert _verify_svix_signature(body, {
            "svix-id": "msg_2",
            "svix-timestamp": stale_ts,
            "svix-signature": f"v1,{self._sign_svix(secret, 'msg_2', stale_ts, body)}",
        }) is False

        future_ts = str(now + 301)
        assert _verify_svix_signature(body, {
            "svix-id": "msg_3",
            "svix-timestamp": future_ts,
            "svix-signature": f"v1,{self._sign_svix(secret, 'msg_3', future_ts, body)}",
        }) is False

        assert _verify_svix_signature(body, {
            "svix-id": "msg_4",
            "svix-timestamp": "not-an-int",
            "svix-signature": "v1,abc",
        }) is False

    def test_resend_webhook_uses_constant_time_bearer_compare(self):
        src = (ROOT / "mission_control" / "routers" / "webhooks.py").read_text(encoding="utf-8")
        assert 'authorization == f"Bearer {WEBHOOK_SECRET}"' not in src
        assert 'hmac.compare_digest(\n        authorization.encode(), f"Bearer {WEBHOOK_SECRET}".encode()' in src

    def test_rate_limit_isolates_forwarded_client_ips(self):
        from fastapi import HTTPException
        from mission_control.routers import webhooks

        webhooks._rate_buckets.clear()

        def make_req(headers: dict[str, str], host: str = "10.0.0.1"):
            lower = {k.lower(): v for k, v in headers.items()}
            return SimpleNamespace(headers=lower, client=SimpleNamespace(host=host))

        bot_req = make_req({"X-Forwarded-For": "203.0.113.9, 10.0.0.1"})
        legit_req = make_req({"X-Forwarded-For": "198.51.100.42, 10.0.0.1"})

        for _ in range(webhooks._RATE_LIMIT):
            webhooks._check_rate_limit(bot_req)

        with pytest.raises(HTTPException) as exc_info:
            webhooks._check_rate_limit(bot_req)
        assert exc_info.value.status_code == 429

        # Legitimate caller behind the same Railway proxy IP is unaffected
        webhooks._check_rate_limit(legit_req)
        webhooks._rate_buckets.clear()

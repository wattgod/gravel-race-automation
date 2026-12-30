"""Brand routing — sequences, senders, and UTM tags are brand-scoped.

Roadie Labs leads must never receive Gravel God copy (and vice versa),
road sends must use the road sender identity, and UTM injection must tag
links for whichever brand's domain appears in the email.
"""

from unittest.mock import patch

from mission_control.config import BRAND_SEQUENCE_SENDERS
from mission_control.sequences import (
    SEQUENCES,
    get_sequences_for_trigger,
    sequence_brand,
)
from mission_control.services.sequence_engine import (
    _inject_utm_params,
    _send_email_sync,
)


class TestSequenceBrandScoping:
    def test_gravel_sequences_default_brand(self):
        for seq_id in ("welcome_v1", "nurture_v1", "race_specific_v1",
                       "post_purchase_v1", "win_back_v1"):
            assert sequence_brand(SEQUENCES[seq_id]) == "gravelgod"

    def test_road_sequences_carry_brand(self):
        for seq_id in ("road_welcome_v1", "road_nurture_v1",
                       "road_race_specific_v1", "road_post_purchase_v1"):
            assert sequence_brand(SEQUENCES[seq_id]) == "roadielabs"

    def test_trigger_filter_defaults_to_gravel(self):
        ids = {s["id"] for s in get_sequences_for_trigger("new_subscriber")}
        assert "welcome_v1" in ids
        assert not any(i.startswith("road_") for i in ids)

    def test_road_trigger_returns_no_gravel_sequences(self):
        # Road sequences are inactive until Resend domain verification,
        # so the road filter returns [] — but never a gravel sequence.
        seqs = get_sequences_for_trigger("new_subscriber", brand="roadielabs")
        assert all(sequence_brand(s) == "roadielabs" for s in seqs)

    def test_road_sequences_activate_cleanly(self):
        # Simulate post-verification activation: active road sequences
        # must surface for the road brand and stay hidden from gravel.
        road = SEQUENCES["road_welcome_v1"]
        original = road["active"]
        try:
            road["active"] = True
            road_ids = {s["id"] for s in
                        get_sequences_for_trigger("new_subscriber", brand="roadielabs")}
            gravel_ids = {s["id"] for s in get_sequences_for_trigger("new_subscriber")}
            assert "road_welcome_v1" in road_ids
            assert "road_welcome_v1" not in gravel_ids
        finally:
            road["active"] = original

    def test_all_road_templates_exist(self):
        from pathlib import Path
        tpl_dir = (Path(__file__).resolve().parent.parent
                   / "templates" / "emails" / "sequences")
        for seq in SEQUENCES.values():
            for variant in seq["variants"].values():
                for step in variant["steps"]:
                    assert (tpl_dir / f"{step['template']}.html").exists(), (
                        f"{seq['id']} references missing template {step['template']}"
                    )


class TestKitRouting:
    """A prep_kit_gate lead gets its own brand's kit path, and only that.
    Until 2026-11-22 an xcskilabs kit lead matched no sequence: no email,
    logged lead_unrouted."""

    def _post(self, client, brand, email, slug="some-race", name="Some Race"):
        return client.post(
            "/webhooks/subscriber",
            json={"email": email, "name": "Kit Rider", "source": "prep_kit_gate",
                  "brand": brand, "race_slug": slug, "race_name": name},
            headers={"Authorization": "Bearer test-secret-123"},
        )

    def _alerts(self, monkeypatch):
        import mission_control.services.sequence_engine as se
        sent = []
        monkeypatch.setattr(se, "_send_email_sync",
                            lambda to, subject, *a, **k: sent.append(subject) or "rs")
        return sent

    def test_xc_kit_lead_is_routed(self, client, fake_db, monkeypatch):
        alerts = self._alerts(monkeypatch)
        resp = self._post(client, "xcskilabs", "xc-kit@example.com",
                          "american-birkebeiner", "American Birkebeiner")
        assert resp.status_code == 200
        assert set(resp.json()["enrolled"]) == {"xc_nurture_v1", "xc_kit_delivery_v1"}
        assert not [r for r in fake_db.store["gg_audit_log"] if r["action"] == "lead_unrouted"]
        assert not any("[UNROUTED]" in s for s in alerts)
        rows = {e["sequence_id"]: e for e in fake_db.store["gg_sequence_enrollments"]}
        assert rows["xc_nurture_v1"]["variant"] == "B"
        assert rows["xc_kit_delivery_v1"]["source_data"]["prep_kit_url"] == (
            "https://xcskilabs.com/race/american-birkebeiner/prep-kit/")

    def test_road_kit_lead_gets_the_new_variants(self, client, fake_db):
        resp = self._post(client, "roadielabs", "road-kit@example.com", "mallorca-312", "Mallorca 312")
        assert set(resp.json()["enrolled"]) == {"road_nurture_v1", "road_kit_delivery_v1"}
        rows = {e["sequence_id"]: e for e in fake_db.store["gg_sequence_enrollments"]}
        assert rows["road_nurture_v1"]["variant"] == "C"
        assert rows["road_kit_delivery_v1"]["variant"] == "B"

    def test_gravel_kit_lead_gets_the_endure_variant(self, client, fake_db):
        resp = self._post(client, "gravelgod", "gg-kit@example.com", "unbound-200", "Unbound 200")
        assert set(resp.json()["enrolled"]) == {"nurture_v1", "kit_delivery_v1"}
        rows = {e["sequence_id"]: e for e in fake_db.store["gg_sequence_enrollments"]}
        assert rows["nurture_v1"]["variant"] == "E"

    def test_each_brand_has_exactly_one_kit_pair(self):
        for brand, pair in (("gravelgod", {"nurture_v1", "kit_delivery_v1"}),
                            ("roadielabs", {"road_nurture_v1", "road_kit_delivery_v1"}),
                            ("xcskilabs", {"xc_nurture_v1", "xc_kit_delivery_v1"})):
            got = ({s["id"] for s in get_sequences_for_trigger("prep_kit_download", brand)}
                   | {s["id"] for s in get_sequences_for_trigger("prep_kit_delivery", brand)})
            assert got == pair, brand

    def test_repeat_xc_kit_submission_does_not_double_enroll(self, client, fake_db):
        assert len(self._post(client, "xcskilabs", "xc-twice@example.com").json()["enrolled"]) == 2
        assert self._post(client, "xcskilabs", "xc-twice@example.com").json()["enrolled"] == []

    def test_xc_kit_delivery_and_checkin_stay_clean_while_diag_links_endure(self):
        from pathlib import Path
        tpl_dir = Path(__file__).resolve().parent.parent / "templates" / "emails" / "sequences"
        for tpl in ("xc_prep_kit_delivery", "xc_prep_checkin", "xc_kit_worry"):
            src = (tpl_dir / f"{tpl}.html").read_text().lower()
            assert "endure" not in src and "questionnaire" not in src, tpl
        for tpl in ("xc_diag_system", "xc_diag_fueling", "xc_diag_boundaries"):
            src = (tpl_dir / f"{tpl}.html").read_text()
            assert "{endure_plan_url}" in src and "{endure_trial_terms}" in src, tpl


class TestBrandSenders:
    def test_both_brands_configured(self):
        for brand in ("gravelgod", "roadielabs"):
            sender = BRAND_SEQUENCE_SENDERS[brand]
            assert sender["from_email"] and "@" in sender["from_email"]
            assert sender["from_name"]
            assert sender["reply_to"]
            assert sender["utm_source"]

    def test_send_uses_road_sender_for_road_brand(self):
        sent = {}

        def fake_send(payload):
            sent.update(payload)
            return {"id": "fake"}

        with patch("resend.Emails.send", side_effect=fake_send), \
             patch("resend.api_key", "test-key"):
            _send_email_sync("rider@example.com", "subj", "<p>hi</p>", "roadielabs")

        road = BRAND_SEQUENCE_SENDERS["roadielabs"]
        assert road["from_email"] in sent["from"]
        assert road["from_name"] in sent["from"]

    def test_send_defaults_to_gravel_sender(self):
        sent = {}

        def fake_send(payload):
            sent.update(payload)
            return {"id": "fake"}

        with patch("resend.Emails.send", side_effect=fake_send), \
             patch("resend.api_key", "test-key"):
            _send_email_sync("rider@example.com", "subj", "<p>hi</p>")

        gravel = BRAND_SEQUENCE_SENDERS["gravelgod"]
        assert gravel["from_email"] in sent["from"]


class TestBrandUtm:
    def test_road_links_get_road_utm_source(self):
        html = '<a href="https://roadielabs.com/road-races/">db</a>'
        out = _inject_utm_params(html, "road_welcome_v1", "A", 0, brand="roadielabs")
        assert "utm_source=roadie_labs" in out
        assert "utm_campaign=road_welcome_v1" in out

    def test_gravel_links_get_gravel_utm_source(self):
        html = '<a href="https://gravelgodcycling.com/guide/">guide</a>'
        out = _inject_utm_params(html, "welcome_v1", "A", 1)
        assert "utm_source=gravel_god" in out

    def test_existing_query_params_preserved(self):
        html = '<a href="https://roadielabs.com/road-races/?tier=1">t1</a>'
        out = _inject_utm_params(html, "road_welcome_v1", "A", 0, brand="roadielabs")
        assert "?tier=1&" in out


class TestConditionalPersonalization:
    """The friend-opener rule: talk about THEM when the capture told us
    anything; never leak an empty placeholder or mustache syntax."""

    def _render(self, tpl, source_data):
        from mission_control.services.sequence_engine import _render_template
        return _render_template(tpl, {"contact_name": "Test Rider",
                                      "source_data": source_data})

    # Both welcome_value templates moved off race_name/race_slug onto the
    # friend-register wb_* context keys (docs/specs/friend-register-copy.md,
    # docs/specs/friend-register-copy-road.md) — they're covered separately
    # below.
    RACE_CONDITIONAL = ("anti_pitch", "repitch", "race_prep_tips",
                        "kit_checkin_pilot", "kit_pitch", "kit_followup",
                        "road_anti_pitch", "road_repitch",
                        "road_prep_variables",
                        "kit_endure_plan", "kit_worry",
                        "road_prep_kit_delivery_notes", "road_kit_endure_plan", "road_kit_worry",
                        "xc_prep_kit_delivery", "xc_prep_checkin",
                        "gg_diag_system", "gg_diag_fueling", "gg_diag_boundaries",
                        "road_diag_system", "road_diag_fueling", "road_diag_boundaries",
                        "xc_diag_system", "xc_diag_fueling", "xc_diag_boundaries", "xc_kit_worry")

    def test_all_race_conditional_templates_render_both_branches(self):
        for tpl in self.RACE_CONDITIONAL:
            known = self._render(tpl, {"race_name": "Big Sugar",
                                       "race_slug": "big-sugar"})
            anon = self._render(tpl, {})
            assert "Big Sugar" in known, f"{tpl}: race not personalized"
            assert "Big Sugar" not in anon, f"{tpl}: race leaked into anon branch"
            for html in (known, anon):
                assert "{{" not in html and "}}" not in html, f"{tpl}: mustache leak"

    def test_welcome_value_renders_without_leaking_placeholders(self):
        # The pitch-count-promise machinery is gone — welcome_value is now
        # the 4-branch friend-register opener (guide/trail/race/anonymous,
        # offseason-aware). This just asserts both the fully anonymous case
        # and a race-context case render clean: no mustache tags, no raw
        # {wb_*} placeholders leaking through.
        for tpl in ("welcome_value", "road_welcome_value"):
            for sd in ({}, {"race_name": "X", "race_slug": "x"}):
                html = self._render(tpl, sd)
                assert "{{" not in html and "}}" not in html, f"{tpl}: mustache leak"
                assert "{wb_guide}" not in html
                assert "{wb_trail}" not in html
                assert "{wb_race}" not in html

    def test_welcome_value_branches_are_mutually_exclusive(self):
        # Exactly one wb_* branch renders when its key + any_context are set.
        for tpl in ("welcome_value", "road_welcome_value"):
            html = self._render(tpl, {"wb_race": "Big Sugar",
                                      "any_context": "1"})
            assert "Big Sugar" in html
            assert "what race are you getting ready for" not in html
            assert "happy offseason" not in html
            assert "{{" not in html and "}}" not in html

    def test_welcome_value_offseason_branch(self):
        for tpl in ("welcome_value", "road_welcome_value"):
            html = self._render(tpl, {"offseason": "1"})
            assert "offseason" in html.lower()
            assert "what race are you getting ready for" not in html
            assert "{{" not in html and "}}" not in html

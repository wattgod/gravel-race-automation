"""Tests for the sequence engine — enrollment, A/B assignment, sending, events."""

import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from mission_control.tests.conftest import make_enrollment


class TestPickVariant:
    """Variant selection weighted random."""

    def test_respects_weights(self, fake_db):
        from mission_control.services.sequence_engine import _pick_variant

        variants = {
            "A": {"weight": 100, "steps": []},
            "B": {"weight": 0, "steps": []},
        }
        # With weight 0 on B, should always pick A
        for _ in range(20):
            assert _pick_variant(variants) == "A"

    def test_single_variant(self, fake_db):
        from mission_control.services.sequence_engine import _pick_variant

        variants = {"ONLY": {"weight": 50, "steps": []}}
        assert _pick_variant(variants) == "ONLY"

    def test_all_zero_weights_raises(self, fake_db):
        from mission_control.services.sequence_engine import _pick_variant

        variants = {
            "A": {"weight": 0, "steps": []},
            "B": {"weight": 0, "steps": []},
        }
        with pytest.raises(ValueError, match="All variant weights are zero"):
            _pick_variant(variants)

    def test_empty_variants_raises(self, fake_db):
        from mission_control.services.sequence_engine import _pick_variant

        with pytest.raises(ValueError, match="No variants defined"):
            _pick_variant({})


class TestEnroll:
    """Enrollment logic — deduplication, variant assignment, scheduling."""

    def test_enrolls_new_contact(self, fake_db):
        from mission_control.services.sequence_engine import enroll

        result = enroll(
            email="new@example.com",
            name="New User",
            sequence_id="welcome_v1",
            source="exit_intent",
        )
        assert result is not None
        assert result["contact_email"] == "new@example.com"
        assert result["sequence_id"] == "welcome_v1"
        assert result["status"] == "active"
        assert result["variant"] in ("A", "B")

    def test_rejects_duplicate_enrollment(self, fake_db):
        from mission_control.services.sequence_engine import enroll

        first = enroll("dupe@example.com", "Dupe", "welcome_v1")
        assert first is not None

        second = enroll("dupe@example.com", "Dupe", "welcome_v1")
        assert second is None

    def test_rejects_inactive_sequence(self, fake_db):
        from mission_control.services.sequence_engine import enroll

        # Patch to make a sequence appear inactive
        with patch("mission_control.services.sequence_engine.get_sequence") as mock_get:
            mock_get.return_value = {"id": "test", "active": False, "variants": {}}
            result = enroll("test@example.com", "Test", "test")
            assert result is None

    def test_rejects_nonexistent_sequence(self, fake_db):
        from mission_control.services.sequence_engine import enroll

        result = enroll("test@example.com", "Test", "nonexistent_v99")
        assert result is None

    def test_sets_next_send_at(self, fake_db):
        from mission_control.services.sequence_engine import enroll

        result = enroll("timing@example.com", "Timing Test", "welcome_v1")
        assert result is not None
        assert result["next_send_at"] is not None

    def test_logs_audit_action(self, fake_db):
        from mission_control.services.sequence_engine import enroll

        enroll("audit@example.com", "Audit Test", "welcome_v1")

        logs = fake_db.store["gg_audit_log"]
        assert any(
            log["action"] == "sequence_enrolled" and "audit@example.com" in log.get("details", "")
            for log in logs
        )

    def test_stores_source_data(self, fake_db):
        from mission_control.services.sequence_engine import enroll

        result = enroll(
            "data@example.com", "Data Test", "welcome_v1",
            source="quiz",
            source_data={"race_slug": "unbound-gravel-200", "race_name": "Unbound 200"},
        )
        assert result["source_data"]["race_slug"] == "unbound-gravel-200"


class TestRenderSubject:
    def test_replaces_placeholders(self, fake_db):
        from mission_control.services.sequence_engine import _render_subject

        result = _render_subject(
            "Your race: {race_name} is coming up",
            {"race_name": "SBT GRVL", "race_slug": "sbt-grvl"},
        )
        assert result == "Your race: SBT GRVL is coming up"

    def test_no_placeholders_unchanged(self, fake_db):
        from mission_control.services.sequence_engine import _render_subject

        result = _render_subject("Welcome to Gravel God", {})
        assert result == "Welcome to Gravel God"

    def test_missing_race_does_not_double_your(self, fake_db):
        from mission_control.services.sequence_engine import _render_subject

        assert _render_subject("your {race_name} prep kit", {}) == "your race prep kit"


class TestRenderTemplate:
    def test_renders_existing_template(self, fake_db):
        from mission_control.services.sequence_engine import _render_template

        html = _render_template("welcome_value", {
            "contact_name": "Sarah Johnson",
            "contact_email": "sarah@example.com",
            "source_data": {"race_name": "Unbound 200"},
        })
        assert "Sarah" in html  # {greeting} resolved to the first name
        assert "Gravel God" in html  # template content present
        assert "{greeting}" not in html  # placeholder replaced
        assert "{first_name}" not in html

    def test_raises_on_missing_template(self, fake_db):
        from mission_control.services.sequence_engine import _render_template

        with pytest.raises(FileNotFoundError, match="nonexistent_template"):
            _render_template("nonexistent_template", {"contact_name": "", "source_data": {}})

    def test_handles_empty_name(self, fake_db):
        from mission_control.services.sequence_engine import _render_template

        html = _render_template("welcome_value", {
            "contact_name": "",
            "contact_email": "anon@example.com",
            "source_data": {},
        })
        assert isinstance(html, str)
        assert len(html) > 100

    def test_prep_kit_delivery_renders_link_only_with_slug(self, fake_db):
        from mission_control.services.sequence_engine import _render_template

        base = {"contact_name": "Jen", "contact_email": "j@example.com"}
        with_slug = _render_template("prep_kit_delivery", {
            **base, "source_data": {"race_name": "Unbound 200", "race_slug": "unbound-200"},
        })
        without_slug = _render_template("prep_kit_delivery", {
            **base, "source_data": {"race_name": "Unbound 200"},
        })
        assert "/race/unbound-200/prep-kit/" in with_slug
        assert "Here is the link" not in without_slug
        assert "Any questions" in without_slug
        assert "the your race" not in without_slug

    def test_legacy_nurture_step_zero_remains_day_two_checkin(self, fake_db):
        from mission_control.sequences import SEQUENCES

        variants = SEQUENCES["nurture_v1"]["variants"]
        # A and B carry legacy rows whose current_step=0 means "the day-2
        # check-in" — their first step must stay byte-identical.
        for key in ("A", "B"):
            assert variants[key]["steps"][0] == {
                "delay_days": 2, "template": "race_prep_tips", "subject": "how'd the prep kit land?",
            }
        # Any newer variant (the 2026-09 kit pitch pilot) may use its own
        # check-in template but must keep step 0 as a day-2 check-in so the
        # current_step semantics stay uniform across variants.
        for key, variant in variants.items():
            assert variant["steps"][0]["delay_days"] == 2
            assert variant["steps"][0]["template"] in ("race_prep_tips", "kit_checkin_pilot")

    def test_legacy_nurture_past_step_zero_completes_without_delivery(self, fake_db):
        """A pre-existing nurture row must never discover the new receipt."""
        import asyncio
        from mission_control.services.sequence_engine import _send_next_step
        from mission_control.tests.conftest import make_enrollment

        enrollment = make_enrollment(
            sequence_id="nurture_v1", variant="A", current_step=1, status="active",
        )
        fake_db.store["gg_sequence_enrollments"].append(enrollment)
        assert asyncio.run(_send_next_step(enrollment)) is True
        assert enrollment["status"] == "completed"
        assert fake_db.store["gg_sequence_sends"] == []


class TestGreeting:
    """A nameless lead used to render 'there —', which reads as a broken merge
    field and cost a real reply ('no guide attached?'). {greeting} carries the
    dash so the nameless case degrades to 'Hey —'."""

    def test_named_lead_addressed_by_first_name(self, fake_db):
        from mission_control.services.sequence_engine import _render_template

        html = _render_template("welcome_value", {
            "contact_name": "Roberto Hofman", "contact_email": "r@x.com",
            "source_data": {"wb_guide": "Race Selection", "any_context": "1"},
        })
        assert "Roberto —" in html
        assert "{greeting}" not in html

    def test_nameless_lead_never_renders_there_dash(self, fake_db):
        from mission_control.services.sequence_engine import _render_template

        html = _render_template("welcome_value", {
            "contact_name": "", "contact_email": "r@x.com",
            "source_data": {"wb_guide": "Race Selection", "any_context": "1"},
        })
        assert "Hey —" in html
        assert "there —" not in html
        assert "{greeting}" not in html

    def test_no_template_uses_bare_first_name_address(self, fake_db):
        """The 'there —' shape is `{first_name} —`. Only sober_welcome may use
        {first_name}, and it addresses inline ('Hi {first_name},')."""
        from pathlib import Path

        tdir = Path(__file__).resolve().parent.parent / "templates" / "emails" / "sequences"
        offenders = [p.name for p in tdir.glob("*.html") if "{first_name} —" in p.read_text()]
        assert offenders == [], f"use {{greeting}} instead: {offenders}"

    def test_greeting_renders_in_every_template_that_uses_it(self, fake_db):
        from pathlib import Path
        from mission_control.services.sequence_engine import _render_template

        tdir = Path(__file__).resolve().parent.parent / "templates" / "emails" / "sequences"
        for p in sorted(tdir.glob("*.html")):
            if "{greeting}" not in p.read_text():
                continue
            for name in ("Roberto Hofman", ""):
                html = _render_template(p.stem, {
                    "contact_name": name, "contact_email": "r@x.com", "source_data": {},
                })
                assert "{greeting}" not in html, f"{p.name} leaked {{greeting}} (name={name!r})"
                assert "there —" not in html, f"{p.name} rendered 'there —' (name={name!r})"


class TestGuideChapterLink:
    """welcome_value asks how a chapter landed; without a link back there is
    nowhere to go, which reads as a promised-but-missing attachment."""

    def test_links_chapter_when_url_known(self, fake_db):
        from mission_control.services.sequence_engine import _render_template

        html = _render_template("welcome_value", {
            "contact_name": "Roberto Hofman", "contact_email": "r@x.com",
            "source_data": {
                "wb_guide": "Race Selection", "any_context": "1",
                "wb_guide_url": "https://gravelgodcycling.com/guide/race-selection/?unlocked=1",
            },
        })
        assert 'href="https://gravelgodcycling.com/guide/race-selection/?unlocked=1"' in html
        assert "pick it back up" in html

    def test_no_link_and_no_marker_when_chapter_unrecognised(self, fake_db):
        from mission_control.services.sequence_engine import _render_template

        html = _render_template("welcome_value", {
            "contact_name": "Jen", "contact_email": "j@x.com",
            "source_data": {"wb_guide": "Some Renamed Chapter", "any_context": "1"},
        })
        assert "wb_guide_url" not in html
        assert "pick it back up" not in html
        assert "/guide/" not in html

    def test_slug_map_matches_guide_content_json(self, fake_db):
        """webhooks.py holds a literal copy of the chapter ids to avoid a runtime
        dependency on wordpress/. If the guide is re-chaptered, this catches the
        drift instead of silently dropping the link."""
        import ast
        import json
        from pathlib import Path

        root = Path(__file__).resolve().parent.parent.parent
        src = (root / "mission_control" / "routers" / "webhooks.py").read_text()
        mapping = next(
            ast.literal_eval(n.value)
            for n in ast.parse(src).body
            if isinstance(n, ast.Assign)
            and getattr(n.targets[0], "id", "") == "GRAVEL_GUIDE_CHAPTER_SLUGS"
        )
        content = json.loads((root / "guide" / "gravel-guide-content.json").read_text())
        real = {c["title"].casefold(): c["id"] for c in content["chapters"]}
        assert mapping == real

    def test_source_data_cannot_override_identity_fields(self, fake_db):
        """source_data comes from the intake worker payload. A key named
        'greeting' must not be able to redefine who the email addresses."""
        from mission_control.services.sequence_engine import _render_template

        html = _render_template("welcome_value", {
            "contact_name": "Roberto Hofman", "contact_email": "r@x.com",
            "source_data": {
                "wb_guide": "Race Selection", "any_context": "1",
                "greeting": "OVERRIDE —", "first_name": "OVERRIDE",
                "contact_name": "OVERRIDE", "contact_email": "attacker@example.com",
            },
        })
        assert "Roberto —" in html
        assert "OVERRIDE" not in html
        assert "attacker@example.com" not in html

    def test_race_name_cannot_inject_html_into_email(self, fake_db):
        """race_name comes from page JS and the intake worker only truncates it.
        Unescaped, a crafted value closes the paragraph and injects an <a> to
        another domain into mail sent from our own sending domain."""
        from mission_control.services.sequence_engine import _render_template

        payload = '</p><a href="https://evil.example">verify account</a><p>'
        html = _render_template("quiz_results_recap", {
            "contact_name": "Victim", "contact_email": "v@x.com",
            "source_data": {
                "race_name": f"Nice Race{payload}",
                "prep_kit_url": "https://gravelgodcycling.com/race/unbound-200/prep-kit/",
            },
        })
        # The characters may survive as inert text; what must not survive is a
        # live anchor pointing off-domain.
        assert 'href="https://evil.example"' not in html
        assert payload not in html
        assert "&lt;a href=" in html  # rendered as visible text, not markup
        # the legitimate link still works
        assert 'href="https://gravelgodcycling.com/race/unbound-200/prep-kit/"' in html

    def test_contact_name_cannot_inject_html(self, fake_db):
        from mission_control.services.sequence_engine import _render_template

        html = _render_template("welcome_value", {
            "contact_name": '<script>alert(1)</script> Bob',
            "contact_email": "b@x.com", "source_data": {},
        })
        assert "<script>" not in html
        assert "&lt;script&gt;" in html

    def test_utm_injection_preserves_unlocked_param(self, fake_db):
        """The chapter URL already carries ?unlocked=1, so the UTM appender must
        use & — otherwise the link lands on a still-locked chapter."""
        from mission_control.services.sequence_engine import (
            _inject_utm_params, _render_template,
        )

        html = _render_template("welcome_value", {
            "contact_name": "Roberto Hofman", "contact_email": "r@x.com",
            "source_data": {
                "wb_guide": "Race Selection", "any_context": "1",
                "wb_guide_url": "https://gravelgodcycling.com/guide/race-selection/?unlocked=1",
            },
        })
        final = _inject_utm_params(html, "welcome_v1", "A", 0, brand="gravelgod")
        assert "/guide/race-selection/?unlocked=1&utm_source=" in final
        assert "?unlocked=1?" not in final
        assert "unlocked=1&amp;utm" not in final  # not double-escaped into the href


class TestRecordEvent:
    def test_records_open_event(self, fake_db):
        from mission_control.services.sequence_engine import record_event

        enrollment = make_enrollment()
        fake_db.store["gg_sequence_enrollments"].append(enrollment)

        send = {
            "id": str(uuid.uuid4()),
            "enrollment_id": enrollment["id"],
            "resend_id": "resend-abc-123",
            "step_index": 0,
            "template": "welcome_value",
            "subject": "Welcome",
            "status": "sent",
            "opened_at": None,
            "clicked_at": None,
        }
        fake_db.store["gg_sequence_sends"].append(send)

        result = record_event("resend-abc-123", "email.opened")
        assert result is True
        assert send["status"] == "opened"
        assert send["opened_at"] is not None

    def test_records_click_event(self, fake_db):
        from mission_control.services.sequence_engine import record_event

        enrollment = make_enrollment()
        fake_db.store["gg_sequence_enrollments"].append(enrollment)

        send = {
            "id": str(uuid.uuid4()),
            "enrollment_id": enrollment["id"],
            "resend_id": "resend-click-456",
            "step_index": 0,
            "template": "welcome_value",
            "subject": "Welcome",
            "status": "sent",
            "opened_at": None,
            "clicked_at": None,
        }
        fake_db.store["gg_sequence_sends"].append(send)

        result = record_event("resend-click-456", "email.clicked")
        assert result is True
        assert send["status"] == "clicked"

    def test_bounce_pauses_enrollment(self, fake_db):
        from mission_control.services.sequence_engine import record_event

        enrollment = make_enrollment(status="active")
        fake_db.store["gg_sequence_enrollments"].append(enrollment)

        send = {
            "id": str(uuid.uuid4()),
            "enrollment_id": enrollment["id"],
            "resend_id": "resend-bounce-789",
            "step_index": 0,
            "template": "welcome_value",
            "subject": "Welcome",
            "status": "sent",
            "opened_at": None,
            "clicked_at": None,
        }
        fake_db.store["gg_sequence_sends"].append(send)

        result = record_event("resend-bounce-789", "email.bounced")
        assert result is True
        assert enrollment["status"] == "paused"

    def test_unknown_resend_id_returns_false(self, fake_db):
        from mission_control.services.sequence_engine import record_event

        result = record_event("nonexistent-id", "email.opened")
        assert result is False

    def test_does_not_overwrite_existing_open(self, fake_db):
        from mission_control.services.sequence_engine import record_event

        enrollment = make_enrollment()
        fake_db.store["gg_sequence_enrollments"].append(enrollment)

        original_time = "2026-02-15T10:00:00+00:00"
        send = {
            "id": str(uuid.uuid4()),
            "enrollment_id": enrollment["id"],
            "resend_id": "resend-double-open",
            "step_index": 0,
            "template": "welcome_value",
            "subject": "Welcome",
            "status": "opened",
            "opened_at": original_time,
            "clicked_at": None,
        }
        fake_db.store["gg_sequence_sends"].append(send)

        result = record_event("resend-double-open", "email.opened")
        # Should return False because opened_at already set
        assert result is False
        assert send["opened_at"] == original_time


class TestPauseResume:
    def test_pause_active_enrollment(self, fake_db):
        from mission_control.services.sequence_engine import pause_enrollment

        enrollment = make_enrollment(status="active")
        fake_db.store["gg_sequence_enrollments"].append(enrollment)

        result = pause_enrollment(enrollment["id"])
        assert result is True
        assert enrollment["status"] == "paused"

    def test_pause_non_active_returns_false(self, fake_db):
        from mission_control.services.sequence_engine import pause_enrollment

        enrollment = make_enrollment(status="completed")
        fake_db.store["gg_sequence_enrollments"].append(enrollment)

        result = pause_enrollment(enrollment["id"])
        assert result is False

    def test_resume_paused_enrollment(self, fake_db):
        from mission_control.services.sequence_engine import resume_enrollment

        enrollment = make_enrollment(status="paused", current_step=1)
        fake_db.store["gg_sequence_enrollments"].append(enrollment)

        result = resume_enrollment(enrollment["id"])
        assert result is True
        assert enrollment["status"] == "active"
        assert enrollment["next_send_at"] is not None

    def test_resume_non_paused_returns_false(self, fake_db):
        from mission_control.services.sequence_engine import resume_enrollment

        enrollment = make_enrollment(status="active")
        fake_db.store["gg_sequence_enrollments"].append(enrollment)

        result = resume_enrollment(enrollment["id"])
        assert result is False


class TestUnsubscribe:
    def test_unsubscribes_all_active(self, fake_db):
        from mission_control.services.sequence_engine import unsubscribe

        email = "unsub@example.com"
        e1 = make_enrollment(contact_email=email, status="active", sequence_id="welcome_v1")
        e2 = make_enrollment(contact_email=email, status="active", sequence_id="nurture_v1")
        e3 = make_enrollment(contact_email=email, status="completed", sequence_id="win_back_v1")

        fake_db.store["gg_sequence_enrollments"].extend([e1, e2, e3])

        count = unsubscribe(email)
        assert count == 2
        assert e1["status"] == "unsubscribed"
        assert e2["status"] == "unsubscribed"
        assert e3["status"] == "completed"  # unchanged

    def test_unsubscribe_no_enrollments(self, fake_db):
        from mission_control.services.sequence_engine import unsubscribe

        count = unsubscribe("nobody@example.com")
        assert count == 0

    def test_unsubscribed_contact_cannot_be_reenrolled(self, fake_db):
        """unsubscribe() only pauses active enrollments — the enroll-time
        guard is what stops a later job (countdown, debrief, win-back)
        from re-enrolling an unsubscribed contact into fresh marketing."""
        from mission_control.services.sequence_engine import enroll

        email = "optout@example.com"
        e = make_enrollment(contact_email=email, status="unsubscribed",
                            sequence_id="nurture_v1")
        fake_db.store["gg_sequence_enrollments"].append(e)

        result = enroll(email, "Opt Out", "race_debrief_v1", source="race_debrief")
        assert result is None
        seq_ids = {r["sequence_id"] for r in fake_db.store["gg_sequence_enrollments"]}
        assert "race_debrief_v1" not in seq_ids

    def test_unsubscribed_contact_still_gets_post_purchase(self, fake_db):
        """Post-purchase is transactional — a marketing opt-out must not
        block the plan-delivery sequence."""
        from mission_control.services.sequence_engine import enroll

        email = "optout-buyer@example.com"
        e = make_enrollment(contact_email=email, status="unsubscribed",
                            sequence_id="nurture_v1")
        fake_db.store["gg_sequence_enrollments"].append(e)

        result = enroll(email, "Opt Out Buyer", "post_purchase_v1",
                        source="plan_purchased")
        assert result is not None
        assert result["sequence_id"] == "post_purchase_v1"


class TestUnsubscribeTokens:
    """HMAC-based unsubscribe token generation and verification."""

    def test_generate_token_deterministic(self, fake_db):
        from mission_control.services.sequence_engine import generate_unsubscribe_token

        t1 = generate_unsubscribe_token("test@example.com")
        t2 = generate_unsubscribe_token("test@example.com")
        assert t1 == t2

    def test_different_emails_different_tokens(self, fake_db):
        from mission_control.services.sequence_engine import generate_unsubscribe_token

        t1 = generate_unsubscribe_token("a@example.com")
        t2 = generate_unsubscribe_token("b@example.com")
        assert t1 != t2

    def test_verify_valid_token(self, fake_db):
        from mission_control.services.sequence_engine import (
            generate_unsubscribe_token, verify_unsubscribe_token,
        )

        email = "valid@example.com"
        token = generate_unsubscribe_token(email)
        assert verify_unsubscribe_token(email, token) is True

    def test_verify_invalid_token(self, fake_db):
        from mission_control.services.sequence_engine import verify_unsubscribe_token

        assert verify_unsubscribe_token("test@example.com", "bogus-token") is False

    def test_case_insensitive_email(self, fake_db):
        from mission_control.services.sequence_engine import (
            generate_unsubscribe_token, verify_unsubscribe_token,
        )

        token = generate_unsubscribe_token("Test@Example.COM")
        assert verify_unsubscribe_token("test@example.com", token) is True

    def test_tests_run_with_a_signing_key(self, fake_db):
        from mission_control.services import sequence_engine as se

        assert se.UNSUBSCRIBE_SECRET

    def test_token_format_unchanged_for_same_key(self, fake_db, monkeypatch):
        """Links already sent must keep validating: same key, same token."""
        import hashlib
        import hmac as _hmac
        from mission_control.services import sequence_engine as se

        monkeypatch.setattr(se, "UNSUBSCRIBE_SECRET", "k-current")
        expected = _hmac.new(b"k-current", b"a@example.com", hashlib.sha256).hexdigest()[:32]
        assert se.generate_unsubscribe_token("A@example.com") == expected

    def test_previous_key_still_unsubscribes(self, fake_db, monkeypatch):
        from mission_control.services import sequence_engine as se

        monkeypatch.setattr(se, "UNSUBSCRIBE_SECRET", "k-old")
        old_token = se.generate_unsubscribe_token("rot@example.com")
        monkeypatch.setattr(se, "UNSUBSCRIBE_SECRET", "k-new")
        monkeypatch.setattr(se, "UNSUBSCRIBE_SECRET_PREVIOUS", ["k-older", "k-old"])
        assert se.verify_unsubscribe_token("rot@example.com", old_token) is True
        # New links are signed with the current key only.
        assert se.generate_unsubscribe_token("rot@example.com") != old_token

    def test_unknown_key_does_not_unsubscribe(self, fake_db, monkeypatch):
        from mission_control.services import sequence_engine as se

        monkeypatch.setattr(se, "UNSUBSCRIBE_SECRET", "k-stranger")
        foreign = se.generate_unsubscribe_token("rot@example.com")
        monkeypatch.setattr(se, "UNSUBSCRIBE_SECRET", "k-new")
        monkeypatch.setattr(se, "UNSUBSCRIBE_SECRET_PREVIOUS", ["k-old"])
        assert se.verify_unsubscribe_token("rot@example.com", foreign) is False

    def test_no_key_raises_instead_of_public_fallback(self, fake_db, monkeypatch):
        from mission_control.services import sequence_engine as se

        monkeypatch.setattr(se, "UNSUBSCRIBE_SECRET", "")
        monkeypatch.setattr(se, "UNSUBSCRIBE_SECRET_PREVIOUS", [])
        with pytest.raises(RuntimeError):
            se.generate_unsubscribe_token("x@example.com")
        # The old public string no longer validates anything.
        import hashlib
        import hmac as _hmac
        public = _hmac.new(b"fallback-dev-secret", b"x@example.com", hashlib.sha256).hexdigest()[:32]
        assert se.verify_unsubscribe_token("x@example.com", public) is False

    def test_non_ascii_token_is_rejected_not_crashing(self, fake_db):
        from mission_control.services.sequence_engine import verify_unsubscribe_token

        assert verify_unsubscribe_token("x@example.com", "tökén") is False

    def test_build_unsubscribe_url(self, fake_db):
        from mission_control.services.sequence_engine import build_unsubscribe_url

        url = build_unsubscribe_url("test@example.com")
        assert "/unsubscribe?" in url
        assert "email=test%40example.com" in url
        assert "token=" in url


class TestInjectUnsubscribe:
    def test_injects_before_body_close(self, fake_db):
        from mission_control.services.sequence_engine import _inject_unsubscribe

        html = "<html><body><p>Hello</p></body></html>"
        result = _inject_unsubscribe(html, "test@example.com")
        assert "Unsubscribe" in result
        assert result.index("Unsubscribe") < result.index("</body>")

    def test_link_contains_email_and_token(self, fake_db):
        from mission_control.services.sequence_engine import _inject_unsubscribe

        html = "<html><body><p>Hello</p></body></html>"
        result = _inject_unsubscribe(html, "test@example.com")
        assert "test%40example.com" in result
        assert "token=" in result


    def test_footer_carries_postal_address_for_every_brand(self, fake_db):
        """CAN-SPAM: every commercial email shows the sender's postal address."""
        from mission_control.services.sequence_engine import _inject_unsubscribe

        html = "<html><body><p>Hello</p></body></html>"
        names = {"gravelgod": "Gravel God Cycling LLC", "roadielabs": "Roadie Labs",
                 "xcskilabs": "XC Ski Labs"}
        for brand, name in names.items():
            result = _inject_unsubscribe(html, "test@example.com", brand)
            assert f"{name} · 2183 Lombardy St, Longmont, CO 80503" in result
            assert result.index("Lombardy") < result.index("</body>")
            if brand != "gravelgod":
                assert "Gravel God" not in result


class TestProcessingLock:
    """process_due_sends() uses async lock to prevent duplicates."""

    def test_lock_exists(self, fake_db):
        import asyncio
        from mission_control.services.sequence_engine import _processing_lock
        assert isinstance(_processing_lock, asyncio.Lock)

    def test_skips_when_locked(self, fake_db):
        import asyncio
        from mission_control.services.sequence_engine import process_due_sends, _processing_lock

        async def run():
            # Acquire lock first
            async with _processing_lock:
                result = await process_due_sends()
            return result

        result = asyncio.new_event_loop().run_until_complete(run())
        assert result["skipped"] is True
        assert result["processed"] == 0


class TestReservedRecipients:
    @pytest.mark.parametrize("valid_recipient_due", [False, True])
    def test_reserved_recipients_pause_without_affecting_delivery(self, fake_db, monkeypatch, valid_recipient_due):
        import asyncio
        from unittest.mock import AsyncMock
        from mission_control.services import sequence_engine as engine

        due = {"status": "active", "next_send_at": "2026-01-01T00:00:00+00:00"}
        reserved = engine.db.insert("gg_sequence_enrollments", {
            **due, "contact_email": "test@lab.Example.COM",
        })
        if valid_recipient_due:
            valid = engine.db.insert("gg_sequence_enrollments", {
                **due, "contact_email": "contact@myexample.com",
            })
        send = AsyncMock(return_value=True)
        monkeypatch.setattr(engine, "_send_next_step", send)

        result = asyncio.run(engine.process_due_sends())

        assert result == {
            "processed": int(valid_recipient_due), "sent": int(valid_recipient_due),
            "errors": 0, "skipped": False,
        }
        assert engine.db.select_one("gg_sequence_enrollments", match={"id": reserved["id"]})["status"] == "paused"
        assert [row["action"] for row in fake_db.store["gg_audit_log"]] == ["sequence_paused"]
        if valid_recipient_due:
            send.assert_awaited_once_with(valid)
        else:
            send.assert_not_awaited()
            assert asyncio.run(engine.process_due_sends()) == result
            assert len(fake_db.store["gg_audit_log"]) == 1


class TestSvixVerification:
    """Resend signs webhooks Svix-style — bearer auth alone never matches."""

    def _sign(self, secret_b64: str, msg_id: str, ts: str, body: bytes) -> str:
        import base64
        import hashlib
        import hmac
        key = base64.b64decode(secret_b64 + "=" * (-len(secret_b64) % 4))
        signed = f"{msg_id}.{ts}.".encode() + body
        return base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest()).decode()

    def test_valid_signature_accepted(self, fake_db, monkeypatch):
        import base64
        import time
        from mission_control.routers.webhooks import _verify_svix_signature
        secret = base64.b64encode(b"test-signing-key").decode()
        monkeypatch.setattr("mission_control.config.RESEND_WEBHOOK_SECRET",
                            f"whsec_{secret}")
        body = b'{"type":"email.opened"}'
        ts = str(int(time.time()))
        sig = self._sign(secret, "msg_1", ts, body)
        headers = {"svix-id": "msg_1", "svix-timestamp": ts,
                   "svix-signature": f"v1,{sig}"}
        assert _verify_svix_signature(body, headers) is True

    def test_bad_signature_rejected(self, fake_db, monkeypatch):
        import base64
        import time
        from mission_control.routers.webhooks import _verify_svix_signature
        secret = base64.b64encode(b"test-signing-key").decode()
        monkeypatch.setattr("mission_control.config.RESEND_WEBHOOK_SECRET",
                            f"whsec_{secret}")
        ts = str(int(time.time()))
        headers = {"svix-id": "msg_1", "svix-timestamp": ts,
                   "svix-signature": "v1,bm90LWEtcmVhbC1zaWduYXR1cmU="}
        assert _verify_svix_signature(b'{"type":"email.opened"}', headers) is False

    def test_missing_headers_rejected(self, fake_db):
        from mission_control.routers.webhooks import _verify_svix_signature
        assert _verify_svix_signature(b"{}", {}) is False


class TestRenderPlaceholderFallback:
    """race_name is optional in source_data — placeholders must never leak."""

    def test_subject_missing_race_name(self, fake_db):
        from mission_control.services.sequence_engine import _render_subject
        assert _render_subject("what {race_name} actually demands", {}) == \
            "what your race actually demands"

    def test_subject_none_race_name(self, fake_db):
        from mission_control.services.sequence_engine import _render_subject
        assert _render_subject("what {race_name} actually demands",
                               {"race_name": None}) == "what your race actually demands"

    def test_subject_present_race_name(self, fake_db):
        from mission_control.services.sequence_engine import _render_subject
        assert _render_subject("what {race_name} actually demands",
                               {"race_name": "Unbound 200"}) == \
            "what Unbound 200 actually demands"

    def test_template_missing_race_name(self, fake_db):
        from mission_control.services.sequence_engine import _render_template
        enrollment = {"contact_name": "Jess Couch", "contact_email": "j@x.com",
                      "source_data": {}}
        html = _render_template("race_deep_dive", enrollment)
        assert "{race_name}" not in html
        assert "your race" in html
        assert "{greeting}" not in html
        assert "{first_name}" not in html

    def test_all_sequence_templates_exist(self, fake_db):
        from pathlib import Path
        from mission_control.sequences import SEQUENCES
        tdir = Path(__file__).resolve().parent.parent / "templates" / "emails" / "sequences"
        for seq in SEQUENCES.values():
            for variant in seq["variants"].values():
                for step in variant["steps"]:
                    assert (tdir / f"{step['template']}.html").exists(), \
                        f"{seq['id']}: template {step['template']} missing"


class TestGetSequenceStats:
    def test_stats_with_enrollments(self, fake_db):
        from mission_control.services.sequence_engine import get_sequence_stats

        # Create enrollments
        e1 = make_enrollment(variant="A", status="completed")
        e2 = make_enrollment(variant="A", status="active",
                             contact_email="e2@test.com")
        e3 = make_enrollment(variant="B", status="completed",
                             contact_email="e3@test.com")

        fake_db.store["gg_sequence_enrollments"].extend([e1, e2, e3])

        # Create sends
        fake_db.store["gg_sequence_sends"].extend([
            {"id": str(uuid.uuid4()), "enrollment_id": e1["id"],
             "step_index": 0, "template": "welcome_value", "subject": "Hi",
             "opened_at": "2026-01-01T00:00:00Z", "clicked_at": None},
            {"id": str(uuid.uuid4()), "enrollment_id": e3["id"],
             "step_index": 0, "template": "welcome_b", "subject": "Hi",
             "opened_at": "2026-01-01T00:00:00Z", "clicked_at": "2026-01-01T01:00:00Z"},
        ])

        stats = get_sequence_stats("welcome_v1")
        assert stats["total"] == 3
        assert stats["completed"] == 2
        assert stats["active"] == 1
        assert "A" in stats["variants"]
        assert "B" in stats["variants"]
        assert stats["variants"]["A"]["total"] == 2
        assert stats["variants"]["B"]["total"] == 1

    def test_stats_empty_sequence(self, fake_db):
        from mission_control.services.sequence_engine import get_sequence_stats

        stats = get_sequence_stats("welcome_v1")
        assert stats["total"] == 0
        assert stats["completion_rate"] == 0


class TestInjectUtmParams:
    """UTM tracking injection into gravelgodcycling.com links."""

    def test_adds_utm_to_simple_link(self, fake_db):
        from mission_control.services.sequence_engine import _inject_utm_params

        html = '<a href="https://gravelgodcycling.com/training/">Get Started</a>'
        result = _inject_utm_params(html, "welcome_v1", "A", 0)
        assert "utm_source=gravel_god" in result
        assert "utm_medium=email" in result
        assert "utm_campaign=welcome_v1" in result
        assert "utm_content=A_0" in result
        assert "?" in result  # first param separator

    def test_adds_utm_with_existing_query_params(self, fake_db):
        from mission_control.services.sequence_engine import _inject_utm_params

        html = '<a href="https://gravelgodcycling.com/race/?filter=gravel">Races</a>'
        result = _inject_utm_params(html, "nurture_v1", "B", 2)
        assert "&utm_source=gravel_god" in result
        assert "?filter=gravel&" in result

    def test_does_not_modify_external_links(self, fake_db):
        from mission_control.services.sequence_engine import _inject_utm_params

        html = '<a href="https://example.com/page">External</a>'
        result = _inject_utm_params(html, "welcome_v1", "A", 0)
        assert result == html  # unchanged

    def test_handles_multiple_links(self, fake_db):
        from mission_control.services.sequence_engine import _inject_utm_params

        html = (
            '<a href="https://gravelgodcycling.com/training/">Plans</a>'
            '<a href="https://example.com/">Other</a>'
            '<a href="https://gravelgodcycling.com/race/quiz/">Quiz</a>'
        )
        result = _inject_utm_params(html, "welcome_v1", "A", 1)
        assert result.count("utm_source=gravel_god") == 2

    def test_preserves_html_structure(self, fake_db):
        from mission_control.services.sequence_engine import _inject_utm_params

        html = '<a href="https://gravelgodcycling.com/training/" class="cta">Go</a>'
        result = _inject_utm_params(html, "welcome_v1", "A", 0)
        assert 'class="cta"' in result


class TestAutoDealCreation:
    """Auto-create deals when enrolling in marketing sequences."""

    def test_creates_deal_on_enroll(self, fake_db):
        from mission_control.services.sequence_engine import enroll

        result = enroll(
            email="newlead@example.com",
            name="New Lead",
            sequence_id="welcome_v1",
            source="exit_intent",
            source_data={"race_name": "Unbound 200", "race_slug": "unbound-200"},
        )
        assert result is not None

        # Verify deal was created
        deals = fake_db.store["gg_deals"]
        matching = [d for d in deals if d["contact_email"] == "newlead@example.com"]
        assert len(matching) == 1
        assert matching[0]["source"] == "exit_intent"
        assert matching[0]["race_name"] == "Unbound 200"

    def test_no_duplicate_deal(self, fake_db):
        from mission_control.services.sequence_engine import enroll

        # Pre-existing deal
        fake_db.store["gg_deals"].append({
            "id": "existing-deal",
            "contact_email": "existing@example.com",
            "stage": "qualified",
        })

        enroll("existing@example.com", "Existing", "welcome_v1", source="quiz")

        deals = [d for d in fake_db.store["gg_deals"]
                 if d["contact_email"] == "existing@example.com"]
        assert len(deals) == 1  # no new deal created

    def test_no_deal_for_post_purchase(self, fake_db):
        from mission_control.services.sequence_engine import enroll

        result = enroll(
            email="customer@example.com",
            name="Customer",
            sequence_id="post_purchase_v1",
            source="plan_purchased",
        )
        assert result is not None

        deals = [d for d in fake_db.store["gg_deals"]
                 if d["contact_email"] == "customer@example.com"]
        assert len(deals) == 0  # no deal for post-purchase


class TestCompletionRelativeDelay:
    """Steps may schedule relative to plan completion instead of a fixed day.

    delay_from_completion_days: N schedules a step at (plan_weeks * 7) + N
    days from enrollment, reading plan_weeks from source_data. Falls back to
    the step's static delay_days (or a documented 12-week default) when
    plan_weeks is missing or invalid.
    """

    def test_resolves_full_delay_with_plan_weeks(self, fake_db):
        from mission_control.services.sequence_engine import _step_delay_days

        step = {"delay_from_completion_days": 3, "delay_days": 42}
        assert _step_delay_days(step, {"plan_weeks": 12}) == 87

    def test_resolves_short_plan(self, fake_db):
        from mission_control.services.sequence_engine import _step_delay_days

        step = {"delay_from_completion_days": 3, "delay_days": 42}
        assert _step_delay_days(step, {"plan_weeks": 6}) == 45

    def test_missing_plan_weeks_falls_back_to_delay_days(self, fake_db):
        from mission_control.services.sequence_engine import _step_delay_days

        step = {"delay_from_completion_days": 3, "delay_days": 42}
        assert _step_delay_days(step, {}) == 42
        assert _step_delay_days(step, None) == 42

    def test_invalid_plan_weeks_falls_back_to_delay_days(self, fake_db):
        from mission_control.services.sequence_engine import _step_delay_days

        step = {"delay_from_completion_days": 3, "delay_days": 42}
        assert _step_delay_days(step, {"plan_weeks": "twelve"}) == 42
        assert _step_delay_days(step, {"plan_weeks": 0}) == 42
        assert _step_delay_days(step, {"plan_weeks": -5}) == 42

    def test_missing_plan_weeks_and_no_delay_days_uses_12wk_default(self, fake_db):
        from mission_control.services.sequence_engine import _step_delay_days

        step = {"delay_from_completion_days": 3}
        assert _step_delay_days(step, {}) == 12 * 7 + 3 == 87

    def test_static_delay_days_step_unaffected(self, fake_db):
        """Regression: steps with only delay_days behave exactly as before."""
        from mission_control.services.sequence_engine import _step_delay_days

        step = {"delay_days": 10}
        assert _step_delay_days(step, {"plan_weeks": 12}) == 10
        assert _step_delay_days(step, {}) == 10
        assert _step_delay_days(step, None) == 10

    def test_enroll_first_step_completion_relative(self, fake_db):
        """enroll() honors delay_from_completion_days on the first step."""
        from mission_control.services.sequence_engine import enroll

        fake_seq = {
            "id": "test_completion_seq",
            "name": "Test Completion Sequence",
            "active": True,
            "trigger": "plan_purchased",
            "variants": {
                "A": {"weight": 100, "steps": [
                    {"delay_from_completion_days": 3, "delay_days": 42,
                     "template": "nps_request", "subject": "one number, honestly"},
                ]},
            },
        }
        with patch(
            "mission_control.services.sequence_engine.get_sequence",
            return_value=fake_seq,
        ):
            before = datetime.now(timezone.utc)
            result = enroll(
                "completer@example.com", "Completer", "test_completion_seq",
                source="plan_purchased", source_data={"plan_weeks": 12},
            )

        assert result is not None
        next_send = datetime.fromisoformat(result["next_send_at"])
        expected = before + timedelta(days=87)
        assert abs((next_send - expected).total_seconds()) < 5

    def test_send_next_step_schedules_completion_relative(self, fake_db):
        """_send_next_step() honors delay_from_completion_days on the next step."""
        import asyncio

        from mission_control.services.sequence_engine import _send_next_step

        fake_seq = {
            "id": "test_completion_seq2",
            "active": True,
            "trigger": "plan_purchased",
            "variants": {
                "A": {"weight": 100, "steps": [
                    {"delay_days": 21, "template": "progress_update",
                     "subject": "welcome to the boring middle"},
                    {"delay_from_completion_days": 3, "delay_days": 42,
                     "template": "nps_request", "subject": "one number, honestly"},
                ]},
            },
        }
        enrollment = make_enrollment(
            sequence_id="test_completion_seq2",
            current_step=0,
            source_data={"plan_weeks": 12},
        )
        fake_db.store["gg_sequence_enrollments"].append(enrollment)

        with patch(
            "mission_control.services.sequence_engine.get_sequence",
            return_value=fake_seq,
        ):
            with patch(
                "mission_control.services.sequence_engine.RESEND_API_KEY",
                "fake-key",
            ):
                with patch(
                    "mission_control.services.sequence_engine._send_email_sync",
                    return_value="resend-id-1",
                ):
                    result = asyncio.new_event_loop().run_until_complete(
                        _send_next_step(enrollment)
                    )

        assert result is True
        assert enrollment["current_step"] == 1
        next_send = datetime.fromisoformat(enrollment["next_send_at"])
        now = datetime.now(timezone.utc)
        # 87 (completion-relative) - 21 (progress_update's delay_days) = 66
        expected = now + timedelta(days=66)
        assert abs((next_send - expected).total_seconds()) < 5


class TestCustomerSuppression:
    """Skip marketing emails to existing customers."""

    def test_suppresses_delivered_customer(self, fake_db):
        import asyncio
        from mission_control.services.sequence_engine import _send_next_step

        # Create a customer in gg_athletes with plan_status=delivered
        fake_db.store["gg_athletes"].append({
            "id": "cust-1",
            "email": "buyer@example.com",
            "plan_status": "delivered",
        })

        enrollment = make_enrollment(
            contact_email="buyer@example.com",
            sequence_id="welcome_v1",
            status="active",
        )
        fake_db.store["gg_sequence_enrollments"].append(enrollment)

        result = asyncio.new_event_loop().run_until_complete(
            _send_next_step(enrollment)
        )
        assert result is True
        assert enrollment["status"] == "completed"

        # Verify suppression was logged
        logs = fake_db.store["gg_audit_log"]
        assert any("Customer suppression" in l.get("details", "") for l in logs)

    def test_does_not_suppress_non_customer(self, fake_db):
        import asyncio
        from mission_control.services.sequence_engine import _send_next_step

        enrollment = make_enrollment(
            contact_email="prospect@example.com",
            sequence_id="welcome_v1",
            status="active",
        )
        fake_db.store["gg_sequence_enrollments"].append(enrollment)

        # No matching athlete — should NOT be suppressed
        # Will fail on sending (no RESEND_API_KEY) but that's after suppression check
        result = asyncio.new_event_loop().run_until_complete(
            _send_next_step(enrollment)
        )
        # Should have proceeded past suppression (enrolled_at not completed by suppression)
        assert enrollment["status"] != "completed" or enrollment.get("completed_at") is not None

    def test_does_not_suppress_post_purchase(self, fake_db):
        import asyncio
        from mission_control.services.sequence_engine import _send_next_step

        fake_db.store["gg_athletes"].append({
            "id": "cust-2",
            "email": "buyer2@example.com",
            "plan_status": "delivered",
        })

        enrollment = make_enrollment(
            contact_email="buyer2@example.com",
            sequence_id="post_purchase_v1",
            status="active",
        )
        fake_db.store["gg_sequence_enrollments"].append(enrollment)

        result = asyncio.new_event_loop().run_until_complete(
            _send_next_step(enrollment)
        )
        # Should NOT be suppressed — post_purchase sequences are allowed for customers
        # The enrollment should NOT have been completed by suppression
        suppression_logs = [
            l for l in fake_db.store["gg_audit_log"]
            if "Customer suppression" in l.get("details", "")
        ]
        assert len(suppression_logs) == 0


class TestEntrySurfaceAttribution:
    """Questionnaire links carry a valid `src=` so the plan funnel can see email."""

    def test_surface_names_are_valid_and_brand_agnostic(self, fake_db):
        from mission_control.services.sequence_engine import entry_surface_for_sequence as f
        assert f("nurture_v1") == "email_nurture"
        assert f("road_nurture_v1") == "email_nurture"
        assert f("welcome_v1") == "email_welcome"
        assert f("kit_delivery_v1") == "email_kit"
        assert f("race_countdown_8_v1") == "email_countdown"
        assert f("race_debrief_v1") == "email_debrief"
        assert f("xc_win_back_v1") == "email_winback"
        assert f("") == "email_other"
        import re
        for sid in ("nurture_v1", "race_countdown_16_v1", "post_purchase_v1", "weird-Seq 9"):
            assert re.match(r"^[a-z_]{1,32}$", f(sid)), f(sid)

    def test_questionnaire_link_gets_src_and_keeps_fragment(self, fake_db):
        from mission_control.services.sequence_engine import _inject_utm_params
        html = ('<a href="https://gravelgodcycling.com/questionnaire/?race=unbound-200#top">go</a>'
                '<a href="https://gravelgodcycling.com/products/training-plans/">plans</a>')
        out = _inject_utm_params(html, "nurture_v1", "A", 1)
        assert 'href="https://gravelgodcycling.com/questionnaire/?race=unbound-200&src=email_nurture&utm_source=' in out
        assert out.count("#top") == 1 and out.endswith('#top">go</a><a href="https://gravelgodcycling.com/products/training-plans/?utm_source=gravel_god&utm_medium=email&utm_campaign=nurture_v1&utm_content=A_1">plans</a>')
        assert "src=" not in out.split("training-plans")[1]  # non-questionnaire links untouched

    def test_template_supplied_src_is_respected(self, fake_db):
        from mission_control.services.sequence_engine import _inject_utm_params
        html = '<a href="https://roadielabs.com/questionnaire/?src=email_custom">go</a>'
        out = _inject_utm_params(html, "road_welcome_v1", "A", 0, brand="roadielabs")
        assert out.count("src=") == 1 and "src=email_custom" in out


class TestPersistentUnsubscribe:
    def test_completed_only_contact_gets_a_suppression_record(self, fake_db):
        from mission_control.services.sequence_engine import enroll, unsubscribe
        email = "done@example.com"
        e1 = make_enrollment(contact_email=email, status="completed", sequence_id="nurture_v1")
        e1["enrolled_at"] = "2026-08-01T00:00:00+00:00"
        e2 = make_enrollment(contact_email=email, status="completed", sequence_id="kit_delivery_v1")
        e2["enrolled_at"] = "2026-08-02T00:00:00+00:00"
        fake_db.store["gg_sequence_enrollments"].extend([e1, e2])
        assert unsubscribe(email) == 1
        assert e2["status"] == "unsubscribed"  # newest marketing enrollment carries the marker
        assert e1["status"] == "completed"
        # ...and the enroll-time guard now holds for later lifecycle sequences
        assert enroll(email, "Done", "race_debrief_v1", source="race_debrief") is None
        assert unsubscribe(email) == 0  # idempotent

    def test_post_purchase_only_contact_is_not_marked(self, fake_db):
        from mission_control.services.sequence_engine import unsubscribe
        email = "buyer@example.com"
        e = make_enrollment(contact_email=email, status="completed", sequence_id="post_purchase_v1")
        fake_db.store["gg_sequence_enrollments"].append(e)
        assert unsubscribe(email) == 0
        assert e["status"] == "completed"


class TestEntrySurfaceNegatives:
    def test_only_the_exact_questionnaire_path_is_tagged(self, fake_db):
        from mission_control.services.sequence_engine import _inject_utm_params
        html = ('<a href="https://gravelgodcycling.com/questionnaire-preview/">p</a>'
                '<a href="https://gravelgodcycling.com/guide/questionnaire/">g</a>'
                '<a href="https://gravelgodcycling.com/questionnaire">q</a>')
        out = _inject_utm_params(html, "welcome_v1", "A", 0)
        assert out.count("src=email_welcome") == 1
        assert 'questionnaire?src=email_welcome&utm_source=' in out

    def test_src_detection_uses_parsed_params_not_substrings(self, fake_db):
        from mission_control.services.sequence_engine import _inject_utm_params
        html = ('<a href="https://gravelgodcycling.com/questionnaire/?img_src=x">a</a>'
                '<a href="https://gravelgodcycling.com/questionnaire/?%73rc=email_custom">b</a>')
        out = _inject_utm_params(html, "welcome_v1", "A", 0)
        first, second = out.split("</a>")[0], out.split("</a>")[1]
        assert "src=email_welcome" in first          # img_src is not src
        assert "src=email_welcome" not in second     # encoded src IS src


class TestSuppressionKeepsCompletionStats:
    def test_marker_row_still_counts_as_completed(self, fake_db):
        from mission_control.services.sequence_engine import get_sequence_stats, unsubscribe
        email = "stats@example.com"
        e = make_enrollment(contact_email=email, status="completed", sequence_id="nurture_v1")
        e["completed_at"] = "2026-09-01T00:00:00+00:00"
        fake_db.store["gg_sequence_enrollments"].append(e)
        before = get_sequence_stats("nurture_v1")["completed"]
        assert unsubscribe(email) == 1 and e["status"] == "unsubscribed"
        after = get_sequence_stats("nurture_v1")
        assert after["completed"] == before
        assert after["variants"][e["variant"]]["completed"] == 1



class TestKitPitchPilot:
    """Nurture variant C — the prep-kit pitch pilot (Matti, 2026-09-12)."""

    def _render(self, tpl, source_data, name="Test Rider"):
        from mission_control.services.sequence_engine import _render_template
        return _render_template(tpl, {"contact_name": name, "source_data": source_data})

    def test_variant_c_is_appended_not_shared(self, fake_db):
        from mission_control.sequences.nurture import SEQUENCE
        v = SEQUENCE["variants"]
        assert [s["template"] for s in v["A"]["steps"]] == ["race_prep_tips"]
        assert [s["template"] for s in v["C"]["steps"]] == ["kit_checkin_pilot", "kit_pitch", "kit_followup"]
        assert [s["delay_days"] for s in v["C"]["steps"]] == [2, 7, 11]
        # E is the active track (Diagnostic Endure Welcome); A, B, C, and D
        # stay, unchanged, for in-flight rows.
        assert {k: x["weight"] for k, x in v.items()} == {
            "A": 0, "B": 0, "C": 0, "D": 0, "E": 100
        }
        assert v["A"]["steps"] is not v["C"]["steps"]
        assert v["D"]["steps"] is not v["C"]["steps"]
        assert v["E"]["steps"] is not v["D"]["steps"]

    def test_single_pitch_plus_one_followup(self, fake_db):
        # Oct 23 2026: recut to Matti's text-a-friend rules (docs/email-voice-model.md).
        checkin = self._render("kit_checkin_pilot", {"race_name": "Big Sugar", "race_slug": "big-sugar"})
        assert "custom plan" not in checkin and "plan talk" not in checkin  # no meta promise
        pitch = self._render("kit_pitch", {"race_name": "Big Sugar", "race_slug": "big-sugar"})
        assert pitch.count("questionnaire/?race=big-sugar") == 1
        assert "if Big Sugar is your A-race" in pitch
        assert "until race week, one 4-week block at a time" in pitch and "P.S." not in pitch
        assert "one payment" not in pitch.lower() and "Two plan adjustments" not in pitch
        assert pitch.index('class="cta"') < pitch.index("stepping stone")
        follow = self._render("kit_followup", {"race_name": "Big Sugar", "race_slug": "big-sugar"})
        assert follow.count("questionnaire/?race=big-sugar") == 1
        assert ("Mine goes on your calendar one 4-week block at a time, and I look over "
                "every block before it goes on.") in follow
        for html in (checkin, pitch, follow):
            assert "48 hours" not in html and "{{" not in html and "{race_" not in html

    def test_kit_path_copy_is_text_length(self, fake_db):
        import re as _re
        for tpl in ("kit_checkin_pilot", "kit_pitch", "kit_followup"):
            html = self._render(tpl, {"race_name": "Big Sugar", "race_slug": "big-sugar"})
            body = html.split('<div class="container">')[1].split("— Matti")[0]
            body = _re.sub(r'<p class="cta">.*?</p>', " ", body, flags=_re.S)
            words = _re.findall(r"[\w'’-]+", _re.sub(r"<[^>]+>", " ", body))
            assert len(words) <= 80, f"{tpl}: {len(words)} words"
            assert body.rstrip().removesuffix("<p>").rstrip().endswith("?</p>") or tpl == "kit_checkin_pilot"

    def test_race_facts_come_from_race_data_only(self, fake_db):
        from mission_control.services.sequence_engine import _race_facts
        facts = _race_facts("unbound-200")
        assert facts["race_facts"] == "1" and facts["race_distance_mi"] == "200"
        assert facts["race_elevation_ft"] == "11,000"
        assert _race_facts("no-such-race-xyz") == {}
        assert _race_facts("../../etc/passwd") == {}
        assert _race_facts(None) == {}
        from mission_control.services.sequence_engine import _is_real_number
        assert not _is_real_number(True) and not _is_real_number(float("nan")) and _is_real_number(11000)

    def test_caller_cannot_forge_race_facts_or_bad_slug_hrefs(self, fake_db):
        html = self._render("kit_pitch", {"race_name": "Fake", "race_slug": "../x",
                                          "race_facts": "1", "race_distance_mi": "9999"})
        assert "9999" not in html and "miles with about" not in html
        assert "/questionnaire/?race=" not in html  # bad slug dropped → generic CTA
        assert "race/../x" not in html

    def test_checkin_arms_match_once_the_promise_line_is_gone(self, fake_db):
        a = self._render("race_prep_tips", {"race_name": "Big Sugar", "race_slug": "big-sugar"})
        c = self._render("kit_checkin_pilot", {"race_name": "Big Sugar", "race_slug": "big-sugar"})
        import re as _re
        strip = lambda h: _re.sub(r"\s+", " ", _re.sub(r"<[^>]+>", " ", h.split('<div class="container">')[1]))
        a_t, c_t = strip(a), strip(c)
        assert "Did it cover what you needed?" in a_t and "Did it cover what you needed?" in c_t
        assert "happy to help" in a_t and "happy to help" in c_t
        assert "custom plan" not in a_t and "custom plan" not in c_t

    def test_pitch_never_states_course_numbers(self, fake_db):
        with_facts = self._render("kit_pitch", {"race_name": "Unbound Gravel 200", "race_slug": "unbound-200"})
        assert "miles with about" not in with_facts and "Unbound Gravel 200" in with_facts
        anon = self._render("kit_pitch", {})
        assert "miles with about" not in anon and "questionnaire/?race=" not in anon
        assert "if this race is your A-race" in anon

    def test_engine_tags_pilot_cta_with_email_surface(self, fake_db):
        from mission_control.services.sequence_engine import _inject_utm_params
        html = self._render("kit_pitch", {"race_name": "Big Sugar", "race_slug": "big-sugar"})
        out = _inject_utm_params(html, "nurture_v1", "C", 1)
        assert "questionnaire/?race=big-sugar&src=email_nurture&utm_source=gravel_god" in out


def _kit_path_templates():
    """Every template a prep-kit lead can receive, on every brand."""
    from mission_control.sequences import SEQUENCES
    return sorted({step["template"] for seq in SEQUENCES.values()
                   if seq.get("trigger") in ("prep_kit_download", "prep_kit_delivery")
                   for v in seq["variants"].values() for step in v["steps"]})


# Templates added or reworded on 2026-11-22 (kit follow-ups, Endure offer,
# XC kit path). Copy DRAFT pending Matti's read.
_NEW_KIT_TEMPLATES = (
    "kit_followup", "kit_endure_plan", "kit_worry",
    "road_prep_kit_delivery_notes", "road_kit_endure_plan", "road_kit_worry",
    "xc_prep_kit_delivery", "xc_prep_checkin",
    "gg_diag_system", "gg_diag_fueling", "gg_diag_boundaries",
    "road_diag_system", "road_diag_fueling", "road_diag_boundaries",
    "xc_diag_system", "xc_diag_fueling", "xc_diag_boundaries", "xc_kit_worry",
)
_DIAG_ENDURE_TEMPLATES = (
    "gg_diag_system", "gg_diag_fueling", "gg_diag_boundaries",
    "road_diag_system", "road_diag_fueling", "road_diag_boundaries",
    "xc_diag_system", "xc_diag_fueling", "xc_diag_boundaries",
)
_ENDURE_TEMPLATES = ("kit_endure_plan", "road_kit_endure_plan") + _DIAG_ENDURE_TEMPLATES
_TPL_DIR = __import__("pathlib").Path(__file__).resolve().parent.parent / "templates" / "emails" / "sequences"


class TestKitEndureOffer:
    """Kit nurture tracks across Gravel God (E), Roadie Labs (C), and XC Ski Labs (B).
    Retired variants stay intact at weight 0 for in-flight enrollments."""

    SD = {"race_name": "Unbound 200", "race_slug": "unbound-200"}

    def _render(self, tpl, source_data=None, brand=None, name="Test Rider"):
        from mission_control.services.sequence_engine import _render_template
        if brand is None:
            brand = ("roadielabs" if tpl.startswith("road_") else
                     "xcskilabs" if tpl.startswith("xc_") else "gravelgod")
        sd = self.SD if source_data is None else source_data
        return _render_template(tpl, {"contact_name": name, "source_data": sd}, brand=brand)

    @staticmethod
    def _body(html):
        return html.split('<div class="container">')[1].split("— Matti")[0]

    @staticmethod
    def _text(fragment):
        import html as _html
        import re as _re
        return _re.sub(r"\s+", " ", _html.unescape(_re.sub(r"<[^>]+>", " ", fragment))).strip()

    def test_new_variants_are_appended_and_take_all_new_enrollments(self, fake_db):
        from mission_control.sequences import SEQUENCES
        gg = SEQUENCES["nurture_v1"]["variants"]
        assert [(s["delay_days"], s["template"]) for s in gg["D"]["steps"]] == [
            (2, "kit_checkin_pilot"), (7, "kit_endure_plan"), (11, "kit_worry")]
        assert [s["template"] for s in gg["C"]["steps"]] == ["kit_checkin_pilot", "kit_pitch", "kit_followup"]
        assert [(s["delay_days"], s["template"]) for s in gg["E"]["steps"]] == [
            (2, "kit_checkin_pilot"), (4, "gg_diag_system"), (7, "gg_diag_fueling"),
            (10, "gg_diag_boundaries"), (12, "kit_worry")]
        assert {k: v["weight"] for k, v in gg.items()} == {
            "A": 0, "B": 0, "C": 0, "D": 0, "E": 100
        }

        road = SEQUENCES["road_nurture_v1"]["variants"]
        assert [s["template"] for s in road["A"]["steps"]] == ["road_prep_variables"]
        assert [(s["delay_days"], s["template"]) for s in road["B"]["steps"]] == [
            (2, "road_prep_variables"), (7, "road_kit_endure_plan"), (11, "road_kit_worry")]
        assert [(s["delay_days"], s["template"]) for s in road["C"]["steps"]] == [
            (2, "road_prep_variables"), (4, "road_diag_system"), (7, "road_diag_fueling"),
            (10, "road_diag_boundaries"), (12, "road_kit_worry")]
        assert {k: v["weight"] for k, v in road.items()} == {"A": 0, "B": 0, "C": 100}

        xc = SEQUENCES["xc_nurture_v1"]["variants"]
        assert [s["template"] for s in xc["A"]["steps"]] == ["xc_prep_checkin"]
        assert [(s["delay_days"], s["template"]) for s in xc["B"]["steps"]] == [
            (2, "xc_prep_checkin"), (4, "xc_diag_system"), (7, "xc_diag_fueling"),
            (10, "xc_diag_boundaries"), (12, "xc_kit_worry")]
        assert {k: v["weight"] for k, v in xc.items()} == {"A": 0, "B": 100}

        delivery = SEQUENCES["road_kit_delivery_v1"]["variants"]
        assert [s["template"] for s in delivery["A"]["steps"]] == ["road_prep_kit_delivery"]
        assert delivery["A"]["weight"] == 0 and delivery["B"]["weight"] == 100
        assert [s["template"] for s in delivery["B"]["steps"]] == ["road_prep_kit_delivery_notes"]

        for steps in (gg["D"]["steps"], road["B"]["steps"]):
            offer = steps[1]
            assert offer["subject"] == "your {race_name} plan"
            assert offer["race_premise"] == "upcoming" and offer["requires"] == "endure_plan_url"
            assert steps[2]["subject"] == "the part that worries you"
            assert "race_premise" not in steps[2] and "requires" not in steps[2]

        for steps in (gg["E"]["steps"], road["C"]["steps"], xc["B"]["steps"]):
            for diag in steps[1:4]:
                assert diag["race_premise"] == "upcoming"
                assert diag["requires"] == "endure_plan_url"
            assert "race_premise" not in steps[4] and "requires" not in steps[4]

    def test_new_enrollments_land_in_the_new_variants(self, fake_db):
        from mission_control.services.sequence_engine import enroll
        for seq_id, want in (("nurture_v1", "E"), ("road_nurture_v1", "C"),
                             ("xc_nurture_v1", "B"), ("road_kit_delivery_v1", "B")):
            got = {enroll(f"{seq_id}-{i}@example.com", "N", seq_id, source="prep_kit_gate",
                          source_data=self.SD)["variant"] for i in range(100)}
            assert got == {want}, seq_id

    def test_xc_kit_sequences(self, fake_db):
        from mission_control.sequences import SEQUENCES
        d = SEQUENCES["xc_kit_delivery_v1"]
        n = SEQUENCES["xc_nurture_v1"]
        assert (d["brand"], d["trigger"], d["active"]) == ("xcskilabs", "prep_kit_delivery", True)
        assert (n["brand"], n["trigger"], n["active"]) == ("xcskilabs", "prep_kit_download", True)
        assert d["variants"]["A"]["steps"] == [{"delay_days": 0, "template": "xc_prep_kit_delivery",
                                                "subject": "your {race_name} prep kit"}]
        assert n["variants"]["A"]["steps"] == [{"delay_days": 2, "template": "xc_prep_checkin",
                                                "subject": "did the prep kit cover it?"}]

    def test_gravel_endure_offer_copy(self, fake_db):
        from mission_control.services.endure_offer import ENDURE_TRIAL_TERMS
        html = self._render("kit_endure_plan")
        text = self._text(self._body(html))
        assert text == (
            "Test — if Unbound 200 is the one you're building toward, Endure will build your "
            "season for it. Your race is already filled in, so it asks for your hours, the days "
            "you ride and a few things about you. The first 14 days are free, and nothing is "
            "charged until the plan is on your calendar. Start my Unbound 200 plan "
            f"{ENDURE_TRIAL_TERMS} How many hours a week do you really have?")
        assert html.count("https://endurelabs.app/sign-up?") == 1

    def test_road_endure_offer_copy(self, fake_db):
        from mission_control.services.endure_offer import ENDURE_TRIAL_TERMS
        html = self._render("road_kit_endure_plan", {"race_name": "Mallorca 312",
                                                     "race_slug": "mallorca-312"})
        assert self._text(self._body(html)) == (
            "Test — if Mallorca 312 is the target, Endure will build your season for it. The "
            "race is already filled in, so it asks for your hours, the days you ride and a few "
            "things about you. The first 14 days are free. Nothing is charged until the plan is "
            f"on your calendar. Start my Mallorca 312 plan {ENDURE_TRIAL_TERMS} "
            "Where is the training at right now?")
        assert "utm_source=roadie-labs" in html and "discipline=road" in html

    def test_worry_copy_and_fallback(self, fake_db):
        gg = self._text(self._body(self._render("kit_worry")))
        assert gg == ("Test — reply with the one thing about Unbound 200 that worries you and "
                      "I'll tell you what I'd do about it. Is it the distance, the climbing or "
                      "eating enough?")
        anon = self._text(self._body(self._render("kit_worry", {})))
        assert anon.startswith("Test — reply with the one thing about your race that worries you")
        road = self._text(self._body(self._render("road_kit_worry", {"race_name": "Mallorca 312"})))
        assert road.endswith("Is it the distance, the climbing or the pace in the bunch?")
        road_anon = self._text(self._body(self._render("road_kit_worry", {})))
        assert "about your race that worries you" in road_anon
        for tpl in ("kit_worry", "road_kit_worry"):
            assert "href" not in self._body(self._render(tpl))

    def test_followup_copy(self, fake_db):
        html = self._render("kit_followup", {"race_name": "Big Sugar", "race_slug": "big-sugar"})
        body = self._body(html)
        paras = [self._text(p) for p in __import__("re").findall(r"<p[^>]*>.*?</p>", body, flags=16)]
        assert paras == [
            "Test — the week that decides a plan is week six, when work blows up and you miss "
            "five days. Mine goes on your calendar one 4-week block at a time, and I look over "
            "every block before it goes on.",
            "BUILD MY Big Sugar PLAN →",
            "If it's not this season, that's fine too.",
            "Which week usually derails you?",
        ]

    def test_road_day_zero_promises_three_notes(self, fake_db):
        new = self._render("road_prep_kit_delivery_notes", {"race_name": "Mallorca 312",
                                                            "race_slug": "mallorca-312"})
        old = self._render("road_prep_kit_delivery", {"race_name": "Mallorca 312",
                                                      "race_slug": "mallorca-312"})
        promise_old = "In a couple of days I’ll send one short note about the race."
        promise_new = "Over the next two weeks I’ll send up to three short notes about the race."
        assert promise_new in self._text(new) and promise_old not in self._text(new)
        assert self._text(new).replace(promise_new, promise_old) == self._text(old)

    def test_xc_delivery_copy(self, fake_db):
        html = self._render("xc_prep_kit_delivery", {"race_name": "American Birkebeiner",
                                                     "race_slug": "american-birkebeiner"})
        assert self._text(self._body(html)) == (
            "Test — thanks for grabbing the American Birkebeiner prep kit. Here is the link so "
            "it does not get lost. Open the prep kit . In a couple of days I’ll send one short "
            "note about the race. Questions about the race, hit reply. What are you trying to "
            "sort out?")
        assert '<a href="https://xcskilabs.com/race/american-birkebeiner/prep-kit/">Open the prep kit</a>' in html
        no_slug = self._render("xc_prep_kit_delivery", {"race_name": "American Birkebeiner"})
        assert "prep-kit/" not in no_slug and "Here is the link" not in no_slug
        anon = self._text(self._body(self._render("xc_prep_kit_delivery", {})))
        assert anon.startswith("Test — thanks for grabbing the prep kit.")

    def test_xc_checkin_copy(self, fake_db):
        text = self._text(self._body(self._render("xc_prep_checkin", {"race_name": "Vasaloppet"})))
        assert text == ("Test — thanks for grabbing the Vasaloppet prep kit. Questions about the "
                        "race, hit reply. Did it cover what you needed?")

    def test_xc_links_get_xc_utm(self, fake_db):
        from mission_control.services.sequence_engine import _inject_utm_params
        html = self._render("xc_prep_kit_delivery", {"race_name": "Vasaloppet", "race_slug": "vasaloppet"})
        out = _inject_utm_params(html, "xc_kit_delivery_v1", "A", 0, brand="xcskilabs")
        assert "/race/vasaloppet/prep-kit/?utm_source=xc_ski_labs" in out

    @pytest.mark.parametrize("tpl", _NEW_KIT_TEMPLATES)
    def test_new_copy_is_text_length_and_ends_on_a_question(self, fake_db, tpl):
        import re as _re
        body = self._body(self._render(tpl))
        # Not counted: the button and the small print under it (the sign-off
        # is already cut). The greeting IS counted, so this is stricter than
        # the 80-words-excluding-greeting rule.
        counted = _re.sub(r'<p class="(?:cta|terms)">.*?</p>', " ", body, flags=_re.S)
        words = _re.findall(r"[\w'’-]+", self._text(counted))
        assert len(words) <= 80, f"{tpl}: {len(words)} words"
        last = _re.findall(r"<p[^>]*>(.*?)</p>", body, flags=_re.S)[-1]
        assert self._text(last).endswith("?"), f"{tpl} ends on {last!r}"

    @pytest.mark.parametrize("tpl", _NEW_KIT_TEMPLATES)
    def test_new_copy_has_no_em_dash_or_exclamation(self, fake_db, tpl):
        import re as _re
        src = (_TPL_DIR / f"{tpl}.html").read_text()
        body = src.split('<div class="container">')[1].split("<p>— Matti</p>")[0]
        assert "—" not in body and "&mdash;" not in body, tpl
        assert "!" not in self._text(self._body(self._render(tpl))), tpl

    @pytest.mark.parametrize("tpl", _NEW_KIT_TEMPLATES)
    def test_new_copy_has_no_all_caps_button(self, fake_db, tpl):
        import re as _re
        if tpl == "kit_followup":
            pytest.skip("keeps its existing BUILD MY ... PLAN button (brief: label unchanged)")
        html = self._render(tpl)
        for label in _re.findall(r"<a [^>]*>(.*?)</a>", self._body(html), flags=_re.S):
            letters = _re.sub(r"[^A-Za-z]", "", self._text(label))
            assert not (len(letters) >= 4 and letters.isupper()), f"{tpl}: {label!r}"

    def test_no_kit_path_template_says_rebuild(self, fake_db):
        templates = _kit_path_templates()
        assert {"kit_followup", "kit_endure_plan", "xc_prep_checkin"} <= set(templates)
        for tpl in templates:
            assert "rebuild" not in (_TPL_DIR / f"{tpl}.html").read_text().lower(), tpl

    def test_disclosure_sits_under_every_endure_button(self, fake_db):
        import re as _re
        from mission_control.services.endure_offer import ENDURE_TRIAL_TERMS
        for path in sorted(_TPL_DIR.glob("*.html")):
            src = path.read_text()
            buttons = src.count('href="{endure_plan_url}"')
            assert buttons == src.count("endure_plan_url}") - src.count("{{#endure_plan_url}}") \
                - src.count("{{/endure_plan_url}}"), path.name
            assert "endurelabs.app" not in src, f"{path.name}: hard-coded Endure link"
            assert "14 days free. Card required" not in src, f"{path.name}: hard-coded terms"
            for m in _re.finditer(r'<a href="\{endure_plan_url\}">[^<]*</a></p>\s*', src):
                assert src[m.end():].startswith('<p class="terms">{endure_trial_terms}</p>'), path.name
        for tpl in _ENDURE_TEMPLATES:
            html = self._render(tpl)
            link = html.index('href="https://endurelabs.app/sign-up?')
            terms = html.index(ENDURE_TRIAL_TERMS)
            assert link < terms
            assert html.count(ENDURE_TRIAL_TERMS) == 1

    def test_endure_button_and_terms_vanish_without_a_link(self, fake_db):
        cases = [(tpl, sd) for tpl in _ENDURE_TEMPLATES
                 for sd in ({}, {"race_slug": "unbound-200"}, {"race_name": "Unbound 200"})]
        cases.append(("kit_endure_plan", {"race_name": "Tour Divide", "race_slug": "tour-divide"}))
        cases.append(("kit_endure_plan", dict(self.SD, _brand="unknown-brand")))
        for tpl, sd in cases:
            sd = dict(sd)
            brand = sd.pop("_brand", None)
            html = self._render(tpl, sd, brand=brand)
            assert "endurelabs.app" not in html and 'class="cta"' not in html, (tpl, sd)
            assert "{endure" not in html and "{{" not in html

    def test_xc_delivery_and_checkin_stay_clean_while_xc_diag_links_endure(self, fake_db):
        for tpl in ("xc_prep_kit_delivery", "xc_prep_checkin", "xc_kit_worry"):
            assert "endure" not in (_TPL_DIR / f"{tpl}.html").read_text().lower(), tpl
            html = _render_template_for(tpl, {"race_name": "Vasaloppet",
                                              "race_slug": "vasaloppet"}, "xcskilabs")
            assert "endurelabs" not in html.lower(), tpl
        for tpl in ("xc_diag_system", "xc_diag_fueling", "xc_diag_boundaries"):
            html = _render_template_for(tpl, {"race_name": "American Birkebeiner",
                                              "race_slug": "american-birkebeiner"}, "xcskilabs")
            assert "https://endurelabs.app/sign-up?" in html, tpl
            assert "utm_source=xc-ski-labs" in html, tpl
            assert "discipline=xc_ski" in html, tpl
            assert "race=american-birkebeiner" in html, tpl

    @pytest.mark.parametrize("tpl", _DIAG_ENDURE_TEMPLATES + ("xc_kit_worry",))
    def test_diagnostic_copy_respects_product_voice_guardrails(self, fake_db, tpl):
        html = self._render(tpl)
        lower = self._text(self._body(html)).lower()
        for banned in ("strava", "ai coach", "david", "sweet spot", "free trial", "no gimmicks"):
            assert banned not in lower, f"{tpl} contains banned phrase {banned!r}"


def _render_template_for(tpl, source_data, brand):
    from mission_control.services.sequence_engine import _render_template
    return _render_template(tpl, {"contact_name": "Test Rider", "source_data": source_data}, brand=brand)


class TestRetiredVariantsStillSendInFlight:
    """Oct 2026: welcome B (Sober) and nurture A went to weight 0. New
    enrollments must never land in them, and a contact already enrolled in
    one must keep receiving that variant's next step, because the engine
    reads the variant stored on the enrollment row, not the weights."""

    def test_new_welcome_enrollments_are_all_value_first(self, fake_db):
        from mission_control.services.sequence_engine import enroll
        variants = {enroll(f"w{i}@example.com", "W", "welcome_v1")["variant"] for i in range(200)}
        assert variants == {"A"}

    def test_new_nurture_enrollments_are_all_kit_path(self, fake_db):
        from mission_control.services.sequence_engine import enroll
        sd = {"race_name": "Big Sugar", "race_slug": "big-sugar"}
        variants = {enroll(f"n{i}@example.com", "N", "nurture_v1", source="prep_kit_gate",
                           source_data=sd)["variant"] for i in range(200)}
        assert variants == {"E"}

    def test_retired_variants_keep_their_steps(self, fake_db):
        from mission_control.sequences import SEQUENCES
        b = SEQUENCES["welcome_v1"]["variants"]["B"]
        assert [s["template"] for s in b["steps"]] == [
            "sober_welcome", "sober_pacing", "sober_scoring",
            "sober_pitch", "sober_repitch", "sober_breathing"]
        assert [s["template"] for s in SEQUENCES["nurture_v1"]["variants"]["A"]["steps"]] == ["race_prep_tips"]
        assert [s["template"] for s in SEQUENCES["nurture_v1"]["variants"]["D"]["steps"]] == [
            "kit_checkin_pilot", "kit_endure_plan", "kit_worry"]

    @pytest.mark.parametrize("seq_id,variant,step,template", [
        ("welcome_v1", "B", 2, "sober_scoring"),
        ("nurture_v1", "A", 0, "race_prep_tips"),
        ("nurture_v1", "D", 2, "kit_worry"),
    ])
    def test_in_flight_retired_enrollment_gets_its_next_step(
            self, fake_db, monkeypatch, seq_id, variant, step, template):
        import asyncio
        from mission_control.services import sequence_engine as se
        from mission_control.tests.conftest import make_enrollment

        monkeypatch.setattr(se, "RESEND_API_KEY", "test-key")
        monkeypatch.setattr(se, "_send_email_sync", lambda *a, **k: "resend-test-id")
        enrollment = make_enrollment(
            sequence_id=seq_id, variant=variant, current_step=step, status="active",
            source="prep_kit_gate" if seq_id == "nurture_v1" else "exit_intent",
            source_data={"race_name": "Big Sugar", "race_slug": "big-sugar"},
        )
        fake_db.store["gg_sequence_enrollments"].append(enrollment)
        assert asyncio.run(se._send_next_step(enrollment)) is True
        sends = fake_db.store["gg_sequence_sends"]
        assert [s["template"] for s in sends] == [template]
        assert enrollment["variant"] == variant


class TestReceiptSequencesAreOneEmail:
    """A one-email receipt (a season review, an exit survey, a race debrief)
    must stay one email. unsubscribe() skips every sequence under
    sequence_engine._RECEIPT_TRIGGERS so a pending receipt still goes; that
    skip must never quietly cover a multi-step sequence added under one of
    those triggers later."""

    def test_the_race_debrief_is_a_receipt(self):
        from mission_control.services.sequence_engine import _RECEIPT_TRIGGERS
        assert "plan_debrief" in _RECEIPT_TRIGGERS

    def test_every_receipt_sequence_has_exactly_one_step(self):
        from mission_control.sequences import SEQUENCES
        from mission_control.services.sequence_engine import _RECEIPT_TRIGGERS
        receipts = {sid: seq for sid, seq in SEQUENCES.items() if seq.get("trigger") in _RECEIPT_TRIGGERS}
        assert {"athlete_review_v1", "athlete_exit_v1", "road_athlete_exit_v1",
                "xc_athlete_exit_v1", "plan_debrief_v1", "road_plan_debrief_v1"} <= set(receipts)
        for sid, seq in receipts.items():
            for key, variant in seq["variants"].items():
                assert len(variant["steps"]) == 1, f"{sid} variant {key} has {len(variant['steps'])} steps"

    def test_receipts_are_transactional(self):
        from mission_control.services.sequence_engine import _POST_PURCHASE_TRIGGERS, _RECEIPT_TRIGGERS
        assert _RECEIPT_TRIGGERS <= _POST_PURCHASE_TRIGGERS


class TestDailyCap:
    """One email per person per day across every sequence they're in."""

    def _setup(self, fake_db, monkeypatch, hours_ago, trigger_seq="welcome_v1"):
        import mission_control.services.sequence_engine as se
        monkeypatch.setattr(se, "RESEND_API_KEY", "test-key")
        monkeypatch.setattr(se, "_send_email_sync", lambda *a, **k: "resend-test-id")
        earlier = make_enrollment(contact_email="two@example.com",
                                  sequence_id="kit_delivery_v1", status="completed")
        due = make_enrollment(contact_email="two@example.com", sequence_id=trigger_seq)
        fake_db.store["gg_sequence_enrollments"].extend([earlier, due])
        sent_at = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
        fake_db.store["gg_sequence_sends"].append({
            "id": str(uuid.uuid4()), "enrollment_id": earlier["id"],
            "template": "prep_kit_delivery", "sent_at": sent_at.isoformat(),
        })
        return se, due, sent_at

    def test_second_email_same_day_waits(self, fake_db, monkeypatch):
        import asyncio
        se, due, sent_at = self._setup(fake_db, monkeypatch, hours_ago=2)
        assert asyncio.run(se._send_next_step(due)) is True
        assert len(fake_db.store["gg_sequence_sends"]) == 1  # nothing new sent
        assert due["current_step"] == 0
        held = datetime.fromisoformat(due["next_send_at"])
        assert held == sent_at + timedelta(hours=24)
        assert any(l.get("action") == "sequence_step_deferred"
                   for l in fake_db.store["gg_audit_log"])

    def test_sends_once_the_day_has_passed(self, fake_db, monkeypatch):
        import asyncio
        se, due, _ = self._setup(fake_db, monkeypatch, hours_ago=25)
        assert asyncio.run(se._send_next_step(due)) is True
        assert len(fake_db.store["gg_sequence_sends"]) == 2
        assert due["current_step"] == 1

    def test_prep_kit_delivery_is_never_held(self, fake_db, monkeypatch):
        import asyncio
        se, due, _ = self._setup(fake_db, monkeypatch, hours_ago=1,
                                 trigger_seq="kit_delivery_v1")
        due["source_data"] = {"race_name": "Unbound", "race_slug": "unbound-200"}
        assert asyncio.run(se._send_next_step(due)) is True
        assert len(fake_db.store["gg_sequence_sends"]) == 2

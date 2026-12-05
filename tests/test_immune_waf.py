"""Regression tests for the SiteGround WAF-challenge handling in the immune
link checker (Roadie Labs 2026-07-22 incident: 18 false dead/money-path
findings that were all HTTP 202 bot-challenge responses).

Covers: challenge classification, retry budget, checker exit semantics, and
immune_check's parsing of the checker's output (including crash handling).
"""

from __future__ import annotations

import io
import sys
import urllib.error
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import check_links
import immune_check


class FakeResponse:
    def __init__(self, status: int, headers: dict[str, str] | None = None,
                 body: bytes = b"", content_type: str = "text/html"):
        self.status = status
        hdrs = {"Content-Type": content_type}
        hdrs.update(headers or {})
        self.headers = hdrs
        self._body = body

    def read(self, n: int = -1) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


# ── Challenge classification ─────────────────────────────────────────────────
def test_202_is_challenged_not_dead(monkeypatch):
    monkeypatch.setattr(check_links.urllib.request, "urlopen",
                        lambda req, timeout=15: FakeResponse(202, {"sg-captcha": "challenge"}))
    status, _, challenged = check_links._fetch_once("https://gravelgodcycling.com/x/", 15, False)
    assert status == 202 and challenged


def test_404_with_sg_captcha_header_is_dead_not_challenged(monkeypatch):
    err = urllib.error.HTTPError(
        "https://gravelgodcycling.com/x/", 404, "Not Found",
        {"sg-captcha": "challenge"}, io.BytesIO(b""))
    def raise_it(req, timeout=15):
        raise err
    monkeypatch.setattr(check_links.urllib.request, "urlopen", raise_it)
    status, _, challenged = check_links._fetch_once("https://gravelgodcycling.com/x/", 15, False)
    assert status == 404 and not challenged


def test_200_is_clean(monkeypatch):
    monkeypatch.setattr(check_links.urllib.request, "urlopen",
                        lambda req, timeout=15: FakeResponse(200, body=b"<html></html>"))
    status, _, challenged = check_links._fetch_once("https://gravelgodcycling.com/", 15, False)
    assert status == 200 and not challenged


# ── Cloudflare email-protection rewrite (#785) ───────────────────────────────
def test_cdn_cgi_email_protection_is_skipped():
    """Cloudflare rewrites `mailto:` hrefs server-side into
    `/cdn-cgi/l/email-protection#<hash>` before the crawler ever sees them —
    that path only resolves through Cloudflare's edge JS in a real browser,
    so it must never be queued as a dead-link candidate."""
    assert check_links.normalize_url(
        "/cdn-cgi/l/email-protection#7f4a5e...") is None
    assert check_links.normalize_url(
        "https://gravelgodcycling.com/cdn-cgi/l/email-protection#7f4a5e...") is None


def test_rewritten_mailto_link_never_queued_by_extractor():
    html = ('<a href="/cdn-cgi/l/email-protection#7f4a5e...">'
            'coach@gravelgodcycling.com</a>')
    extractor = check_links.LinkExtractor("https://gravelgodcycling.com/")
    extractor.feed(html)
    assert extractor.urls == set()
    assert extractor.cta_urls == set()


# ── Retry budget ─────────────────────────────────────────────────────────────
def test_retry_backoff_consumes_budget(monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr(check_links.time, "sleep", sleeps.append)
    monkeypatch.setattr(check_links, "_fetch_once",
                        lambda url, timeout, text_mode: (202, "", True))
    monkeypatch.setattr(check_links, "_challenge_budget",
                        check_links.CHALLENGE_RETRY_BUDGET)
    status, _, challenged = check_links.fetch("https://gravelgodcycling.com/x/")
    assert challenged
    assert sleeps == list(check_links.CHALLENGE_BACKOFF)
    assert check_links._challenge_budget == \
        check_links.CHALLENGE_RETRY_BUDGET - sum(check_links.CHALLENGE_BACKOFF)


def test_exhausted_budget_skips_sleeping(monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr(check_links.time, "sleep", sleeps.append)
    monkeypatch.setattr(check_links, "_fetch_once",
                        lambda url, timeout, text_mode: (202, "", True))
    monkeypatch.setattr(check_links, "_challenge_budget", 5)
    status, _, challenged = check_links.fetch("https://gravelgodcycling.com/x/")
    assert challenged and sleeps == []


def test_incident_pattern_fits_subprocess_timeout():
    """18 persistently challenged URLs (the Jul 22 pattern) must not be able
    to sleep past immune_check's 900s subprocess timeout."""
    assert check_links.CHALLENGE_RETRY_BUDGET + 300 < 900


# ── immune_check parsing of checker output ───────────────────────────────────
def parse(monkeypatch, stdout, returncode, stderr=""):
    fake = SimpleNamespace(stdout=stdout, stderr=stderr, returncode=returncode)
    monkeypatch.setattr(immune_check.subprocess, "run", lambda *a, **k: fake)
    return immune_check.run_live_link_check()


def test_mixed_waf_and_dead(monkeypatch):
    stdout = (
        "  WAF challenge on https://gravelgodcycling.com/a/ — retrying in 20s\n"
        "Loaded 1538 URLs from live sitemap(s)\n"
        "Checked 200 sitemap seed pages + 300 discovered/required URLs\n"
        "\nWAF-CHALLENGED (2): still behind SiteGround's bot challenge after retries\n"
        "   202  https://gravelgodcycling.com/a/\n"
        "   202  https://gravelgodcycling.com/a/\n"
        "\nDEAD LINKS (2):\n"
        "   404  https://gravelgodcycling.com/questionnaire/\n"
        "   500  https://gravelgodcycling.com/some-page/\n")
    findings = parse(monkeypatch, stdout, 1)
    codes = [f.code for f in findings]
    assert codes.count("live-check-challenged") == 1
    assert "money-path-404" in codes and "dead-link" in codes
    assert "live-check-failed" not in codes
    challenged = next(f for f in findings if f.code == "live-check-challenged")
    assert "https://gravelgodcycling.com/a/" in challenged.detail
    assert challenged.lane == immune_check.YELLOW
    money = next(f for f in findings if f.code == "money-path-404")
    assert money.lane == immune_check.RED


def test_challenged_only_rc2(monkeypatch):
    stdout = (
        "\nWAF-CHALLENGED (1): still behind SiteGround's bot challenge after retries\n"
        "   202  https://gravelgodcycling.com/questionnaire/\n"
        "No dead links found, but the scan is INCONCLUSIVE (WAF challenges).\n")
    findings = parse(monkeypatch, stdout, 2)
    assert [f.code for f in findings] == ["live-check-challenged"]
    assert "questionnaire" in findings[0].detail


def test_crash_is_a_finding_not_silence(monkeypatch):
    findings = parse(monkeypatch, "", 3, stderr="Traceback (most recent call last): ...")
    assert [f.code for f in findings] == ["live-check-failed"]
    assert "Traceback" in findings[0].detail


def test_rc1_without_parsable_dead_lines_flags_drift(monkeypatch):
    findings = parse(monkeypatch, "SOMETHING UNEXPECTED\n", 1)
    assert [f.code for f in findings] == ["live-check-failed"]


def test_clean_run_yields_nothing(monkeypatch):
    findings = parse(monkeypatch, "All links alive.\n", 0)
    assert findings == []


# ── Fingerprint stability for volatile-detail findings ──────────────────────
def test_volatile_code_fingerprints_on_code_alone():
    """Findings with inherently volatile details (e.g. live-check-challenged with
    shifting WAF-challenged URL lists) must fingerprint on code alone, not detail,
    so they can stabilize against baseline.json even when the specific URLs change.
    """
    f1 = immune_check.Finding(
        "live-check-challenged", immune_check.YELLOW, "low",
        "Live Check Challenged by WAF",
        "12 URLs unverifiable: https://example.com/a/ https://example.com/b/",
        "WAF variance", None, "check_links")
    f2 = immune_check.Finding(
        "live-check-challenged", immune_check.YELLOW, "low",
        "Live Check Challenged by WAF", 
        "8 URLs unverifiable: https://example.com/c/ https://example.com/d/",
        "WAF variance", None, "check_links")
    assert immune_check.fingerprint(f1) == immune_check.fingerprint(f2) == "live-check-challenged"


def test_prep_kit_blocked_fingerprints_stable():
    """prep-kit-check-blocked (transport noise, no stable URL list) should also
    fingerprint on code alone."""
    f1 = immune_check.Finding(
        "prep-kit-check-blocked", immune_check.YELLOW, "low",
        "Prep-Kit Coverage Partially Blocked",
        "some kit URLs returned non-404 errors (WAF challenge / timeout) — coverage unverified for those",
        "Transport noise", None, "check_prep_kit_coverage")
    f2 = immune_check.Finding(
        "prep-kit-check-blocked", immune_check.YELLOW, "low",
        "Prep-Kit Coverage Partially Blocked",
        "different detail text here for variation",
        "Transport noise", None, "check_prep_kit_coverage")
    assert immune_check.fingerprint(f1) == immune_check.fingerprint(f2) == "prep-kit-check-blocked"


def test_deploy_parity_skipped_fingerprints_stable():
    """deploy-parity-skipped (informational skip) should fingerprint on code alone."""
    f = immune_check.Finding(
        "deploy-parity-skipped", immune_check.GREEN, "low",
        "Deploy Parity Skipped",
        "no SSH creds in this environment — live-tree drift unverified (not a defect)",
        "Informational skip", None, "deploy_parity")
    assert immune_check.fingerprint(f) == "deploy-parity-skipped"


def test_normal_findings_still_fingerprint_with_detail():
    """Findings that don't have volatile details should continue using code::detail."""
    f1 = immune_check.Finding(
        "prep-kit-missing", immune_check.YELLOW, "high",
        "Prep kit missing: dirty-kanza",
        "https://gravelgodcycling.com/race/dirty-kanza/prep-kit/",
        "Generate the kit", None, "check_prep_kit_coverage")
    f2 = immune_check.Finding(
        "prep-kit-missing", immune_check.YELLOW, "high",
        "Prep kit missing: unbound-gravel",
        "https://gravelgodcycling.com/race/unbound-gravel/prep-kit/",
        "Generate the kit", None, "check_prep_kit_coverage")
    fp1 = immune_check.fingerprint(f1)
    fp2 = immune_check.fingerprint(f2)
    # Different races should have different fingerprints
    assert fp1 != fp2
    assert fp1 == "prep-kit-missing::https://gravelgodcycling.com/race/dirty-kanza/prep-kit/"
    assert fp2 == "prep-kit-missing::https://gravelgodcycling.com/race/unbound-gravel/prep-kit/"


def test_second_scan_with_different_challenged_urls_is_not_new(monkeypatch):
    """End-to-end: two scans with different WAF-challenged URLs should produce the
    same fingerprint, so the second run marks new:false (the core bug being fixed)."""
    # First scan: 2 challenged URLs
    stdout1 = (
        "\nWAF-CHALLENGED (2): still behind SiteGround's bot challenge after retries\n"
        "   202  https://gravelgodcycling.com/a/\n"
        "   202  https://gravelgodcycling.com/b/\n")
    findings1 = parse(monkeypatch, stdout1, 2)
    assert len(findings1) == 1
    fp1 = immune_check.fingerprint(findings1[0])
    
    # Second scan: different 2 challenged URLs
    stdout2 = (
        "\nWAF-CHALLENGED (2): still behind SiteGround's bot challenge after retries\n"
        "   202  https://gravelgodcycling.com/c/\n"
        "   202  https://gravelgodcycling.com/d/\n")
    findings2 = parse(monkeypatch, stdout2, 2)
    assert len(findings2) == 1
    fp2 = immune_check.fingerprint(findings2[0])
    
    # Same fingerprint despite different URLs
    assert fp1 == fp2 == "live-check-challenged"
    
    # Simulate baseline acceptance: if first run's fingerprint is in baseline,
    # second run should be marked new:false
    baseline = {fp1}
    immune_check.mark_new(findings2, baseline)
    assert not findings2[0].new


# ── Transport failures are inconclusive, not dead (#122) ─────────────────────
# WAF-hardened days surfaced as connection resets/timeouts rather than 202s,
# and the bare `except Exception` recorded them as ERR dead links, so
# link-check.yml went red with nothing actually broken.
import http.client
import socket
import ssl

URL = "https://gravelgodcycling.com/race/unbound-200/"


def _urlopen_raising(exc):
    def raise_it(req, timeout=15):
        raise exc
    return raise_it


@pytest.mark.parametrize("exc", [
    socket.timeout("timed out"),
    TimeoutError("timed out"),
    ConnectionResetError(104, "Connection reset by peer"),
    ConnectionRefusedError(111, "Connection refused"),
    urllib.error.URLError(socket.timeout("timed out")),
    urllib.error.URLError(ConnectionResetError(104, "reset")),
    ssl.SSLError(1, "[SSL: WRONG_VERSION_NUMBER] wrong version number"),
    http.client.RemoteDisconnected("Remote end closed connection without response"),
    http.client.IncompleteRead(b""),
], ids=lambda e: type(e).__name__)
def test_transport_failure_is_inconclusive_not_dead(monkeypatch, exc):
    monkeypatch.setattr(check_links.urllib.request, "urlopen", _urlopen_raising(exc))
    status, body, challenged = check_links._fetch_once(URL, 15, False)
    assert status == 0 and body == "" and challenged


@pytest.mark.parametrize("code", [404, 410, 500, 503])
def test_http_error_is_dead_not_inconclusive(monkeypatch, code):
    err = urllib.error.HTTPError(URL, code, "boom", {}, io.BytesIO(b""))
    monkeypatch.setattr(check_links.urllib.request, "urlopen", _urlopen_raising(err))
    status, _, challenged = check_links._fetch_once(URL, 15, False)
    assert status == code and not challenged


def test_malformed_url_is_still_dead(monkeypatch):
    """Non-transport exceptions (a broken href) keep counting as dead."""
    monkeypatch.setattr(check_links.urllib.request, "urlopen",
                        _urlopen_raising(ValueError("unknown url type")))
    status, _, challenged = check_links._fetch_once("htp:/broken", 15, False)
    assert status == 0 and not challenged


def test_transport_failure_takes_the_retry_path(monkeypatch, capsys):
    sleeps: list[float] = []
    monkeypatch.setattr(check_links.time, "sleep", sleeps.append)
    monkeypatch.setattr(check_links.urllib.request, "urlopen",
                        _urlopen_raising(socket.timeout("timed out")))
    monkeypatch.setattr(check_links, "_challenge_budget",
                        check_links.CHALLENGE_RETRY_BUDGET)
    status, _, challenged = check_links.fetch(URL)
    assert status == 0 and challenged
    assert sleeps == list(check_links.CHALLENGE_BACKOFF)
    assert "connection error on" in capsys.readouterr().out


def test_err_rows_under_waf_header_parse_as_challenged(monkeypatch):
    """The checker prints status 0 as ERR; immune_check must file those under
    live-check-challenged (YELLOW/low), never dead-link or live-check-failed."""
    stdout = (
        "\nWAF-CHALLENGED (2): still behind SiteGround's bot challenge (202) or "
        "unreachable (ERR: timeout/reset/TLS) after retries — scan inconclusive, NOT dead links\n"
        "   ERR  https://gravelgodcycling.com/questionnaire/\n"
        "   202  https://gravelgodcycling.com/race/unbound-200/\n"
        "No dead links found, but the scan is INCONCLUSIVE (WAF challenges).\n")
    findings = parse(monkeypatch, stdout, 2)
    assert [f.code for f in findings] == ["live-check-challenged"]
    assert findings[0].lane == immune_check.YELLOW
    assert "questionnaire" in findings[0].detail

"""Regression test for #765: a fingerprint that's IN the all-time baseline
(immune/baseline.json, last written 2026-07-12) must still be able to surface
as a live regression. Before this fix, `mark_new()` only checked set
membership against that baseline, so a race whose bad data was fixed and then
regressed back to the exact same bad state produced a byte-identical
fingerprint and was reported as known backlog forever — invisible to the
nightly digest.

The fix: `mark_new()` also diffs against the immediately-previous run's live
fingerprint set (persisted in immune/report.json's new "fingerprints" key,
read back by `load_previous_fingerprints()` before that file is overwritten).
A baselined fingerprint absent from the previous run and present again now has
"reappeared after clearing" and is flagged `new=True` regardless of baseline
membership.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import immune_check


def _finding(detail: str) -> immune_check.Finding:
    return immune_check.Finding(
        "bad-geo", immune_check.YELLOW, "high", "Bad Geo",
        detail, "re-geocode", None, "audit_race_data")


# ── load_previous_fingerprints() ──────────────────────────────────────────────
def test_load_previous_fingerprints_none_when_report_missing(tmp_path, monkeypatch):
    """First run ever (or a fresh clone) has no report.json yet — must not
    silently behave like 'the previous run had zero findings', or every
    long-accepted baseline fingerprint would look reappeared on that one run."""
    monkeypatch.setattr(immune_check, "REPORT_FILE", tmp_path / "report.json")
    assert immune_check.load_previous_fingerprints() is None


def test_load_previous_fingerprints_none_when_key_absent(tmp_path, monkeypatch):
    """A report.json written before this fix shipped has no 'fingerprints' key
    — must also return None (not an empty set) for the same reason."""
    report_file = tmp_path / "report.json"
    report_file.write_text(json.dumps({"counts": {"total": 0}, "findings": []}))
    monkeypatch.setattr(immune_check, "REPORT_FILE", report_file)
    assert immune_check.load_previous_fingerprints() is None


def test_load_previous_fingerprints_reads_the_set(tmp_path, monkeypatch):
    report_file = tmp_path / "report.json"
    report_file.write_text(json.dumps({"fingerprints": ["bad-geo::x", "bad-geo::y"]}))
    monkeypatch.setattr(immune_check, "REPORT_FILE", report_file)
    assert immune_check.load_previous_fingerprints() == {"bad-geo::x", "bad-geo::y"}


# ── mark_new(): reappeared-after-clearing ─────────────────────────────────────
def test_cleared_then_reappeared_fingerprint_is_flagged_new():
    """The core bug: a fingerprint that pre-exists in the all-time baseline but
    was absent from the immediately-previous run (it cleared) and is present
    again now (it came back) must be new=True, not silently known backlog."""
    f = _finding("some-race: MISSING COORDS: lat=None, lng=None")
    fp = immune_check.fingerprint(f)
    baseline = {fp}          # byte-identical to a July-2026 baseline entry
    previous_run = set()     # last run did NOT have this finding — it had cleared

    immune_check.mark_new([f], baseline, previous_run)

    assert f.reappeared is True
    assert f.new is True


def test_continuously_present_baselined_fingerprint_stays_known():
    """A baselined fingerprint that was ALSO present last run (never cleared)
    must remain known backlog — reappearance detection must not false-positive
    on ordinary steady-state backlog."""
    f = _finding("some-other-race: MISSING COORDS: lat=None, lng=None")
    fp = immune_check.fingerprint(f)
    baseline = {fp}
    previous_run = {fp}      # present last run too — never cleared

    immune_check.mark_new([f], baseline, previous_run)

    assert f.reappeared is False
    assert f.new is False


def test_no_previous_run_never_flags_reappearance():
    """previous_fingerprints=None (no prior run to diff against) must disable
    the reappearance check for that run, not treat the whole baseline as
    reappeared. This is the default-arg behavior relied on by existing callers
    (e.g. test_immune_waf.py's two-arg mark_new() calls)."""
    f = _finding("yet-another-race: MISSING COORDS: lat=None, lng=None")
    fp = immune_check.fingerprint(f)
    baseline = {fp}

    immune_check.mark_new([f], baseline)  # no third argument

    assert f.reappeared is False
    assert f.new is False


def test_genuinely_new_fingerprint_still_flagged_new_without_reappearing():
    """A fingerprint that's new to the baseline (never seen before) must still
    flag new=True via the pre-existing path, and must not be mislabeled as
    'reappeared' (it never cleared — it simply never existed before)."""
    f = _finding("brand-new-race: MISSING COORDS: lat=None, lng=None")
    fp = immune_check.fingerprint(f)
    baseline: set[str] = set()
    previous_run: set[str] = set()

    immune_check.mark_new([f], baseline, previous_run)

    assert f.new is True
    assert f.reappeared is False


def test_red_findings_always_new_regardless_of_reappearance_logic():
    """Pre-existing safety guarantee must survive this change: RED findings
    are always new, even if somehow baselined and present last run."""
    f = immune_check.Finding(
        "security", immune_check.RED, "critical", "Security",
        "possible hardcoded key", "handle by hand", None, "immune")
    fp = immune_check.fingerprint(f)
    baseline = {fp}
    previous_run = {fp}

    immune_check.mark_new([f], baseline, previous_run)

    assert f.new is True


# ── End-to-end: write_outputs() persists fingerprints for the next run ───────
def test_write_outputs_persists_fingerprints_for_next_run(tmp_path, monkeypatch):
    monkeypatch.setattr(immune_check, "IMMUNE_DIR", tmp_path)
    monkeypatch.setattr(immune_check, "REPORT_FILE", tmp_path / "report.json")
    monkeypatch.setattr(immune_check, "SCANS_FILE", tmp_path / "scans.jsonl")

    f = _finding("some-race: MISSING COORDS: lat=None, lng=None")
    immune_check.write_outputs([f], {"live": False})

    previous = immune_check.load_previous_fingerprints()
    assert previous == {immune_check.fingerprint(f)}

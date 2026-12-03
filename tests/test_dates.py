"""
Tests for date field consistency.

Validates that:
1. Every profile has both date and date_specific fields
2. date_specific follows recognizable patterns
3. Profiles with specific dates have valid month references
"""

import json
import re
import pytest
from pathlib import Path

RACE_DATA_DIR = Path(__file__).parent.parent / "race-data"

MONTHS_ORDERED = (
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
)
MONTH_TO_NUM = {m: i + 1 for i, m in enumerate(MONTHS_ORDERED)}
VALID_MONTHS = set(MONTHS_ORDERED)

# Pre-existing intentional non-month vitals.date entries (cancelled / hold / global series).
KNOWN_NON_MONTH_DATE_SLUGS = frozenset({
    "gravel-fever",
    "gravel-locos",
    "grinduro",
})

# Pre-existing >2-month contradictions between vitals.date and vitals.date_specific.
# Adjacent <=2 month shifts are allowed to match scripts/fact_check_profiles.py:268
# used by weekly-fact-refresh.yml.
KNOWN_MONTH_CONTRADICTION_SLUGS = frozenset({
    "graean-cymru",
    "gravel-one-fifty",
    "khomas100",
    "little-sugar-mtb",
    "mammoth-tuff",
})


def extract_ordered_months(text: str) -> list[str]:
    """Deterministically extract month names appearing in text, ordered Jan..Dec."""
    return [m for m in MONTHS_ORDERED if re.search(rf"\b{m}\b", text)]


def circular_month_distance(m1: int, m2: int) -> int:
    """Circular distance in months (0..6) between two 1-based month numbers."""
    diff = abs(m1 - m2)
    return min(diff, 12 - diff)


def find_non_month_date_slugs(profiles) -> dict[str, str]:
    """Return {slug: date_str} for profiles whose vitals.date lacks timing info."""
    suspicious = {}
    for fname, race in profiles:
        vitals = race.get("vitals", {})
        date = str(vitals.get("date", "")).strip()
        if not date:
            continue
        has_month = any(re.search(rf"\b{m}\b", date, re.IGNORECASE) for m in MONTHS_ORDERED)
        has_season = any(s in date.lower() for s in ["spring", "summer", "fall", "winter", "autumn"])
        has_annually = "annual" in date.lower()
        has_specific = bool(re.search(r'\d{4}', date))
        if not (has_month or has_season or has_annually or has_specific):
            suspicious[fname.removesuffix(".json")] = date
    return suspicious


def find_month_contradictions(profiles, max_shift: int = 2) -> dict[str, str]:
    """Return {slug: detail} for profiles with zero month overlap and circular shift > max_shift."""
    contradictions = {}
    for fname, race in profiles:
        vitals = race.get("vitals", {})
        date = str(vitals.get("date", ""))
        ds = str(vitals.get("date_specific", ""))

        d_months = extract_ordered_months(date)
        ds_months = extract_ordered_months(ds)

        if d_months and ds_months and not (set(d_months) & set(ds_months)):
            min_shift = min(
                circular_month_distance(MONTH_TO_NUM[dm], MONTH_TO_NUM[dsm])
                for dm in d_months
                for dsm in ds_months
            )
            if min_shift > max_shift:
                contradictions[fname.removesuffix(".json")] = (
                    f"date={d_months}, date_specific={ds_months} (shift={min_shift} mo)"
                )
    return contradictions


def assert_allowlist_exact(
    actual: dict[str, str],
    allowlist: frozenset[str],
    label: str,
    allowlist_name: str,
) -> None:
    """Fail if any unexpected slug is present OR any allowlisted slug is now resolved."""
    actual_slugs = set(actual.keys())
    unexpected = sorted(actual_slugs - allowlist)
    if unexpected:
        details = "\n".join(f"  {s}: {actual[s]}" for s in unexpected)
        pytest.fail(
            f"{len(unexpected)} unexpected {label}:\n{details}"
        )
    stale = sorted(allowlist - actual_slugs)
    if stale:
        pytest.fail(
            f"{len(stale)} stale entry(s) in {allowlist_name} "
            f"(now resolved — remove from allowlist): {stale}"
        )

# Recognized date_specific patterns (all acceptable)
VALID_DATE_PATTERNS = [
    r"^\d{4}:\s*(January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2}",  # "2026: May 17"
    r"^\d{4}:\s*(Spring|Summer|Fall|Winter|Autumn)\s+TBD",  # "2026: Spring TBD"
    r"^\d{4}:\s*(Spring|Summer|Fall|Winter)/?(Spring|Summer|Fall|Winter)?\s+TBD",  # "2026: Spring/Fall TBD"
    r"^\d{4}:\s*TBD",  # "2026: TBD"
    r"^\d{4}:\s*Various",  # "2026: Various dates"
    r"^Check\s+",  # "Check official website for date"
    r"^Status:",  # "Status: UNCERTAIN - Last held August 2022"
    r"^Paused\s+for\s+\d{4}",  # "Paused for 2026 — returning May 2027"
    r"^Cancelled\s+for\s+\d{4}",  # "Cancelled for 2026" (Haute Route Pyrenees)
    r"^\d{4}:\s*(January|February|March|April|May|June|July|August|September|October|November|December)",  # "2026: July 11-12"
    r"^\d{4}:\s*\w+",  # Any year: something pattern
    r"^\d{4}\s+was\s+the\s+final",  # "2025 was the final ride..."
    r"^Self-scheduled",  # "Self-scheduled — any day..."
    r"^Last\s+held:",  # "Last held: May 26, 2024. Cancelled..."
    r"^Final\s+edition:",  # "Final edition: June 2-4, 2023."
    r"^Event\s+cancelled",  # "Event cancelled in 2024..."
    r"^TBD\s*[—–-]",  # "TBD — no future date set..."
    r"^\d{4}\s+(January|February|March|April|May|June|July|August|September|October|November|December|Arizona|Northern|Chicagoland|New)",  # Multi-date: "2026 Arizona: Feb 14..."
    r"^(January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2},?\s+\d{4}",  # "August 29, 2026 (...)"
]


def get_all_profiles():
    """Load all race profiles."""
    profiles = []
    for f in sorted(RACE_DATA_DIR.glob("*.json")):
        data = json.loads(f.read_text())
        race = data.get("race", data)
        profiles.append((f.name, race))
    return profiles


class TestDatePresence:
    """Every profile must have date fields."""

    def test_all_have_date(self):
        """Every profile must have a 'date' field in vitals."""
        missing = []
        for fname, race in get_all_profiles():
            vitals = race.get("vitals", {})
            if not vitals.get("date"):
                missing.append(fname)

        if missing:
            pytest.fail(f"{len(missing)} profiles missing vitals.date:\n" +
                        "\n".join(f"  {f}" for f in missing))

    def test_all_have_date_specific(self):
        """Every profile must have a 'date_specific' field in vitals."""
        missing = []
        for fname, race in get_all_profiles():
            vitals = race.get("vitals", {})
            if not vitals.get("date_specific"):
                missing.append(fname)

        if missing:
            pytest.fail(f"{len(missing)} profiles missing vitals.date_specific:\n" +
                        "\n".join(f"  {f}" for f in missing))


class TestDateFormat:
    """date_specific must follow a recognizable pattern."""

    def test_date_specific_recognizable(self):
        """date_specific should match one of the known valid patterns."""
        unrecognized = []
        for fname, race in get_all_profiles():
            vitals = race.get("vitals", {})
            ds = str(vitals.get("date_specific", "")).strip()
            if not ds:
                continue

            matched = any(re.search(p, ds) for p in VALID_DATE_PATTERNS)
            if not matched:
                unrecognized.append(f"  {fname}: {ds!r}")

        if unrecognized:
            pytest.fail(
                f"{len(unrecognized)} profiles with unrecognized date_specific format:\n" +
                "\n".join(unrecognized[:20]) +
                "\n\nAdd new pattern to VALID_DATE_PATTERNS if format is intentional."
            )

    def test_date_field_mentions_frequency(self):
        """The 'date' field should indicate timing (month, season, or 'annually')."""
        suspicious = find_non_month_date_slugs(get_all_profiles())
        assert_allowlist_exact(
            suspicious,
            KNOWN_NON_MONTH_DATE_SLUGS,
            "profiles with vague vitals.date field",
            "KNOWN_NON_MONTH_DATE_SLUGS",
        )


class TestDateConsistency:
    """Month in date should be consistent with month derived from date_specific."""

    def test_month_field_populated(self):
        """Profiles with specific dates must not have >2-month contradictions vs vitals.date."""
        contradictions = find_month_contradictions(get_all_profiles(), max_shift=2)
        assert_allowlist_exact(
            contradictions,
            KNOWN_MONTH_CONTRADICTION_SLUGS,
            "date/date_specific month contradictions (>2 months)",
            "KNOWN_MONTH_CONTRADICTION_SLUGS",
        )

"""Every race fact in the 2027 guide drafts traces to a race record.

The guides are docs/drafts/guides-2027/<brand>/*.md; the checker is
scripts/check_guide_sources.py (wattgod/endurelabs#6449 slice B).
"""
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))

import check_guide_sources as cgs  # noqa: E402


def test_six_guides_two_per_brand():
    by_brand = {}
    for path in cgs.guides():
        by_brand.setdefault(path.parent.name, []).append(path.name)
    assert {brand: len(names) for brand, names in by_brand.items()} == {"gravel": 2, "road": 2, "xc": 2}


def test_no_unsourced_facts():
    problems, facts, files = cgs.run_check()
    assert problems == []
    assert files == 6 and facts > 0


def test_guides_are_drafts():
    for path in cgs.guides():
        assert cgs._front_matter(path.read_text())[0].get("status") == "draft", path.name


def _span(slug, field, evidence, shown):
    return f'<span data-race="{slug}" data-field="{field}" data-evidence="{evidence}">{shown}</span>'


def test_checker_catches_a_wrong_date():
    records = cgs.Records("gravel")
    good = cgs.check_span(records, "unbound-200", "vitals.date_specific", "2027: June 5", "June 5, 2027")
    wrong_day = cgs.check_span(records, "unbound-200", "vitals.date_specific", "2027: June 5", "June 6, 2027")
    not_in_record = cgs.check_span(records, "unbound-200", "vitals.date_specific", "2027: July 5", "July 5, 2027")
    assert good == []
    assert wrong_day and not_in_record


def test_checker_catches_a_fact_outside_a_span(tmp_path, monkeypatch):
    guide = tmp_path / "gravel" / "x.md"
    guide.parent.mkdir()
    body = ("---\nbrand: gravel\nstatus: draft\n---\n\n"
            "Unbound is on June 5 and costs $345.\n\n"
            f"It is {_span('unbound-200', 'vitals.distance_mi', '200', '200')} miles.\n")
    monkeypatch.setattr(cgs, "GUIDE_DIR", tmp_path)
    guide.write_text(cgs.stamp(body, cgs.Records("gravel")))
    monkeypatch.setattr(cgs, "REPO_FOR_REL", tmp_path, raising=False)
    problems, facts = cgs.check_guide(guide)
    text = "\n".join(problems)
    assert facts == 1
    assert "'June' has no source span" in text
    assert "number '5' has no source span" in text
    assert "currency '$' has no source span" in text

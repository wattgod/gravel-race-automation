"""Tests for the Endure Race Time Simulator embed, collapsible questionnaire terms,
and coaching receipts rendering."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "wordpress"))

import generate_neo_brutalist as gnb  # noqa: E402
import generate_coaching as gc  # noqa: E402


def _unbound_rd() -> dict:
    return gnb.load_race_data(ROOT / "race-data" / "unbound-200.json")


def test_race_page_embeds_endure_simulator_when_commerce_enabled():
    rd = _unbound_rd()
    html = gnb.build_train_for_race(rd, include_commerce=True)
    assert 'id="gg-race-sim-frame"' in html
    assert "https://endurelabs.app/embed/race-simulator?" in html
    assert "slug=unbound-200" in html
    assert "brand=gravelgod" in html
    assert "surface=gravel" in html
    assert "$49.99" not in html


def test_race_page_omits_simulator_when_commerce_suppressed():
    rd = _unbound_rd()
    html = gnb.build_train_for_race(rd, include_commerce=False)
    assert 'id="gg-race-sim-frame"' not in html


def test_inline_js_bridges_simulator_origin_and_worker():
    js = gnb.build_inline_js()
    assert "e.origin!=='https://endurelabs.app'" in js
    assert "endure-race-simulator-embed" in js
    assert "source:'race_simulator_embed'" in js


def test_worker_accepts_race_simulator_embed_source():
    worker_js = (ROOT / "workers" / "fueling-lead-intake" / "worker.js").read_text(encoding="utf-8")
    known = re.search(r"KNOWN_SOURCES\s*=\s*\[[^\]]*\]", worker_js)
    answers = re.search(r"ANSWER_SOURCES\s*=\s*\[[^\]]*\]", worker_js)
    assert known and "'race_simulator_embed'" in known.group(0)
    assert answers and "'race_simulator_embed'" in answers.group(0)


def test_questionnaire_terms_are_collapsible_above_fold():
    q_html = (ROOT / "web" / "training-plans-questionnaire.html").read_text(encoding="utf-8")
    assert '<details class="gg-purchase-terms">' in q_html
    assert '<summary class="gg-purchase-summary">' in q_html
    assert '<span id="gg-plan-total">' in q_html
    assert "$49.99 every 4 weeks" in q_html
    # Full 7-row terms remain present inside the disclosure.
    assert q_html.count('class="gg-purchase-row"') == 7


def test_coaching_page_renders_receipts_when_ledger_path_set(monkeypatch):
    fixture = ROOT / "tests" / "fixtures" / "receipts_synthetic.json"
    monkeypatch.setenv("GG_RECEIPTS_PATH", str(fixture))
    html = gc.generate_coaching_page()
    assert 'data-receipt-id="r-901"' in html
    assert "From coached athletes" in html

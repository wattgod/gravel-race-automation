#!/usr/bin/env python3
"""
A/B experiment configuration — source of truth for all running experiments.

Defines experiment variants, page targeting, traffic allocation, and
conversion events. Exports to web/ab/experiments.json for client-side
consumption without requiring page rebuilds.

Usage:
    python wordpress/ab_experiments.py          # export experiments.json
    python wordpress/ab_experiments.py --print  # print config to stdout
"""

import argparse
import json
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

PROJECT_ROOT = Path(__file__).resolve().parent.parent
OUTPUT_DIR = PROJECT_ROOT / "web" / "ab"

# ── Experiment definitions ───────────────────────────────────

EXPERIMENTS = [
    # NOTE: "homepage_hero_tagline" retired 2026-07-18 (ladder-strip-spec.md
    # ADDENDUM #1) \u2014 ran at 100% traffic with no end date on stale
    # hardcoded-count variants ("757 races") that would have clobbered the
    # new hero sub-line at runtime. data-ab="hero_tagline" was dropped from
    # generate_homepage.py's hero deck in the same change.
    # training_price_frame retired 2026-11-13: every variant priced the retired
    # one-off plan (per-day and per-week framings) and would have overwritten the plan
    # billed every 4 weeks on the homepage and /about/ at runtime.
    # cta_button_text retired 2026-12-01 (Phase 2A): replaced by Endure-primary
    # experiment targeting /race/* and organic hubs.
    {
        "id": "endure_cta_copy",
        "description": "Test Endure CTA button copy on race pages and organic hubs",
        "selector": "[data-ab='endure_cta_btn']",
        "pages": [
            "/race/*",
            "/race/tier-*",
            "/race/best-gravel-races-*",
            "/race/calendar/*",
            "/race/power-rankings-*",
        ],
        "traffic": 1.0,
        "start": "2026-11-30",
        "end": None,
        "variants": [
            {
                "id": "control",
                "name": "Start Free 14-Day Trial",
                "content": "Start Free 14-Day Trial",
            },
            {
                "id": "variant_a",
                "name": "Build My Endure Plan",
                "content": "Build My Endure Plan",
            },
            {
                "id": "variant_b",
                "name": "Train With Endure",
                "content": "Train With Endure",
            },
        ],
        "conversion": {
            "type": "click",
            "selector": "[data-ab='endure_cta_btn']",
        },
    },
    # coaching_scarcity retired 2026-09-28 (docs/specs/receipts-social-proof-2026.md
    # §4): all three variants claimed scarcity (open spots, a monthly cap, a next
    # intake window) that nothing backed. The data-ab hook was removed from
    # /about/ and the homepage in the same change; tests/test_no_unsourced_proof.py
    # fails if that copy returns.
    # ── Race page experiments (wildcard matching required) ──
    # race_sticky_cta_copy retired 2026-09-10: the spine-v2 race page renders no
    # sticky CTA (docs/race-page-spine-v2-canonical.md), so the experiment had no
    # target; GA4 still logged 820 exposed users in 28 days. See #338 follow-up.
    # race_coaching_teaser retired 2026-09-10 for the same reason: the live
    # coaching footnote (build_coaching_footnote) carries no data-ab target; all
    # 384 generated profiles lacked it.

]


def validate_experiments() -> list[str]:
    """Return list of validation errors (empty = valid)."""
    errors = []
    ids_seen = set()
    for exp in EXPERIMENTS:
        eid = exp.get("id", "<missing>")
        if not exp.get("id"):
            errors.append("Experiment missing 'id'")
            continue
        if eid in ids_seen:
            errors.append(f"Duplicate experiment id: {eid}")
        ids_seen.add(eid)

        if not exp.get("selector"):
            errors.append(f"{eid}: missing 'selector'")
        if not exp.get("variants") or len(exp["variants"]) < 2:
            errors.append(f"{eid}: need at least 2 variants")
        if not exp.get("pages"):
            errors.append(f"{eid}: missing 'pages'")

        variant_ids = set()
        has_control = False
        for v in exp.get("variants", []):
            vid = v.get("id", "<missing>")
            if not v.get("id"):
                errors.append(f"{eid}: variant missing 'id'")
            if vid in variant_ids:
                errors.append(f"{eid}: duplicate variant id: {vid}")
            variant_ids.add(vid)
            if vid == "control":
                has_control = True
            if not v.get("content"):
                errors.append(f"{eid}/{vid}: missing 'content'")
        if not has_control:
            errors.append(f"{eid}: no 'control' variant")

        traffic = exp.get("traffic", 1.0)
        if not (0 < traffic <= 1.0):
            errors.append(f"{eid}: traffic must be 0 < t <= 1.0, got {traffic}")

        if exp.get("start"):
            try:
                date.fromisoformat(exp["start"])
            except ValueError:
                errors.append(f"{eid}: invalid start date: {exp['start']}")
        if exp.get("end"):
            try:
                date.fromisoformat(exp["end"])
            except ValueError:
                errors.append(f"{eid}: invalid end date: {exp['end']}")

    return errors


def export_config() -> dict:
    """Return the client-side config dict (subset of full config)."""
    today = date.today().isoformat()
    active = []
    for exp in EXPERIMENTS:
        if exp.get("start") and exp["start"] > today:
            continue
        if exp.get("end") and exp["end"] < today:
            continue
        active.append({
            "id": exp["id"],
            "selector": exp["selector"],
            "pages": exp["pages"],
            "traffic": exp["traffic"],
            "variants": [
                {"id": v["id"], "name": v["name"], "content": v["content"]}
                for v in exp["variants"]
            ],
            "conversion": exp["conversion"],
        })
    return {"version": 1, "generated": today, "experiments": active}


def write_config():
    """Export experiments.json to web/ab/."""
    errors = validate_experiments()
    if errors:
        print("Validation errors:")
        for e in errors:
            print(f"  - {e}")
        sys.exit(1)

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    config = export_config()
    out_path = OUTPUT_DIR / "experiments.json"
    out_path.write_text(json.dumps(config, indent=2, ensure_ascii=False) + "\n")
    print(f"Exported {len(config['experiments'])} active experiment(s) to {out_path}")
    return config


def main():
    parser = argparse.ArgumentParser(description="A/B experiment config manager")
    parser.add_argument("--print", action="store_true", help="Print config to stdout")
    args = parser.parse_args()

    if args.print:
        errors = validate_experiments()
        if errors:
            for e in errors:
                print(f"  ERROR: {e}", file=sys.stderr)
            sys.exit(1)
        config = export_config()
        print(json.dumps(config, indent=2, ensure_ascii=False))
    else:
        write_config()


if __name__ == "__main__":
    main()

"""Phase 3A regression tests: ranking integrity, veracity loop repair,
LLM refusal purge, dead code cleanup, and CI auto-deploy workflows.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import prose_qc  # noqa: E402
import veracity_guards as vg  # noqa: E402
import verify_race_rankings as vrr  # noqa: E402
import youtube_validate as yv  # noqa: E402


# ---------------------------------------------------------------------------
# 1. Circular self-verification guards
# ---------------------------------------------------------------------------


class TestCircularSelfVerificationBlocked:
    @pytest.mark.parametrize(
        "url",
        [
            "https://gravelgodcycling.com/race/unbound-200/",
            "https://www.gravelgodcycling.com/race/leadville-100/",
            "https://sub.gravelgodcycling.com/data",
            "https://roadielabs.com/race/maratona/",
            "https://www.roadielabs.com/race/l-etape/",
            "https://xcskilabs.com/race/birkie/",
            "https://www.xcskilabs.com/rankings/",
        ],
    )
    def test_source_tier_rejects_self_domains(self, url):
        # Even if a profile erroneously listed our own domain as official_site,
        # source_tier must still return TIER_SELF (-1).
        race = {
            "name": "Test Race",
            "vitals": {"website": url},
            "logistics": {"official_site": url},
            "citations": [{"url": url, "category": "official"}],
        }
        assert vg.TIER_SELF == -1
        assert vg.source_tier(url, race) == vg.TIER_SELF
        assert vg.is_self_domain(url) is True
        assert vg.official_domains(race) == set()

    def test_self_citation_never_writes_or_stores_provenance(self, tmp_path, monkeypatch):
        race_dir = tmp_path / "race-data"
        race_dir.mkdir()
        race_data = {
            "race": {
                "name": "Self Cite Race",
                "vitals": {
                    "distance_mi": 100,
                    "elevation_ft": 5000,
                    "prize_purse": "$5,000",
                    "registration": "$100",
                },
                "logistics": {"official_site": "https://gravelgodcycling.com/race/self-cite/"},
                "gravel_god_rating": {"overall_score": 60, "tier": 2, "display_tier": 2},
            }
        }
        path = race_dir / "self-cite.json"
        path.write_text(json.dumps(race_data), encoding="utf-8")
        monkeypatch.setattr(vrr, "RACE_DATA", race_dir)

        verdicts = [
            {
                "field": "distance_mi",
                "verdict": "mismatch",
                "web_value": "85",
                "confidence": "high",
                "source_url": "https://gravelgodcycling.com/race/self-cite/",
                "source_type": "official_site",
                "course_scope": "standard_course",
                "note": None,
            },
            {
                "field": "registration_cost",
                "verdict": "mismatch",
                "web_value": "$120",
                "confidence": "high",
                "source_url": "https://roadielabs.com/race/self-cite/",
                "source_type": "other",
                "course_scope": "standard_course",
                "note": None,
            },
            {
                "field": "elevation_ft",
                "verdict": "confirmed",
                "web_value": "5000",
                "confidence": "high",
                "source_url": "https://xcskilabs.com/race/self-cite/",
                "source_type": "other",
                "course_scope": "standard_course",
                "note": None,
            },
        ]
        changes = vrr.apply_fixes("self-cite", verdicts, dry_run=False, allow_review=True)
        assert len(changes) == 2
        assert all(c.get("flag_only") and "self-citation" in c.get("reason", "") for c in changes)
        updated = json.loads(path.read_text(encoding="utf-8"))["race"]["vitals"]
        assert updated["distance_mi"] == 100
        assert updated["registration"] == "$100"

        entry = {}
        vrr.record_provenance(entry, "self-cite", verdicts, "2026-11-30T00:00:00+00:00")
        assert entry.get("sources", {}) == {}

    def test_verify_race_blocks_self_domains_in_web_search_tool(self, tmp_path, monkeypatch):
        race_dir = tmp_path / "race-data"
        race_dir.mkdir()
        (race_dir / "demo.json").write_text(
            json.dumps({"race": {"name": "Demo", "vitals": {"distance_mi": 50}}}),
            encoding="utf-8",
        )
        monkeypatch.setattr(vrr, "RACE_DATA", race_dir)

        captured = {}

        class FakeMessages:
            def create(self, **kwargs):
                captured.update(kwargs)
                return SimpleNamespace(
                    stop_reason="end_turn",
                    content=[SimpleNamespace(type="text", text='{"fields": []}')],
                    usage=SimpleNamespace(input_tokens=1, output_tokens=1),
                )

        client = SimpleNamespace(messages=FakeMessages())
        res = vrr.verify_race(client, "demo")
        assert res["slug"] == "demo"
        search_tool = captured["tools"][0]
        assert set(search_tool["blocked_domains"]) == set(vg.SELF_DOMAINS)

    def test_verify_state_has_zero_self_citations_and_zero_orphans(self):
        state = json.loads((ROOT / "data" / "verification" / "verify_state.json").read_text(encoding="utf-8"))
        race_slugs = {p.stem for p in (ROOT / "race-data").glob("*.json")}

        orphans = set(state.keys()) - race_slugs
        assert orphans == set(), f"Orphan slugs still in verify_state.json: {sorted(orphans)[:10]}"

        self_cites = []
        for slug, entry in state.items():
            for field, rec in (entry.get("sources") or {}).items():
                if vg.is_self_domain((rec or {}).get("url")):
                    self_cites.append((slug, field, rec.get("url")))
        assert self_cites == [], f"Self-citations still in verify_state.json: {self_cites[:10]}"


# ---------------------------------------------------------------------------
# 2. Systemic veracity + prose_qc bug fixes
# ---------------------------------------------------------------------------


class TestSystemicVeracityFixes:
    def test_is_shorter_option_allows_legitimate_decrease_mentioning_both_distances(self):
        verdict = {
            "course_scope": "standard_course",
            "note": "2026 race is 50 miles. Database states 55 miles.",
        }
        assert vg.is_shorter_option(verdict, old=55, new=50) is False

    @pytest.mark.parametrize(
        "note,scope",
        [
            ("Official site lists a shorter option of 50 miles.", "standard_course"),
            ("This is the short course distance.", "standard_course"),
            ("Half distance route is 50 miles.", "standard_course"),
            ("Medium route is 65 km.", "standard_course"),
            ("50k option listed on registration page.", "standard_course"),
            ("Standard route shortened? Actually marked by agent.", "shorter_option"),
        ],
    )
    def test_is_shorter_option_still_blocks_explicit_shorter_options(self, note, scope):
        verdict = {"course_scope": scope, "note": note}
        assert vg.is_shorter_option(verdict, old=100, new=50) is True

    def test_over_50_percent_delta_routes_to_review_queue_without_mutating(self, tmp_path, monkeypatch):
        race_dir = tmp_path / "race-data"
        race_dir.mkdir()
        race_data = {
            "race": {
                "name": "Veneto Gravel",
                "vitals": {"distance_mi": 65, "elevation_ft": 3000},
                "logistics": {"official_site": "https://venetogravel.it/"},
                "gravel_god_rating": {"overall_score": 65, "tier": 2, "display_tier": 2},
            }
        }
        path = race_dir / "veneto-gravel.json"
        path.write_text(json.dumps(race_data), encoding="utf-8")
        monkeypatch.setattr(vrr, "RACE_DATA", race_dir)

        verdict = {
            "field": "distance_mi",
            "verdict": "mismatch",
            "web_value": "447",
            "confidence": "high",
            "source_url": "https://venetogravel.it/route/",
            "source_type": "official_site",
            "course_scope": "standard_course",
            "note": "Official flagship course is 720 km (447 mi).",
        }
        changes = vrr.apply_fixes("veneto-gravel", [verdict], dry_run=False)
        assert len(changes) == 1
        assert changes[0]["flag_only"] is True
        assert changes[0]["needs_review"] is True
        assert json.loads(path.read_text(encoding="utf-8"))["race"]["vitals"]["distance_mi"] == 65

    def test_registration_cost_handled_in_apply_fixes_and_provenance(self, tmp_path, monkeypatch):
        race_dir = tmp_path / "race-data"
        race_dir.mkdir()
        race_data = {
            "race": {
                "name": "Cost Test Race",
                "vitals": {"distance_mi": 100, "registration": "$90"},
                "logistics": {"official_site": "https://costtest.example/"},
                "gravel_god_rating": {"overall_score": 60, "tier": 2, "display_tier": 2},
            }
        }
        path = race_dir / "cost-test.json"
        path.write_text(json.dumps(race_data), encoding="utf-8")
        monkeypatch.setattr(vrr, "RACE_DATA", race_dir)

        verdict = {
            "field": "registration_cost",
            "verdict": "mismatch",
            "web_value": "$125",
            "confidence": "high",
            "source_url": "https://costtest.example/register",
            "source_type": "official_site",
            "course_scope": "standard_course",
            "note": None,
        }
        changes = vrr.apply_fixes("cost-test", [verdict], dry_run=False)
        assert any(c["field"] == "vitals.registration" and c["new"] == "$125" for c in changes)
        assert json.loads(path.read_text(encoding="utf-8"))["race"]["vitals"]["registration"] == "$125"

        entry = {}
        vrr.record_provenance(entry, "cost-test", [verdict], "2026-11-30T00:00:00+00:00")
        assert entry["sources"]["registration_cost"]["value"] == "$125"

    def test_tier_recompute_updates_business_tier_and_override_reason(self, tmp_path, monkeypatch):
        race_dir = tmp_path / "race-data"
        race_dir.mkdir()
        rating = {
            "logistics": 3, "length": 4, "technicality": 4, "elevation": 4,
            "climate": 4, "altitude": 3, "adventure": 4, "prestige": 5,
            "race_quality": 4, "experience": 4, "community": 4,
            "field_depth": 4, "value": 3, "expenses": 3, "cultural_impact": 0,
            "overall_score": 76,
            "tier": 1, "tier_label": "TIER 1",
            "display_tier": 1, "display_tier_label": "TIER 1",
            "editorial_tier": 1, "editorial_tier_label": "TIER 1",
            "business_tier": 1, "business_tier_label": "TIER 1",
            "tier_override_reason": "Prestige 5 + score >= 75 — promoted to Tier 1",
        }
        race_data = {
            "race": {
                "name": "Prestige Drop Race",
                "vitals": {"distance_mi": 100, "elevation_ft": 6500},
                "logistics": {"official_site": "https://prestigedrop.example/"},
                "gravel_god_rating": rating,
            }
        }
        path = race_dir / "prestige-drop.json"
        path.write_text(json.dumps(race_data), encoding="utf-8")
        monkeypatch.setattr(vrr, "RACE_DATA", race_dir)

        # Dropping distance 100 -> 62 drops length 4 -> 3; sum 53 -> 52 -> score 74 (<75 P5 T1 floor -> T2)
        verdict = {
            "field": "distance_mi",
            "verdict": "mismatch",
            "web_value": "62",
            "confidence": "high",
            "source_url": "https://prestigedrop.example/course",
            "source_type": "official_site",
            "course_scope": "standard_course",
            "note": None,
        }
        changes = vrr.apply_fixes("prestige-drop", [verdict], dry_run=False, allow_review=True)
        assert any(c.get("tier_change") for c in changes)
        new_rating = json.loads(path.read_text(encoding="utf-8"))["race"]["gravel_god_rating"]
        assert new_rating["overall_score"] == 74
        assert new_rating["tier"] == 2
        assert new_rating["display_tier"] == 2
        assert new_rating["business_tier"] == 2
        assert new_rating["business_tier_label"] == "TIER 2"
        assert "tier_override_reason" not in new_rating

    def test_prose_qc_includes_cultural_impact(self):
        # Synthetic high cultural_impact profile
        data = {
            "race": {
                "gravel_god_rating": {
                    "logistics": 4, "length": 5, "technicality": 4, "elevation": 4,
                    "climate": 4, "altitude": 2, "adventure": 5, "prestige": 5,
                    "race_quality": 5, "experience": 5, "community": 5,
                    "field_depth": 5, "value": 3, "expenses": 3,
                    "cultural_impact": 5,
                    "overall_score": round((59 + 5) / 70 * 100),  # 91, vs 84 without CI
                }
            }
        }
        assert prose_qc.check_score_math(data) == []

        # Real high-CI profiles must not fail score math
        for slug in ("unbound-200", "the-rift"):
            profile = json.loads((ROOT / "race-data" / f"{slug}.json").read_text(encoding="utf-8"))
            assert prose_qc.check_score_math(profile) == [], f"{slug} falsely failed prose_qc.check_score_math"


# ---------------------------------------------------------------------------
# 3. Zero LLM refusal strings in race-data/ and web/race-index.json
# ---------------------------------------------------------------------------


class TestNoLLMRefusalsInData:
    def test_zero_llm_refusals_in_race_data(self):
        hits = []
        for path in sorted((ROOT / "race-data").glob("*.json")):
            race = json.loads(path.read_text(encoding="utf-8")).get("race", {})
            st = ((race.get("youtube_data") or {}).get("rider_intel") or {}).get("search_text") or ""
            if st and yv.LLM_REFUSAL_RE.search(st):
                hits.append((path.stem, st[:120]))
        assert hits == [], f"LLM refusal strings found in race-data: {hits}"

    def test_zero_llm_refusals_in_race_index(self):
        index = json.loads((ROOT / "web" / "race-index.json").read_text(encoding="utf-8"))
        hits = []
        for entry in index:
            st = entry.get("st") or ""
            if st and yv.LLM_REFUSAL_RE.search(st):
                hits.append((entry.get("slug"), st[:120]))
        assert hits == [], f"LLM refusal strings found in web/race-index.json: {hits}"


# ---------------------------------------------------------------------------
# 4. Dead workflow & orphan race-pack cleanup
# ---------------------------------------------------------------------------


class TestDeadCodeCleanup:
    @pytest.mark.parametrize(
        "name",
        [
            "auto-process-races.yml",
            "fast-process-races.yml",
            "aggressive-process.yml",
            "update-existing.yml",
        ],
    )
    def test_dead_workflows_removed(self, name):
        assert not (ROOT / ".github" / "workflows" / name).exists()

    def test_no_orphan_race_packs(self):
        race_slugs = {p.stem for p in (ROOT / "race-data").glob("*.json")}
        pack_slugs = {p.stem for p in (ROOT / "web" / "race-packs").glob("*.json")}
        orphans = pack_slugs - race_slugs
        assert orphans == set(), f"Orphan race packs remain: {sorted(orphans)[:10]}"


# ---------------------------------------------------------------------------
# 5. CI Auto-Deploy & Workflow YAML validation
# ---------------------------------------------------------------------------


class TestWorkflowWiringPhase3A:
    @pytest.mark.parametrize(
        "name",
        [
            "publish-site.yml",
            "deploy-roadie-site.yml",
            "weekly-fact-refresh.yml",
            "rankings-veracity.yml",
            "test.yml",
        ],
    )
    def test_modified_workflows_parse_as_valid_yaml(self, name):
        wf = yaml.safe_load((ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8"))
        assert isinstance(wf, dict)
        assert "jobs" in wf

    def test_publish_site_auto_deploys_on_main_push(self):
        wf = yaml.safe_load((ROOT / ".github" / "workflows" / "publish-site.yml").read_text(encoding="utf-8"))
        triggers = wf[True]
        assert "push" in triggers and "workflow_dispatch" in triggers
        assert "main" in triggers["push"]["branches"]
        paths = set(triggers["push"]["paths"])
        assert {"race-data/**", "wordpress/**", "web/**", "config/**", "data/**"} <= paths
        assert wf["concurrency"]["group"] == "publish-site"
        assert wf["concurrency"]["cancel-in-progress"] is False

    def test_deploy_roadie_site_builds_and_syncs_index_sitemap_ab_redirects(self):
        text = (ROOT / ".github" / "workflows" / "deploy-roadie-site.yml").read_text(encoding="utf-8")
        for cmd in (
            "python3 scripts/generate_index.py",
            "python3 scripts/generate_sitemap.py",
            "python3 wordpress/ab_experiments.py",
        ):
            assert cmd in text
        for flag in ("--sync-index", "--sync-sitemap", "--sync-ab", "--sync-redirects"):
            assert flag in text

    def test_weekly_fact_refresh_caps_rebuilds_index_and_opens_pr(self):
        raw = (ROOT / ".github" / "workflows" / "weekly-fact-refresh.yml").read_text(encoding="utf-8")
        wf = yaml.safe_load(raw)
        assert wf["permissions"]["pull-requests"] == "write"
        assert "fact_check_profiles.py --auto-fix || true" not in raw
        assert "git checkout -- race-data/" not in raw
        assert "scripts/generate_index.py" in raw
        assert "web/race-index.json" in raw
        assert "gh pr create" in raw

    def test_rankings_veracity_opens_real_prs(self):
        raw = (ROOT / ".github" / "workflows" / "rankings-veracity.yml").read_text(encoding="utf-8")
        wf = yaml.safe_load(raw)
        assert wf["permissions"]["pull-requests"] == "write"
        assert "gh pr create" in raw

    def test_ci_test_workflow_push_paths_cover_full_stack(self):
        wf = yaml.safe_load((ROOT / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8"))
        paths = set(wf[True]["push"]["paths"])
        for required in ("wordpress/**", "web/**", "workers/**", "mission_control/**", "race-data/**"):
            assert required in paths

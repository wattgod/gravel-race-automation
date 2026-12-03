"""Phase 3A regression tests: ranking integrity, veracity loop repair,
LLM refusal purge, dead code cleanup, and CI auto-deploy workflows.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import os
import subprocess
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
        assert "scripts/generate_index.py --with-jsonld" in raw
        assert "web/race-index.json" in raw
        assert "web/jsonld/" in raw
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


# ---------------------------------------------------------------------------
# 6. AST reachability guard for wordpress/generate_neo_brutalist.py
# ---------------------------------------------------------------------------


class TestDeadBuildFunctionsRemoved:
    def test_all_build_functions_reachable_from_generate_page_or_main(self):
        src = (ROOT / "wordpress" / "generate_neo_brutalist.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        top_funcs = {
            node.name: node
            for node in tree.body
            if isinstance(node, ast.FunctionDef)
        }
        edges: dict[str, set[str]] = {}
        for name, fn in top_funcs.items():
            callees: set[str] = set()
            for node in ast.walk(fn):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    if node.func.id in top_funcs:
                        callees.add(node.func.id)
            edges[name] = callees

        reachable: set[str] = set()
        stack = ["generate_page", "main"]
        while stack:
            cur = stack.pop()
            if cur in reachable or cur not in edges:
                continue
            reachable.add(cur)
            stack.extend(edges[cur])

        build_funcs = sorted(n for n in top_funcs if n.startswith("build_"))
        uncalled = [n for n in build_funcs if n not in reachable]
        assert uncalled == [], f"Uncalled def build_* functions in generate_neo_brutalist.py: {uncalled}"


# ---------------------------------------------------------------------------
# 7. Debt allowlist enforcement, determinism & youtube_validate photo guard
# ---------------------------------------------------------------------------


class TestDebtAllowlistsAndWorkflowGuards:
    def test_dates_allowlist_fails_on_unexpected_and_stale_entries(self):
        sys.path.insert(0, str(ROOT / "tests"))
        import test_dates  # noqa: E402

        # Exact match passes
        test_dates.assert_allowlist_exact(
            {"a": "bad"}, frozenset({"a"}), "vague date", "ALLOWLIST"
        )
        # Unexpected entry fails
        with pytest.raises(pytest.fail.Exception, match="unexpected"):
            test_dates.assert_allowlist_exact(
                {"a": "bad", "b": "worse"}, frozenset({"a"}), "vague date", "ALLOWLIST"
            )
        # Stale entry fails
        with pytest.raises(pytest.fail.Exception, match="stale"):
            test_dates.assert_allowlist_exact(
                {}, frozenset({"a"}), "vague date", "ALLOWLIST"
            )

    def test_enrichment_allowlist_fails_on_unexpected_and_stale_entries(self):
        sys.path.insert(0, str(ROOT / "tests"))
        import test_enrichment  # noqa: E402

        test_enrichment.assert_partial_enrichment_allowlist(
            {"burgr-95"}, frozenset({"burgr-95"})
        )
        with pytest.raises(pytest.fail.Exception, match="unexpected"):
            test_enrichment.assert_partial_enrichment_allowlist(
                {"burgr-95", "new-broken"}, frozenset({"burgr-95"})
            )
        with pytest.raises(pytest.fail.Exception, match="stale"):
            test_enrichment.assert_partial_enrichment_allowlist(
                set(), frozenset({"burgr-95"})
            )

    def test_dates_month_contradiction_is_deterministic_across_hash_seeds(self):
        script = (
            "import sys; sys.path.insert(0, 'tests'); "
            "import test_dates as td; "
            "profiles = td.get_all_profiles(); "
            "print(sorted(td.find_non_month_date_slugs(profiles).items())); "
            "print(sorted(td.find_month_contradictions(profiles, max_shift=2).items()))"
        )
        outputs = []
        for seed in ("1", "42", "999"):
            env = {**os.environ, "PYTHONHASHSEED": seed}
            res = subprocess.run(
                [sys.executable, "-c", script],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            outputs.append(res.stdout)
        assert outputs[0] == outputs[1] == outputs[2]

    def test_youtube_validate_skips_disk_photo_check_when_photos_dir_missing(self, tmp_path, monkeypatch):
        missing_dir = tmp_path / "no-race-photos"
        monkeypatch.setattr(yv, "PHOTOS_DIR", missing_dir)
        photos = [{
            "type": "video-1",
            "file": "frame.jpg",
            "url": "/race-photos/demo-race/frame.jpg",
            "alt": "Riders on gravel",
            "credit": "YouTube",
            "primary": True,
        }]
        # Non-disk schema checks still pass when PHOTOS_DIR is absent
        assert yv.validate_photos("demo-race.json", "demo-race", photos) == []
        # Non-disk errors are still caught even when PHOTOS_DIR is absent
        bad_photos = [{**photos[0], "url": "/wrong-prefix/frame.jpg", "alt": "<script>x</script>"}]
        errs = yv.validate_photos("demo-race.json", "demo-race", bad_photos)
        assert any("url must start with" in e for e in errs)
        assert any("alt text contains HTML" in e for e in errs)

        # When PHOTOS_DIR exists, missing file on disk IS flagged
        missing_dir.mkdir()
        errs_with_dir = yv.validate_photos("demo-race.json", "demo-race", photos)
        assert any("file not found on disk: frame.jpg" in e for e in errs_with_dir)

    def test_dates_non_month_word_boundary(self):
        if str(ROOT / "tests") not in sys.path:
            sys.path.insert(0, str(ROOT / "tests"))
        import test_dates  # noqa: E402

        assert test_dates.find_non_month_date_slugs(
            [("maybe-race.json", {"vitals": {"date": "Maybe next year"}})]
        ) == {"maybe-race": "Maybe next year"}
        assert test_dates.find_non_month_date_slugs(
            [("may-race.json", {"vitals": {"date": "May 2026"}})]
        ) == {}

    def test_playwright_test_files_resolve_all_fixtures(self, tmp_path):
        self_name = Path(__file__).name
        pw_files = [
            str(p.relative_to(ROOT))
            for p in sorted((ROOT / "tests").glob("test_*.py"))
            if p.name != self_name and "playwright" in p.read_text(encoding="utf-8")
        ]
        assert "tests/test_mobile_playwright.py" in pw_files

        py_paths = [str(ROOT)]
        try:
            has_pw = importlib.util.find_spec("playwright.sync_api") is not None
        except ModuleNotFoundError:
            has_pw = False
        if not has_pw:
            pw_dir = tmp_path / "playwright"
            pw_dir.mkdir()
            (pw_dir / "__init__.py").write_text("", encoding="utf-8")
            (pw_dir / "sync_api.py").write_text(
                "class Error(Exception):\n    pass\n\ndef sync_playwright():\n    pass\n",
                encoding="utf-8",
            )
            py_paths.insert(0, str(tmp_path))

        existing_pypath = os.environ.get("PYTHONPATH")
        if existing_pypath:
            py_paths.append(existing_pypath)
        env = {**os.environ, "PYTHONPATH": os.pathsep.join(py_paths)}

        res = subprocess.run(
            [sys.executable, "-m", "pytest", *pw_files, "--setup-plan", "-q"],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        combined = res.stdout + "\n" + res.stderr
        assert res.returncode == 0, f"Playwright fixture setup failed:\n{combined}"
        assert "not found" not in combined.lower(), f"Missing fixture reported:\n{combined}"

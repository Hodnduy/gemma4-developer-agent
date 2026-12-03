#!/usr/bin/env python3
"""Local verification tests for the lean Single-Agent v4 (anti-compaction) submission, packaging, and subprocess-clean dev suite."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))
sys.path.insert(0, str(REPO_ROOT / "evaluation"))

import build_submission as bs  # noqa: E402
import kaggle_eval_runner as ker  # noqa: E402


class TestSubmissionV3AndSuite(unittest.TestCase):
    def test_submission_single_agent_v3_clean_and_valid(self) -> None:
        sub_dir = REPO_ROOT / "submission_graph"
        files, warnings = bs.validate_source(sub_dir)
        self.assertEqual(warnings, [])
        expected_files = {
            "agent.yaml",
            "configs/sampling.yaml",
            "eval_config.yaml",
            "prompts/system.md",
            "skills/swe-toolkit/SKILL.md",
            "skills/swe-toolkit/scripts/locate.py",
            "skills/swe-toolkit/scripts/safe_edit.py",
            "skills/swe-toolkit/scripts/preflight.py",
        }
        rel_names = {str(p.relative_to(sub_dir)) for p in files}
        self.assertEqual(rel_names, expected_files)

        agent_cfg = bs.load_yaml_with_includes(sub_dir / "agent.yaml", sub_dir)
        self.assertEqual(agent_cfg["model"], "gemma-4-31b-it-qat-w4a16-ct")
        self.assertNotIn("adapter", agent_cfg)
        self.assertNotIn("agent_class", agent_cfg)
        self.assertEqual(agent_cfg["skills"], ["skills/swe-toolkit"])
        self.assertEqual(
            agent_cfg["tools"],
            ["run_command", "read_file", "edit_file", "get_status", "submit_patch"],
        )
        for excluded_tool in ("write_file", "search_similar_code", "get_code_neighbors", "get_code_subgraph"):
            self.assertNotIn(excluded_tool, agent_cfg["tools"])
        self.assertEqual(
            agent_cfg["generate_content_config"],
            {
                "temperature": 0.2,
                "top_p": 0.95,
                "max_output_tokens": 4096,
                "thinking_config": {"thinking_budget": 768, "include_thoughts": True},
            },
        )
        # Ensure generous context headroom on 32768-token 4xL4 vLLM (compaction at 14336)
        self.assertLessEqual(
            agent_cfg["generate_content_config"]["max_output_tokens"] + 14336,
            32768,
        )

        # Ensure system prompt stays close to proven v1 length (~8KB), avoids standalone graph.py / write_file, and has zero repo leaks
        sys_prompt_raw = (sub_dir / "prompts" / "system.md").read_text(encoding="utf-8")
        self.assertLessEqual(len(sys_prompt_raw), 8500)
        self.assertNotIn("{hints}", sys_prompt_raw)
        sys_prompt = sys_prompt_raw.lower()
        self.assertNotIn("write_file", sys_prompt)
        self.assertNotIn("graph.py", sys_prompt)
        for repo_leak in (
            "fastapi",
            "httpx",
            "ahttpx",
            "requests",
            "rich",
            "split_graphemes",
            "inline_snapshot",
            "getpass",
            "apirouter",
            "single-line",
            "vibe",
            "http routes",
            "sync/async",
        ):
            self.assertNotIn(repo_leak, sys_prompt)

        eval_cfg = ker.read_eval_config_section(sub_dir)
        self.assertEqual(eval_cfg["max_time_minutes"], 6.25)
        self.assertEqual(eval_cfg["max_tool_calls"], 50)
        self.assertEqual(eval_cfg["timeout_seconds"], 60)
        self.assertEqual(eval_cfg["max_turns"], 65)

    def test_submission_slot2_deep_clean_and_valid(self) -> None:
        """Verify active submission/ (Clean-5-Tools: tb=4096, max_out=8192, temp=0.2, 6.5m/40c/120s/80t, no write_file/skills/graph) packs with 0 warnings."""
        sub_dir = REPO_ROOT / "submission"
        files, warnings = bs.validate_source(sub_dir)
        self.assertEqual(warnings, [])
        expected_files = {
            "agent.yaml",
            "configs/sampling.yaml",
            "eval_config.yaml",
            "prompts/system.md",
        }
        self.assertEqual({str(p.relative_to(sub_dir)) for p in files}, expected_files)

        agent_cfg = bs.load_yaml_with_includes(sub_dir / "agent.yaml", sub_dir)
        self.assertEqual(agent_cfg["model"], "gemma-4-31b-it-qat-w4a16-ct")
        self.assertNotIn("adapter", agent_cfg)
        self.assertNotIn("agent_class", agent_cfg)
        self.assertNotIn("skills", agent_cfg)
        self.assertNotIn("sub_agents", agent_cfg)
        self.assertEqual(
            agent_cfg["tools"],
            ["run_command", "read_file", "edit_file", "get_status", "submit_patch"],
        )
        for excluded_tool in ("write_file", "search_similar_code", "get_code_neighbors", "get_code_subgraph"):
            self.assertNotIn(excluded_tool, agent_cfg["tools"])
        self.assertEqual(
            agent_cfg["generate_content_config"],
            {
                "temperature": 0.2,
                "top_p": 0.95,
                "max_output_tokens": 8192,
                "thinking_config": {"thinking_budget": 4096, "include_thoughts": True},
            },
        )
        # Ensure generous headroom on 4xL4 vLLM (32768 ctx, compaction at 14336)
        self.assertLessEqual(14336 + agent_cfg["generate_content_config"]["max_output_tokens"], 32768)

        sys_prompt_raw = (sub_dir / "prompts" / "system.md").read_text(encoding="utf-8")
        self.assertLessEqual(len(sys_prompt_raw), 5500)
        self.assertIn("{problem_description}", sys_prompt_raw)
        self.assertIn("{hints?}", sys_prompt_raw)
        self.assertNotIn("{hints}", sys_prompt_raw)
        sys_prompt = sys_prompt_raw.lower()
        self.assertNotIn("write_file", sys_prompt)
        self.assertNotIn("/tmp/repro.py", sys_prompt)
        self.assertNotIn("run_skill_script", sys_prompt)
        self.assertNotIn("graph.py", sys_prompt)
        for repo_leak in (
            "fastapi",
            "httpx",
            "ahttpx",
            "requests",
            "rich",
            "split_graphemes",
            "inline_snapshot",
            "getpass",
            "apirouter",
            "http routes",
            "sync/async",
        ):
            self.assertNotIn(repo_leak, sys_prompt)

        eval_cfg = ker.read_eval_config_section(sub_dir)
        self.assertEqual(eval_cfg["max_time_minutes"], 6.5)
        self.assertEqual(eval_cfg["max_tool_calls"], 40)
        self.assertEqual(eval_cfg["timeout_seconds"], 120)
        self.assertEqual(eval_cfg["max_turns"], 80)

        with tempfile.TemporaryDirectory() as tmp:
            out_zip = Path(tmp) / "submission.zip"
            self.assertEqual(bs.build_submission(sub_dir, out_zip), [])
            with zipfile.ZipFile(out_zip) as zf:
                self.assertEqual(set(zf.namelist()), expected_files)

    def test_build_prod_and_2gpu_override_zips(self) -> None:
        sub_dir = REPO_ROOT / "submission"
        dev_profile = REPO_ROOT / "evaluation" / "profiles" / "sampling_2xgpu_dev.yaml"
        ab_prod_profile = REPO_ROOT / "evaluation" / "profiles" / "sampling_ab_keep_thoughts.yaml"
        ab_dev_profile = REPO_ROOT / "evaluation" / "profiles" / "sampling_2xgpu_dev_keep_thoughts.yaml"
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            prod_zip = tmp_path / "submission.zip"
            dev_zip = tmp_path / "submission_dev_2gpu.zip"
            ab_prod_zip = tmp_path / "submission_ab_keep_thoughts.zip"
            ab_dev_zip = tmp_path / "submission_dev_2gpu_keep_thoughts.zip"

            w1 = bs.build_submission(sub_dir, prod_zip)
            self.assertEqual(w1, [])
            with zipfile.ZipFile(prod_zip) as zf:
                self.assertEqual(
                    set(zf.namelist()),
                    {
                        "agent.yaml",
                        "configs/sampling.yaml",
                        "eval_config.yaml",
                        "prompts/system.md",
                    },
                )
                prod_sampling = yaml.safe_load(zf.read("configs/sampling.yaml"))
                self.assertEqual(prod_sampling["max_output_tokens"], 8192)
                self.assertNotIn("presence_penalty", prod_sampling)
                self.assertEqual(prod_sampling["thinking_config"]["thinking_budget"], 4096)
                self.assertIs(prod_sampling["thinking_config"]["include_thoughts"], True)

            w2 = bs.build_submission(sub_dir, dev_zip, sampling_override=dev_profile)
            self.assertEqual(w2, [])
            with zipfile.ZipFile(dev_zip) as zf:
                dev_sampling = yaml.safe_load(zf.read("configs/sampling.yaml"))
                self.assertEqual(dev_sampling["max_output_tokens"], 4096)
                self.assertNotIn("presence_penalty", dev_sampling)
                self.assertEqual(dev_sampling["thinking_config"]["thinking_budget"], 768)
                self.assertIs(dev_sampling["thinking_config"]["include_thoughts"], True)

            w3 = bs.build_submission(sub_dir, ab_prod_zip, sampling_override=ab_prod_profile)
            self.assertEqual(w3, [])
            with zipfile.ZipFile(ab_prod_zip) as zf:
                ab_sampling = yaml.safe_load(zf.read("configs/sampling.yaml"))
                self.assertEqual(ab_sampling["max_output_tokens"], 4096)
                self.assertEqual(ab_sampling["thinking_config"]["thinking_budget"], 1024)
                self.assertIs(ab_sampling["thinking_config"]["include_thoughts"], True)

            w4 = bs.build_submission(sub_dir, ab_dev_zip, sampling_override=ab_dev_profile)
            self.assertEqual(w4, [])
            with zipfile.ZipFile(ab_dev_zip) as zf:
                ab_dev_sampling = yaml.safe_load(zf.read("configs/sampling.yaml"))
                self.assertEqual(ab_dev_sampling["max_output_tokens"], 4096)
                self.assertEqual(ab_dev_sampling["thinking_config"]["thinking_budget"], 1024)
                self.assertIs(ab_dev_sampling["thinking_config"]["include_thoughts"], True)

    def test_validator_rejects_disallowed_extensions_traversal_and_adk_braces(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "sub"
            (base / "configs").mkdir(parents=True)
            (base / "prompts").mkdir(parents=True)
            (base / "configs" / "sampling.yaml").write_text("temperature: 0.2\nmax_output_tokens: 4096\n")
            (base / "prompts" / "system.md").write_text("Fix the bug cleanly.\n")
            (base / "agent.yaml").write_text(
                "name: a\nmodel: gemma-4-31b-it-qat-w4a16-ct\ninstruction: !include prompts/system.md\n"
                "generate_content_config: !include configs/sampling.yaml\n"
            )
            bs.validate_source(base)

            # 1. Disallowed extension (.bin)
            bad_ext = base / "weights.bin"
            bad_ext.write_text("bad")
            with self.assertRaises(bs.SubmissionValidationError):
                bs.validate_source(base)
            bad_ext.unlink()

            # 2. Unescaped ADK placeholder
            (base / "prompts" / "system.md").write_text("Bad {unknown_var} placeholder.\n")
            with self.assertRaises(bs.SubmissionValidationError):
                bs.validate_source(base)
            (base / "prompts" / "system.md").write_text("Valid {problem_description} placeholder.\n")
            bs.validate_source(base)

            # 3. Path traversal in !include
            (base / "agent.yaml").write_text(
                "name: a\nmodel: gemma-4-31b-it-qat-w4a16-ct\ninstruction: !include ../secret.md\n"
            )
            with self.assertRaises(bs.SubmissionValidationError):
                bs.validate_source(base)

            # 4. Eval config > 6.5m triggers warning
            (base / "agent.yaml").write_text(
                "name: a\nmodel: gemma-4-31b-it-qat-w4a16-ct\ninstruction: !include prompts/system.md\n"
            )
            (base / "eval_config.yaml").write_text("evaluation:\n  max_time_minutes: 8\n")
            _, warns = bs.validate_source(base)
            self.assertTrue(any("12h" in w for w in warns))

    def test_dev_suite_16_subprocess_clean_integrity(self) -> None:
        suite_json = REPO_ROOT / "evaluation" / "dev_suite_16.json"
        suite_ids_txt = REPO_ROOT / "evaluation" / "dev_suite_16_ids.txt"
        tasks_path = REPO_ROOT / "tasks.jsonl"

        ids_from_txt = ker.load_suite_ids(suite_ids_txt)
        meta = ker.load_suite_metadata(suite_json)
        self.assertEqual(len(ids_from_txt), 16)
        self.assertEqual(len(set(ids_from_txt)), 16)
        self.assertEqual(ids_from_txt, list(meta.keys()))

        with tasks_path.open(encoding="utf-8") as f:
            tasks_by_id = {json.loads(line)["instance_id"]: json.loads(line) for line in f}
        for tid in ids_from_txt:
            self.assertIn(tid, tasks_by_id)
            task = tasks_by_id[tid]
            self.assertNotIn(task["repo"], {"psf/requests", "encode/httpx"})
            self.assertNotIn("inline_snapshot", task["test_patch"])
            self.assertNotIn("dirty_equals", task["test_patch"])
            self.assertNotIn("from .utils", task["test_patch"])

        buckets: dict[str, int] = {}
        repos: set[str] = set()
        for tid, rec in meta.items():
            buckets[rec["bucket"]] = buckets.get(rec["bucket"], 0) + 1
            repos.add(rec["repo"])

        self.assertEqual(
            buckets,
            {
                "single_file_named": 4,
                "single_file_unnamed": 4,
                "new_file_feature": 4,
                "multi_file_complex": 4,
            },
        )
        self.assertEqual(repos, {"fastapi/fastapi", "Textualize/rich"})
        for kept_ref in ("fastapi_14873", "fastapi_15588", "fastapi_15661", "rich_4070"):
            self.assertIn(kept_ref, meta)

    def test_dev_suite_32_and_quick_presets_integrity(self) -> None:
        eval_dir = REPO_ROOT / "evaluation"
        suite16_ids = ker.load_suite_ids(eval_dir / "dev_suite_16_ids.txt")
        suite32_ids = ker.load_suite_ids(eval_dir / "dev_suite_32_ids.txt")
        suite8_ids = ker.load_suite_ids(eval_dir / "dev_suite_8_ids.txt")
        suite4_ids = ker.load_suite_ids(eval_dir / "dev_suite_4_ids.txt")
        meta32 = ker.load_suite_metadata(eval_dir / "dev_suite_32.json")

        self.assertEqual(len(suite32_ids), 32)
        self.assertEqual(len(set(suite32_ids)), 32)
        self.assertEqual(suite32_ids, list(meta32.keys()))
        # First 16 tasks of dev_suite_32 are exactly dev_suite_16 for direct A/B comparability
        self.assertEqual(suite32_ids[:16], suite16_ids)
        # Ensure broken subprocess task fastapi_13207 (hidden inline_snapshot via tests/utils.py) stays excluded
        self.assertNotIn("fastapi_13207", suite32_ids)
        self.assertIn("fastapi_14616", suite32_ids)

        # Quick presets (8 and 4) are clean subsets of dev_suite_32
        self.assertEqual(len(suite8_ids), 8)
        self.assertEqual(len(set(suite8_ids)), 8)
        self.assertTrue(set(suite8_ids).issubset(set(suite32_ids)))

        self.assertEqual(len(suite4_ids), 4)
        self.assertEqual(len(set(suite4_ids)), 4)
        self.assertTrue(set(suite4_ids).issubset(set(suite32_ids)))

        # Verify all 32 tasks are subprocess-clean in tasks.jsonl
        tasks_path = REPO_ROOT / "tasks.jsonl"
        with tasks_path.open(encoding="utf-8") as f:
            tasks_by_id = {json.loads(line)["instance_id"]: json.loads(line) for line in f}
        buckets32: dict[str, int] = {}
        buckets8: dict[str, int] = {}
        buckets4: dict[str, int] = {}
        for tid in suite32_ids:
            self.assertIn(tid, tasks_by_id)
            task = tasks_by_id[tid]
            self.assertIn(task["repo"], {"fastapi/fastapi", "Textualize/rich"})
            for banned in ("inline_snapshot", "dirty_equals", "from .utils", "pytest_asyncio", "respx", "trio"):
                self.assertNotIn(banned, task["test_patch"])
            b = meta32[tid]["bucket"]
            buckets32[b] = buckets32.get(b, 0) + 1
        for tid in suite8_ids:
            b = meta32[tid]["bucket"]
            buckets8[b] = buckets8.get(b, 0) + 1
        for tid in suite4_ids:
            b = meta32[tid]["bucket"]
            buckets4[b] = buckets4.get(b, 0) + 1

        self.assertEqual(
            buckets32,
            {
                "single_file_named": 8,
                "single_file_unnamed": 8,
                "new_file_feature": 8,
                "multi_file_complex": 8,
            },
        )
        self.assertEqual(
            buckets8,
            {
                "single_file_named": 2,
                "single_file_unnamed": 2,
                "new_file_feature": 2,
                "multi_file_complex": 2,
            },
        )
        self.assertEqual(
            buckets4,
            {
                "single_file_named": 1,
                "new_file_feature": 2,
                "multi_file_complex": 1,
            },
        )

    def test_resolve_eval_selection_flexible_modes(self) -> None:
        eval_dir = REPO_ROOT / "evaluation"
        # 1. Preset run modes (both positional and keyword eval_dir)
        sel_4, meta_4 = ker.resolve_eval_selection(eval_dir, run_mode="smoke_4")
        self.assertEqual(len(sel_4), 4)
        self.assertEqual(len(meta_4), 32)

        sel_8, _ = ker.resolve_eval_selection(eval_dir=eval_dir, run_mode="fast_8")
        self.assertEqual(len(sel_8), 8)

        sel_16, _ = ker.resolve_eval_selection(eval_dir, run_mode="dev_16")
        self.assertEqual(len(sel_16), 16)

        sel_32, _ = ker.resolve_eval_selection(eval_dir, run_mode="full_32")
        self.assertEqual(len(sel_32), 32)

        # 2. Custom task_ids (list and comma-separated string)
        sel_custom, _ = ker.resolve_eval_selection(
            eval_dir,
            run_mode="full_32",
            task_ids=["rich_4070", "fastapi_14794"],
        )
        self.assertEqual(sel_custom, ["rich_4070", "fastapi_14794"])

        sel_csv, _ = ker.resolve_eval_selection(
            eval_dir,
            task_ids="rich_4070, fastapi_15661",
        )
        self.assertEqual(sel_csv, ["rich_4070", "fastapi_15661"])

        # 3. Bucket filter + per_bucket cap
        sel_bucket, meta = ker.resolve_eval_selection(
            eval_dir,
            run_mode="full_32",
            buckets=["multi_file_complex", "new_file_feature"],
            per_bucket=2,
        )
        self.assertEqual(len(sel_bucket), 4)
        self.assertEqual(
            [meta[t]["bucket"] for t in sel_bucket],
            ["new_file_feature", "new_file_feature", "multi_file_complex", "multi_file_complex"],
        )

        # 4. Task limit
        sel_lim, _ = ker.resolve_eval_selection(eval_dir, run_mode="dev_16", task_limit=3)
        self.assertEqual(len(sel_lim), 3)

    def test_kaggle_eval_runner_helpers(self) -> None:
        self.assertEqual(ker.compute_vllm_runtime_profile(4)["max_model_len"], 32768)
        self.assertEqual(ker.compute_vllm_runtime_profile(2)["max_model_len"], 16384)

        meta = ker.load_suite_metadata(REPO_ROOT / "evaluation" / "dev_suite_16.json")
        fake_records = [
            {"id": "fastapi_14873", "resolved": True, "patch_chars": 120, "tool_calls": 6, "duration_seconds": 95.0},
            {"id": "fastapi_15588", "resolved": False, "patch_chars": 0, "tool_calls": 40, "duration_seconds": 360.0},
        ]
        summary = ker.summarize_results(fake_records, meta)
        self.assertEqual(summary["resolved"], 1)
        self.assertEqual(summary["total_tasks"], 2)
        self.assertEqual(summary["resolution_rate"], 0.5)
        self.assertTrue(summary["fits_within_12h_budget"])

    def test_validator_enforces_adk_skill_frontmatter_and_script_syntax(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "sub"
            (base / "configs").mkdir(parents=True)
            (base / "prompts").mkdir(parents=True)
            (base / "configs" / "sampling.yaml").write_text("temperature: 0.2\nmax_output_tokens: 4096\n")
            (base / "prompts" / "system.md").write_text("Fix cleanly.\n")

            # 1. Underscore name rejected (must be kebab-case)
            bad_skill = base / "skills" / "bad_skill"
            bad_skill.mkdir(parents=True)
            (bad_skill / "SKILL.md").write_text("---\nname: bad_skill\ndescription: test\n---\nBody\n")
            (base / "agent.yaml").write_text(
                "name: a\nmodel: gemma-4-31b-it-qat-w4a16-ct\ninstruction: !include prompts/system.md\n"
                "skills:\n  - skills/bad_skill\n"
            )
            with self.assertRaises(bs.SubmissionValidationError):
                bs.validate_source(base)

            # 2. Mismatched name vs directory rejected
            good_dir = base / "skills" / "good-skill"
            (good_dir / "scripts").mkdir(parents=True)
            (good_dir / "SKILL.md").write_text("---\nname: other-name\ndescription: test\n---\nBody\n")
            (base / "agent.yaml").write_text(
                "name: a\nmodel: gemma-4-31b-it-qat-w4a16-ct\ninstruction: !include prompts/system.md\n"
                "skills:\n  - skills/good-skill\n"
            )
            with self.assertRaises(bs.SubmissionValidationError):
                bs.validate_source(base)

            # 3. Broken Python syntax in scripts/*.py rejected
            (good_dir / "SKILL.md").write_text("---\nname: good-skill\ndescription: test\n---\nBody\n")
            (good_dir / "scripts" / "broken.py").write_text("def bad(x, *, **kwargs):\n    pass\n")
            with self.assertRaises(bs.SubmissionValidationError):
                bs.validate_source(base)

            # 4. Valid skill passes
            (good_dir / "scripts" / "broken.py").write_text("def ok(x):\n    return x\n")
            bs.validate_source(base)

    def test_swe_toolkit_scripts_end_to_end(self) -> None:
        scripts_dir = REPO_ROOT / "submission_graph" / "skills" / "swe-toolkit" / "scripts"
        locate_py = scripts_dir / "locate.py"
        safe_edit_py = scripts_dir / "safe_edit.py"
        preflight_py = scripts_dir / "preflight.py"

        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            (ws / "mypkg").mkdir()
            (ws / "tests").mkdir()
            (ws / "mypkg" / "__init__.py").write_text("from .calc import Calculator\n")
            (ws / "mypkg" / "calc.py").write_text(
                "class Calculator:\n"
                "    def add(self, a: int, b: int) -> int:\n"
                "        return a + b\n"
                "\n"
                "    def divide(self, a: int, b: int) -> float:\n"
                "        if b == 0:\n"
                "            raise ValueError('cannot divide by zero')\n"
                "        return a / b\n"
            )
            (ws / "tests" / "test_calc.py").write_text(
                "from mypkg.calc import Calculator\n"
                "\n"
                "def test_divide_by_zero():\n"
                "    assert Calculator().add(1, 2) == 3\n"
            )
            subprocess.run(["git", "init", "-q"], cwd=ws, check=True)
            subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=ws, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=ws, check=True)
            subprocess.run(["git", "add", "-A"], cwd=ws, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "baseline"], cwd=ws, check=True)

            # 1. locate.py outline + symbol + query + related tests
            r_out = subprocess.run(
                [sys.executable, str(locate_py), "--file", "mypkg/calc.py", "--symbol", "Calculator.divide"],
                cwd=ws, capture_output=True, text=True, check=True,
            )
            self.assertIn("Calculator.divide (L5-L8)", r_out.stdout)
            self.assertIn("tests/test_calc.py", r_out.stdout)

            r_q = subprocess.run(
                [sys.executable, str(locate_py), "--query", "cannot divide", "--pkg", "mypkg"],
                cwd=ws, capture_output=True, text=True, check=True,
            )
            self.assertIn("mypkg/calc.py:7:", r_q.stdout)

            # 2. safe_edit.py rejects protected test file
            r_prot = subprocess.run(
                [sys.executable, str(safe_edit_py), "--file", "tests/test_calc.py", "--old", "1, 2", "--new", "2, 2"],
                cwd=ws, capture_output=True, text=True,
            )
            self.assertNotEqual(r_prot.returncode, 0)
            self.assertIn("protected", r_prot.stderr.lower())

            # 3. safe_edit.py auto-rolls back on SyntaxError (like bare * before **kwargs)
            before_bytes = (ws / "mypkg" / "calc.py").read_bytes()
            r_syn = subprocess.run(
                [
                    sys.executable, str(safe_edit_py),
                    "--file", "mypkg/calc.py",
                    "--start-line", "2", "--end-line", "3",
                    "--new", "    def add(self, a: int, *, **kwargs) -> int:\n        return a",
                ],
                cwd=ws, capture_output=True, text=True,
            )
            self.assertNotEqual(r_syn.returncode, 0)
            self.assertIn("ROLLBACK", r_syn.stderr)
            self.assertEqual((ws / "mypkg" / "calc.py").read_bytes(), before_bytes)

            # 4. safe_edit.py valid line-range edit + unescaped literal \n recovery both succeed
            r_unesc_line = subprocess.run(
                [
                    sys.executable, str(safe_edit_py),
                    "--file", "mypkg/calc.py",
                    "--start-line", "6", "--end-line", "7",
                    "--new", r"        if b == 0:\n            raise ZeroDivisionError('cannot divide by zero')",
                ],
                cwd=ws, capture_output=True, text=True, check=True,
            )
            self.assertIn("ast.parse=OK", r_unesc_line.stdout)
            self.assertIn("unescaped", r_unesc_line.stdout)

            r_unesc_old = subprocess.run(
                [
                    sys.executable, str(safe_edit_py),
                    "--file", "mypkg/calc.py",
                    "--old", r"    def add(self, a: int, b: int) -> int:\n        return a + b",
                    "--new", r"    def add(self, a: int, b: int) -> int:\n        return int(a + b)",
                ],
                cwd=ws, capture_output=True, text=True, check=True,
            )
            self.assertIn("unescaped", r_unesc_old.stdout)
            self.assertIn("return int(a + b)", (ws / "mypkg" / "calc.py").read_text())

            # 5. safe_edit.py --create rolls back invalid new file, accepts valid new file
            r_bad_new = subprocess.run(
                [sys.executable, str(safe_edit_py), "--file", "scripts/helper.py", "--create", "--new", "def f(*, **k):\n pass\n"],
                cwd=ws, capture_output=True, text=True,
            )
            self.assertNotEqual(r_bad_new.returncode, 0)
            self.assertFalse((ws / "scripts" / "helper.py").exists())

            subprocess.run(
                [sys.executable, str(safe_edit_py), "--file", "scripts/helper.py", "--create", "--new", "def run() -> int:\n    return 0\n"],
                cwd=ws, capture_output=True, text=True, check=True,
            )
            self.assertTrue((ws / "scripts" / "helper.py").is_file())

            # 6. preflight.py auto-reverts protected test edit, removes output.txt/repro*/tmp/repro.py, keeps scripts/helper.py, passes
            (ws / "tests" / "test_calc.py").write_text("# tampered\n")
            (ws / "output.txt").write_text("junk\n")
            (ws / "repro.py").write_text("print('scratch')\n")
            (ws / "repro_zwj.py").write_text("print('zwj')\n")
            (ws / "tmp").mkdir()
            (ws / "tmp" / "repro.py").write_text("print('tmp')\n")

            r_pre = subprocess.run(
                [sys.executable, str(preflight_py)],
                cwd=ws, capture_output=True, text=True, check=True,
            )
            self.assertIn("PREFLIGHT PASS", r_pre.stdout)
            self.assertIn("mypkg.calc", r_pre.stdout)
            self.assertFalse((ws / "output.txt").exists())
            self.assertFalse((ws / "repro.py").exists())
            self.assertFalse((ws / "repro_zwj.py").exists())
            self.assertFalse((ws / "tmp").exists())
            self.assertTrue((ws / "scripts" / "helper.py").is_file())
            self.assertIn("test_divide_by_zero", (ws / "tests" / "test_calc.py").read_text())

            # 7. preflight.py catches NameError in an edited submodule NOT imported by __init__.py!
            (ws / "mypkg" / "lazy_sub.py").write_text("class Broken:\n    fn = missing_module.foo\n")
            r_name = subprocess.run(
                [sys.executable, str(preflight_py)],
                cwd=ws, capture_output=True, text=True,
            )
            self.assertNotEqual(r_name.returncode, 0)
            self.assertIn("PREFLIGHT FAIL", r_name.stdout)
            self.assertIn("missing_module", r_name.stdout)
            (ws / "mypkg" / "lazy_sub.py").unlink()

            # 8. preflight.py catches removed top-level import ('zlib') still used inside a method body (rich_4070 bug!)
            (ws / "mypkg" / "svg.py").write_text(
                "import zlib\n"
                "from typing import Optional\n\n"
                "def export_svg(data: bytes, title: Optional[str] = None) -> int:\n"
                "    return zlib.adler32(data)\n"
            )
            subprocess.run(["git", "add", "mypkg/svg.py"], cwd=ws, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "add svg"], cwd=ws, check=True)

            # Remove top-level `import zlib` without adding local import inside export_svg -> MUST FAIL!
            (ws / "mypkg" / "svg.py").write_text(
                "from __future__ import annotations\n"
                "from typing import TYPE_CHECKING\n"
                "if TYPE_CHECKING:\n"
                "    from typing import Optional\n\n"
                "def export_svg(data: bytes, title: Optional[str] = None) -> int:\n"
                "    return zlib.adler32(data)\n"
            )
            r_dangling = subprocess.run(
                [sys.executable, str(preflight_py)],
                cwd=ws, capture_output=True, text=True,
            )
            self.assertNotEqual(r_dangling.returncode, 0)
            self.assertIn("Removed top-level import/symbol 'zlib'", r_dangling.stdout)
            self.assertNotIn("Optional", r_dangling.stdout)  # Optional is in annotations + TYPE_CHECKING -> no false positive!

            # Now defer `import zlib` inside export_svg -> MUST PASS!
            (ws / "mypkg" / "svg.py").write_text(
                "from __future__ import annotations\n"
                "from typing import TYPE_CHECKING\n"
                "if TYPE_CHECKING:\n"
                "    from typing import Optional\n\n"
                "def export_svg(data: bytes, title: Optional[str] = None) -> int:\n"
                "    import zlib\n"
                "    return zlib.adler32(data)\n"
            )
            r_fixed = subprocess.run(
                [sys.executable, str(preflight_py)],
                cwd=ws, capture_output=True, text=True, check=True,
            )
            self.assertIn("PREFLIGHT PASS", r_fixed.stdout)

    def test_swe_toolkit_finds_subprocess_sandbox_workspace_from_external_cwd(self) -> None:
        """Simulate Kaggle SubprocessSandbox where run_skill_script cwd is NOT workspace/."""
        import os
        scripts_dir = REPO_ROOT / "submission_graph" / "skills" / "swe-toolkit" / "scripts"
        with tempfile.TemporaryDirectory() as tmp:
            sb = Path(tmp) / "swegemma_sandbox_fake_123"
            ws = sb / "workspace"
            sb_tmp = sb / "tmp"
            ext_cwd = Path(tmp) / "unrelated_skill_runner_dir"
            ws.mkdir(parents=True)
            sb_tmp.mkdir(parents=True)
            ext_cwd.mkdir(parents=True)

            (ws / "pkg").mkdir()
            (ws / "pkg" / "__init__.py").write_text("")
            (ws / "pkg" / "mod.py").write_text("def greet(name: str) -> str:\n    return f'hi {name}'\n")
            subprocess.run(["git", "init", "-q"], cwd=ws, check=True)
            subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=ws, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=ws, check=True)
            subprocess.run(["git", "add", "-A"], cwd=ws, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "baseline"], cwd=ws, check=True)

            env = os.environ.copy()
            env["TEST_TMPDIR"] = str(sb_tmp)

            # locate.py finds workspace/pkg/mod.py even when cwd is unrelated_skill_runner_dir
            r_loc = subprocess.run(
                [sys.executable, str(scripts_dir / "locate.py"), "--file", "pkg/mod.py"],
                cwd=ext_cwd, env=env, capture_output=True, text=True, check=True,
            )
            self.assertIn("def greet(name: str) -> str", r_loc.stdout)

            # safe_edit.py edits workspace/pkg/mod.py from external cwd
            r_ed = subprocess.run(
                [sys.executable, str(scripts_dir / "safe_edit.py"), "--file", "pkg/mod.py", "--old", "hi ", "--new", "hello "],
                cwd=ext_cwd, env=env, capture_output=True, text=True, check=True,
            )
            self.assertIn("ast.parse=OK", r_ed.stdout)

            # preflight.py sees the real diff and smoke-imports pkg.mod from external cwd
            r_pre = subprocess.run(
                [sys.executable, str(scripts_dir / "preflight.py")],
                cwd=ext_cwd, env=env, capture_output=True, text=True, check=True,
            )
            self.assertIn("PREFLIGHT PASS", r_pre.stdout)
            self.assertIn("pkg.mod", r_pre.stdout)

    def test_locate_large_file_preserves_top_level_and_handles_adk_dashdash(self) -> None:
        locate_py = REPO_ROOT / "submission_graph" / "skills" / "swe-toolkit" / "scripts" / "locate.py"
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            (ws / "bigpkg").mkdir()
            (ws / "tests").mkdir()
            (ws / "bigpkg" / "__init__.py").write_text("")
            (ws / "tests" / "test_big_mod.py").write_text("def test_final_router():\n    assert True\n")
            (ws / ".adk_exec_deadbeef.py").write_text("HIDDEN_SENTINEL = 1\n")

            # Build a large file (>200 symbols & verbose Annotated[T, Doc(...)] signatures)
            lines = [
                "from typing import Annotated, Any",
                "class Doc:",
                "    def __init__(self, text: str) -> None: ...",
                "",
                "class HugeFirstClass:",
            ]
            for i in range(95):
                lines.extend([
                    f"    def method_{i:03d}(",
                    "        self,",
                    '        flag: Annotated[bool, Doc("""A very long multiline docstring explaining this parameter in detail.""")] = False,',
                    "    ) -> None:",
                    "        return None",
                ])
            lines.append("\nclass FinalRouter:")
            for i in range(40):
                lines.extend([
                    f"    def route_{i:02d}(self, path: str) -> str:",
                    "        x = path",
                    "        y = x.strip()",
                    "        return y",
                ])
            lines.append("\ndef tail_helper(x: int) -> int:\n    return x + 1\n")
            (ws / "bigpkg" / "big_mod.py").write_text("\n".join(lines))

            subprocess.run(["git", "init", "-q"], cwd=ws, check=True)
            subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=ws, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=ws, check=True)
            subprocess.run(["git", "add", "bigpkg", "tests"], cwd=ws, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "baseline"], cwd=ws, check=True)

            # 1. Leading `--` (ADK positional_args quirk) works cleanly
            r_out = subprocess.run(
                [sys.executable, str(locate_py), "--", "--file", "bigpkg/big_mod.py"],
                cwd=ws, capture_output=True, text=True, check=True,
            )
            # Top-level classes/funcs at the bottom of the file MUST remain visible
            self.assertIn("class HugeFirstClass", r_out.stdout)
            self.assertIn("class FinalRouter", r_out.stdout)
            self.assertIn("def tail_helper(x: int) -> int", r_out.stdout)
            # Verbose Doc(...) text must NOT bloat the signature line
            self.assertNotIn("A very long multiline docstring", r_out.stdout)
            # Related Tests at the bottom must NOT be truncated off
            self.assertIn("tests/test_big_mod.py", r_out.stdout)

            # 2. --symbol on a large class (>150 lines) lists its methods outline
            r_cls = subprocess.run(
                [sys.executable, str(locate_py), "--file", "bigpkg/big_mod.py", "--symbol", "FinalRouter"],
                cwd=ws, capture_output=True, text=True, check=True,
            )
            self.assertIn("Class Members (40;", r_cls.stdout)
            self.assertIn("def route_00(self, path: str) -> str", r_cls.stdout)
            self.assertIn("def route_39(self, path: str) -> str", r_cls.stdout)

            # 3. Hidden dotfile (.adk_exec_*.py) must be skipped by --query
            r_q = subprocess.run(
                [sys.executable, str(locate_py), "--query", "HIDDEN_SENTINEL"],
                cwd=ws, capture_output=True, text=True, check=True,
            )
            self.assertIn("No source matches found", r_q.stdout)

    def test_preflight_catches_called_module_import_without_false_positives(self) -> None:
        preflight_py = REPO_ROOT / "submission_graph" / "skills" / "swe-toolkit" / "scripts" / "preflight.py"
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            (ws / "app").mkdir()
            (ws / "app" / "__init__.py").write_text("")
            (ws / "app" / "prompt.py").write_text(
                "from getpass import getpass\n"
                "import time\n"
                "import math\n\n"
                "class Cli:\n"
                "    def ask(self, secret: bool) -> str:\n"
                "        if secret:\n"
                "            return getpass('pw: ')\n"
                "        return 'ok'\n\n"
                "    def shadowed_param(self, time) -> int:\n"
                "        return time()\n\n"
                "    def rebound_local(self) -> int:\n"
                "        import copy\n"
                "        copy = lambda v: v\n"
                "        return copy(1)\n\n"
                "    def preexisting_weird(self):\n"
                "        return math()\n"
            )
            subprocess.run(["git", "init", "-q"], cwd=ws, check=True)
            subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=ws, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=ws, check=True)
            subprocess.run(["git", "add", "-A"], cwd=ws, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "baseline"], cwd=ws, check=True)

            # 1. Introduce classic lazy-import bug: `import getpass` instead of `from getpass import getpass`
            (ws / "app" / "prompt.py").write_text(
                "import time\n"
                "import math\n\n"
                "class Cli:\n"
                "    def ask(self, secret: bool) -> str:\n"
                "        if secret:\n"
                "            import getpass\n"
                "            return getpass('pw: ')\n"
                "        return 'ok'\n\n"
                "    def shadowed_param(self, time) -> int:\n"
                "        return time()\n\n"
                "    def rebound_local(self) -> int:\n"
                "        import copy\n"
                "        copy = lambda v: v\n"
                "        return copy(1)\n\n"
                "    def preexisting_weird(self):\n"
                "        return math()\n"
            )
            r_fail = subprocess.run(
                [sys.executable, str(preflight_py)],
                cwd=ws, capture_output=True, text=True,
            )
            self.assertNotEqual(r_fail.returncode, 0)
            self.assertIn("PREFLIGHT FAIL", r_fail.stdout)
            self.assertIn("Module 'getpass'", r_fail.stdout)
            self.assertIn("not callable", r_fail.stdout)
            # Zero false positives on shadowed_param, rebound_local, or pre-existing HEAD pattern!
            self.assertNotIn("Module 'time'", r_fail.stdout)
            self.assertNotIn("Module 'copy'", r_fail.stdout)
            self.assertNotIn("Module 'math'", r_fail.stdout)

            # 2. Fix with `from getpass import getpass` -> MUST PASS (and test `--` arg prefix too)
            (ws / "app" / "prompt.py").write_text(
                "import time\n"
                "import math\n\n"
                "class Cli:\n"
                "    def ask(self, secret: bool) -> str:\n"
                "        if secret:\n"
                "            from getpass import getpass\n"
                "            return getpass('pw: ')\n"
                "        return 'ok'\n\n"
                "    def shadowed_param(self, time) -> int:\n"
                "        return time()\n\n"
                "    def rebound_local(self) -> int:\n"
                "        import copy\n"
                "        copy = lambda v: v\n"
                "        return copy(1)\n\n"
                "    def preexisting_weird(self):\n"
                "        return math()\n"
            )
            r_pass = subprocess.run(
                [sys.executable, str(preflight_py), "--", "--no-clean"],
                cwd=ws, capture_output=True, text=True, check=True,
            )
            self.assertIn("PREFLIGHT PASS", r_pass.stdout)

    def test_locate_generic_filename_and_src_layout_related_tests(self) -> None:
        """Generic filenames (utils.py, __init__.py) in src/ layouts must resolve subpackage tests."""
        locate_py = REPO_ROOT / "submission_graph" / "skills" / "swe-toolkit" / "scripts" / "locate.py"
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            (ws / "src" / "my_pkg" / "auth").mkdir(parents=True)
            (ws / "src" / "my_pkg" / "billing").mkdir(parents=True)
            (ws / "tests").mkdir()
            (ws / "src" / "my_pkg" / "__init__.py").write_text("")
            (ws / "src" / "my_pkg" / "auth" / "__init__.py").write_text("")
            (ws / "src" / "my_pkg" / "auth" / "utils.py").write_text("def parse_token(raw: str) -> str:\n    return raw.strip()\n")
            (ws / "src" / "my_pkg" / "billing" / "__init__.py").write_text("def charge(amount: int) -> int:\n    return amount\n")

            # Decoy test file with "utils" in its filename
            (ws / "tests" / "test_misc_utils.py").write_text("def test_misc():\n    assert True\n")
            # Real auth test file whose keyword-matched test sits AFTER 10 unrelated tests
            auth_test_lines = ["from my_pkg.auth.utils import parse_token\n"]
            for i in range(10):
                auth_test_lines.append(f"def test_other_{i}():\n    assert True\n")
            auth_test_lines.append("def test_auth_token_parse():\n    assert parse_token(' a ') == 'a'\n")
            (ws / "tests" / "test_auth.py").write_text("\n".join(auth_test_lines))
            (ws / "tests" / "test_billing_flow.py").write_text(
                "from my_pkg.billing import charge\n\ndef test_billing_charge():\n    assert charge(5) == 5\n"
            )

            subprocess.run(["git", "init", "-q"], cwd=ws, check=True)
            subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=ws, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=ws, check=True)
            subprocess.run(["git", "add", "-A"], cwd=ws, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "baseline"], cwd=ws, check=True)

            # 1. Generic utils.py in src/my_pkg/auth/utils.py -> ranks tests/test_auth.py first & finds deep test_auth_token_parse
            r_auth = subprocess.run(
                [sys.executable, str(locate_py), "--file", "src/my_pkg/auth/utils.py"],
                cwd=ws, capture_output=True, text=True, check=True,
            )
            self.assertIn("Related Tests:", r_auth.stdout)
            rel_section = r_auth.stdout.split("Related Tests:", 1)[1].strip().splitlines()
            self.assertTrue(rel_section[0].strip().startswith("- tests/test_auth.py"), rel_section)
            self.assertIn("test_auth_token_parse", rel_section[0])

            # 2. Generic __init__.py in src/my_pkg/billing/__init__.py -> finds tests/test_billing_flow.py
            r_bill = subprocess.run(
                [sys.executable, str(locate_py), "--file", "src/my_pkg/billing/__init__.py"],
                cwd=ws, capture_output=True, text=True, check=True,
            )
            self.assertIn("tests/test_billing_flow.py", r_bill.stdout)
            self.assertIn("test_billing_charge", r_bill.stdout)

    def test_locate_embedded_graph_and_quoted_args_recovery(self) -> None:
        """Verify embedded typed AST graph inside locate.py, quoted-args recovery across scripts, and zero workspace pollution."""
        import os

        scripts_dir = REPO_ROOT / "submission_graph" / "skills" / "swe-toolkit" / "scripts"
        locate_py = scripts_dir / "locate.py"
        safe_edit_py = scripts_dir / "safe_edit.py"
        preflight_py = scripts_dir / "preflight.py"
        skill_md = REPO_ROOT / "submission_graph" / "skills" / "swe-toolkit" / "SKILL.md"

        # Standalone graph.py must be removed and zero repo leaks in locate.py / SKILL.md
        self.assertFalse((scripts_dir / "graph.py").exists())
        for path in (locate_py, skill_md):
            txt = path.read_text(encoding="utf-8").lower()
            self.assertNotIn("graph.py", txt)
            for repo_leak in ("fastapi", "httpx", "ahttpx", "requests", "split_graphemes", "apirouter"):
                self.assertNotIn(repo_leak, txt, f"Leak {repo_leak!r} found in {path.name}")

        with tempfile.TemporaryDirectory() as tmp:
            sb = Path(tmp) / "swegemma_sandbox_graph_999"
            ws = sb / "workspace"
            sb_tmp = sb / "tmp"
            ext_cwd = Path(tmp) / "ext_runner"
            ws.mkdir(parents=True)
            sb_tmp.mkdir(parents=True)
            ext_cwd.mkdir(parents=True)

            (ws / "mylib").mkdir()
            (ws / "tests").mkdir()
            (ws / "mylib" / "__init__.py").write_text("from .engine import Engine\n")
            (ws / "mylib" / "templates.py").write_text(
                'HTML_EXPORT_TEMPLATE = "<html><body>{body}</body></html>"\n'
            )
            (ws / "mylib" / "base.py").write_text(
                "class BaseFormatter:\n"
                "    def render_cell(self, text: str) -> str:\n"
                "        return text\n"
            )
            (ws / "mylib" / "compat_v1.py").write_text(
                "from .base import BaseFormatter\n\n"
                "class V1Formatter(BaseFormatter):\n"
                "    def render_cell(self, text: str) -> str:\n"
                "        return text.strip()\n"
            )
            (ws / "mylib" / "compat_v2.py").write_text(
                "from .base import BaseFormatter\n"
                "from .templates import HTML_EXPORT_TEMPLATE\n\n"
                "class V2Formatter(BaseFormatter):\n"
                "    def render_cell(self, text: str) -> str:\n"
                "        return HTML_EXPORT_TEMPLATE.format(body=text)\n"
            )
            (ws / "mylib" / "engine.py").write_text(
                "from .compat_v2 import V2Formatter\n\n"
                "class Engine:\n"
                "    def export_html(self, payload: str) -> str:\n"
                "        from .compat_v1 import V1Formatter\n"
                "        _ = V1Formatter()\n"
                "        return V2Formatter().render_cell(payload)\n"
            )
            (ws / "tests" / "test_export.py").write_text(
                "from mylib.engine import Engine\n"
                "from mylib.compat_v2 import V2Formatter\n\n"
                "def test_export_html_template():\n"
                "    assert '<html>' in Engine().export_html('hi')\n"
            )
            subprocess.run(["git", "init", "-q"], cwd=ws, check=True)
            subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=ws, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=ws, check=True)
            subprocess.run(["git", "add", "-A"], cwd=ws, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "baseline"], cwd=ws, check=True)

            env = os.environ.copy()
            env["TEST_TMPDIR"] = str(sb_tmp)

            # 1. --query with natural-language bug description (0 exact substring matches) triggers embedded BM25+PPR!
            r_loc = subprocess.run(
                [sys.executable, str(locate_py), "--", "--query", "HTML export template"],
                cwd=ext_cwd, env=env, capture_output=True, text=True, check=True,
            )
            self.assertIn("mylib/templates.py", r_loc.stdout)
            self.assertIn("mylib/engine.py", r_loc.stdout)
            self.assertIn("tests/test_export.py", r_loc.stdout)

            # 2. --file --symbol appends compact 1-hop Graph Context (callers, overrides, sibling_override) + tests!
            r_ctx = subprocess.run(
                [sys.executable, str(locate_py), "--file", "mylib/compat_v2.py", "--symbol", "V2Formatter.render_cell"],
                cwd=ws, env=env, capture_output=True, text=True, check=True,
            )
            self.assertIn("Graph Context (Cross-File):", r_ctx.stdout)
            self.assertIn("mylib/engine.py", r_ctx.stdout)
            self.assertIn("overrides mylib/base.py", r_ctx.stdout)
            self.assertIn("sibling_override mylib/compat_v1.py", r_ctx.stdout)
            self.assertIn("tests/test_export.py", r_ctx.stdout)

            # 3. --file outline appends compact Cross-File Links distinguishing [top] vs [deferred] imports & importers
            r_imp = subprocess.run(
                [sys.executable, str(locate_py), "--file", "mylib/engine.py"],
                cwd=ws, env=env, capture_output=True, text=True, check=True,
            )
            self.assertIn("Cross-File Links:", r_imp.stdout)
            self.assertIn("mylib/compat_v2.py[top]", r_imp.stdout)
            self.assertIn("mylib/compat_v1.py[deferred]", r_imp.stdout)
            self.assertIn("Imported By (1): mylib/__init__.py", r_imp.stdout)

            # 4. No-args fallback prints compact RepoMap instead of crashing
            r_map = subprocess.run(
                [sys.executable, str(locate_py)],
                cwd=ws, env=env, capture_output=True, text=True, check=True,
            )
            self.assertIn("REPO MAP", r_map.stdout)
            self.assertIn("Most Central Modules:", r_map.stdout)

            # 5. Quoted-args bug recovery (seen in rich_3777 & rich_4070 traces: ['"--file"', '"mylib/engine.py"'] & 's"--file"')
            r_q1 = subprocess.run(
                [sys.executable, str(locate_py), '"--file"', '"mylib/engine.py"'],
                cwd=ws, env=env, capture_output=True, text=True, check=True,
            )
            self.assertIn("class Engine", r_q1.stdout)

            r_q2 = subprocess.run(
                [sys.executable, str(locate_py), 's"--file"', '"mylib/base.py"'],
                cwd=ws, env=env, capture_output=True, text=True, check=True,
            )
            self.assertIn("class BaseFormatter", r_q2.stdout)

            # 6. Zero stray files inside /workspace after all locate.py + graph runs (cache stays strictly in TEST_TMPDIR)
            st = subprocess.run(["git", "status", "--porcelain"], cwd=ws, capture_output=True, text=True, check=True)
            self.assertEqual(st.stdout.strip(), "")
            self.assertTrue(any(sb_tmp.glob("_swe_graph_*.json")))

            # 7. Quoted flags on safe_edit.py & preflight.py work cleanly without mangling quoted Python code in --old/--new
            r_se = subprocess.run(
                [
                    sys.executable, str(safe_edit_py),
                    '"--file"', '"mylib/templates.py"',
                    '"--old"', '"<html><body>{body}</body></html>"',
                    '"--new"', '"<html><main>{body}</main></html>"',
                ],
                cwd=ws, env=env, capture_output=True, text=True, check=True,
            )
            self.assertIn("ast.parse=OK", r_se.stdout)
            self.assertIn('"<html><main>{body}</main></html>"', (ws / "mylib" / "templates.py").read_text())

            r_pf = subprocess.run(
                [sys.executable, str(preflight_py), '"--no-clean"'],
                cwd=ws, env=env, capture_output=True, text=True, check=True,
            )
            self.assertIn("PREFLIGHT PASS", r_pf.stdout)

    def test_compare_slots_union_and_discordance(self) -> None:
        import compare_slots as cs  # noqa: E402

        s1 = {
            "t1": {"id": "t1", "bucket": "single_file_named", "resolved": True, "patch_chars": 200, "duration_seconds": 120.0},
            "t2": {"id": "t2", "bucket": "single_file_unnamed", "resolved": True, "patch_chars": 300, "duration_seconds": 180.0},
            "t3": {"id": "t3", "bucket": "multi_file_complex", "resolved": False, "patch_chars": 0, "duration_seconds": 350.0},
            "t4": {"id": "t4", "bucket": "multi_file_complex", "resolved": False, "patch_chars": 100, "duration_seconds": 350.0},
        }
        s2 = {
            "t1": {"id": "t1", "bucket": "single_file_named", "resolved": True, "patch_chars": 210, "duration_seconds": 130.0},
            "t2": {"id": "t2", "bucket": "single_file_unnamed", "resolved": False, "patch_chars": 100, "duration_seconds": 250.0},
            "t3": {"id": "t3", "bucket": "multi_file_complex", "resolved": True, "patch_chars": 500, "duration_seconds": 290.0},
            "t4": {"id": "t4", "bucket": "multi_file_complex", "resolved": False, "patch_chars": 0, "duration_seconds": 360.0},
        }
        rep = cs.compare_slots(s1, s2, n_private=58, n_trials=2000, seed=42)
        self.assertEqual(rep["common_tasks"], 4)
        self.assertEqual(rep["slot1_resolved"], 2)
        self.assertEqual(rep["slot2_resolved"], 2)
        self.assertEqual(rep["union_resolved"], 3)
        self.assertEqual(rep["both_pass"], ["t1"])
        self.assertEqual(rep["only_slot1"], ["t2"])
        self.assertEqual(rep["only_slot2"], ["t3"])
        self.assertEqual(rep["discordant_count"], 2)
        self.assertGreater(rep["expected_private_max_of_2"], rep["expected_private_slot1"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

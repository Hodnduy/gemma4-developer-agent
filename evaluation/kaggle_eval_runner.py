#!/usr/bin/env python3
"""Reusable Kaggle evaluation runner for the Gemma 4 Developer Agent dev suite."""

from __future__ import annotations

import asyncio
import concurrent.futures
import json
import os
import re
import shutil
import subprocess
import time
import urllib.request
from collections import defaultdict
from pathlib import Path
from typing import Any

import yaml

ALLOWED_MODEL_NAMES = frozenset({
    "gemma-4-31b-it-qat-w4a16-ct",
    "gemma-4-12b-it-qat-w4a16-ct",
    "gemma-4-e4b-it-qat-w4a16-ct",
    "gemma-4-e2b-it-qat-w4a16-ct",
})

MODEL_VLLM_EXTRA_ARGS = {
    "gemma-4-12b-it-qat-w4a16-ct": (
        "--hf-overrides",
        '{"architectures": ["Gemma4ForCausalLM"], "model_type": "gemma4"}',
    ),
}

_SAFE_PATH_COMPONENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def run_sync(coro_or_fn: Any, *args: Any, **kwargs: Any) -> Any:
    """Run an async coroutine synchronously inside a notebook or script."""
    if callable(coro_or_fn) and not asyncio.iscoroutine(coro_or_fn):
        fn = lambda: coro_or_fn(*args, **kwargs)
    else:
        fn = lambda: coro_or_fn
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    if loop is not None and loop.is_running():
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(lambda: asyncio.run(fn())).result()
    return asyncio.run(fn())


RUN_MODE_FILES: dict[str, str] = {
    "smoke": "dev_suite_4_ids.txt",
    "smoke_4": "dev_suite_4_ids.txt",
    "4": "dev_suite_4_ids.txt",
    "fast": "dev_suite_8_ids.txt",
    "fast_8": "dev_suite_8_ids.txt",
    "8": "dev_suite_8_ids.txt",
    "dev": "dev_suite_16_ids.txt",
    "dev_16": "dev_suite_16_ids.txt",
    "16": "dev_suite_16_ids.txt",
    "full": "dev_suite_32_ids.txt",
    "full_32": "dev_suite_32_ids.txt",
    "32": "dev_suite_32_ids.txt",
}


def load_suite_metadata(suite_json_path: Path) -> dict[str, dict[str, Any]]:
    """Load task bucket/repo metadata from a suite JSON file (e.g. dev_suite_16.json or dev_suite_32.json)."""
    payload = json.loads(suite_json_path.read_text(encoding="utf-8"))
    return {item["instance_id"]: item for item in payload.get("tasks", [])}


def load_suite_ids(ids_path: Path) -> list[str]:
    """Load ordered instance_ids from a text file (ignoring comments/blanks)."""
    ids: list[str] = []
    for line in ids_path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            ids.append(stripped)
    return ids


def resolve_eval_selection(
    eval_dir: Path | None = None,
    *,
    run_mode: str | None = None,
    suite_ids_path: Path | None = None,
    suite_json_path: Path | None = None,
    task_ids: list[str] | str | None = None,
    buckets: list[str] | str | None = None,
    per_bucket: int | None = None,
    task_limit: int | None = None,
) -> tuple[list[str], dict[str, dict[str, Any]]]:
    """Resolve ordered instance_ids and full metadata for quick or full benchmark runs."""
    base_dir = (
        eval_dir
        or (suite_json_path.parent if suite_json_path else None)
        or (suite_ids_path.parent if suite_ids_path else None)
        or Path(__file__).resolve().parent
    )

    meta: dict[str, dict[str, Any]] = {}
    for fname in ("dev_suite_16.json", "dev_suite_32.json"):
        cand = base_dir / fname
        if cand.is_file():
            meta.update(load_suite_metadata(cand))
    if suite_json_path is not None and suite_json_path.is_file():
        meta.update(load_suite_metadata(suite_json_path))

    if task_ids is not None:
        raw_ids = task_ids.split(",") if isinstance(task_ids, str) else list(task_ids)
        selected = [tid.strip() for tid in raw_ids if tid and tid.strip()]
    elif run_mode is not None:
        key = run_mode.strip().lower()
        if key not in RUN_MODE_FILES:
            raise ValueError(
                f"Unknown run_mode={run_mode!r}. Expected one of: {sorted(RUN_MODE_FILES.keys())}"
            )
        mode_path = base_dir / RUN_MODE_FILES[key]
        selected = load_suite_ids(mode_path)
    elif suite_ids_path is not None and suite_ids_path.is_file():
        selected = load_suite_ids(suite_ids_path)
    else:
        fallback_ids = base_dir / "dev_suite_16_ids.txt"
        selected = load_suite_ids(fallback_ids) if fallback_ids.is_file() else list(meta.keys())

    if buckets is not None:
        raw_buckets = buckets.split(",") if isinstance(buckets, str) else list(buckets)
        allowed_buckets = {b.strip() for b in raw_buckets if b and b.strip()}
        selected = [tid for tid in selected if meta.get(tid, {}).get("bucket") in allowed_buckets]

    if per_bucket is not None and per_bucket > 0:
        counts: dict[str, int] = defaultdict(int)
        sliced: list[str] = []
        for tid in selected:
            b = meta.get(tid, {}).get("bucket", "unspecified")
            if counts[b] < per_bucket:
                counts[b] += 1
                sliced.append(tid)
        selected = sliced

    if task_limit is not None:
        selected = selected[:task_limit]

    return selected, meta


def read_eval_config_section(agent_dir: Path) -> dict[str, Any]:
    """Read eval_config.yaml or eval_config.yml defaults matching inference.py."""
    eval_file = next(
        (p for name in ("eval_config.yaml", "eval_config.yml") if (p := agent_dir / name).is_file()),
        None,
    )
    raw = yaml.safe_load(eval_file.read_text(encoding="utf-8")) or {} if eval_file else {}
    section = raw.get("evaluation", raw)
    turns_raw = section.get("max_turns", section.get("max_llm_calls"))
    return {
        "timeout_seconds": int(section.get("timeout_seconds", 300)),
        "verification_timeout_seconds": int(section.get("verification_timeout_seconds", 300)),
        "max_tool_calls": int(section.get("max_tool_calls", 100)),
        "max_time_minutes": float(section.get("max_time_minutes", 60.0)),
        "max_turns": int(turns_raw) if turns_raw is not None else None,
    }


def compute_vllm_runtime_profile(gpu_count: int) -> dict[str, int]:
    """Choose safe vLLM tensor parallelism & context length by available GPUs."""
    if gpu_count >= 4:
        return {"tp_size": 4, "max_model_len": 32768, "token_threshold": 14336}
    if gpu_count >= 2:
        return {"tp_size": 2, "max_model_len": 16384, "token_threshold": 11500}
    return {"tp_size": 1, "max_model_len": 16384, "token_threshold": 11500}


def summarize_results(
    records: list[dict[str, Any]],
    suite_meta: dict[str, dict[str, Any]] | None = None,
    *,
    estimated_total_test_tasks: int = 120,
    estimated_setup_seconds_per_task: float = 35.0,
) -> dict[str, Any]:
    """Aggregate pass rate, per-bucket/per-repo metrics, and 12h wall-clock projection."""
    total = len(records)
    resolved_count = sum(1 for r in records if r.get("resolved"))
    non_empty_patches = sum(1 for r in records if int(r.get("patch_chars", 0)) > 0)
    durations = [float(r.get("duration_seconds", 0.0)) for r in records]
    tool_calls = [int(r.get("tool_calls", 0)) for r in records]

    by_bucket: dict[str, dict[str, Any]] = defaultdict(lambda: {"total": 0, "resolved": 0, "durations": []})
    by_repo: dict[str, dict[str, Any]] = defaultdict(lambda: {"total": 0, "resolved": 0, "durations": []})

    for r in records:
        tid = r["id"]
        repo = r.get("repo") or (suite_meta.get(tid, {}).get("repo") if suite_meta else "unknown")
        bucket = r.get("bucket") or (suite_meta.get(tid, {}).get("bucket") if suite_meta else "unspecified")
        for group_map, key in ((by_bucket, bucket), (by_repo, repo)):
            group_map[key]["total"] += 1
            if r.get("resolved"):
                group_map[key]["resolved"] += 1
            group_map[key]["durations"].append(float(r.get("duration_seconds", 0.0)))

    def _finalize_groups(groups: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for k, v in sorted(groups.items()):
            cnt = v["total"]
            out[k] = {
                "resolved": v["resolved"],
                "total": cnt,
                "rate": round(v["resolved"] / cnt, 4) if cnt else 0.0,
                "avg_duration_s": round(sum(v["durations"]) / cnt, 1) if cnt else 0.0,
            }
        return out

    avg_dur = (sum(durations) / total) if total else 0.0
    projected_minutes = (
        (avg_dur + estimated_setup_seconds_per_task) * estimated_total_test_tasks / 60.0 + 15.0
        if total
        else 0.0
    )

    return {
        "total_tasks": total,
        "resolved": resolved_count,
        "resolution_rate": round(resolved_count / total, 4) if total else 0.0,
        "non_empty_patches": non_empty_patches,
        "avg_tool_calls": round(sum(tool_calls) / total, 2) if total else 0.0,
        "avg_duration_seconds": round(avg_dur, 1),
        "max_duration_seconds": round(max(durations), 1) if durations else 0.0,
        "projected_120_tasks_minutes_incl_setup": round(projected_minutes, 1),
        "fits_within_12h_budget": projected_minutes <= 720.0,
        "by_bucket": _finalize_groups(by_bucket),
        "by_repo": _finalize_groups(by_repo),
        "tasks": records,
    }


def _is_vllm_healthy(url: str = "http://127.0.0.1:8000/v1/models", timeout: int = 5) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return resp.status == 200
    except Exception:
        return False


def stage_submission_dir(
    src_submission_dir: Path,
    dest_dir: Path,
    *,
    sampling_override: Path | None = None,
) -> Path:
    """Copy submission directory cleanly to writable working path and optionally override sampling."""
    if dest_dir.exists():
        shutil.rmtree(dest_dir)
    shutil.copytree(
        src_submission_dir,
        dest_dir,
        ignore=shutil.ignore_patterns(".DS_Store", "._*", "__pycache__", "*.pyc"),
    )
    if sampling_override is not None:
        target = dest_dir / "configs" / "sampling.yaml"
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(sampling_override, target)
    return dest_dir


def run_kaggle_dev_eval(
    *,
    agent_dir: Path,
    data_dir: Path = Path("/kaggle/input/competitions/gemma-4-developer-agent"),
    results_dir: Path = Path("/kaggle/working/results"),
    eval_dir: Path | None = None,
    run_mode: str | None = None,
    suite_ids_path: Path | None = None,
    suite_json_path: Path | None = None,
    task_ids: list[str] | None = None,
    buckets: list[str] | None = None,
    per_bucket: int | None = None,
    task_limit: int | None = None,
    sandbox: str = "subprocess",
    verbose: bool = True,
) -> dict[str, Any]:
    """Validate submission, start vLLM, run dev tasks, and write summary report."""
    import litellm
    import torch
    from adk_submission import VllmConfig, VllmServer, discover_adapters, validate_directory
    from adk_submission.discovery import discover_declared_models
    from google.adk.agents.context_cache_config import ContextCacheConfig
    from google.adk.apps._configs import EventsCompactionConfig
    from swegemma.config import ALLOWED_ADAPTER_EXTENSIONS, EvalConfig, build_submission_limits
    from swegemma.evaluate import Evaluator
    from swegemma.models import load_tasks

    litellm.drop_params = True
    os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
    os.environ["VLLM_WORKER_MULTIPROC_METHOD"] = "spawn"

    limits, gen_constraints = build_submission_limits()
    validate_directory(agent_dir, limits=limits)

    declared_models = discover_declared_models(agent_dir)
    assert len(declared_models) == 1, f"Expected 1 declared model, got: {sorted(declared_models)}"
    declared_model = next(iter(declared_models))
    assert declared_model in ALLOWED_MODEL_NAMES, f"Unsupported model: {declared_model!r}"

    model_path = Path(f"/kaggle/input/models/google/gemma-4/other/{declared_model}/2")
    assert model_path.exists(), f"Model weights not found at {model_path}"

    adapters = discover_adapters(str(agent_dir), adapter_extensions=ALLOWED_ADAPTER_EXTENSIONS)
    adapter_map = getattr(adapters, "adapters", None) or {}
    for adapter_name in adapter_map:
        assert _SAFE_PATH_COMPONENT.fullmatch(adapter_name), f"Unsafe adapter name: {adapter_name!r}"
    detected_ranks = [
        r for info in adapter_map.values() if (r := getattr(info, "rank", None)) is not None and r > 0
    ]

    gpu_count = torch.cuda.device_count() if torch.cuda.is_available() else 1
    profile = compute_vllm_runtime_profile(gpu_count)

    if _is_vllm_healthy():
        subprocess.run(["pkill", "-9", "-f", "vllm"], check=False)
        time.sleep(2)

    vllm_cfg = VllmConfig(
        model=str(model_path),
        port=8000,
        host="127.0.0.1",
        tool_call_parser="gemma4",
        reasoning_parser="gemma4",
        max_model_len=profile["max_model_len"],
        dtype="bfloat16" if (torch.cuda.is_available() and torch.cuda.is_bf16_supported()) else "auto",
        gpu_memory_utilization=0.88 if gpu_count >= 4 else 0.85,
        enable_auto_tool_choice=True,
        enable_lora=bool(adapter_map),
        max_loras=max(1, len(adapter_map)),
        max_lora_rank=max(detected_ranks) if detected_ranks else 128,
        scheduler_reserve_full_isl=False,
        tensor_parallel_size=profile["tp_size"],
        startup_timeout=1200,
        extra_args=MODEL_VLLM_EXTRA_ARGS.get(declared_model, ()),
    )

    server_instance = VllmServer(vllm_cfg, adapter_manifest=adapters)

    try:
        server_instance.start()
        models = server_instance.create_model_registry(
            aliases=[declared_model],
            model_prefix="openai/",
            api_key=os.environ.get("LOCAL_API_KEY", "EMPTY"),
        )

        tasks_path = data_dir / "tasks.jsonl"
        all_tasks = load_tasks(tasks_path)
        task_by_id = {t.instance_id: t for t in all_tasks}

        if any(x is not None for x in (run_mode, suite_ids_path, suite_json_path, task_ids, buckets, per_bucket)):
            selected_ids, suite_meta = resolve_eval_selection(
                eval_dir=eval_dir,
                run_mode=run_mode,
                suite_ids_path=suite_ids_path,
                suite_json_path=suite_json_path,
                task_ids=task_ids,
                buckets=buckets,
                per_bucket=per_bucket,
                task_limit=task_limit,
            )
            selected_tasks = [task_by_id[tid] for tid in selected_ids if tid in task_by_id]
        else:
            suite_meta = {}
            selected_tasks = all_tasks[:task_limit] if task_limit is not None else all_tasks

        eval_budget = read_eval_config_section(agent_dir)
        eval_config = EvalConfig(
            tasks_path=tasks_path,
            snapshots_dir=data_dir / "snapshots",
            results_dir=results_dir,
            submission_dir=agent_dir,
            models=models,
            sandbox=sandbox,
            timeout_seconds=eval_budget["timeout_seconds"],
            verification_timeout_seconds=eval_budget["verification_timeout_seconds"],
            max_time_minutes=eval_budget["max_time_minutes"],
            max_tool_calls=eval_budget["max_tool_calls"],
            max_turns=eval_budget["max_turns"],
            limits=limits,
            generation_constraints=gen_constraints,
            adapter_manifest=adapters,
            context_cache_config=ContextCacheConfig(min_tokens=2048, ttl_seconds=1800, cache_intervals=10),
            events_compaction_config=EventsCompactionConfig(
                compaction_interval=15 if gpu_count >= 4 else 10,
                overlap_size=2,
                token_threshold=profile["token_threshold"],
                event_retention_size=5 if gpu_count >= 4 else 8,
            ),
            graph_dir=str(data_dir / "graphs"),
            embeddings_dir=str(data_dir / "embeddings"),
            wheels_dir=data_dir / "wheels",
            verbose=verbose,
        )

        evaluator = Evaluator(eval_config)
        results_dir.mkdir(parents=True, exist_ok=True)
        patches_dir = results_dir / "patches"
        test_out_dir = results_dir / "test_outputs"
        patches_dir.mkdir(parents=True, exist_ok=True)
        test_out_dir.mkdir(parents=True, exist_ok=True)

        records: list[dict[str, Any]] = []
        for idx, task in enumerate(selected_tasks, start=1):
            print(f"[{idx}/{len(selected_tasks)}] Evaluating {task.instance_id} ({task.repo})...")
            res = run_sync(
                evaluator.evaluate_task,
                task=task,
                task_index=idx,
                total_tasks=len(selected_tasks),
            )
            patch_text = (res.agent_patch or "").strip()
            (patches_dir / f"{task.instance_id}.patch").write_text(patch_text, encoding="utf-8")
            (test_out_dir / f"{task.instance_id}.log").write_text(res.test_output or "", encoding="utf-8")

            rec = {
                "id": task.instance_id,
                "repo": task.repo,
                "bucket": suite_meta.get(task.instance_id, {}).get("bucket", "unspecified"),
                "resolved": bool(res.resolved),
                "test_exit_code": res.test_exit_code,
                "patch_chars": len(patch_text),
                "tool_calls": res.tool_calls,
                "duration_seconds": round(float(res.duration_seconds), 2),
            }
            records.append(rec)
            print(
                f"  -> resolved={rec['resolved']} | exit={rec['test_exit_code']} | "
                f"calls={rec['tool_calls']}/{eval_budget['max_tool_calls']} | "
                f"patch={rec['patch_chars']}B | {rec['duration_seconds']}s"
            )

            summary = summarize_results(records, suite_meta)
            (results_dir / "suite_summary.json").write_text(
                json.dumps(summary, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )

        return summarize_results(records, suite_meta)
    finally:
        server_instance.stop()

# Autonomous SWE Coding Agent — Google Gemma 4 Developer Agent Competition

> **TL;DR:** Designed and iterated a declarative single-agent software engineering system on **`gemma-4-31b-it-qat-w4a16-ct`** (**Google ADK** + **vLLM**) to autonomously diagnose and patch real-world Python repository issues under strict offline hardware and time budgets (**4× NVIDIA L4**, 32k context, 12h cap across ~120 hidden tasks).
>
> Our final **Clean-5-Tools** architecture (`submission/`, `final A`) achieved **0.18 on the Kaggle Private Leaderboard** (**Silver-medal / Top ~4.2% score tier**, Ranks `#44–#305` out of **7,238 teams**), with `final B` (`temperature=0.4`) achieving **0.17 Private LB** (Bronze/Silver score tier). Due to extreme Public-to-Private leaderboard shake-up, our two selected submissions scored **0.15** and **0.13** officially.

---

## 🏆 Results & Verified Private Leaderboard Proof

Every submission ran end-to-end across **~120 hidden private-repository tasks** (~58 Public + ~58–62 Private) in a single 12-hour offline Docker + 4×L4 vLLM session (no post-deadline re-run).

| Submission | Architecture & Key Config | Public LB (58 tasks) | **Private LB (~60 tasks)** | Selected? | Key Takeaway |
| :--- | :--- | :---: | :---: | :---: | :--- |
| **`final A` (`submission/`)** | **Clean-5-Tools** (no `write_file`, no `skills`, no graph) · `tb=4096`, `max_out=8192`, `temp=0.2` · `40c / 6.5m / 120s / 80t` | `0.15` | **`0.18`** *(Silver tier, #44–#305 / 7,238)* | No | **Best overall generalization** (`0.165` avg across ~120 tasks); zero hangs/schema loops |
| **`final B`** | Same **Clean-5-Tools** · `temp=0.4` · `40c / 6.5m / 120s / 80t` | `0.12` | **`0.17`** *(Bronze/Silver tier)* | No | Confirmed `temp=0.4` resilience on unseen private repos despite noisy Public draw |
| **`final C v2`** | 6-Tools (+`write_file`) · `temp=0.2` · tightened to `30c / 6.0m / 90s` | `0.15` | `0.15` | **Yes** | Safer runtime, but cutting `40 -> 30` calls & re-adding `write_file` hurt hard Private tasks |
| **`final C`** | 6-Tools (+`write_file`) · `temp=0.2` · `40c / 7.5m / 180s` | *Timeout* | *Timeout* | — | Empirically mapped the 12h wall-clock ceiling (`6.5m / 120s` fits; `7.5m / 180s` exceeds 12h) |
| **`v0.17` baseline** | 6-Tools + optional `skills` · `tb=768`, `max_out=4096` · `40c / 6.5m / 90s` | `0.17` | `0.13` | **Yes** | Shallow thinking (`tb=768`) generalized worse on unfamiliar Private repositories |

![Kaggle My Submissions Proof showing Private 0.18 (final A), 0.17 (final B), and 0.15 (final C v2)](./proof.png)

> [!NOTE]
> **Context on Leaderboard Variance & Selection:** Across all **7,238 teams**, the preliminary Private LB cutoffs sat at **Gold `0.20`** (`#24`), **Silver `0.17–0.18`** (`#44–#361`), and **Bronze `0.17`** (`#723`), with legitimate top agents maxing out at `0.22` (`#2–#4`). Public-to-Private rank correlation for Public `>= 0.20` was only `0.11` (22 teams at Public `0.24–0.25` dropped to a median Private rank of `#2,132`). While Public-LB noise led us to select `final C v2` + `v0.17` (`0.15` official) instead of `final A` + `final B`, **both Clean-5-Tools runs (`0.18` and `0.17`) decisively outperformed every other architecture on the unseen Private split**.

---

## 🏗️ Final Architecture (`submission/` — `final A`, 0.18 Private LB)

The production submission in [`submission/`](./submission/) is a minimal, declarative **Google ADK** single-agent package (**4 files, ~7.3 KB total**) compiled safely by `adk-submission` with zero custom skill scripts, zero graph tools, and zero sub-agent handoff overhead.

```mermaid
flowchart LR
    subgraph Sub["submission/ (Declarative ADK Bundle — 4 Files)"]
        A["agent.yaml<br/>(gemma-4-31b-it-qat-w4a16-ct)"]
        S["configs/sampling.yaml<br/>(temp=0.2, tb=4096, out=8192)"]
        E["eval_config.yaml<br/>(40 calls, 6.5m, 120s, 80 turns)"]
        P["prompts/system.md<br/>(Pinned Spec + Anti-Compaction)"]
    end

    subgraph Runtime["4x L4 vLLM Server (32k Context, Compaction @ 14,336)"]
        LLM["Gemma 4 31B W4A16<br/>(include_thoughts=true)"]
    end

    subgraph Sandbox["Offline Docker Sandbox (/workspace)"]
        T["5 Native Tools:<br/>run_command | read_file | edit_file<br/>get_status (free) | submit_patch (free)"]
        V["Hermetic Pytest & Unified Git Diff"]
    end

    A --> S & E & P
    Sub --> LLM
    LLM <-->|"Batched git grep / sed slices<br/>One-Strike heredoc fallback"| T
    T --> V
```

### Key Production Parameters

| File | Settings | Rationale |
| :--- | :--- | :--- |
| [`submission/agent.yaml`](./submission/agent.yaml) | **5 core tools**: `run_command`, `read_file`, `edit_file`, `get_status`, `submit_patch` | Removes `write_file` (84% error rate), 3 graph tools (empty hits), and `skills` (vLLM parser hang) |
| [`submission/configs/sampling.yaml`](./submission/configs/sampling.yaml) | `temperature: 0.2`, `top_p: 0.95`, `thinking_budget: 4096`, `max_output_tokens: 8192`, `include_thoughts: true` | Maximizes deep root-cause reasoning on unseen private repos while keeping `14,336 + 8,192 <= 32,768` headroom (zero `MAX_TOKENS` truncations) |
| [`submission/eval_config.yaml`](./submission/eval_config.yaml) | `max_tool_calls: 40`, `max_time_minutes: 6.5`, `timeout_seconds: 120`, `max_turns: 80` | Covers 94% of resolved local call budgets and 100% of durations while fitting cleanly inside the 12h Kaggle cap |
| [`submission/prompts/system.md`](./submission/prompts/system.md) | 5,460 chars (50 lines), verbatim `{problem_description}` + `{hints?}` pinned at bottom | Survives ADK context compaction; enforces edit-by-Call-10, `sed`-batched slicing, and single-word `Done` exit |

---

## 🔬 Systematic Ablations: Why Simple Beat Complex

Before converging on **Clean-5-Tools**, we benchmarked four major agentic paradigms across **100+ local ATIF execution traces** (`dev_suite_16`, `dev_suite_32`, `fast_8`) and live Kaggle submissions:

| Paradigm Explored | Local / LB Outcome | Root Cause of Failure Under 32k Context & 12h Cap |
| :--- | :--- | :--- |
| **AST Code-Graph & Semantic Retrieval** | `0/6` local (`agentGraph`) · `0.00` LB | Semantic lookup frequently returned empty results; extra graph outputs accelerated ADK compaction (`14,336` tokens) and delayed first edits. |
| **Multi-Agent (`SequentialAgent` / Analyzer)** | `4/16` local (`6` empty patches) | Context loss across agent transfers and duplicated exploration consumed budget before writing source code. |
| **PEFT LoRA Fine-Tuning** ([notebook](./gemma-4-developer-agent_withLORA.ipynb)) | `11/32` vs `14/32` base | SFT trajectories caused thinking collapse (`thoughts=0`) and repetitive tool loops under quantized W4A16 serving. |
| **Custom ADK Skills (`run_skill_script`)** | `0.01` LB (`1/58`) | Triggered a fatal `vllm 0.19.1` `_parse_gemma4_array` infinite loop on unquoted `]` in array arguments (`args: list[str]`), freezing the inference server mid-run. |
| **Clean-5-Tools Single Agent (`submission/`)** | **`4/8` (`fast_8`, 224.2s avg)** · **`0.18` Private LB** | Zero vLLM freezes, zero `FileWriteError`, zero `MAX_TOKENS`, fastest mean task duration across all suites (projected `533m / 720m`). |

---

## 🛠️ Root-Cause Debugging from 100+ Execution Traces

Quantitative auditing of ATIF JSON trajectories uncovered five concrete serving and harness bottlenecks that drove the final design:

1. **Eliminated `write_file` Path-Traversal & Schema Loops (`43/51` calls failed):** Across 96 historical traces, **84.3% (`43/51`)** of `write_file` invocations threw `FileWriteError` attempting to write scratch scripts to `/tmp/`, another `7.8%` illegally edited `tests/`, and `5.9%` dropped required `filepath` parameters — while **0/33 resolved tasks** ever needed `write_file`. Dropping `write_file` and using `run_command` heredocs (`cat << 'EOF'`) for new files reduced `write_file` errors to **0** (with **0 malformed keys** on `run_command` across all traces).
2. **Mitigated vLLM `read_file` Key-Quoting Bug (`start_line"`):** When Gemma 4 passed `start_line`/`end_line`, vLLM's `gemma4` tool parser occasionally emitted malformed keys like `'start_line"'`, causing `read_file` to silently return `status: ok` with lines `1–150` and trigger cascading in-context retries (up to 22 reads and 2× compaction in a single task). Instructing batched `nl -ba <file> | sed -n 'START,ENDp'` via `run_command` for files `>150` lines reduced `read_file` anomalies to **`0/8` tasks** on `fast_8`.
3. **One-Strike `edit_file` Recovery:** Double-JSON-encoded tool outputs (`\0`, `"""`) and colon-splitting on Python type annotations (`mandatory input parameters are not present`) caused up to 15× retry loops. Enforcing a strict One-Strike fallback to quoted Python heredocs (`python3 - << 'EOF'` asserting exact single-match before writing) cut edit schema errors sharply (`7/8` tasks on `fast_8` had **0 schema errors**).
4. **Compaction-Resistant Prompting & Time-to-First-Edit:** Across all 96 local traces, passing runs landed their first edit **~80–90 seconds earlier** and issued **half as many reads** as failing runs. Pinning `{problem_description}` + `{hints?}` at the end of `system.md`, making pre-edit repro scripts optional, and capping exploration at Call 20 / 4.0m lowered mean `fast_8` duration to **224.2s/task** (fastest across all experiments).
5. **Strict Static Packaging & Validation ([`scripts/build_submission.py`](./scripts/build_submission.py)):** Built a pre-submit validator checking ADK `!include` resolution, allowed extensions, unescaped `{var}` template hazards, repo-name leak prevention, and 12h budget safety before zipping.

---

## 📁 Repository Structure

```text
├── submission/                         # Final Plan A agent (0.18 Private LB — Clean-5-Tools)
│   ├── agent.yaml                      # Root ADK declarative agent (5 native tools)
│   ├── configs/sampling.yaml           # Production 4x L4 sampling (temp=0.2, tb=4096, out=8192)
│   ├── eval_config.yaml                # 12h-calibrated budgets (40c, 6.5m, 120s, 80t)
│   └── prompts/system.md               # Compaction-proof workflow & pinned specification
├── evaluation/                         # Local benchmark harness, suites & slot comparison
│   ├── kaggle_eval_runner.py           # Interactive Kaggle / subprocess evaluation runner
│   ├── dev_suite_{4,8,16,32}*.{json,txt} # Stratified subprocess-clean dev suites
│   ├── compare_slots.py                # Monte Carlo Slot #1 vs Slot #2 Private LB estimator
│   ├── profiles/                       # 2x-GPU dev & A/B sampling override profiles
│   └── verify_phase0.py                # Unit tests for submission contract & packaging
├── scripts/
│   └── build_submission.py             # Static validator & clean submission.zip packager
├── gemma-4-developer-agent.ipynb       # End-to-end Kaggle inference & evaluation notebook
├── gemma-4-developer-agent_withLORA.ipynb # LoRA fine-tuning & ablation experiment notebook
├── HARNESS_README.md                   # Complete technical reference for swegemma & ADK
├── proof.png                           # Verified Kaggle Private & Public LB screenshot
└── pyproject.toml                      # Python environment & project metadata
```

---

## 🚀 Quickstart: Validate & Package

Validate [`submission/`](./submission/) statically and package a clean competition-ready `submission.zip` (with `agent.yaml` at archive root and zero OS metadata):

```bash
# Static validation only (checks YAML schema, !include paths, ADK placeholders, extensions)
python3 scripts/build_submission.py -s submission --check-only

# Build verified submission.zip
python3 scripts/build_submission.py -s submission -o submission.zip
```

For full harness internals (`swegemma`, `adk-submission`, two-container verification lifecycle, and tool JSON schemas), see [`HARNESS_README.md`](./HARNESS_README.md).

---

## 💡 Key Lessons Learned

1. **Harness & Parser Hygiene > Architectural Complexity:** Under a 32k context window with fixed compaction and strict wall-clock limits, eliminating tool-parser failure modes and context bloat yielded far higher gains than Graph-RAG, Multi-Agent orchestration, or small-scale LoRA fine-tuning.
2. **Audit Full Trajectories, Not Just Scalar Scores:** Inspecting raw ATIF tool-call traces immediately surfaced non-obvious bugs (`start_line"` silent resets, `write_file` path errors, `missing params` colon splits) that aggregate pass/fail metrics hid.
3. **Never Overfit Final Selection to High-Variance Public Splits:** With only 58 Public tasks (`SD ≈ 1.5–1.8` tasks/draw), trusting architectural fundamentals and full trace diagnostics over a single noisy Public draw (`0.15` vs `0.17`) is critical when selecting final submissions.

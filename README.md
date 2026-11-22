# Google - The Gemma 4 Developer Agent Competition

A competitive autonomous software engineering agent built with Google ADK and Gemma 4 models to independently navigate codebases, diagnose issues, and draft bug-fixing patches on SWE-Bench style benchmarks.

---

## 📌 Executive Summary & Key Highlights

- **Objective:** Build an autonomous SWE agent using post-trained / LoRA fine-tuned **Gemma 4** models that operates on real codebases to resolve GitHub issues.
- **Evaluation Metric:** PASS/FAIL resolution rate (similar to [SWE-Bench](https://www.swebench.com/SWE-bench/)). Patches are applied to target repositories and evaluated against test suites (`pytest`).
- **Compute Environment:** 4x NVIDIA L4 GPUs (96 GB VRAM total), hermetic offline execution (No Internet).
- **Time Limits:** Total budget of **12 hours** to submit patches for all benchmark tasks (inclusive of sandbox setup, excluding verification).
- **Architecture:** Built on top of **Google ADK (Agent Development Kit)** and evaluated via the `swegemma` harness (`adk-submission` + `adk-eval-core`).

---

## 📊 Dataset & Benchmark Details

The benchmark evaluates agents on solving real-world Python bug fixes and feature requests. To assist in large repository navigation and semantic retrieval without internet access, rich AST code graphs and pre-computed embeddings are provided.

### Dataset Overview & Splits
- **Public Dev / Training Set:** **129 tasks** across 4 major open-source Python repositories:
  - `fastapi/fastapi`
  - `encode/httpx`
  - `psf/requests`
  - `Textualize/rich`
- **Hidden Test Set:** ~**120 tasks** (evenly split between Public and Private Leaderboard), curated from a set of private repositories.
- **Verification Pipeline:**
  - *Fail-to-Pass:* Baseline reproducer (`test_patch`) on `base_commit` must fail.
  - *Pass-to-Pass:* Solution (`patch`) + `test_patch` must pass all test suites.
  - *Frontier Model Solvability:* Verified that a frontier model can solve or come within 1 test case of solving each task.

### Dataset Assets & Schema

| Asset / File | Description & Schema |
| :--- | :--- |
| **`tasks.jsonl`** | 129 development tasks. Each JSON record contains:<br>• `instance_id`: Unique ID (e.g. `fastapi_11194`, `rich_3454`).<br>• `repo`: Source repository (`owner/repo`).<br>• `base_commit`: 40-char commit SHA before the fix.<br>• `problem_statement`: Bug report / issue description provided as agent prompt.<br>• `hints_text`: Maintainer comments / discussions (optional).<br>• `patch`: Reference unified git diff fix (omitted in test set).<br>• `test_patch`: Verification test diff executed during Phase 2 grading.<br>• `created_at`: ISO-8601 timestamp. |
| **`snapshots/`** | 129 tarballs (`<instance_id>.tgz`) containing full git working trees frozen at `base_commit` with forward history stripped. |
| **`graphs/`** | 256 JSON AST call/dependency graphs (129 `<instance_id>.json` + 127 `<repo>_<commit>.json`).<br>Powers `get_code_neighbors` & `get_code_subgraph`:<br>• `nodes`: List of symbols with `id`, `name`, and full source `text`.<br>• `edges`: Directed relationships (`source`, `target`, `type="calls"`, `key`). |
| **`embeddings/`** | 256 compressed `.npz` archives with 256-dim float32 vectors (`embedding_[0-255]`) per AST symbol. Powers `search_similar_code`. |
| **`wheels/`** | 124 offline Python wheels mounted at `/wheels/` for internet-free editable dependency installation. |
| **`docker/`** | Sandbox build files (`Dockerfile.sandbox`, `Dockerfile.public`) with Python 3.13 and compatibility shims (`imp.py`, `telnetlib.py`). |
| **`sandbox/setup.py`** | Container init script: resolves offline wheels, runs `pip install --no-index --find-links=/wheels -e .`, and commits a clean baseline Git commit. |
| **`submission.parquet`** | Evaluation output: `id` (matches `instance_id`) and `prediction` (unified git diff or `NO_PATCH`). |

---

## 🔒 Hidden Test Set & Private Evaluation Mechanics

Summary of official competition pages and Kaggle Staff / Host clarifications from the competition discussion board (verified as of November 2026).

### Execution & Final Scoring Lifecycle (No Post-Deadline Re-run)
- **Public & Private Run Together at Submission Time:** Every submission is evaluated on **all ~120 hidden tasks (both public and private splits) in the same 12-hour run** — inclusive of vLLM server startup and sandbox setup, excluding patch verification time ([Ryan Holbrook, #745805](https://www.kaggle.com/competitions/gemma-4-developer-agent/discussion/745805)).
- **No Separate Re-run After Deadline:** Hosts intentionally evaluate the full test set on every submission so that any submission receiving a Public LB score is guaranteed to have completed cleanly on the Private split too, avoiding silent private-only crashes after deadline ([Ryan Holbrook, #746008](https://www.kaggle.com/competitions/gemma-4-developer-agent/discussion/746008)).
- **Final Selection & Tie-Breaking:** After the Final Submission Deadline (December 2, 2026), Kaggle unlocks the pre-computed Private LB scores and takes the **better of up to 2 selected Final Submissions** ([Elan Markowitz, #752220](https://www.kaggle.com/competitions/gemma-4-developer-agent/discussion/752220)). Ties are broken by **earlier submission timestamp** ([Ryan Holbrook, #760126](https://www.kaggle.com/competitions/gemma-4-developer-agent/discussion/760126)). The same private scoring and tie-breaking rules apply to the **$10,000 Small Model Bonus** (Gemma E2B / E4B) ([Elan Markowitz, #751104](https://www.kaggle.com/competitions/gemma-4-developer-agent/discussion/751104)).
- **Single-Run Variance (No Deterministic / Multi-Run Averaging):** Each submission is scored from a single execution; hosts noted deterministic inference would not eliminate score variance across near-identical submissions ([Ryan Holbrook, #760126](https://www.kaggle.com/competitions/gemma-4-developer-agent/discussion/760126)). Community measurements on identical bundles observed a single-run Public LB standard deviation of ~1.43–1.78 tasks (see [gemma-4-lb-58-tasks-bronze-is-a-124-team-tie.ipynb](./gemma-4-lb-58-tasks-bronze-is-a-124-team-tie.ipynb)).

### Scope, Size & Codebase Characteristics (Public vs. Private Test)
Public and private test tasks are two halves of the same curated hidden test set, built with identical task schema, graph/embedding generation, and verification pipelines:

| Aspect | Verified Details | Source |
| :--- | :--- | :--- |
| **Task Count & Split** | ~120 tasks total, evenly divided 50/50. Observed 2-decimal truncated Public LB scores uniquely identify **58 public tasks** (~0.0172/task), implying **~58–62 private tasks**. | Data page, [#743506](https://www.kaggle.com/competitions/gemma-4-developer-agent/discussion/743506) |
| **Repositories** | Drawn exclusively from **non-public private repositories**. **Zero overlap** with the 4 public dev repos (`fastapi`, `rich`, `requests`, `httpx`). | [#744951](https://www.kaggle.com/competitions/gemma-4-developer-agent/discussion/744951), [#747248](https://www.kaggle.com/competitions/gemma-4-developer-agent/discussion/747248) |
| **Language & Diversity** | Real-world **Python** bug fixes and feature requests across *"a variety of repos of varying sizes and domains"*; task counts are uneven across repos. | Data page, [#748428](https://www.kaggle.com/competitions/gemma-4-developer-agent/discussion/748428) |
| **`async def` Usage** | **0 private repo tasks** touch `async def` functions; `async def` makes up **≤1.8%** of all functions across the private repos (very different from `fastapi`/`httpx` in dev). | [Elan Markowitz, #745998](https://www.kaggle.com/competitions/gemma-4-developer-agent/discussion/745998) |
| **Task Quality & Gold Patch** | Reviewed and edited much more thoroughly than dev tasks to remove impossible/underspecified cases. **100% of test tasks pass verification with the gold patch** (fail before, pass after). | [#743817](https://www.kaggle.com/competitions/gemma-4-developer-agent/discussion/743817), [#747248](https://www.kaggle.com/competitions/gemma-4-developer-agent/discussion/747248), [#748428](https://www.kaggle.com/competitions/gemma-4-developer-agent/discussion/748428) |
| **Difficulty Filter** | Filtered using a strong commercial frontier model with a simple config, keeping only tasks it solved or missed by at most 1 assertion (verified solvable from the given prompt). | [#743817](https://www.kaggle.com/competitions/gemma-4-developer-agent/discussion/743817), [#748428](https://www.kaggle.com/competitions/gemma-4-developer-agent/discussion/748428) |
| **Sandbox & Scorer** | Same Docker sandbox as dev with repo-specific offline `wheels/` (no network timeout delay during setup). Package & test dependencies are pre-installed and importable in-place; agents can run `pytest`. Scorer runs `pytest` with a **300s per-task timeout** (gold patches finish well within this). `eval_config.yaml` affects agent execution only, not scoring. | [Ryan Holbrook, #748428](https://www.kaggle.com/competitions/gemma-4-developer-agent/discussion/748428) |

### Undisclosed Details (Unanswered in Discussions)
- **Task-Level vs. Repo-Level Public/Private Split:** Hosts have not confirmed whether public and private splits share the same private repositories (random task split) or separate repositories ([#752017](https://www.kaggle.com/competitions/gemma-4-developer-agent/discussion/752017)). A repo-level split would increase public-to-private domain shift and shake-up.
- **Specific Repository Metadata:** Repository names, total repo count, specific application domains, and any non-Python auxiliary code ratio have not been disclosed ([#745796](https://www.kaggle.com/competitions/gemma-4-developer-agent/discussion/745796), [#755391](https://www.kaggle.com/competitions/gemma-4-developer-agent/discussion/755391)).
- **Prompt Origin Ratio:** Breakdown of `problem_statement` coming from GitHub issues vs. PR descriptions is undisclosed ([#753499](https://www.kaggle.com/competitions/gemma-4-developer-agent/discussion/753499)).
- **Per-Submission Telemetry:** Failure/timeout counts on hidden tasks are intentionally withheld to prevent probing ([#745805](https://www.kaggle.com/competitions/gemma-4-developer-agent/discussion/745805)).

> [!TIP]
> **Engineering & Submission Takeaways:**
> 1. **Budget for ~120 tasks, not ~60:** Every 12-hour submission processes both public and private splits (plus vLLM startup & sandbox setup).
> 2. **Avoid overfitting to dev repos / async code:** None of the 4 dev repos appear in test, and private test tasks do not involve `async def`. Favor general Python repo-navigation and `pytest` debugging skills/LoRA data.
> 3. **Always use both Final Submission slots:** There is zero downside (best private score wins), and using 2 strong/diverse runs hedges against single-run stochastic variance on ~58–62 private tasks.

---

## 🏗️ Submission Architecture & Contract

Submissions are packaged as a `submission.zip` containing a declarative ADK configuration (`agent.yaml`), prompts, custom tools/skills, and optional PEFT LoRA adapters.

```text
submission.zip
├── agent.yaml                  # REQUIRED: Root agent declarative config
├── configs/
│   └── sampling.yaml           # Generation parameters loaded via !include
├── prompts/
│   ├── system.md               # System instructions loaded via !include
│   └── analyzer.md
├── sub_agents/
│   └── code_analyzer.yaml      # Sub-agent or AgentTool YAML definitions
├── adapters/                   # Optional: PEFT LoRA adapters (.safetensors)
│   ├── main_lora/
│   │   ├── adapter_config.json
│   │   └── adapter_model.safetensors
│   └── tool_lora/
│       ├── adapter_config.json
│       └── adapter_model.safetensors
└── skills/                     # Optional: Custom ADK Skill directories
    └── repo_navigation/
        ├── SKILL.md            # Manifest with YAML frontmatter
        ├── scripts/            # Scripts executed inside sandbox (/workspace)
        └── resources/          # Domain knowledge markdown files
```

> [!IMPORTANT]
> - **Declarative Validation:** Python code is compiled via `adk-submission` into ADK runners without arbitrary `importlib` execution.
> - **!include Tag:** Paths must be relative to the file using `!include`. Path traversal (`../` or symlinks) outside submission root is strictly disallowed.

---

## 🤖 Models & Adapter Rules

### Supported Base Models
Submissions must strictly use one of the supported Gemma 4 quantized variants:
- `gemma-4-31b-it-qat-w4a16-ct`
- `gemma-4-12b-it-qat-w4a16-ct`
- `gemma-4-e4b-it-qat-w4a16-ct` *(Eligible for Small Model Bonus)*
- `gemma-4-e2b-it-qat-w4a16-ct` *(Eligible for Small Model Bonus)*

### Single-Model & LoRA Constraint
- **Single Base Model Rule:** Every agent and subagent within a submission **must** use the identical base model. Mixing base models is not permitted.
- **Multi-Adapter Support:** Different LoRA adapters can be mapped to different sub-agents or tools (e.g., `main_lora` for root coder, `tool_lora` for analyzer agent). Adapters must be in PEFT `.safetensors` format under `adapters/<adapter_name>/`.

---

## 🛠️ Built-in Harness Tools Reference

Agents interact with the repository (`/workspace`) inside a secure Docker sandbox via the following 9 harness tools:

| Category | Tool | Signature & Description |
| :--- | :--- | :--- |
| **Workspace / Shell** | `run_command` | `(command: str) -> str`<br>Executes bash command in `/bin/bash -c` inside `/workspace`. |
| | `submit_patch` | `() -> str`<br>Stages untracked files (`git add -N .`) and captures `git diff HEAD` from `/workspace`. |
| | `get_status` | `() -> str`<br>Returns current live budget consumption and patch status. |
| **File Operations** | `read_file` | `(filepath: str, start_line: int \| None, end_line: int \| None) -> str`<br>Reads file with 1-indexed inclusive line slicing. |
| | `edit_file` | `(filepath: str, old_string: str, new_string: str, allow_multiple: bool = False) -> str`<br>Performs safe string replacement in existing non-empty file. |
| | `write_file` | `(filepath: str, content: str) -> str`<br>Creates or overwrites a file (auto-creates directories via `mkdir -p`). |
| **Code Intelligence** | `get_code_neighbors` | `(node: str, edge_type: str \| None, max_neighbors: int = 50) -> str`<br>Finds incoming/outgoing neighbors of a symbol in the call/dependency graph. |
| | `search_similar_code` | `(query: str, k: int = 10) -> str`<br>Retrieves top-k graph nodes by cosine similarity from pre-computed embeddings. |
| | `get_code_subgraph` | `(nodes: list[str]) -> str`<br>Extracts induced subgraph (interconnecting edges) for symbol list. |

---

## 🗓️ Competition Timeline

| Milestone | Date (11:59 PM UTC) |
| :--- | :--- |
| **Competition Launch** | September 23, 2026 |
| **Research Paper Submission Deadline (Optional)** | November 12, 2026 |
| **Entry & Team Merger Deadline** | November 25, 2026 |
| **Final Submission Deadline** | December 2, 2026 |

---

## 🏆 Prize Structure ($110,000 Total)

- **Main Track ($65,000):**
  - 🥇 1st Place: $37,000
  - 🥈 2nd Place: $18,000
  - 🥉 3rd Place: $10,000
- **Research Paper Track ($35,000):** Focus on parameter-efficient fine-tuning, RL, code comprehension, and graph reasoning.
- **Small Model Bonus ($10,000):** Dedicated to highest-ranking submission using `gemma-4-e2b` or `gemma-4-e4b`.

---

## 📁 Repository Structure

```text
├── submission/             # Agent definition (agent.yaml, prompts, configs, sub_agents)
├── training/               # Fine-tuning scripts (SFT, RL, LoRA training)
├── evaluation/             # Local benchmark evaluation scripts & harness runners
├── data/
│   ├── raw/                # Raw SWE issues / benchmarks
│   └── sft/                # Processed trajectory & instruction-tuning datasets
├── tasks.jsonl             # 129 benchmark evaluation tasks (instances)
├── HARNESS_README.md       # Detailed technical reference for the swegemma harness
└── README.md               # Overview, dataset specifications & quick-start guide
```

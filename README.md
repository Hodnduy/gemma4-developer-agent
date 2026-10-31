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

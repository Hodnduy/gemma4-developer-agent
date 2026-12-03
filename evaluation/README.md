# Benchmark & Evaluation Harness Guide

Thư mục `evaluation/` chuẩn hóa quy trình kiểm tra cấu hình submission và đo điểm A/B trên Kaggle interactive notebook (`subprocess` sandbox) trước khi nộp Kaggle Docker scorer.

## 1. Cấu trúc thư mục

```text
evaluation/
├── README.md                          # Hướng dẫn quy trình đánh giá & đóng gói
├── compare_slots.py                   # So sánh Union, Discordance & mô phỏng kỳ vọng Private max(S1, S2)
├── dev_suite_4_ids.txt                # Preset smoke_4 (4 task tiêu biểu — 1 bài/bucket, chạy ~10 phút)
├── dev_suite_8_ids.txt                # Preset fast_8 (8 task cân bằng — 2 bài/bucket, chạy ~20 phút)
├── dev_suite_16.json                  # Metadata 16 task sạch cho subprocess sandbox (4 bài/bucket)
├── dev_suite_16_ids.txt               # Preset dev_16 (16 instance_id sạch cho subprocess, chạy ~45 phút)
├── dev_suite_16_docker_orig_ids.txt   # Bản lưu 16 task gốc (cho Docker sandbox có đủ httpbin/inline_snapshot)
├── dev_suite_32.json                  # Metadata 32 task sạch cho subprocess sandbox (8 bài/bucket)
├── dev_suite_32_ids.txt               # Preset full_32 (32 instance_id sạch cho subprocess, chạy ~90 phút)
├── kaggle_eval_runner.py              # Runner chạy eval linh hoạt trên Kaggle interactive notebook
├── profiles/
│   ├── sampling_2xgpu_dev.yaml               # Profile 2-GPU dev (include_thoughts=true, budget=768, max_out=4096)
│   ├── sampling_2xgpu_dev_keep_thoughts.yaml # Profile A/B 2-GPU dev (include_thoughts=true, budget=1024, max_out=4096)
│   └── sampling_ab_keep_thoughts.yaml        # Profile A/B 4-GPU prod (include_thoughts=true, budget=1024, max_out=4096)
└── verify_phase0.py                          # Unit test kiểm tra cấu hình & suite trên máy local
```

## 2. Cấu hình Submission hiện tại (Single `LlmAgent` v1-clean + Hidden Graph trong `locate.py`)

- **`submission/agent.yaml`**: Single `LlmAgent` tinh gọn trên `gemma-4-31b-it-qat-w4a16-ct` (không LoRA, không sub-agent, không built-in graph tools), giữ đúng **5 tool cốt lõi** (`run_command`, `read_file`, `edit_file`, `get_status`, `submit_patch`) — **loại bỏ `write_file`** (bẫy `Path traversal detected: '/tmp/repro.py'` chiếm 80–86% lỗi trong trace) và giữ 1 ADK skill `skills/swe-toolkit` gồm đúng **3 script** (`locate.py`, `safe_edit.py`, `preflight.py`).
- **`submission/skills/swe-toolkit/`** (`name: swe-toolkit`, kebab-case chuẩn Google ADK `SkillToolset`):
  - `scripts/locate.py`: Self-contained AST locator **nhúng ngầm lõi đồ thị AST có kiểu** (`contains`, `imports`, `inherits`, `overrides`, `calls`, `tests`, cache lưu ở `/tmp` ngoài `/workspace`):
    - `--file <path>`: AST outline phân bổ theo ngân sách ký tự + 2 dòng `Cross-File Links` (`Imports [top/deferred]`, `Imported By`) + `Related Tests`.
    - `--file <path> --symbol <sym>`: mã nguồn đánh số dòng + khối gọn `Graph Context (Cross-File)` (`Callers`, `Callees`, `Hierarchy/Overrides/Sibling Overrides`) + `Related Tests` (luôn được ghim ở cuối để không bị cắt mất khi file/hàm dài).
    - `--query "<sym_or_keywords>"`: kết hợp exact AST/text hits với **Hybrid BM25 + Typed Personalized PageRank 1–2 hop** (giải được cả câu mô tả bug không khớp nguyên văn).
    - Gọi không tham số tự trả về `REPO MAP` thay vì báo lỗi; `_normalize_argv()` trên cả 3 script tự động bóc dấu ngoặc kép thừa (như `'"--file"'`, `s"--file"`).
  - `scripts/safe_edit.py`: Sửa mã theo `--old/--new` (exact/flexible indent), theo khoảng dòng `--start-line/--end-line` (`--insert-before`), hoặc `--create`; tự chặn file test/config bảo vệ, kiểm tra `ast.parse + compile` sau khi ghi và **tự hoàn tác (auto-rollback)** nếu sinh `SyntaxError`.
  - `scripts/preflight.py`: Cổng kiểm định 1-call trước `submit_patch()`: tự hoàn tác file test/config lỡ chạm, xóa file rác hiển nhiên (`output.txt`, `repro*.py`, `*.log`, `*.bak`), kiểm tra cú pháp in-memory + AST diff-aware bắt import bị xóa/module-not-callable + smoke import mọi submodule `.py` thay đổi và in `git status -s` + `git diff --stat`.
- **`submission/prompts/system.md`** (~`8.2` KB, giữ nguyên cấu trúc nền `submission_v1.zip` đạt `14/32 = 43.8%` — chỉ xóa `write_file`, đồng bộ mốc `6.25m / 50 calls / 60s`, siết One-Strike Rule khi `edit_file` thiếu `old_string`, và giữ nguyên bộ 3 script quen thuộc).
- **`submission/configs/sampling.yaml`** (giữ nguyên chuẩn ổn định từ `submission_v1.zip` cho 4× L4 `max_model_len=32768`):
  - `temperature: 0.2`, `top_p: 0.95`
  - `max_output_tokens: 4096`, `thinking_budget: 768`, `include_thoughts: true`.
- **`submission/eval_config.yaml`** (Monte Carlo Sweet Spot 5.000 lượt + Audit 52 trace):
  - `timeout_seconds: 60`, `max_tool_calls: 50`, `max_time_minutes: 6.25`, `max_turns: 65`.

## 3. Bộ benchmark 32 tasks sạch & Chế độ Test Nhanh (`smoke_4` / `fast_8` / `dev_16` / `full_32`)

Để giảm sai số thống kê (±3.1%/task thay vì ±6.25%/task) mà vẫn cho phép **test nhanh sau mỗi lần sửa submission**, `kaggle_eval_runner.py` và `gemma-4-developer-agent.ipynb` hỗ trợ 4 preset có sẵn cùng bộ lọc tùy chỉnh 1 dòng:

### 3.1. Các chế độ `RUN_MODE` trong Notebook (Cell 2)

| `RUN_MODE` | Số task | Thời gian ước tính | Mục đích sử dụng |
| :--- | :---: | :---: | :--- |
| `"smoke_4"` | **4 tasks** (1 bài/bucket) | ~8–12 phút | Kiểm tra nhanh vừa sửa skill/prompt (`fastapi_14479`, `fastapi_15589`, `fastapi_15661`, `rich_4070`) |
| `"fast_8"` | **8 tasks** (2 bài/bucket) | ~18–25 phút | Vòng lặp tinh chỉnh nhanh cân bằng 4 nhóm khó |
| `"dev_16"` | **16 tasks** (4 bài/bucket) | ~40–50 phút | So sánh A/B trực tiếp với các lần chạy 16 tasks trước |
| `"full_32"` | **32 tasks** (8 bài/bucket) | ~80–100 phút | Đánh giá độ tin cậy cao trước khi chốt bản nộp Leaderboard |

### 3.2. Tùy chọn lọc linh hoạt khi debug
Ngoài `RUN_MODE`, trong Cell 2 của `gemma-4-developer-agent.ipynb` có thể bật bất kỳ tùy chọn nào dưới đây:
- **`CUSTOM_TASK_IDS = ["rich_4070", "fastapi_14306"]`**: Chỉ chạy đúng 1 hoặc vài bài đang muốn sửa lỗi (~2–6 phút).
- **`ONLY_BUCKETS = ["multi_file_complex"]`** + **`PER_BUCKET = 2`**: Chỉ test riêng nhóm bài khó (ví dụ lấy 2 bài mỗi nhóm).
- **`TASK_LIMIT = 3`**: Cắt nhanh `N` bài đầu tiên của bất kỳ chế độ nào.

### 3.3. Danh sách 32 tasks sạch (`dev_suite_32`, 16 bài đầu = `dev_suite_16`)
Tất cả 32 bài đã được kiểm chứng không dính `httpbin`, `inline_snapshot`, `dirty_equals`, `from .utils`, `pytest_asyncio`, `respx`, hay `trio`:

1. **`single_file_named`** (8):
   - *Core 16*: `fastapi_14873`, `fastapi_14479`, `fastapi_14786`, `rich_3905`
   - *Expanded +16*: `fastapi_14463`, `fastapi_14301`, `rich_3882`, `rich_3480`
2. **`single_file_unnamed`** (8):
   - *Core 16*: `fastapi_15588`, `fastapi_15589`, `rich_4077`, `rich_4006`
   - *Expanded +16*: `fastapi_5624`, `fastapi_14616`, `rich_4075`, `rich_3935`
3. **`new_file_feature`** (8):
   - *Core 16*: `fastapi_15661`, `fastapi_15280`, `fastapi_15785`, `fastapi_14794`
   - *Expanded +16*: `fastapi_14258`, `fastapi_13920`, `fastapi_9753`, `rich_3052`
4. **`multi_file_complex`** (8):
   - *Core 16*: `fastapi_14306`, `rich_4070`, `rich_3934`, `rich_3938`
   - *Expanded +16*: `fastapi_14986`, `fastapi_14372`, `rich_3486`, `rich_3777`

## 4. Lệnh chạy trên máy local (Mac)

1. Kiểm tra tính hợp lệ & đóng gói `submission.zip`:
   ```bash
   .venv/bin/python scripts/build_submission.py -s submission -o submission.zip
   ```
2. Đóng gói bản test cho Kaggle 2-GPU notebook (`max_model_len=16384`):
   ```bash
   .venv/bin/python scripts/build_submission.py \
     --sampling-override evaluation/profiles/sampling_2xgpu_dev.yaml \
     -o submission_dev_2gpu.zip
   ```
3. So sánh độ bổ trợ (`Union`, `Discordance` & kỳ vọng Private `max(S1, S2)`) giữa bản nền `v1` và bản nâng cấp mới:
   ```bash
   .venv/bin/python evaluation/compare_slots.py \
     --slot1 results_agentNew results_agentNew_2 \
     --slot2 results_new_1 results_new_2
   ```
4. Chạy bộ unit test xác nhận:
   ```bash
   .venv/bin/python evaluation/verify_phase0.py
   ```

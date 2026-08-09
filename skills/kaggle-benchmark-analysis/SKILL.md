---
name: kaggle-benchmark-analysis
description: >-
  Analyze any Kaggle benchmark, evaluation task run, or notebook across domains. Extract quantitative evaluation results (pass rates, avg scores, input/output tokens) from public and internal task runs (`results.json` and `run.json`), and execute full trajectory auto-analysis via the `autoanalysis` pipeline (`run_analysis`) by converting Kaggle traces to ATIF JSON format and generating interactive HTML reports with quantitative and qualitative failure mode, strength, and suggestion breakdowns. Use whenever the user asks to analyze any Kaggle benchmark or evaluation run, compare models across benchmark tasks or domains, extract token usage or pass rates from task runs, or run trajectory analysis on Earhart, internal, or public benchmark traces.
---

# Kaggle Benchmark & Evaluation Analysis Workflow

A generalized operational guide and toolkit for analyzing any Kaggle benchmark, evaluation task run, or notebook, constructing model comparison matrices, and executing deep trajectory auto-analysis (`autoanalysis`) on benchmark traces.

## Overview of Kaggle Benchmark Data Structure

Kaggle benchmarks evaluate AI agents across professional tasks or multi-domain suites (such as AutomationBench across `sales`, `finance`, `support`, `operations`, `marketing`, `hr`).

Task runs and evaluation traces are located in two primary environments:
- **Public benchmarks**: Hosted under Kaggle benchmark runs `goefft/<benchmark-or-domain-name>` (e.g., `AutomationBench-sales/2`). These typically contain `results.json` files with pre-calculated metrics for each task
- **Internal / Rehearsal benchmarks**: Hosted under internal runs (e.g., `goefft/<benchmark-or-domain-name>-internal` with model slug `google/gemini-kaggle-eval-slot-3`). Depending on whether the test runner generated evaluation summaries, these either include `results.json` or require deriving task scores directly from the `assertions` array inside the `run.json` trace archive

Local run downloads typically reside in:
- `/usr/local/google/home/nicholaskang/automationbench_downloads/goefft_<benchmark-or-domain-name>[-internal]/`
- `/usr/local/google/home/nicholaskang/automationbench_all_runs/<domain>/<model_slug>/`
- `/usr/local/google/home/nicholaskang/automationbench_notebooks/<domain>/`

## Step 1: Extracting Quantitative Metadata and Comparison Tables

When generating multi-model comparison tables across domains or tasks (pass rate, average score, input tokens, output tokens):

### Metric definitions
- **Pass rate**: Fraction of the tasks where all assertions passed (`score == 1.0`). A task either fully passes (`1.0`) or fails (`< 1.0`)
- **Avg score**: Mean score across all tasks in the evaluation suite (`assertions passed / total assertions`). Ranges 0.0–1.0
- **Input tokens**: Total tokens consumed as input (`prompt + context`) across all tasks (`inputTokens`)
- **Output tokens**: Total tokens generated across all tasks (`outputTokens`)

### Extraction methodology
1. **When `results.json` is present**:
   Load `results.json` and read the top-level `summary` or iterate through the `tasks` / `results` array (`passed`, `score`, `input_tokens`, `output_tokens`)
2. **When `results.json` is missing (derived from `run.json`)**:
   Load the `.run.json` file. Read total tokens from `data['results'][0]['totalMetrics']` (`inputTokens`, `outputTokens`) or by summing `conv['metrics']` across all conversations in `data['conversations']`
   Calculate per-task scores by parsing top-level `data['assertions']`:
   - Group assertions by `conversationRequestIds[0].conversationId`
   - Strip any 8-character hex hash suffix from the conversation ID (e.g., `sales.update_contact_phone-a3db6b07` -> `sales.update_contact_phone`) to ensure consistent task indexing
   - Compute `score = passed_asserts / total_asserts` and `passed = (passed_asserts == total_asserts and total_asserts > 0)`

## Step 2: Converting Traces to ATIF JSON v2 for Autoanalysis

The google3 `autoanalysis` pipeline (`//learning/gemini/agents/agents_area/evaluation/analysis:run_analysis`) expects trajectories formatted in ATIF JSON schema (`schema_version: ATIF-v1.7`). Kaggle benchmark traces use a different schema (`conversations -> requests -> contents -> parts`).

Use the helper script [`convert_kaggle_to_atif.py`](file:///usr/local/google/home/nicholaskang/.agents/skills/kaggle-benchmark-analysis/scripts/convert_kaggle_to_atif.py) to convert any Kaggle benchmark `run.json` archives into individual ATIF JSON files.

### Critical conversion gotchas handled by the script
- **Embedded markdown tool calls**: Kaggle benchmarks often log tool calls inside markdown text of `ASSISTANT` responses:
  ```markdown
  **Tool calls:**
  - `api_search` (id=`call_id...`)
  ```json
  {"query": "...", "top_k": 5}
  ```
  ```
  The script regex-parses these markdown blocks into structured `tool_calls` dictionaries so `DefaultStatsAnalyzer` accurately counts tool usage (`num_tool_calls`)
- **Tool observations (`CONTENT_ROLE_CONTEXT`)**: Tool outputs return with role `CONTENT_ROLE_CONTEXT`. These must be mapped to ATIF `observation` steps with `results[0].content`
- **Reward and score mapping**: You **MUST** pass `reward = float(task_score)` at the top level and inside `final_metrics` (`score`, `passed`, `num_tool_calls`). Do not set `reward = 0.0` or else autoanalysis will mark all trajectories as `0% successful`

### Running the converter
```bash
python3 /usr/local/google/home/nicholaskang/.agents/skills/kaggle-benchmark-analysis/scripts/convert_kaggle_to_atif.py \
  --run_json /path/to/AutomationBench-sales.run.json \
  --domain sales \
  --results_json /path/to/results.json \
  --output_dir /path/to/output_dir/sales
```
*(If `--results_json` is omitted or does not exist, the script automatically derives exact task scores from top-level assertions inside `run.json`)*

## Step 3: Executing Autoanalysis in a CitC Workspace

Because `run_analysis` compiles and runs via Blaze (`blaze-for-agents run`), execute it inside a valid CitC workspace that contains the `autoanalysis` codebase (`/google/src/cloud/{user}/{client}/google3`).

### Essential runtime flags and ACL gotchas
1. **AtifJsonSource reward extraction patch**:
   Before running `run_analysis`, verify that `/google/src/cloud/{user}/{client}/google3/learning/gemini/agents/agents_area/evaluation/analysis/sources/atif_json_source.py` inside your CitC workspace does **not** hardcode `reward=0.0` inside `parse_atif_json`. If it does, patch it to read `reward = float(data.get('reward', final_metrics.get('score', 0.0)))` so partial scores (`> 0`) are recognized as successes
2. **Client type and API key (`--client_type=EVERGREEN`)**:
   By default, `run_analysis` uses `DITTO` and requires membership in DeepMind groups (`mdb/deepmind-gemini-agents-phoenix`, `mdb/gemini-agents-phoenix-ditto-access`). If the user lacks DITTO access, pass `--client_type=EVERGREEN --api_key="<GEMINI_API_KEY>"` to invoke Gemini directly via AI Studio / GenAI SDK
3. **CNS access group override (`--user_report_access_group=""`)**:
   By default, `run_analysis` attempts to create CNS output directories with group `deepmind-resources-colossus`. If the user is not in this group, directory creation will fail with `STATUS_INVALID_ARGUMENT`. Pass `--user_report_access_group=""` (empty string) to create directories using the user's default primary group

### Execution command template
```bash
/google/bin/releases/arca9-local-blaze-cli/blaze-for-agents run //learning/gemini/agents/agents_area/evaluation/analysis:run_analysis -- \
  --atif_json_path="/path/to/atif_output/domain1/*.json" \
  --atif_json_path="/path/to/atif_output/domain2/*.json" \
  --consider_only_failed_trajectories=false \
  --analysis_type=ALL \
  --cns_output_root="/cns/qb-d/home/{USERNAME}/kaggle_autoanalysis/ttl=21d" \
  --user_report_access_group="" \
  --client_type=EVERGREEN \
  --api_key="<GEMINI_API_KEY>" \
  --request_tag="skill"
```

## Step 4: Regenerating HTML Reports with Corrected Statistics

If you need to update summary table metrics (such as after patching `reward` or tool call counts) without waiting to re-run LLM calls across hundreds of trajectories, use the cached LLM markdown outputs on CNS (`failure_modes`, `strengths`, `suggestions`).

### Running the regenerator
1. Copy the helper script [`regenerate_report.py`](file:///usr/local/google/home/nicholaskang/.agents/skills/kaggle-benchmark-analysis/scripts/regenerate_report.py) into your CitC workspace at:
   `/google/src/cloud/{user}/{client}/google3/learning/gemini/agents/agents_area/evaluation/analysis/regenerate_report.py`
2. Add a `py_configurable_binary` target in `/google/src/cloud/{user}/{client}/google3/learning/gemini/agents/agents_area/evaluation/analysis/BUILD`:
   ```starlark
   py_configurable_binary(
       name = "regenerate_report",
       srcs = ["regenerate_report.py"],
       deps = [
           ":html_report",
           "//learning/gemini/agents/agents_area/evaluation/analysis/analyzers:base_analyzer",
           "//learning/gemini/agents/agents_area/evaluation/analysis/sources:atif_json_source",
           "//pyglib:gfile",
           "//third_party/py/absl:app",
           "//third_party/py/absl/flags",
       ],
   )
   ```
3. Run the target via Blaze, pointing it to the ATIF JSON paths and the CNS root where the LLM markdown reports were cached:
   ```bash
   /google/bin/releases/arca9-local-blaze-cli/blaze-for-agents run //learning/gemini/agents/agents_area/evaluation/analysis:regenerate_report -- \
     --atif_json_path="/path/to/atif_output/*/*.json" \
     --cns_output_root="/cns/qb-d/home/{USERNAME}/kaggle_autoanalysis/ttl=21d" \
     --local_output_path="/usr/local/google/home/{USERNAME}/kaggle_analysis/autoanalysis_report.html"
   ```
   This loads the trajectories, runs `DefaultStatsAnalyzer.analyze_batch(trajectories)`, computes `analyzer.compute_summary_metrics(stats_list)`, and outputs an interactive HTML report containing both exact quantitative metrics and full qualitative LLM breakdowns in under 60 seconds

## Step 5: Serving the Interactive HTML Report Locally

To allow the user to view the generated HTML report directly in their browser without manual file copying:

1. Copy the `.html` file to a local workspace directory (e.g., `/usr/local/google/home/{username}/kaggle_analysis/`)
2. Start a local Python HTTP server on an available port (e.g., `9876`) in the background:
   ```bash
   fuser -k 9876/tcp 2>/dev/null; cd /usr/local/google/home/{USERNAME}/kaggle_analysis && python3 -m http.server 9876
   ```
3. Provide the user with the direct URL formatted with their dev machine hostname:
   `http://{HOSTNAME}.c.googlers.com:9876/{report_filename}.html`

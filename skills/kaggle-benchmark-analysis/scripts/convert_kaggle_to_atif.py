#!/usr/bin/env python3
"""Convert Kaggle AutomationBench run.json / results.json traces to ATIF JSON v2 format.

Features:
- Extracts embedded markdown tool calls (**Tool calls:** - `tool` (id=`...`)) into structured tool_calls.
- Maps tool responses (CONTENT_ROLE_CONTEXT) to ATIF observation steps.
- Handles ID mismatches by stripping 8-char hex hash suffixes (e.g. `-64c45fd0`).
- Derives scores and pass/fail from top-level assertions when results.json is absent.
- Sets reward = score and populates final_metrics for autoanalysis ingestion.
"""

import argparse
import glob
import json
import os
import re
import sys


def parse_tool_calls_from_text(text):
    """Parse tool calls from markdown-formatted text like:
    **Tool calls:**
    - `api_search` (id=`...`)
    ```json
    {"query": "...", "top_k": 5}
    ```
    """
    tool_calls = []
    pattern = r'- `(\w+)` \(id=`[^`]*`\)'
    matches = list(re.finditer(pattern, text))

    if not matches:
        return tool_calls

    for i, match in enumerate(matches):
        func_name = match.group(1)
        start = match.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        segment = text[start:end]

        json_match = re.search(r'```(?:json)?\s*\n(.*?)\n```', segment, re.DOTALL)
        args = {}
        if json_match:
            try:
                args = json.loads(json_match.group(1))
            except json.JSONDecodeError:
                pass

        tool_calls.append({
            "tool_call_id": f"call_{i}_{func_name}",
            "function_name": func_name,
            "arguments": args,
        })

    return tool_calls


def convert_conversation_to_atif(conversation, domain, task_result=None):
    """Convert a single Kaggle benchmark conversation to ATIF JSON format."""
    conv_id = conversation.get("id", "unknown")
    model_slug = conversation.get("modelVersionSlug", "unknown")
    metrics = conversation.get("metrics", {})

    steps = []
    step_counter = 0
    total_tool_calls = 0

    for req in conversation.get("requests", []):
        contents = req.get("contents", [])

        for content in contents:
            role = content.get("role", "")
            parts = content.get("parts", [])

            if "SYSTEM" in role:
                source = "system"
            elif "USER" in role:
                source = "user"
            elif "ASSISTANT" in role:
                source = "agent"
            elif "CONTEXT" in role:
                source = "system"
            else:
                source = "agent"

            message_parts = []
            tool_calls = []

            for part in parts:
                if isinstance(part, dict) and "text" in part:
                    text = part["text"]
                    message_parts.append(text)

                    if "ASSISTANT" in role and "**Tool calls:**" in text:
                        parsed_calls = parse_tool_calls_from_text(text)
                        tool_calls.extend(parsed_calls)
                        total_tool_calls += len(parsed_calls)

                elif isinstance(part, str):
                    message_parts.append(part)

            message_text = "\n".join(message_parts) if message_parts else None

            step = {
                "step_id": step_counter,
                "source": source,
            }

            if message_text:
                step["message"] = message_text

            if tool_calls:
                step["tool_calls"] = tool_calls

            if "CONTEXT" in role and message_text:
                step["observation"] = {
                    "results": [{
                        "source_call_id": f"call_{step_counter}",
                        "content": message_text[:5000],
                    }]
                }

            steps.append(step)
            step_counter += 1

    reward = 0.0
    task_score = 0.0
    task_passed = False
    num_tool_calls_result = total_tool_calls

    if task_result:
        task_score = float(task_result.get("score", 0.0))
        task_passed = bool(task_result.get("passed", False))
        reward = task_score
        num_tool_calls_result = task_result.get("num_tool_calls", total_tool_calls)

    atif = {
        "schema_version": "ATIF-v1.7",
        "session_id": conv_id,
        "trajectory_id": conv_id,
        "reward": reward,
        "agent": {
            "name": "automationbench",
            "version": "1.0.5",
            "model_name": model_slug,
        },
        "steps": steps,
        "final_metrics": {
            "domain": domain,
            "input_tokens": metrics.get("inputTokens", 0),
            "output_tokens": metrics.get("outputTokens", 0),
            "score": task_score,
            "passed": task_passed,
            "num_tool_calls": num_tool_calls_result,
        },
        "notes": f"Domain: {domain}, Model: {model_slug}, Score: {task_score}, Passed: {task_passed}",
    }

    return atif, reward


def load_results_by_name(results_json_path):
    """Load results.json and index by task name."""
    if not results_json_path or not os.path.exists(results_json_path):
        return {}
    with open(results_json_path) as f:
        data = json.load(f)
    tasks = data.get("tasks", data.get("results", []))
    by_name = {}
    for t in tasks:
        name = t.get("name", t.get("id", ""))
        by_name[name] = t
    return by_name


def build_assertion_index(data):
    """Build task score index from top-level assertions if results.json is missing."""
    conv_asserts = {}
    for a in data.get("assertions", []):
        for cr in a.get("conversationRequestIds", []):
            cid = cr.get("conversationId")
            if cid:
                cname = re.sub(r'-[0-9a-f]{8}$', '', cid)
                if cname not in conv_asserts:
                    conv_asserts[cname] = {"total": 0, "passed": 0}
                conv_asserts[cname]["total"] += 1
                if a.get("status") == "BENCHMARK_TASK_RUN_ASSERTION_STATUS_PASSED":
                    conv_asserts[cname]["passed"] += 1

    by_name = {}
    for cname, stats in conv_asserts.items():
        total = stats["total"]
        passed = stats["passed"]
        score = passed / total if total > 0 else 0.0
        by_name[cname] = {
            "score": score,
            "passed": (passed == total and total > 0),
        }
    return by_name


def convert_run_json(run_json_path, domain, results_json_path=None, output_dir=None):
    """Convert a full run.json to individual ATIF JSON files."""
    print(f"Loading {run_json_path}...")
    with open(run_json_path) as f:
        data = json.load(f)

    results_by_name = load_results_by_name(results_json_path)
    if results_by_name:
        print(f"  Loaded {len(results_by_name)} task results from results.json")
    else:
        results_by_name = build_assertion_index(data)
        print(f"  Derived {len(results_by_name)} task scores from top-level assertions")

    conversations = data.get("conversations", [])
    print(f"  Found {len(conversations)} conversations")

    if output_dir is None:
        output_dir = os.path.join(os.path.dirname(run_json_path), "atif_output")
    os.makedirs(output_dir, exist_ok=True)

    converted = 0
    passed = 0
    total_tool_calls = 0
    for conv in conversations:
        conv_id = conv.get("id", "unknown")
        task_name = re.sub(r'-[0-9a-f]{8}$', '', conv_id)
        task_result = results_by_name.get(task_name) or results_by_name.get(conv_id)

        atif, reward = convert_conversation_to_atif(conv, domain, task_result)

        if reward >= 1.0:
            passed += 1
        total_tool_calls += atif["final_metrics"]["num_tool_calls"]

        safe_id = conv_id.replace("/", "_").replace(".", "_")
        output_path = os.path.join(output_dir, f"{safe_id}.json")
        with open(output_path, "w") as f:
            json.dump(atif, f, indent=2)
        converted += 1

    avg_tools = total_tool_calls / max(converted, 1)
    print(f"  Converted {converted} trajectories | {passed}/{converted} passed ({100*passed/max(converted,1):.1f}%) | Avg tool calls: {avg_tools:.1f}")
    return output_dir, converted, passed


def main():
    parser = argparse.ArgumentParser(description="Convert AutomationBench run.json to ATIF JSON format.")
    parser.add_argument("--run_json", required=True, help="Path to AutomationBench *.run.json file")
    parser.add_argument("--domain", required=True, help="Domain name (e.g., sales, finance, support)")
    parser.add_argument("--results_json", help="Path to results.json file (optional)")
    parser.add_argument("--output_dir", required=True, help="Directory to store ATIF JSON files")
    args = parser.parse_args()

    convert_run_json(args.run_json, args.domain, args.results_json, args.output_dir)


if __name__ == "__main__":
    main()

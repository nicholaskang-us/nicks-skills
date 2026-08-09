#!/usr/bin/env python3
"""Regenerate the autoanalysis HTML report with exact summary statistics and existing LLM analysis text.

Must be run inside the google3 / CitC workspace where `autoanalysis` is located:
  /google/bin/releases/arca9-local-blaze-cli/blaze-for-agents run //learning/gemini/agents/agents_area/evaluation/analysis:regenerate_html -- --atif_json_path="..." ...
"""

import argparse
import collections
import glob
import os
import sys

from absl import app
from absl import flags
from google3.pyglib import gfile
from google3.learning.gemini.agents.agents_area.evaluation.analysis import html_report
from google3.learning.gemini.agents.agents_area.evaluation.analysis.sources import atif_json_source
from google3.learning.gemini.agents.agents_area.evaluation.analysis.analyzers import base_analyzer

FLAGS = flags.FLAGS
flags.DEFINE_multi_string("atif_json_path", [], "Glob patterns to ATIF JSON files.")
flags.DEFINE_string("cns_output_root", "", "Root CNS directory containing failure_modes, strengths, suggestions, and reports.")
flags.DEFINE_string("local_output_path", "", "Local path to save the generated HTML file.")
flags.DEFINE_string("dataset_name", "atif_json", "Dataset label for the report.")
flags.DEFINE_string("intermediate_report_path", "", "CNS path to intermediate report folder (e.g. .../reports/atif_json/atif_json_6f9ff249_...).")


def main(argv):
    if not FLAGS.atif_json_path:
        print("ERROR: Must provide at least one --atif_json_path glob.")
        sys.exit(1)
    if not FLAGS.cns_output_root:
        print("ERROR: Must provide --cns_output_root.")
        sys.exit(1)

    print("Loading ATIF JSON files...")
    source = atif_json_source.AtifJsonSource(FLAGS.atif_json_path)
    trajectories = source._load_all_trajectories()
    print(f"Loaded {len(trajectories)} trajectories.")

    print("Running DefaultStatsAnalyzer...")
    analyzer = base_analyzer.DefaultStatsAnalyzer()
    analyzer.analyze_batch(trajectories)

    stats_by_xid = {source.get_url(): [t.stats for t in trajectories if t.stats]}

    analyzer_summary_metrics = collections.defaultdict(dict)
    for label, stats_list in stats_by_xid.items():
        metrics = analyzer.compute_summary_metrics(stats_list)
        if metrics:
            analyzer_summary_metrics[analyzer.name][label] = metrics

    cns_root = FLAGS.cns_output_root.rstrip("/")
    fm_glob = sorted(gfile.Glob(f"{cns_root}/failure_modes/atif_json/*.md"))
    st_glob = sorted(gfile.Glob(f"{cns_root}/strengths/atif_json/*.md"))
    sg_glob = sorted(gfile.Glob(f"{cns_root}/suggestions/atif_json/*.md"))

    if not (fm_glob and st_glob and sg_glob):
        print(f"ERROR: Could not find markdown files in {cns_root}/(failure_modes|strengths|suggestions)/atif_json/")
        sys.exit(1)

    with gfile.Open(fm_glob[-1], "r") as f:
        fm_content = f.read()
    with gfile.Open(st_glob[-1], "r") as f:
        st_content = f.read()
    with gfile.Open(sg_glob[-1], "r") as f:
        sg_content = f.read()

    analysis_content = {
        "failure_modes": fm_content,
        "strengths": st_content,
        "suggestions": sg_content,
    }

    inter_path = FLAGS.intermediate_report_path
    if not inter_path:
        inter_globs = sorted(gfile.Glob(f"{cns_root}/reports/atif_json/*"))
        if inter_globs:
            inter_path = inter_globs[-1]

    intermediate_paths = {
        source.get_url(): inter_path
    }

    print("Regenerating HTML report...")
    report_cns_path = html_report.create_html_report(
        dataset_name=source.get_url(),
        analysis_content=analysis_content,
        intermediate_results_paths=intermediate_paths,
        cns_output_root=cns_root,
        display_on_leaderboard=False,
        stats_by_xid=stats_by_xid,
        show_trajectory_details=True,
        invocation_command="run_analysis --atif_json_path='...' --analysis_type=ALL",
        analyzer_summary_metrics=analyzer_summary_metrics,
    )
    print(f"Created HTML report on CNS: {report_cns_path}")

    if FLAGS.local_output_path:
        with gfile.Open(report_cns_path, "r") as f_in:
            with open(FLAGS.local_output_path, "w") as f_out:
                f_out.write(f_in.read())
        print(f"Copied to local machine: {FLAGS.local_output_path}")


if __name__ == "__main__":
    app.run(main)

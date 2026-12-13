"""End-to-end demo of RegWatch.

    python run_demo.py              # simulated compliance officer
    python run_demo.py --interactive  # you approve/reject in the terminal

Outputs (in ./out): logs.jsonl, audit.jsonl, alerts.jsonl, metrics.json,
jira_tasks.json, report.md
"""

from __future__ import annotations

import argparse
import json
from collections import Counter

from regwatch.agents import load_sources
from regwatch.config import DATA_DIR
from regwatch.orchestrator import Pipeline, build_context, evaluate, load_labels
from regwatch.reviewers import CLIReviewer, SimulatedReviewer

# Fault injection for the demo: the analyst "hallucinates" a quote once for this
# document, so you can watch the critic catch it and trigger a rework.
DEMO_FAULTS = {"SYN-CBUAE-CIR-2026-09": "corrupt_citation_once"}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--interactive", action="store_true")
    ap.add_argument("--dataset", choices=["synthetic", "real", "live"], default="synthetic",
                    help="synthetic test feeds | real regulator excerpts | live Tavily feeds")
    args = ap.parse_args()

    if args.dataset == "real":
        sources = load_sources(DATA_DIR / "real" / "sources.json")
        labels = load_labels(DATA_DIR / "real" / "sources")
        faults = {}
    elif args.dataset == "live":
        sources = load_sources(DATA_DIR / "live_sources.json")
        labels = {}                         # live data has no ground-truth labels
        faults = {}
    else:
        sources, labels, faults = None, load_labels(), DEMO_FAULTS

    ctx = build_context(faults=faults)
    reviewer = CLIReviewer("you") if args.interactive or args.dataset == "live" \
        else SimulatedReviewer(labels)
    pipe = Pipeline(ctx, sources=sources)
    print(f"Dataset: {args.dataset}")

    print("\n== Cycle 1: monitoring + processing ==")
    cycle = pipe.run_cycle(reviewer)
    mon = cycle["monitoring"]
    print(f"\nSources: {mon['sources']}")
    print(f"New/amended documents: {len(mon['documents'])}, duplicates skipped: {mon['duplicates']}")

    rows = []
    print(f"\n{'Document':32} {'v':>2} {'Outcome':15} {'Lane':5} {'Conf':>5} {'Tasks':>5}  Path")
    for r in cycle["results"]:
        v = r.get("verification") or {}
        line = (f"{r['doc']['doc_id']:32} {r['doc']['version']:>2} {r.get('outcome', '?'):15} "
                f"{v.get('lane', '-'):5} {v.get('confidence', 0) or 0:>5.2f} "
                f"{len(r.get('tasks', [])):>5}  {' > '.join(r['path'])}")
        print(line)
        rows.append(line)

    print("\n== Conflicts resolved ==")
    for r in cycle["results"]:
        for c in r.get("conflicts", []):
            print(f"  {r['doc']['doc_id']}: {c['kind']} ({c['between'][0]} vs {c['between'][1]})"
                  f" -> {c['resolution']}: {c['outcome']}")

    ev = evaluate(cycle, ctx, labels)
    print("\n== Evaluation against success criteria ==")
    print(json.dumps(ev, indent=2))

    print("\n== Cycle 2: same feeds again (idempotency check) ==")
    cycle2 = pipe.run_cycle(reviewer)
    print(f"New documents: {len(cycle2['monitoring']['documents'])}, "
          f"duplicates skipped: {cycle2['monitoring']['duplicates']}")

    alerts = Counter(a["rule"] for a in ctx.telemetry.alerts.items)
    tasks = json.loads(ctx.jira_path.read_text()) if ctx.jira_path.exists() else []
    report = ["# RegWatch demo report", "", "## Documents", "```", *rows, "```", "",
              "## Evaluation", "```json", json.dumps(ev, indent=2), "```", "",
              "## Alerts", *[f"- {k}: {v}" for k, v in alerts.items()], "",
              "## Tasks created", *[f"- {t['task_id']} | {t['priority']} | {t['owner']} | due {t['due']}"
                                    for t in tasks]]
    (ctx.settings.out_dir / "report.md").write_text("\n".join(report), encoding="utf-8")
    print(f"\nTasks in mock Jira: {len(tasks)}. Outputs written to {ctx.settings.out_dir}/")


if __name__ == "__main__":
    main()

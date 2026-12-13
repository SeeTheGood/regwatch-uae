"""Human reviewers for the approval gate.

`SimulatedReviewer` stands in for a compliance officer in the demo and tests.
It knows the ground-truth label of each synthetic document, so it behaves
like a competent reviewer: it rejects items that are not really relevant and
approves the rest. `CLIReviewer` asks a real person in the terminal.
"""

from __future__ import annotations

import json
from typing import Any, Protocol


class Reviewer(Protocol):
    """Anything that turns a review packet into a human decision."""
    def review(self, packet: dict[str, Any]) -> dict[str, Any]: ...


class SimulatedReviewer:
    """Decides from the dataset labels; used by tests and the command-line demo."""
    def __init__(self, labels: dict[str, dict[str, Any]], name: str = "compliance.officer"):
        self.labels = labels
        self.name = name
        self.seen: list[dict[str, Any]] = []

    def review(self, packet: dict[str, Any]) -> dict[str, Any]:
        self.seen.append(packet)
        label = self.labels.get(packet["doc_id"], {})
        if packet["errors"]:
            return {"action": "approve", "reviewer": self.name,
                    "comment": "Agents failed; approving for manual assessment."}
        if not label.get("relevant", True):
            return {"action": "reject", "reviewer": self.name,
                    "comment": "Not applicable to our licences or business lines."}
        gaps = (packet.get("mapping") or {}).get("gaps", [])
        comment = "Approved." if not gaps else f"Approved; assign owner for gaps {gaps}."
        return {"action": "approve", "reviewer": self.name, "comment": comment}


class CLIReviewer:
    """Asks a person in the terminal to approve, edit or reject (run_demo.py --interactive)."""
    def __init__(self, name: str):
        self.name = name

    def review(self, packet: dict[str, Any]) -> dict[str, Any]:
        print("\n" + "=" * 70)
        print(f"REVIEW  {packet['doc_id']}  [{packet['lane']} lane: {packet['lane_reason']}]")
        print(f"{packet['source']}: {packet['title']}  confidence={packet['confidence']}"
              f"  urgent={packet['urgent']}")
        for o in packet["obligations"]:
            print(f"  - {o['obl_id']}: {o['summary_en']}\n      [{o['citation']['article']}] "
                  f"\"{o['citation']['quote_src']}\"")
        for f in packet["findings"]:
            print(f"  ! {f['severity']}: {f['check']} {f['detail']}")
        for c in packet["conflicts"]:
            print(f"  ~ conflict {c['kind']}: {json.dumps(c['positions'])} -> {c['outcome']}")
        a = ""
        while a not in ("a", "r"):
            a = input("Approve or reject? [a/r] ").strip().lower()
        comment = input("Comment: ").strip()
        return {"action": "approve" if a == "a" else "reject", "reviewer": self.name,
                "comment": comment}

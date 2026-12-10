"""Agreement between the model and the hand labels, per task -> evals/agreement.json.

    python -m evals.agreement

rate = items labelled correct / items labelled (skipped items are not counted).
The report shows these rates next to each AI finding type.
"""

from __future__ import annotations

import json
from datetime import date

from evals.export import ROOT, TASKS, load

OUT = ROOT / "evals" / "agreement.json"


def compute() -> dict:
    result = {}
    for task in TASKS:
        items = load(task)
        labelled = [i for i in items if i.get("label") in ("correct", "incorrect")]
        correct = sum(i["label"] == "correct" for i in labelled)
        versions = sorted({i.get("prompt_version") or "" for i in labelled})
        result[task] = {
            "items": len(items),
            "labelled": len(labelled),
            "correct": correct,
            "rate": round(correct / len(labelled), 3) if labelled else None,
            "prompt_versions": versions,
        }
    return {"date": date.today().isoformat(), "tasks": result}


def main() -> int:
    data = compute()
    OUT.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print(f"{'task':<18} {'labelled':>8} {'correct':>8} {'rate':>6}")
    for task, r in data["tasks"].items():
        rate = f"{r['rate']:.0%}" if r["rate"] is not None else "-"
        print(f"{task:<18} {r['labelled']:>4}/{r['items']:<3} {r['correct']:>8} {rate:>6}")
    print(f"\nWritten to {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

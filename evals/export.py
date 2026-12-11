"""Export AI outputs from saved runs for hand-labelling (plan, Day 5 step 3).

    python -m evals.export                 # 20 items per task from the latest run of each site
    python -m evals.export --per-task 30

Writes evals/labels/<task>.jsonl, one item per line, with everything needed to judge it:
the model's verdict, its quote, and the text of the passages it was shown. Labels already
given are kept when the export is run again (items are matched by id).

What one item is:
- brand_clarity: one part (what / who for / where) of one site
- buyer_questions: one question for one site
- fact_consistency: one reported conflict, or one extracted fact (conflicts come first)
- claim_support: one claim and the model's supported / not supported verdict

Items whose quote failed verification are not exported: they never reach a finding. Nor are
items from older runs that did not record the passages, as there is nothing to judge them by.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LABELS_DIR = ROOT / "evals" / "labels"
TASKS = ("brand_clarity", "buyer_questions", "fact_consistency", "claim_support")
PART_WORDS = {"what": "what the brand offers", "who_for": "who it is for", "where": "where it operates"}


def latest_ai_runs(runs_root: Path) -> list[Path]:
    """The newest run with AI outputs, per site."""
    out = []
    for site in sorted(d for d in runs_root.iterdir() if d.is_dir()) if runs_root.exists() else []:
        runs = sorted(r for r in site.iterdir() if (r / "ai_outputs.json").exists() and (r / "passages.json").exists())
        if runs:
            out.append(runs[-1])
    return out


def _passages(run_dir: Path) -> dict[str, dict]:
    return {p["id"]: p for p in json.loads((run_dir / "passages.json").read_text(encoding="utf-8"))}


def _texts(ids, passages) -> list[dict]:
    return [{"id": i, "url": passages[i]["url"], "text": passages[i]["text"]} for i in ids if i in passages]


def items_for(run_dir: Path) -> dict[str, list[dict]]:
    """Every labellable item of one run, by task."""
    data = json.loads((run_dir / "ai_outputs.json").read_text(encoding="utf-8"))
    passages = _passages(run_dir)
    site = run_dir.parent.name
    out: dict[str, list[dict]] = {t: [] for t in TASKS}

    def add(task: str, key: str, question: str, model: dict, shown: list[str]) -> None:
        cited = model.get("passage_id")
        if cited and shown and cited not in shown:  # found via another question in the same call
            shown = [cited, *shown]
        if not _texts(shown, passages):  # older runs did not record what the model was shown
            return
        out[task].append({
            "id": f"{site}/{run_dir.name}/{task}/{key}", "site": site, "task": task,
            "prompt_version": prompt_version, "question": question, "model": model,
            "passages": _texts(shown, passages), "label": "", "note": "",
        })

    for t in data.get("tasks", []):
        task, prompt_version = t["task"], t.get("prompt_version")
        if task not in TASKS:  # faq_drafts: handoff drafts, not labelled
            continue
        for n, r in enumerate(t.get("results", [])):
            status = str(r.get("status", ""))
            if status.startswith("dropped") or "finding" in r:
                continue
            if task == "brand_clarity":
                add(task, r["part"], f"Does the site state {PART_WORDS[r['part']]}?",
                    {"verdict": "stated" if r["stated"] else "not stated", "answer": r.get("answer", ""),
                     "quote": r.get("quote", ""), "passage_id": r.get("passage_id", "")},
                    r.get("passages", []))
            elif task == "buyer_questions":
                verdict = "answered" if status == "grounded" else "not answered"
                likely = r.get("likely_on_uncrawled_pages") or []
                if likely:
                    verdict = "not answered (unverified)"
                add(task, r["question_id"], f"Buyer question: {r.get('question', r['question_id'])}",
                    {"verdict": verdict, "answer": r.get("answer", ""), "quote": r.get("quote", ""),
                     "passage_id": r.get("passage_id", ""), "likely_on_uncrawled_pages": likely},
                    r.get("passages", []))
            elif task == "fact_consistency":
                if r.get("conflict"):
                    add(task, f"conflict-{n}", "Do these pages really give different values for the same fact?",
                        {"verdict": "inconsistent", "entity": r["entity"], "variant": r["variant"],
                         "attribute": r["attribute"], "values": r["values"]},
                        [v["passage_id"] for v in r["values"]])
                else:
                    add(task, f"fact-{n}", "Is this fact extracted correctly from the quote?",
                        {"verdict": "fact", **{k: r.get(k, "") for k in
                                               ("entity", "variant", "attribute", "value", "unit", "quote", "passage_id")}},
                        [r.get("passage_id", "")])
            elif task == "claim_support" and status in ("supported", "not supported"):
                add(task, r["claim_id"], f'Claim ({r["kind"]}): "{r["quote"]}" Is the verdict right?',
                    {"verdict": status, "claim": r["claim"], "evidence": r.get("evidence", ""),
                     "quote": r.get("evidence_quote", ""), "passage_id": r.get("evidence_passage_id", "")},
                    r.get("passages", []))
    # Conflicts are the findings: label them before single facts.
    out["fact_consistency"].sort(key=lambda i: "/conflict-" not in i["id"])
    return out


def _round_robin(per_site: list[list[dict]], limit: int) -> list[dict]:
    """Take items from each site in turn, so the sample covers every site."""
    picked: list[dict] = []
    i = 0
    while len(picked) < limit and any(i < len(items) for items in per_site):
        for items in per_site:
            if i < len(items) and len(picked) < limit:
                picked.append(items[i])
        i += 1
    return picked


def load(task: str) -> list[dict]:
    path = LABELS_DIR / f"{task}.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def save(task: str, items: list[dict]) -> None:
    LABELS_DIR.mkdir(parents=True, exist_ok=True)
    (LABELS_DIR / f"{task}.jsonl").write_text(
        "".join(json.dumps(i, ensure_ascii=False) + "\n" for i in items), encoding="utf-8")


def export(runs_root: Path, per_task: int = 20) -> dict[str, int]:
    runs = latest_ai_runs(runs_root)
    by_run = [items_for(r) for r in runs]
    counts = {}
    for task in TASKS:
        old = {i["id"]: i for i in load(task)}
        labelled = [i for i in old.values() if i.get("label")]
        fresh = [i for i in _round_robin([r[task] for r in by_run], per_task) if i["id"] not in old or not old[i["id"]].get("label")]
        items = labelled + fresh[: max(0, per_task - len(labelled))]
        save(task, items)
        counts[task] = len(items)
    return counts


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--runs-dir", type=Path, default=ROOT / "runs")
    parser.add_argument("--per-task", type=int, default=20)
    args = parser.parse_args(argv)
    sites = [r.parent.name for r in latest_ai_runs(args.runs_dir)]
    counts = export(args.runs_dir, args.per_task)
    print(f"Sites: {', '.join(sites) or 'none'}")
    for task, n in counts.items():
        print(f"  {task:<17} {n} items -> evals/labels/{task}.jsonl")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

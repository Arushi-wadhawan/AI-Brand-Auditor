"""Label exported AI outputs by hand, one at a time, in the terminal.

    python -m evals.label                     # every task, unlabelled items only
    python -m evals.label buyer_questions     # one task

For each item, read the question, the model's verdict and the passages it was shown, then
type:  c  correct   i  incorrect   s  skip   b  back one   q  quit
Add a note after the letter if useful:  i  the returns policy is in p-3-2
Each answer is saved at once, so quitting loses nothing.
"""

from __future__ import annotations

import sys
import textwrap

from evals.export import TASKS, load, save

WIDTH = 100


def _wrap(text: str, indent: str = "    ") -> str:
    return textwrap.fill(text, WIDTH, initial_indent=indent, subsequent_indent=indent)


def show(item: dict, n: int, total: int) -> str:
    m = item["model"]
    lines = ["", "=" * WIDTH, f"[{n}/{total}] {item['task']}  {item['site']}  ({item['prompt_version']})",
             "", item["question"], ""]
    if item["task"] == "fact_consistency" and m["verdict"] == "inconsistent":
        lines.append(f"MODEL: {m['entity']} ({m['variant'] or 'no variant'}), {m['attribute']} differs:")
        for v in m["values"]:
            lines.append(_wrap(f'{v["value"]} {v["unit"]}  on {v["url"]}  "{v["quote"]}" [{v["passage_id"]}]'))
    elif item["task"] == "fact_consistency":
        lines.append(f"MODEL: {m['entity']} | variant: {m['variant'] or '-'} | {m['attribute']} = {m['value']} {m['unit']}")
        lines.append(_wrap(f'quote: "{m["quote"]}" [{m["passage_id"]}]'))
    else:
        lines.append(f"MODEL: {m['verdict'].upper()}")
        for key in ("claim", "answer", "evidence"):
            if m.get(key):
                lines.append(_wrap(f"{key}: {m[key]}"))
        if m.get("quote"):
            lines.append(_wrap(f'quote: "{m["quote"]}" [{m["passage_id"]}]'))
        if m.get("likely_on_uncrawled_pages"):
            lines.append(_wrap("likely answered on pages not crawled: " + ", ".join(m["likely_on_uncrawled_pages"])))
    lines.append("")
    lines.append("PASSAGES SHOWN TO THE MODEL:")
    for p in item["passages"]:
        lines.append(f"  [{p['id']}] {p['url']}")
        lines.append(_wrap(p["text"], "      "))
    return "\n".join(lines)


def label_task(task: str, ask=input, out=print) -> bool:
    """Label one task's unlabelled items. False if the user quit."""
    items = load(task)
    todo = [i for i, it in enumerate(items) if not it.get("label")]
    if not items:
        out(f"{task}: nothing exported yet (run python -m evals.export)")
        return True
    out(f"\n{task}: {len(items) - len(todo)} of {len(items)} labelled")
    pos = 0
    while pos < len(todo):
        idx = todo[pos]
        out(show(items[idx], pos + 1, len(todo)))
        answer = ask("\nc correct / i incorrect / s skip / b back / q quit > ").strip()
        key, _, note = answer.partition(" ")
        key = key.lower()
        if key == "q":
            return False
        if key == "b":
            pos = max(0, pos - 1)
            items[todo[pos]]["label"] = ""
            save(task, items)
            continue
        if key == "s":
            pos += 1
            continue
        if key not in ("c", "i"):
            out("Type c, i, s, b or q.")
            continue
        items[idx]["label"] = "correct" if key == "c" else "incorrect"
        items[idx]["note"] = note.strip()
        save(task, items)
        pos += 1
    return True


def main(argv=None) -> int:
    args = sys.argv[1:] if argv is None else argv
    tasks = args or list(TASKS)
    unknown = set(tasks) - set(TASKS)
    if unknown:
        print(f"unknown task(s): {', '.join(sorted(unknown))}; known: {', '.join(TASKS)}")
        return 2
    for task in tasks:
        if not label_task(task):
            break
    print("\nDone for now. Run  python -m evals.agreement  to see the rates.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

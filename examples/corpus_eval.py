"""How good are the claim checks? Runs them on hand-labelled copy and prints what they miss."""

import json
from pathlib import Path

from growthcrew.brand import Brand
from growthcrew.guardrails import claims

HERE = Path(__file__).parent


def evaluate() -> dict:
    brand = Brand.load(HERE / "brand.json")
    rows = json.loads((HERE / "copy_corpus.json").read_text(encoding="utf-8"))
    flagged = [(r, bool(claims(r["text"], r["cites"], brand))) for r in rows]
    return {"bad": sum(not r["ok"] for r, _ in flagged), "good": sum(r["ok"] for r, _ in flagged),
            "caught": sum(f and not r["ok"] for r, f in flagged),
            "missed": [r["text"] for r, f in flagged if not f and not r["ok"]],
            "false_alarms": [r["text"] for r, f in flagged if f and r["ok"]]}


if __name__ == "__main__":
    result = evaluate()
    print(f"caught {result['caught']} of {result['bad']} bad, "
          f"{len(result['false_alarms'])} false alarms on {result['good']} good")
    for kind in ("missed", "false_alarms"):
        for text in result[kind]:
            print(f"  {kind[:-1] if kind.endswith('s') else kind}: {text}")

"""Reproduce every number in the README and draw the figures, standard library only.

    python examples/make_figures.py            # writes docs/figures/*.svg and stats.json

Runs 40 campaigns against the scripted stand-in model (examples/mock_llm.py, policy
"sloppy"), the claim checks on the hand-labelled corpus, and the A/B calculation.
Output is deterministic; CI regenerates it and fails if it differs from what is committed.
"""

from __future__ import annotations

import json
import math
import sys
import threading
from collections import Counter, defaultdict
from datetime import datetime, timezone
from html import escape
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path[:0] = [str(ROOT / "src"), str(HERE)]

import mock_llm  # noqa: E402
from corpus_eval import evaluate  # noqa: E402

from growthcrew.brand import Brand  # noqa: E402
from growthcrew.campaign import Campaign  # noqa: E402
from growthcrew.llm import ChatClient  # noqa: E402
from growthcrew.report import experiment  # noqa: E402
from growthcrew.store import Store  # noqa: E402

CAMPAIGNS = 40
DAY = datetime(2026, 3, 4, 3, 0, tzinfo=timezone.utc)      # 12:00 in Seoul
CHANNELS = ["instagram", "linkedin", "x"]

# Light chart palette: validated categorical slots 1-2, the blue ordinal ramp,
# and the status colour for "needs a person" (always shown with its label).
SURFACE, INK, INK_2, GRID, AXIS = "#ffffff", "#191919", "#666666", "#e7e7e7", "#c2c2c2"
BLUE, ORANGE = "#257de0", "#f47230"
TRIES = ["#1757ac", "#338ced", "#84b9f3"]   # first, second, third attempt (ordinal)
CRITICAL = "#dc3c3d"
FONT = 'system-ui, -apple-system, "Segoe UI", Roboto, sans-serif'


# ---- data ---------------------------------------------------------------------------

def campaigns() -> dict:
    brand = Brand.load(HERE / "brand.json")
    notes = json.loads((HERE / "notes.json").read_text(encoding="utf-8"))
    contacts = json.loads((HERE / "contacts.json").read_text(encoding="utf-8"))
    server = mock_llm.make_server("sloppy")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        store = Store()
        store.add_contacts(contacts)
        url = f"http://127.0.0.1:{server.server_address[1]}"
        crew = Campaign(store, ChatClient("mock", url, "k", backoff=0), brand)
        for n in range(CAMPAIGNS):
            run_id = crew.create(f"wave-{n}", "Get trial lessons")
            crew.run(run_id, notes, CHANNELS, DAY)
    finally:
        server.shutdown()
        server.server_close()

    tasks: dict[tuple, list[dict]] = defaultdict(list)
    for call in store.all("SELECT * FROM calls ORDER BY id"):
        tasks[(call["run_id"], call["step"], call["agent"])].append(call)
    outcomes: dict[str, Counter] = defaultdict(Counter)
    for (_, _, agent), calls in tasks.items():
        outcomes[agent]["escalated" if not calls[-1]["ok"] else f"try {len(calls)}"] += 1

    problems = Counter()
    for calls in tasks.values():
        for call in calls:
            seen = set()
            for p in json.loads(call["problems"]):
                label = _problem_label(p)
                if label not in seen:              # one draft, one count per kind of problem
                    problems[label] += 1
                    seen.add(label)

    drafts = [calls for (_, _, agent), calls in tasks.items() if agent in ("writer", "outreach")]
    items = Counter(r["status"] for r in store.all("SELECT status FROM items"))
    return {
        "campaigns": CAMPAIGNS,
        "first_drafts": len(drafts),
        "first_drafts_rejected": sum(1 for c in drafts if not c[0]["ok"]),
        "fixed_and_queued": sum(1 for c in drafts if not c[0]["ok"] and c[-1]["ok"]),
        "handed_to_a_person": sum(1 for c in drafts if not c[-1]["ok"]),
        "creators_skipped": items["blocked"],
        "distinct_outreach_drafts": len({c[0]["step"] for c in drafts if c[0]["agent"] == "outreach"}),
        "outcomes": {a: dict(sorted(o.items())) for a, o in sorted(outcomes.items())},
        "problems": dict(problems.most_common()),
    }


def _problem_label(p: str) -> str:
    rules = [("does not say who is writing", "outreach does not say who is writing"),
             ("theme cites unknown note", "theme cites a note that does not exist"),
             ("numbers not backed", "number not backed by a cited fact"),
             ("link is missing utm", "link missing its UTM tags"),
             ("cites facts that do not exist", "cites a brand fact that does not exist"),
             ("unknown fact id", "cites a brand fact that does not exist"),
             ("absolute claim", "absolute claim (guaranteed, 100%)"),
             ("limit is", "post over the channel length limit")]
    return next((label for key, label in rules if key in p), p.split(":")[0])


def ab_curve() -> dict:
    rows = []
    for n in (100, 150, 200, 300, 400, 600, 800, 1000, 1500, 2000, 3000, 4000, 6000, 8000, 10000):
        r = experiment(round(0.05 * n), n, round(0.07 * n), n)
        rows.append({"n": n, "diff": r["diff"], "low": r["ci"][0], "high": r["ci"][1], "p": r["p"]})
    return {"rows": rows, "needed_per_arm": experiment(20, 400, 28, 400)["needed_per_arm"]}


# ---- svg helpers --------------------------------------------------------------------

def _f(x: float) -> str:
    return f"{x:.1f}".rstrip("0").rstrip(".")


def _text(x, y, s, size=12, fill=INK, anchor="start", weight=None) -> str:
    w = f' font-weight="{weight}"' if weight else ""
    return (f'<text x="{_f(x)}" y="{_f(y)}" font-size="{size}" fill="{fill}" '
            f'text-anchor="{anchor}"{w}>{escape(str(s))}</text>')


def _svg(width: int, height: int, label: str, body: list[str]) -> str:
    return "\n".join([
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img" aria-label="{escape(label)}" font-family=\'{FONT}\'>',
        f"<title>{escape(label)}</title>",
        f'<rect width="{width}" height="{height}" rx="8" fill="{SURFACE}"/>', *body, "</svg>", ""])


def _header(title: str, *subtitle: str) -> list[str]:
    return [_text(24, 32, title, 16, INK, weight="600"),
            *(_text(24, 52 + 16 * i, s, 12, INK_2) for i, s in enumerate(subtitle))]


def _bar(x, y, w, h, fill, tip, round_end=True) -> str:
    """Horizontal bar: square at the baseline, 4px rounded data end."""
    if w <= 0:
        return ""
    r = min(4, w / 2, h / 2) if round_end else 0
    d = (f"M{_f(x)},{_f(y)} H{_f(x + w - r)} Q{_f(x + w)},{_f(y)} {_f(x + w)},{_f(y + r)} "
         f"V{_f(y + h - r)} Q{_f(x + w)},{_f(y + h)} {_f(x + w - r)},{_f(y + h)} H{_f(x)} Z")
    return f'<g><title>{escape(tip)}</title><path d="{d}" fill="{fill}"/></g>'


def _block(x, y, w, h, fill, tip) -> str:
    return (f'<g><title>{escape(tip)}</title><rect x="{_f(x)}" y="{_f(y)}" width="{_f(w)}" '
            f'height="{h}" rx="4" fill="{fill}"/></g>')


def _swatch(x, y, fill, label) -> list[str]:
    return [f'<rect x="{_f(x)}" y="{_f(y - 9)}" width="10" height="10" rx="2" fill="{fill}"/>',
            _text(x + 16, y, label, 12, INK_2)]


# ---- figures ------------------------------------------------------------------------

def fig_attempts(stats: dict) -> str:
    order = ["researcher", "strategist", "writer", "outreach"]
    keys = [("try 1", "passed first time", TRIES[0], "#ffffff"),
            ("try 2", "fixed on the 2nd try", TRIES[1], "#ffffff"),
            ("try 3", "fixed on the 3rd try", TRIES[2], "#0b0b0b"),
            ("escalated", "handed to a person", CRITICAL, "#ffffff")]
    left, width, right = 116, 760, 90
    plot_w = width - left - right
    top, band, h = 112, 44, 28
    height = top + band * len(order) + 34
    body = _header("How many tries each agent needed before its checks passed",
                   f"{stats['campaigns']} campaigns with the scripted stand-in model. "
                   "A failed check goes back to the agent; after three tries, to a person.")
    x = left
    for key, label, fill, _ in keys:
        body += _swatch(x, 86, fill, label)
        x += 34 + len(label) * 6.2
    body.append(_text(width - right + 16, top - 8, "tasks", 12, INK_2))
    for i, agent in enumerate(order):
        o = stats["outcomes"].get(agent, {})
        total = sum(o.values())
        y = top + band * i
        body.append(_text(left - 14, y + h / 2 + 4, agent, 13, INK, "end"))
        cursor = left
        parts = [(k, label, fill, ink, o.get(k, 0)) for k, label, fill, ink in keys if o.get(k, 0)]
        for j, (k, label, fill, ink, n) in enumerate(parts):
            w = plot_w * n / total
            gap = 2 if j < len(parts) - 1 else 0
            body.append(_block(cursor, y, w - gap, h, fill, f"{agent}: {n} of {total} {label}"))
            text = f"{n / total:.0%}"
            if w - gap >= len(text) * 7 + 12:
                body.append(_text(cursor + 8, y + h / 2 + 4, text, 12, ink, weight="600"))
            cursor += w
        body.append(_text(width - right + 16, y + h / 2 + 4, f"{total}", 12, INK))
    return _svg(width, height, "Attempts needed per agent before its checks passed", body)


def fig_problems(stats: dict) -> str:
    items = list(stats["problems"].items())
    left, width, right = 290, 760, 60
    plot_w = width - left - right
    top, band, h = 84, 34, 20
    height = top + band * len(items) + 20
    peak = max(n for _, n in items)
    body = _header("What the checks sent back",
                   "Drafts rejected per kind of problem, first and repeat attempts, "
                   f"{stats['campaigns']} campaigns. One draft can have several problems.")
    for i, (label, n) in enumerate(items):
        y = top + band * i
        body.append(_text(left - 14, y + h / 2 + 4, label, 12, INK, "end"))
        w = plot_w * n / peak
        body.append(_bar(left, y, w, h, BLUE, f"{label}: {n} drafts"))
        body.append(_text(left + w + 8, y + h / 2 + 4, f"{n}", 12, INK))
    body.append(f'<line x1="{left}" y1="{top - 6}" x2="{left}" y2="{top + band * len(items) - 10}" '
                f'stroke="{AXIS}" stroke-width="1"/>')
    return _svg(width, height, "Problems the checks found in agent drafts", body)


def fig_claims(corpus: dict) -> str:
    left, width = 150, 760
    plot_w = width - left - 40
    top, h = 112, 28
    missed = corpus["missed"]
    height = top + 2 * 52 + 40 + 18 * len(missed) + 24
    body = _header("The claim checks on 30 hand-labelled lines of copy",
                   "Deterministic rules only. Every miss is a claim with no digit or trigger word, "
                   "which is why a person approves everything.")
    body += _swatch(left, 86, BLUE, "right verdict") + _swatch(left + 120, 86, ORANGE, "wrong verdict")
    alarms = len(corpus["false_alarms"])
    rows = [("should be rejected", corpus["caught"], "caught", corpus["bad"] - corpus["caught"], "missed"),
            ("should pass", corpus["good"] - alarms, "passed", alarms,
             "false alarm" if alarms == 1 else "false alarms")]
    per = plot_w / max(corpus["bad"], corpus["good"])
    for i, (name, right_n, right_l, wrong_n, wrong_l) in enumerate(rows):
        y = top + 52 * i
        body.append(_text(left - 14, y + h / 2 + 4, name, 13, INK, "end"))
        body.append(_text(left - 14, y + h / 2 + 20, f"{right_n + wrong_n} lines", 11, INK_2, "end"))
        w1, w2 = per * right_n, per * wrong_n
        body.append(_block(left, y, w1 - 2, h, BLUE, f"{name}: {right_n} {right_l}"))
        body.append(_text(left + 8, y + h / 2 + 4, f"{right_n} {right_l}", 12, "#ffffff", weight="600"))
        body.append(_block(left + w1, y, w2, h, ORANGE, f"{name}: {wrong_n} {wrong_l}"))
        label = f"{wrong_n} {wrong_l}"
        if w2 >= len(label) * 7 + 12:
            body.append(_text(left + w1 + 8, y + h / 2 + 4, label, 12, "#ffffff", weight="600"))
        else:
            body.append(_text(left + w1 + w2 + 8, y + h / 2 + 4, label, 12, INK))
    y = top + 2 * 52 + 22
    body.append(_text(24, y, "Missed:", 12, INK, weight="600"))
    for k, line in enumerate(missed):
        body.append(_text(84, y + 18 * k, line, 12, INK_2))
    return _svg(width, height, "Claim-check verdicts on hand-labelled copy", body)


def fig_ab(ab: dict) -> str:
    rows, need = ab["rows"], ab["needed_per_arm"]
    left, width, right = 72, 760, 40
    top, plot_h = 96, 230
    height = top + plot_h + 64
    lo_n, hi_n = math.log10(100), math.log10(10000)
    x = lambda n: left + (math.log10(n) - lo_n) / (hi_n - lo_n) * (width - left - right)
    y_lo, y_hi = -0.06, 0.10
    y = lambda v: top + (y_hi - v) / (y_hi - y_lo) * plot_h
    body = _header("A 2-point lift is noise at 400 visitors per arm and a result at 4,000",
                   "Conversion 5% (A) against 7% (B). Band: 95% interval of the difference B − A. "
                   "No winner until the band clears zero.")
    for t in (-0.06, -0.04, -0.02, 0, 0.02, 0.04, 0.06, 0.08, 0.10):
        body.append(f'<line x1="{left}" y1="{_f(y(t))}" x2="{width - right}" y2="{_f(y(t))}" '
                    f'stroke="{AXIS if t == 0 else GRID}" stroke-width="1"/>')
        body.append(_text(left - 8, y(t) + 4, f"{t * 100:+.0f} pt" if t else "0", 11, INK_2, "end"))
    for n in (100, 1000, 10000):
        body.append(_text(x(n), top + plot_h + 18, f"{n:,}", 11, INK_2, "middle"))
    body.append(_text((left + width - right) / 2, top + plot_h + 40,
                      "visitors per arm (log scale)", 11, INK_2, "middle"))
    band = (" ".join(f"{_f(x(r['n']))},{_f(y(r['high']))}" for r in rows) + " " +
            " ".join(f"{_f(x(r['n']))},{_f(y(r['low']))}" for r in reversed(rows)))
    body.append(f'<polygon points="{band}" fill="{BLUE}" fill-opacity="0.12"/>')
    for key in ("high", "low"):
        pts = " ".join(f"{_f(x(r['n']))},{_f(y(r[key]))}" for r in rows)
        body.append(f'<polyline points="{pts}" fill="none" stroke="{BLUE}" stroke-width="2" '
                    f'stroke-linejoin="round" stroke-linecap="round"/>')
    pts = " ".join(f"{_f(x(r['n']))},{_f(y(r['diff']))}" for r in rows)
    body.append(f'<polyline points="{pts}" fill="none" stroke="{INK_2}" stroke-width="1.5" '
                f'stroke-dasharray="6 4"/>')
    body.append(_text(x(1000), y(0.02) - 8, "observed difference +2 pt", 11, INK_2, "middle"))
    body.append(f'<line x1="{_f(x(need))}" y1="{top}" x2="{_f(x(need))}" y2="{top + plot_h}" '
                f'stroke="{INK_2}" stroke-width="1.5" stroke-dasharray="6 4"/>')
    body.append(_text(x(need) + 6, top + 12, f"{need:,} per arm for 80% power", 11, INK_2))
    for n in (400, 4000):
        r = next(r for r in rows if r["n"] == n)
        sig = r["p"] < 0.05
        cx, cy = x(n), y(r["diff"])
        body.append(f'<line x1="{_f(cx)}" y1="{_f(y(r["low"]))}" x2="{_f(cx)}" y2="{_f(y(r["high"]))}" '
                    f'stroke="{INK}" stroke-width="2" stroke-linecap="round"/>')
        body.append(f'<g><title>{n:,} per arm: {r["diff"] * 100:+.1f} pt '
                    f'[{r["low"] * 100:+.1f}, {r["high"] * 100:+.1f}], p = {r["p"]:.4f}</title>'
                    f'<circle cx="{_f(cx)}" cy="{_f(cy)}" r="5" fill="{INK if sig else SURFACE}" '
                    f'stroke="{SURFACE if sig else INK}" stroke-width="2"/></g>')
        note = f"{n:,}: p = {r['p']:.2f}, no winner" if not sig else f"{n:,}: p = {r['p']:.4f}, B wins"
        body.append(_text(cx + 10, y(r["low"]) + 16, note, 11, INK))
    return _svg(width, height, "Confidence interval of an A/B difference against sample size", body)


def main() -> int:
    out = ROOT / "docs" / "figures"
    out.mkdir(parents=True, exist_ok=True)
    stats = campaigns()
    corpus = evaluate()
    ab = ab_curve()
    stats["claim_checks"] = {k: corpus[k] for k in ("caught", "bad", "good")} | {
        "false_alarms": len(corpus["false_alarms"]), "missed": corpus["missed"]}
    files = {"attempts.svg": fig_attempts(stats), "problems.svg": fig_problems(stats),
             "claim_checks.svg": fig_claims(corpus), "ab_test.svg": fig_ab(ab),
             "stats.json": json.dumps(stats, indent=2, ensure_ascii=False) + "\n"}
    for name, text in files.items():
        (out / name).write_text(text, encoding="utf-8", newline="\n")
        print(out / name)
    return 0


if __name__ == "__main__":
    sys.exit(main())

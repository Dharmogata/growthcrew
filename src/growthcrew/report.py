"""How each agent is doing, and whether an experiment actually found something."""

from __future__ import annotations

import json
import math
from collections import Counter
from statistics import NormalDist

from .store import Store


def crew(store: Store, price_in: float = 0.0, price_out: float = 0.0) -> list[dict]:
    """Per agent: tasks, first-pass rate, escalations, tokens, cost (USD per 1M tokens)."""
    rows = []
    for (agent,) in store.db.execute("SELECT DISTINCT agent FROM calls ORDER BY agent").fetchall():
        calls = store.all("SELECT * FROM calls WHERE agent=? ORDER BY id", agent)
        tasks: dict[tuple, list[dict]] = {}
        for c in calls:
            tasks.setdefault((c["run_id"], c["step"]), []).append(c)
        reasons = Counter(p.split(":")[0] for c in calls for p in json.loads(c["problems"]))
        tokens_in = sum(c["prompt_tokens"] for c in calls)
        tokens_out = sum(c["completion_tokens"] for c in calls)
        rows.append({
            "agent": agent, "tasks": len(tasks), "calls": len(calls),
            "first_pass": sum(t[0]["ok"] for t in tasks.values()) / len(tasks),
            "escalated": sum(not t[-1]["ok"] for t in tasks.values()),
            "tokens": tokens_in + tokens_out,
            "cost": (tokens_in * price_in + tokens_out * price_out) / 1e6,
            "top_problem": reasons.most_common(1)[0][0] if reasons else "",
        })
    return rows


def experiment(conv_a: int, n_a: int, conv_b: int, n_b: int, alpha: float = 0.05) -> dict:
    """Two-proportion z-test with a confidence interval and the sample size still needed."""
    if not (0 <= conv_a <= n_a and 0 <= conv_b <= n_b and n_a and n_b):
        raise ValueError("conversions must be between 0 and a positive number of visitors")
    norm = NormalDist()
    a, b = conv_a / n_a, conv_b / n_b
    pooled = (conv_a + conv_b) / (n_a + n_b)
    se0 = math.sqrt(pooled * (1 - pooled) * (1 / n_a + 1 / n_b))
    p = 2 * (1 - norm.cdf(abs(b - a) / se0)) if se0 else 1.0
    se = math.sqrt(a * (1 - a) / n_a + b * (1 - b) / n_b)
    z = norm.inv_cdf(1 - alpha / 2)
    needed = None
    if a != b:
        power = norm.inv_cdf(0.8)
        needed = math.ceil((z + power) ** 2 * (a * (1 - a) + b * (1 - b)) / (a - b) ** 2)
    return {"rate_a": a, "rate_b": b, "diff": b - a, "ci": (b - a - z * se, b - a + z * se),
            "p": p, "significant": p < alpha, "needed_per_arm": needed}

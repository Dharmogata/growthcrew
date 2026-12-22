"""Lead scoring. Rules, not a model: sales can read why a lead got its score."""

from __future__ import annotations

import json
import re

from .store import Store

EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
RULES = [
    ("requested a trial lesson", 40, lambda d: d.get("action") == "trial"),
    ("visited pricing", 20, lambda d: d.get("pricing_views", 0) >= 1),
    ("has a deadline within 90 days", 20, lambda d: 0 <= d.get("days_to_goal", 999) <= 90),
    ("came from a creator link", 10, lambda d: d.get("utm_source") == "creator"),
    ("business buyer", 15, lambda d: d.get("seats", 1) >= 5),
    ("disposable email", -50, lambda d: d["email"].split("@")[1] in {"mailinator.com", "tempmail.com"}),
]


def score(data: dict) -> tuple[int, str, list[str]]:
    hits = [(reason, points) for reason, points, rule in RULES if rule(data)]
    total = max(0, min(100, sum(p for _, p in hits)))
    tier = "hot" if total >= 60 else "warm" if total >= 30 else "nurture"
    return total, tier, [f"{r} ({p:+d})" for r, p in hits]


def intake(store: Store, data: dict) -> dict:
    """Score and upsert one lead. Submitting the form twice updates, never duplicates."""
    email = str(data.get("email", "")).strip().lower()
    if not EMAIL.fullmatch(email):
        raise ValueError("a valid email is required")
    data = {**data, "email": email}
    for key in ("pricing_views", "days_to_goal", "seats"):
        if key in data:
            data[key] = int(data[key])
    total, tier, reasons = score(data)
    store.execute(
        "INSERT INTO leads VALUES(?,?,?,?,?,?,0) ON CONFLICT(email) DO UPDATE SET name=excluded.name,"
        "score=excluded.score,tier=excluded.tier,reasons=excluded.reasons,data=excluded.data,synced=0",
        email, data.get("name", ""), total, tier, json.dumps(reasons), json.dumps(data, ensure_ascii=False))
    return {"email": email, "score": total, "tier": tier, "reasons": reasons}

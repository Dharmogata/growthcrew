"""The campaign workflow: research, angle, posts, creator outreach, approval, dispatch.

Every step is written to the store before the next one starts, so a crashed run
continues where it stopped instead of paying for (or sending) the same thing twice.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from . import guardrails
from .agents import OUTREACH, RESEARCHER, STRATEGIST, WRITER, NeedsHuman, run_agent
from .brand import Brand
from .llm import ChatClient
from .store import Store, utcnow

ZONES = {"KR": "Asia/Seoul", "US": "America/New_York", "JP": "Asia/Tokyo", "GB": "Europe/London"}


def local_now(contact: dict, now: datetime | None = None) -> datetime:
    now = now or datetime.now(timezone.utc)
    return now.astimezone(ZoneInfo(ZONES.get(contact["country"], "UTC")))


class Campaign:
    def __init__(self, store: Store, client: ChatClient, brand: Brand):
        self.store, self.client, self.brand = store, client, brand

    # -- running -----------------------------------------------------------
    def create(self, campaign: str, goal: str) -> str:
        if not re.fullmatch(r"[a-z0-9-]{3,40}", campaign):
            raise ValueError("campaign must be 3-40 characters of a-z, 0-9 and '-'")
        run_id = uuid.uuid4().hex[:12]
        self.store.execute("INSERT INTO runs VALUES(?,?,?,?,?)",
                           run_id, campaign, goal, "running", utcnow())
        return run_id

    def _step(self, run_id: str, name: str, work: Callable[[], dict]) -> dict | None:
        done = self.store.one("SELECT * FROM steps WHERE run_id=? AND name=?", run_id, name)
        if done and done["status"] == "done":
            return json.loads(done["output"])
        if done and done["status"] == "needs_human":
            return None
        try:
            output, status, error = work(), "done", None
        except NeedsHuman as problem:
            output, status, error = None, "needs_human", str(problem)
        self.store.execute("INSERT OR REPLACE INTO steps VALUES(?,?,?,?,?)", run_id, name, status,
                           json.dumps(output, ensure_ascii=False), error)
        return output

    def run(self, run_id: str, notes: list[dict], channels: list[str],
            now: datetime | None = None) -> str:
        """Do every step that has not been done. Returns the run status."""
        run = self.store.one("SELECT * FROM runs WHERE id=?", run_id)
        if run is None:
            raise KeyError(run_id)
        ids = {n["id"] for n in notes}

        def evidence(data):
            return [f"theme cites unknown note {e}" for t in data["themes"]
                    for e in (t.get("evidence") or ["(none)"]) if e not in ids]

        def known_facts(data):
            missing = [f for f in data["facts"] if f not in self.brand.facts]
            return [f"unknown fact id {f}" for f in missing]

        research = self._step(run_id, "research", lambda: run_agent(
            RESEARCHER, self.client, self.store, run_id, "research", {"notes": notes}, evidence))
        angle = research and self._step(run_id, "strategy", lambda: run_agent(
            STRATEGIST, self.client, self.store, run_id, "strategy",
            {"goal": run["goal"], "themes": research["themes"], "facts": self.brand.facts},
            known_facts))
        if not angle:
            return self._finish(run_id, "needs_human")

        for channel in channels:
            self._write(run_id, run["campaign"], channel, angle)
        for contact in self.store.all("SELECT * FROM contacts WHERE kind='creator' ORDER BY email"):
            self._draft(run_id, contact, angle, now)
        return self._finish(run_id, "awaiting_approval")

    def _finish(self, run_id: str, status: str) -> str:
        self.store.execute("UPDATE runs SET status=? WHERE id=?", status, run_id)
        return status

    def _write(self, run_id: str, campaign: str, channel: str, angle: dict) -> None:
        step = f"write:{channel}"
        link = (f"https://{self.brand.site}/start?utm_source={channel}"
                f"&utm_medium=social&utm_campaign={campaign}")
        task = {"channel": channel, "angle": angle["angle"], "link": link, "voice": self.brand.voice,
                "facts": {f: self.brand.facts[f] for f in angle["facts"]},
                "limit": guardrails.LIMITS.get(channel)}
        post = self._step(run_id, step, lambda: run_agent(
            WRITER, self.client, self.store, run_id, step, task,
            lambda d: guardrails.copy(d["text"], d["facts"], channel, self.brand, campaign)))
        if post:
            self.store.add_item(f"{run_id}:{step}", run_id, "post", channel, post, "pending")

    def _draft(self, run_id: str, contact: dict, angle: dict, now: datetime | None) -> None:
        step = f"outreach:{contact['email']}"
        blocked = guardrails.may_contact(contact, self.store.last_sent(contact["email"]),
                                         local_now(contact, now))
        if blocked and not blocked.startswith("night-time"):
            self.store.add_item(f"{run_id}:{step}", run_id, "outreach", contact["email"], {},
                                "blocked", blocked)
            return
        task = {"creator": {"name": contact["name"], "country": contact["country"],
                            **json.loads(contact["profile"])},
                "angle": angle["angle"], "sender": self.brand.sender}
        message = self._step(run_id, step, lambda: run_agent(
            OUTREACH, self.client, self.store, run_id, step, task,
            lambda d: guardrails.outreach(d["subject"], d["body"], contact, self.brand)))
        if message:
            self.store.add_item(f"{run_id}:{step}", run_id, "outreach", contact["email"],
                                message, "pending")

    # -- people decide, then it is sent --------------------------------------
    def decide(self, item_id: str, approve: bool, by: str) -> bool:
        """Approve or reject one pending item. False if there was nothing to decide."""
        if not by.strip():
            raise ValueError("a decision needs a name")
        return self.store.execute(
            "UPDATE items SET status=?, decided_by=? WHERE id=? AND status='pending'",
            "approved" if approve else "rejected", by, item_id).rowcount == 1

    def dispatch(self, run_id: str, send: Callable[[dict], None],
                 now: datetime | None = None) -> dict[str, int]:
        """Send approved items. Each is claimed first, so two workers cannot both send it."""
        counts = {"sent": 0, "blocked": 0, "deferred": 0, "failed": 0}
        for item in self.store.all("SELECT * FROM items WHERE run_id=? AND status='approved' "
                                   "ORDER BY id", run_id):
            if item["kind"] == "outreach":
                contact = self.store.contact(item["target"])
                reason = guardrails.may_contact(contact, self.store.last_sent(item["target"]),
                                                local_now(contact, now))
                if reason:
                    later = reason.startswith("night-time")
                    self.store.execute("UPDATE items SET status=?, note=? WHERE id=?",
                                       "approved" if later else "blocked", reason, item["id"])
                    counts["deferred" if later else "blocked"] += 1
                    continue
            if self.store.execute("UPDATE items SET status='sending' WHERE id=? AND "
                                  "status='approved'", item["id"]).rowcount != 1:
                continue
            try:
                send({"idempotency_key": item["id"], "kind": item["kind"],
                      "target": item["target"], **json.loads(item["payload"])})
            except Exception as error:  # delivery is unknown: a person checks before any retry
                self.store.execute("UPDATE items SET status='failed', note=? WHERE id=?",
                                   str(error)[:300], item["id"])
                counts["failed"] += 1
                continue
            stamp = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
            self.store.execute("UPDATE items SET status='sent', note=NULL, sent_at=? WHERE id=?",
                               stamp.isoformat(timespec="seconds"), item["id"])
            counts["sent"] += 1
        return counts

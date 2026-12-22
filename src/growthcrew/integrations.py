"""Outbound connections: an n8n (or any) webhook, and HubSpot contacts."""

from __future__ import annotations

import json
import urllib.request

from .store import Store


def post_json(url: str, body: dict, headers: dict | None = None, timeout: float = 15) -> dict:
    request = urllib.request.Request(
        url, data=json.dumps(body, ensure_ascii=False).encode(), method="POST",
        headers={"Content-Type": "application/json", **(headers or {})})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = response.read()
    return json.loads(raw) if raw.strip().startswith((b"{", b"[")) else {}


def webhook_sender(url: str):
    def send(item: dict) -> None:
        post_json(url, item, {"Idempotency-Key": item["idempotency_key"]})
    return send


class HubSpot:
    """Upserts leads by email through the CRM v3 batch endpoint (100 per call)."""

    def __init__(self, token: str, base_url: str = "https://api.hubapi.com"):
        self.token, self.base_url = token, base_url.rstrip("/")

    def sync(self, store: Store) -> int:
        rows = store.all("SELECT * FROM leads WHERE synced=0 ORDER BY email")
        for i in range(0, len(rows), 100):
            batch = rows[i:i + 100]
            post_json(f"{self.base_url}/crm/v3/objects/contacts/batch/upsert", {"inputs": [
                {"idProperty": "email", "id": r["email"], "properties": {
                    "email": r["email"], "firstname": r["name"],
                    "growthcrew_score": str(r["score"]), "growthcrew_tier": r["tier"]}}
                for r in batch]}, {"Authorization": f"Bearer {self.token}"})
            for r in batch:  # a lead that changed during the call stays unsynced
                store.execute("UPDATE leads SET synced=1 WHERE email=? AND data=?",
                              r["email"], r["data"])
        return len(rows)

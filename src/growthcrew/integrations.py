"""Outbound connections: an n8n (or any) webhook, and HubSpot contacts."""

from __future__ import annotations

import json
import urllib.error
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

    PROPERTIES = [
        {"name": "growthcrew_score", "label": "growthcrew score", "type": "number",
         "fieldType": "number", "groupName": "contactinformation",
         "description": "Lead score 0-100 from growthcrew's rules"},
        {"name": "growthcrew_tier", "label": "growthcrew tier", "type": "string",
         "fieldType": "text", "groupName": "contactinformation",
         "description": "hot, warm or nurture"},
    ]

    def __init__(self, token: str, base_url: str = "https://api.hubapi.com"):
        self.token, self.base_url = token, base_url.rstrip("/")

    def setup(self) -> list[str]:
        """Create the two custom contact properties sync writes. Safe to run twice."""
        done = []
        for prop in self.PROPERTIES:
            try:
                post_json(f"{self.base_url}/crm/v3/properties/contacts", prop,
                          {"Authorization": f"Bearer {self.token}"})
                done.append(f"created {prop['name']}")
            except urllib.error.HTTPError as error:
                if error.code != 409:            # 409: the property already exists
                    raise
                done.append(f"exists  {prop['name']}")
        return done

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

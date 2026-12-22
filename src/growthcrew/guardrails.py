"""Deterministic checks on agent output.

A model is never asked whether its own copy is acceptable. Each check returns a
list of problems written so they can be fed straight back to the agent.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime, time
from urllib.parse import parse_qs, urlparse

from .brand import Brand

LIMITS = {"instagram": 2200, "linkedin": 3000, "x": 280, "email": 5000, "kakao": 1000}
NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
URL = re.compile(r"https?://[^\s)>\]\"']+")
PLACEHOLDER = re.compile(r"\{\{.*?\}\}|\[(?:name|이름|company|insert[^\]]*)\]", re.I)
GUARANTEE = re.compile(
    r"\bguarantee[ds]?\b|\b100\s*%|\brisk[- ]free\b|\bbest in the world\b|"
    r"보장|무조건|100\s*퍼센트|세계\s*최고|업계\s*1위", re.I)


def _norm(text: str) -> str:
    return unicodedata.normalize("NFKC", text)


def _numbers(text: str) -> set[str]:
    return {n.replace(",", "").rstrip(".") for n in NUMBER.findall(text)}


def claims(text: str, cited: list[str], brand: Brand) -> list[str]:
    """Numbers must come from a cited fact; absolute claims are never allowed."""
    text = _norm(text)
    problems = []
    unknown = [c for c in cited if c not in brand.facts]
    if unknown:
        problems.append(f"cites facts that do not exist: {', '.join(unknown)}")
    allowed = _numbers(" ".join(brand.facts[c] for c in cited if c in brand.facts))
    stray = sorted(_numbers(URL.sub("", text)) - allowed)
    if stray:
        problems.append(f"numbers not backed by a cited fact: {', '.join(stray)}")
    for match in GUARANTEE.finditer(text):
        problems.append(f"absolute claim: '{match.group(0)}'")
    lowered = text.lower()
    problems += [f"banned phrase: '{b}'" for b in brand.banned if b.lower() in lowered]
    return problems


def links(text: str, brand: Brand, campaign: str) -> list[str]:
    """Every link goes to our own site and carries attribution."""
    problems = []
    found = [u.rstrip(".,;:!?") for u in URL.findall(text)]
    if not found:
        return ["no tracked link"]
    for url in found:
        parsed = urlparse(url)
        if parsed.hostname != brand.site:
            problems.append(f"link leaves {brand.site}: {url}")
            continue
        query = parse_qs(parsed.query)
        for key in ("utm_source", "utm_medium", "utm_campaign"):
            if not query.get(key):
                problems.append(f"link is missing {key}")
        if query.get("utm_campaign", [campaign])[0] != campaign:
            problems.append(f"utm_campaign must be '{campaign}'")
    return problems


def copy(text: str, cited: list[str], channel: str, brand: Brand, campaign: str) -> list[str]:
    if channel not in LIMITS:
        return [f"unknown channel: {channel}"]
    problems = claims(text, cited, brand) + links(text, brand, campaign)
    if len(text) > LIMITS[channel]:
        problems.append(f"{channel} limit is {LIMITS[channel]} characters, got {len(text)}")
    if PLACEHOLDER.search(text):
        problems.append("unfilled placeholder")
    return problems


def outreach(subject: str, body: str, contact: dict, brand: Brand) -> list[str]:
    """Copy checks for one message to one person."""
    problems = []
    if PLACEHOLDER.search(subject + body):
        problems.append("unfilled placeholder")
    if contact["name"] not in body:
        problems.append(f"does not address {contact['name']}")
    if brand.sender not in body:
        problems.append("does not say who is writing")
    if "unsubscribe" not in body.lower() and "수신거부" not in body.replace(" ", ""):
        problems.append("no way to opt out")
    if contact["country"] == "KR" and not subject.startswith("(광고)"):
        problems.append("subject to a Korean recipient must start with (광고)")
    return problems + claims(subject + "\n" + body, [], brand)


def may_contact(contact: dict, last_sent: datetime | None, now: datetime,
                cooldown_days: int = 14) -> str | None:
    """Why this person must not be messaged now, or None.

    Checked when drafting and again at send time, because people opt out in between.
    `now` is the recipient's local time.
    """
    if contact["opted_out"]:
        return "opted out"
    if contact["country"] == "KR" and not contact["consent"]:
        return "no prior consent on record (KR)"
    if last_sent and (now - last_sent).days < cooldown_days:
        return f"contacted {(now - last_sent).days} days ago"
    if (contact["country"] == "KR" and contact["channel"] in ("sms", "kakao")
            and not time(8) <= now.time() < time(21)):
        return "night-time sending to KR needs separate consent"
    return None

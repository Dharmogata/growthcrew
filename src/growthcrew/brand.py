"""The brand file: the only facts agents may state, and the words they may not use."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Brand:
    name: str
    site: str
    audience: str
    voice: str
    facts: dict[str, str]
    banned: list[str] = field(default_factory=list)
    sender: str = ""

    @classmethod
    def load(cls, path: str | Path) -> "Brand":
        return cls(**json.loads(Path(path).read_text(encoding="utf-8")))

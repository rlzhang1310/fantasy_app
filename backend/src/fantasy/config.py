"""Load versioned estimation settings and scoring presets from ``config/``."""

from __future__ import annotations

import hashlib
import json
import os
import tomllib
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
CONFIG_DIR = Path(os.environ.get("FANTASY_CONFIG_DIR", REPO_ROOT / "config"))
DATA_DIR = Path(os.environ.get("FANTASY_DATA_DIR", REPO_ROOT / "data"))
MODEL_VERSION = "model-2026.12.04.1"

PLATFORMS = ("espn", "sleeper", "yahoo")
PLATFORM_LABELS = {"espn": "ESPN", "sleeper": "Sleeper", "yahoo": "Yahoo"}
RECEPTIONS = {"standard": 0.0, "half": 0.5, "ppr": 1.0}
RECEPTION_LABELS = {"standard": "Standard", "half": "Half-PPR", "ppr": "PPR"}
POSITIONS = ("All", "QB", "RB", "WR", "TE", "FLEX", "K", "D/ST")
FLEX_POSITIONS = frozenset({"RB", "WR", "TE"})


@lru_cache(maxsize=1)
def estimation() -> dict[str, Any]:
    with open(CONFIG_DIR / "estimation.toml", "rb") as fh:
        return tomllib.load(fh)


@dataclass(frozen=True)
class ScoringPreset:
    key: str
    label: str
    version: str
    verified_on: str
    sources: tuple[dict[str, str], ...]
    offense: dict[str, float]
    kicking: dict[str, Any]
    dst: dict[str, Any]
    assumptions: tuple[str, ...]
    reception: float = 0.0
    reception_key: str = ""
    raw: dict[str, Any] = field(default_factory=dict, compare=False, repr=False)
    # League-only extensions (imported league scoring); the platform presets leave them empty.
    rec_bonus: dict[str, float] = field(default_factory=dict)  # extra points per catch by position (TE premium)
    # component -> [[threshold, points], ...]: one-time bonus when the stat reaches the threshold
    yard_bonuses: dict[str, list[list[float]]] = field(default_factory=dict)
    precision: int = 2  # decimals the host rounds team totals to

    def with_reception(self, reception_key: str) -> "ScoringPreset":
        if reception_key not in RECEPTIONS:
            raise ValueError(f"unknown reception setting {reception_key!r}")
        return ScoringPreset(
            key=self.key, label=self.label, version=self.version, verified_on=self.verified_on,
            sources=self.sources, offense=self.offense, kicking=self.kicking, dst=self.dst,
            assumptions=self.assumptions, reception=RECEPTIONS[reception_key],
            reception_key=reception_key, raw=self.raw, rec_bonus=self.rec_bonus,
            yard_bonuses=self.yard_bonuses, precision=self.precision,
        )

    def reception_points(self, position: str | None) -> float:
        return self.reception + self.rec_bonus.get(position or "", 0.0)

    def rules_fingerprint(self) -> str:
        """Hash of the numeric rules only. Identical rules share computations."""
        body = {"offense": self.offense, "kicking": self.kicking, "dst": self.dst, "rec": self.reception,
                "rec_bonus": self.rec_bonus, "yard_bonuses": self.yard_bonuses}
        return hashlib.sha1(json.dumps(body, sort_keys=True).encode()).hexdigest()[:12]


def _load_preset(path: Path) -> ScoringPreset:
    with open(path, "rb") as fh:
        raw = tomllib.load(fh)
    return ScoringPreset(
        key=raw["preset"], label=raw["label"], version=raw["version"], verified_on=raw["verified_on"],
        sources=tuple(raw.get("sources", [])), offense=dict(raw["offense"]), kicking=dict(raw["kicking"]),
        dst=dict(raw["dst"]), assumptions=tuple(raw.get("assumptions", {}).get("notes", [])), raw=raw,
    )


@lru_cache(maxsize=1)
def presets() -> dict[str, ScoringPreset]:
    out = {}
    for key in PLATFORMS:
        out[key] = _load_preset(CONFIG_DIR / "scoring" / f"{key}.toml")
    return out


def preset(platform: str, reception: str) -> ScoringPreset:
    if platform not in PLATFORMS:
        raise ValueError(f"unknown platform {platform!r}")
    return presets()[platform].with_reception(reception)


def kalshi_contract_preset() -> ScoringPreset:
    """Rules used by KXNFLFFPTS / KXNFLFFPTSLADDER: Sleeper default full PPR."""
    return presets()["sleeper"].with_reception("ppr")

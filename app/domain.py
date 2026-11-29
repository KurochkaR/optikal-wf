"""Datenmodell, Fehler und Hilfsfunktionen mit Pydantic-Validierung."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, field_validator

CHANNELS = ("instagram", "facebook", "tiktok", "linkedin")


class State(str, Enum):
    ENTWURF = "entwurf"
    ZUR_PRUEFUNG = "zur_pruefung"
    FREIGEGEBEN = "freigegeben"
    UEBERGEBEN = "uebergeben"


class WorkflowError(Exception):
    """Fachlicher Fehler mit maschinenlesbarem Code. Wird in der API 1:1 ausgegeben."""

    def __init__(self, code: str, message: str, http_status: int = 409, details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status
        self.details = details or {}

    def to_dict(self) -> dict:
        return {"ok": False, "fehler": {"code": self.code, "nachricht": self.message, "details": self.details}}


def _valid_ts(value: str | None) -> bool:
    if not value:
        return False
    try:
        return datetime.fromisoformat(value).tzinfo is not None
    except ValueError:
        return False


class Variant(BaseModel):
    """Eine Kanalvariante. Alles hier drin wird von der Freigabe abgedeckt."""

    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    channel: str
    text: str = ""
    media_ref: str | None = None  # fiktive Referenz, z. B. "media/w01_tiktok_v1.mp4"
    scheduled_at: str | None = None  # ISO 8601 mit Zeitzone
    overlays: list[str] = Field(default_factory=list)

    @field_validator("channel")
    @classmethod
    def _validate_channel(cls, value: str) -> str:
        if not value or not value.strip():
            raise ValueError("Kanalname darf nicht leer sein.")
        return value

    @field_validator("scheduled_at")
    @classmethod
    def _validate_scheduled_at(cls, value: str | None) -> str | None:
        if value is not None and not _valid_ts(value):
            raise ValueError("scheduled_at muss ein ISO-8601-Zeitstempel mit Zeitzone sein.")
        return value

    def to_dict(self) -> dict:
        return self.model_dump()

    @classmethod
    def from_dict(cls, d: dict) -> "Variant":
        return cls.model_validate(d)


def content_hash(variants: dict[str, Variant]) -> str:
    """SHA-256 über Text, Medienreferenz, Kanäle, Termine und Einblendungen (kanonisch sortiert)."""
    canon = [variants[c].to_dict() for c in sorted(variants)]
    raw = json.dumps(canon, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def missing_fields(variants: dict[str, Variant]) -> list[str]:
    """Liste fehlender oder ungültiger Pflichtangaben. Leer = vollständig zugeordnet."""
    if not variants:
        return ["variants"]
    missing: list[str] = []
    for ch in sorted(variants):
        v = variants[ch]
        if ch not in CHANNELS:
            missing.append(f"{ch}.kanal_unbekannt")
        if not v.text.strip():
            missing.append(f"{ch}.text")
        if not (v.media_ref or "").strip():
            missing.append(f"{ch}.media_ref")
        if not _valid_ts(v.scheduled_at):
            missing.append(f"{ch}.scheduled_at")
    return missing


class Post(BaseModel):
    """Beitragsentwurf über alle Zustände bis zur simulierten Übergabe."""

    model_config = ConfigDict(extra="ignore", validate_assignment=True, use_enum_values=True)

    idea_id: str
    author: str
    variants: dict[str, Variant]
    state: State = State.ENTWURF
    version: int = Field(default=1, ge=1)
    approval: dict | None = None
    history: list[dict] = Field(default_factory=list)

    @property
    def hash(self) -> str:
        return content_hash(self.variants)

    def to_dict(self) -> dict:
        return {
            "idea_id": self.idea_id,
            "author": self.author,
            "state": self.state,
            "version": self.version,
            "content_hash": self.hash,  # wird beim Laden NICHT übernommen, sondern neu berechnet
            "variants": {c: v.to_dict() for c, v in self.variants.items()},
            "approval": self.approval,
            "history": self.history,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Post":
        return cls.model_validate(d)

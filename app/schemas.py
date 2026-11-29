"""Pydantic-v2-Schemas für Eingabedaten, KI-Ausgaben (Plan/Briefing), Übergaben und API."""
from __future__ import annotations

import re
from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    ValidationError,
    ValidationInfo,
    ValidatorFunctionWrapHandler,
    field_validator,
    model_validator,
)

from .domain import CHANNELS, State, _valid_ts

EVIDENZ_WERTE = ("keine", "einzelfund_unbestaetigt", "bestaetigt")
VERBOTENE_WORTE = ("garantiert", "heilt", "heilung", "ohne risiko", "100 %")

ChannelLiteral = Literal["instagram", "facebook", "tiktok", "linkedin"]
RoleLiteral = Literal["prio", "reserve"]
IdeaStatusLiteral = Literal["geplant", "reserve"]
EvidenceLiteral = Literal["keine", "einzelfund_unbestaetigt", "bestaetigt"]


def _non_empty(value: str, field_name: str) -> str:
    if not value or not value.strip():
        raise ValueError(f"{field_name} darf nicht leer sein.")
    return value


def _strict_non_negative_budgets(budgets: dict[str, int]) -> dict[str, int]:
    if not budgets:
        raise ValueError("personenzeiten_min_pro_woche darf nicht leer sein.")
    for person, minutes in budgets.items():
        if isinstance(minutes, bool) or not isinstance(minutes, int) or minutes < 0:
            raise ValueError(f"Ungültiges Zeitbudget für '{person}': {minutes!r}")
    return budgets


# ------------------------------------------------------------ Eingabe-Schemas
class PlanningWeek(BaseModel):
    model_config = ConfigDict(extra="allow")

    kw: StrictInt = Field(ge=1, le=53)
    von: str = Field(min_length=1)
    bis: str = Field(min_length=1)


class TargetGroup(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str = Field(min_length=1)
    name: str = Field(min_length=1)


class InspirationItem(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str = Field(min_length=1)
    kanal: str = Field(min_length=1)
    quelle: str = Field(min_length=1)
    beschreibung: str = Field(min_length=1)
    kennzahlen: dict[str, int | float | None]
    einordnung: str = Field(min_length=1)


class InputConfig(BaseModel):
    """Validiertes Eingabedokument (data/input.json)."""

    model_config = ConfigDict(extra="allow")

    betrieb: str = Field(min_length=1)
    planungswoche: PlanningWeek
    saisonaler_anlass: str = Field(min_length=1)
    tonalitaet: str = Field(min_length=1)
    zielgruppen: list[TargetGroup] = Field(min_length=1)
    themen: list[str] = Field(min_length=1)
    personenzeiten_min_pro_woche: dict[str, StrictInt]
    inspirationsfunde: list[InspirationItem] = Field(default_factory=list)

    @field_validator("personenzeiten_min_pro_woche")
    @classmethod
    def _validate_budgets(cls, value: dict[str, int]) -> dict[str, int]:
        return _strict_non_negative_budgets(value)


# --------------------------------------------------------------- Plan-Schemas
class IdeaSchema(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str = Field(min_length=1)
    rolle: RoleLiteral
    thema: str = Field(min_length=1)
    kanaele: list[str]
    format: str = Field(min_length=1)
    owner: str = Field(min_length=1)
    supporter: str = Field(min_length=1)
    termine: dict[str, str]
    aufwand_min: dict[str, StrictInt]
    status: IdeaStatusLiteral
    inspiration_ids: list[str]
    evidenz: EvidenceLiteral
    begruendung: str

    @field_validator("kanaele")
    @classmethod
    def _validate_channels(cls, value: list[str]) -> list[str]:
        if not value or any(c not in CHANNELS for c in value):
            raise ValueError(f"ungültige Kanäle {value}")
        return value

    @field_validator("aufwand_min")
    @classmethod
    def _validate_effort_values(cls, value: dict[str, int]) -> dict[str, int]:
        for person, minutes in value.items():
            if isinstance(minutes, bool) or not isinstance(minutes, int) or minutes < 0:
                raise ValueError(f"ungültiger Aufwand für '{person}'")
        return value

    @model_validator(mode="after")
    def _validate_idea_rules(self, info: ValidationInfo) -> "IdeaSchema":
        errors: list[str] = []
        if set(self.termine) != set(self.kanaele) or not all(_valid_ts(t) for t in self.termine.values()):
            errors.append(f"{self.id}: Termine müssen je Kanal als ISO-Zeitstempel mit Zeitzone vorliegen")

        expected_status = "geplant" if self.rolle == "prio" else "reserve"
        if self.status != expected_status:
            errors.append(f"{self.id}: Status passt nicht zur Rolle")

        eingabe = (info.context or {}).get("eingabe") if info.context else None
        if eingabe:
            budgets = eingabe["personenzeiten_min_pro_woche"]
            insp = {item["id"]: item for item in eingabe.get("inspirationsfunde", [])}

            if self.owner not in budgets:
                errors.append(f"{self.id}: Owner '{self.owner}' unbekannt")
            elif self.aufwand_min.get(self.owner, 0) <= 0:
                errors.append(f"{self.id}: Owner hat keinen Aufwand eingetragen")

            for person in self.aufwand_min:
                if person not in budgets:
                    errors.append(f"{self.id}: ungültiger Aufwand für '{person}'")

            if any(ref not in insp for ref in self.inspiration_ids):
                errors.append(f"{self.id}: unbekannte Inspirations-ID")
            elif self.evidenz == "keine" and self.inspiration_ids:
                errors.append(f"{self.id}: Evidenz 'keine', aber Inspirationen angegeben")
            elif self.evidenz == "einzelfund_unbestaetigt" and not self.inspiration_ids:
                errors.append(f"{self.id}: 'einzelfund_unbestaetigt' ohne Inspiration")
            elif self.evidenz == "bestaetigt":
                all_known = all(
                    v is not None
                    for ref in self.inspiration_ids
                    for v in insp[ref]["kennzahlen"].values()
                )
                if len(self.inspiration_ids) < 2 or not all_known:
                    errors.append(
                        f"{self.id}: 'bestaetigt' braucht ≥2 Funde mit vollständigen Kennzahlen "
                        "(fehlende bleiben unbekannt)"
                    )

        if errors:
            raise ValueError("; ".join(errors))
        return self


class PlanSchema(BaseModel):
    model_config = ConfigDict(extra="allow")

    kw: StrictInt = Field(ge=1, le=53)
    begruendung: str = Field(min_length=1)
    personenzeiten_min_pro_woche: dict[str, StrictInt] | None = None
    ideen: list[IdeaSchema]
    ki_quelle: dict[str, Any] | None = None
    kapazitaet: dict[str, Any] | None = None

    @field_validator("personenzeiten_min_pro_woche")
    @classmethod
    def _validate_unchanged_budgets(cls, value: dict[str, int] | None, info: ValidationInfo) -> dict[str, int] | None:
        eingabe = (info.context or {}).get("eingabe") if info.context else None
        if value is not None and eingabe and value != eingabe["personenzeiten_min_pro_woche"]:
            raise ValueError("Plan verändert die verfügbaren Personenzeiten – nicht erlaubt")
        return value

    @field_validator("ideen", mode="wrap")
    @classmethod
    def _validate_ideen_collection(cls, value: Any, handler: ValidatorFunctionWrapHandler) -> list[IdeaSchema]:
        if not isinstance(value, list):
            raise ValueError("Genau 5 Ideen erforderlich")

        list_errors: list[str] = []
        if len(value) != 5:
            list_errors.append("Genau 5 Ideen erforderlich")
        if sum(1 for item in value if isinstance(item, dict) and item.get("rolle") == "prio") != 3:
            list_errors.append("Genau 3 Prioritäten erforderlich")
        if sum(1 for item in value if isinstance(item, dict) and item.get("rolle") == "reserve") != 2:
            list_errors.append("Genau 2 Reserven erforderlich")
        ids = [item.get("id") for item in value if isinstance(item, dict)]
        if len(set(ids)) != len(ids):
            list_errors.append("IDs nicht eindeutig")

        try:
            validated = handler(value)
        except ValidationError as exc:
            item_msgs = [err["msg"] for err in exc.errors()]
            combined = list_errors + item_msgs
            raise ValueError("; ".join(combined)) from exc

        if list_errors:
            raise ValueError("; ".join(list_errors))
        return validated


# ----------------------------------------------------------- Briefing-Schemas
class AppointmentInviteSchema(BaseModel):
    model_config = ConfigDict(extra="allow")

    text: str = Field(min_length=1)
    link: str = Field(min_length=1)

    @field_validator("link")
    @classmethod
    def _validate_link(cls, value: str) -> str:
        if urlparse(value).hostname != "example.com":
            raise ValueError("termin_einladung.link muss auf example.com zeigen")
        return value


class ChannelVariantBriefingSchema(BaseModel):
    model_config = ConfigDict(extra="allow")

    channel: str = Field(min_length=1)
    text: str
    overlays: list[str] = Field(default_factory=list)
    scheduled_at: str
    unterschied: str | None = None

    @field_validator("scheduled_at")
    @classmethod
    def _validate_scheduled_at(cls, value: str) -> str:
        if not _valid_ts(value):
            raise ValueError("scheduled_at ungültig")
        return value

    @model_validator(mode="after")
    def _validate_text_compliance(self) -> "ChannelVariantBriefingSchema":
        errors: list[str] = []
        low = self.text.lower()
        for word in VERBOTENE_WORTE:
            if word in low:
                errors.append(f"{self.channel}: unzulässiges Wort '{word}'")
        for url in re.findall(r"https?://[^\s)]+", self.text):
            if urlparse(url).hostname != "example.com":
                errors.append(f"{self.channel}: Link außerhalb von example.com: {url}")
        if errors:
            raise ValueError("; ".join(errors))
        return self


class BriefingSchema(BaseModel):
    model_config = ConfigDict(extra="allow")

    idea_id: str = Field(min_length=1)
    einstieg: str = Field(min_length=1)
    beitragstext: str = Field(min_length=1)
    produktionsplan: list[dict[str, Any]]
    texteinblendungen: list[str]
    titelbild_idee: str = Field(min_length=1)
    termin_einladung: AppointmentInviteSchema
    kanalvarianten: list[ChannelVariantBriefingSchema]
    aufwand_phasen: dict[str, dict[str, StrictInt]]
    rahmen: dict[str, Any] | None = None
    aufwand_details: str | None = None
    ki_quelle: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _validate_against_idea(self, info: ValidationInfo) -> "BriefingSchema":
        errors: list[str] = []
        texts = [v.text for v in self.kanalvarianten]
        if len(set(texts)) != len(texts):
            errors.append("Kanalvarianten sind textgleich (kein erkennbarer Unterschied)")

        idea = (info.context or {}).get("idea") if info.context else None
        if idea:
            if self.idea_id != idea["id"]:
                errors.append("idea_id passt nicht zur Idee")
            channels = [v.channel for v in self.kanalvarianten]
            if set(channels) != set(idea["kanaele"]) or len(channels) != len(set(channels)):
                errors.append(
                    f"Kanalvarianten {channels} passen nicht zu den Kanälen der Idee {idea['kanaele']}"
                )
            sums: dict[str, int] = {}
            for phase in self.aufwand_phasen.values():
                for person, minutes in phase.items():
                    sums[person] = sums.get(person, 0) + minutes
            for person in set(sums) | set(idea["aufwand_min"]):
                if sums.get(person, 0) != idea["aufwand_min"].get(person, 0):
                    errors.append(
                        f"Aufwand {person}: Briefing {sums.get(person, 0)} min ≠ Plan {idea['aufwand_min'].get(person, 0)} min"
                    )

        if errors:
            raise ValueError("; ".join(errors))
        return self


# ----------------------------------------------------------- Übergabe-Schemas
class HandoverItemSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")

    channel: ChannelLiteral
    text: str = Field(min_length=1)
    media_ref: str = Field(min_length=1)
    scheduled_at: str

    @field_validator("scheduled_at")
    @classmethod
    def _validate_ts(cls, value: str) -> str:
        if not _valid_ts(value):
            raise ValueError("scheduled_at muss ein gültiger ISO-Zeitstempel mit Zeitzone sein.")
        return value


class HandoverApprovalSchema(BaseModel):
    model_config = ConfigDict(extra="allow")

    approver: str = Field(min_length=1)
    approved_at: str = Field(min_length=1)


class HandoverPayloadSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")

    payload_version: StrictInt = Field(ge=1)
    simulated: bool = True
    status: Literal["UEBERGEBEN_SIMULIERT"] = "UEBERGEBEN_SIMULIERT"
    hinweis: str = Field(min_length=1)
    idempotency_key: str = Field(min_length=1)
    idea_id: str = Field(min_length=1)
    post_version: StrictInt = Field(ge=1)
    content_hash: str = Field(min_length=64, max_length=64)
    approval: HandoverApprovalSchema
    handed_over_at: str = Field(min_length=1)
    items: list[HandoverItemSchema] = Field(min_length=1)


# --------------------------------------------------------- API-Request/Response
class VariantChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str | None = None
    media_ref: str | None = None
    scheduled_at: str | None = None
    overlays: list[str] | None = None

    @field_validator("scheduled_at")
    @classmethod
    def _validate_scheduled_at(cls, value: str | None) -> str | None:
        if value is not None and not _valid_ts(value):
            raise ValueError("scheduled_at muss ein ISO-8601-Zeitstempel mit Zeitzone sein.")
        return value


class EditRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    editor: str = Field(min_length=1)
    changes: dict[str, VariantChange] = Field(min_length=1)

    @field_validator("editor")
    @classmethod
    def _validate_editor(cls, value: str) -> str:
        return _non_empty(value, "editor")


class SubmitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    by: str = Field(min_length=1)

    @field_validator("by")
    @classmethod
    def _validate_by(cls, value: str) -> str:
        return _non_empty(value, "by")


class ApproveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    approver: str = Field(min_length=1)
    content_hash: str = Field(min_length=1)  # Hash der geprüften Version, siehe GET /posts/{id}

    @field_validator("approver", "content_hash")
    @classmethod
    def _validate_fields(cls, value: str, info: ValidationInfo) -> str:
        return _non_empty(value, info.field_name or "field")


class RejectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reviewer: str = Field(min_length=1)
    comment: str = ""

    @field_validator("reviewer")
    @classmethod
    def _validate_reviewer(cls, value: str) -> str:
        return _non_empty(value, "reviewer")


class CapacityRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    idea_ids: list[str] | None = None


class DatabaseHealthResponse(BaseModel):
    backend: Literal["postgresql", "json"]
    connected: bool


class HealthResponse(BaseModel):
    ok: bool
    ki_simuliert: bool
    ki: str
    database: DatabaseHealthResponse


class PostResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    idea_id: str
    author: str
    state: State
    version: int
    content_hash: str
    variants: dict[str, dict[str, Any]]
    approval: dict[str, Any] | None = None
    history: list[dict[str, Any]] = Field(default_factory=list)


class PublishResponse(BaseModel):
    ok: bool
    status: Literal["uebergeben_simuliert", "bereits_uebergeben"]
    neu_uebergeben: bool
    payload_datei: str
    payload: HandoverPayloadSchema


def format_validation_errors(exc: ValidationError) -> list[str]:
    """Wandelt Pydantic-ValidationError in eine lesbare Fehlerliste um."""
    messages: list[str] = []
    for err in exc.errors():
        loc = ".".join(str(part) for part in err.get("loc", ()) if part != "__root__")
        msg = err.get("msg", "Ungültiger Wert")
        if msg.startswith("Value error, "):
            msg = msg[len("Value error, "):]
        messages.append(f"{loc}: {msg}" if loc else msg)
    return messages

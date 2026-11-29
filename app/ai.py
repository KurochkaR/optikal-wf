"""KI-Schnittstelle. Der Prototyp nutzt nur feste Testantworten (SIMULIERT).

Austausch: eine Klasse mit denselben zwei Methoden schreiben und in get_provider() eintragen.
Die Ausgabe wird in jedem Fall von validate_plan / validate_briefing geprüft, egal woher sie kommt.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Protocol

from .domain import WorkflowError

BASE = Path(__file__).resolve().parent.parent


class AIProvider(Protocol):
    name: str
    simulated: bool

    def generate_plan(self, eingabe: dict) -> dict: ...

    def generate_briefing(self, idea: dict, eingabe: dict) -> dict: ...


class MockAIProvider:
    """Liefert feste Antworten aus data/mock_ai/.

    Grenzen: ignoriert Inhalte der Eingabe, kennt nur KW 49 und nur die Briefings W-01 bis W-03.
    Kein Qualitätsnachweis für echte KI-Ausgaben, nur für Struktur, Validierung und Ablauf.
    """

    name = "MockAIProvider (feste Testantworten)"
    simulated = True

    def __init__(self, mock_dir: Path | str | None = None):
        self.dir = Path(mock_dir) if mock_dir else BASE / "data" / "mock_ai"

    def _meta(self) -> dict:
        return {"anbieter": self.name, "simuliert": True,
                "hinweis": "Feste Testantwort, keine echte KI-Generierung."}

    def generate_plan(self, eingabe: dict) -> dict:
        if eingabe.get("planungswoche", {}).get("kw") != 49:
            raise WorkflowError("MOCK_GRENZE", "Der Mock kennt nur KW 49.", 422)
        plan = json.loads((self.dir / "plan.json").read_text("utf-8"))
        plan["ki_quelle"] = self._meta()
        return plan

    def generate_briefing(self, idea: dict, eingabe: dict) -> dict:
        data = json.loads((self.dir / "briefings.json").read_text("utf-8"))
        if idea["id"] not in data:
            raise WorkflowError("MOCK_GRENZE", f"Für {idea['id']} gibt es kein Mock-Briefing.", 422)
        briefing = copy.deepcopy(data[idea["id"]])
        briefing["ki_quelle"] = self._meta()
        return briefing


def get_provider(name: str | None = None) -> AIProvider:
    name = (name or os.environ.get("AI_PROVIDER", "mock")).lower()
    if name == "mock":
        return MockAIProvider()
    raise NotImplementedError(
        f"KI-Anbieter '{name}' ist nicht implementiert. Klasse mit generate_plan/generate_briefing ergänzen."
    )

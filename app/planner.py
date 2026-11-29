"""Kapazitätsprüfung und Pydantic-Validierung strukturierter KI-Ausgaben (Plan, Briefing)."""
from __future__ import annotations

from pydantic import ValidationError

from .domain import WorkflowError
from .schemas import BriefingSchema, PlanSchema, format_validation_errors



# ---------------------------------------------------------------- Kapazität
def _load(ideas: list[dict], budgets: dict[str, int]) -> dict[str, int]:
    load = {p: 0 for p in budgets}
    for idea in ideas:
        for person, minutes in idea["aufwand_min"].items():
            if person not in budgets:
                raise WorkflowError("VALIDATION", f"Unbekannte Person '{person}' in {idea['id']}", 422)
            load[person] += minutes
    return load


def _fits(ideas: list[dict], budgets: dict[str, int]) -> bool:
    load = _load(ideas, budgets)
    return all(load[p] <= budgets[p] for p in budgets)


def check_capacity(ideen: list[dict], budgets: dict[str, int], selected_ids: list[str] | None = None) -> dict:
    """Prüft die Belastung je Person. Budgets werden nie verändert.

    Ohne selected_ids zählen nur die drei Prioritäten. Reserven zählen nur, wenn sie ausgewählt sind.
    """
    by_id = {i["id"]: i for i in ideen}
    if selected_ids is None:
        selected = [i for i in ideen if i["rolle"] == "prio"]
    else:
        unknown = [s for s in selected_ids if s not in by_id]
        if unknown:
            raise WorkflowError("VALIDATION", f"Unbekannte Ideen-IDs: {unknown}", 422)
        selected = [by_id[s] for s in dict.fromkeys(selected_ids)]

    load = _load(selected, budgets)
    personen, warnungen = {}, []
    for person, avail in budgets.items():
        puffer = avail - load[person]
        personen[person] = {
            "verfuegbar_min": avail,
            "geplant_min": load[person],
            "puffer_min": puffer,
            "auslastung_prozent": round(100 * load[person] / avail) if avail > 0 else None,
            "status": "UEBERSCHRITTEN" if puffer < 0 else "ok",
        }
        if puffer < 0:
            warnungen.append(
                f"{person}: {load[person]} min geplant, nur {avail} min verfügbar "
                f"(+{-puffer} min über Budget). Das Budget wird nicht erhöht."
            )
    return {
        "ausgewaehlt": [i["id"] for i in selected],
        "personen": personen,
        "ok": not warnungen,
        "warnungen": warnungen,
        "alternativen": _alternatives(ideen, selected, budgets) if warnungen else [],
    }


def _alternatives(ideen: list[dict], selected: list[dict], budgets: dict[str, int]) -> list[dict]:
    """Nachvollziehbare Umplanungen. Reserve verschieben > Tausch > Priorität verschieben."""
    sel_ids = {i["id"] for i in selected}
    found: list[tuple[int, dict]] = []
    for out in selected:
        rest = [i for i in selected if i is not out]
        if _fits(rest, budgets):
            rank = 0 if out["rolle"] == "reserve" else 2
            found.append((rank, {
                "typ": "verschieben", "verschiebe": out["id"], "belastung_min": _load(rest, budgets),
                "begruendung": (
                    f"{out['id']} ({out['rolle']}) auf die Folgewoche verschieben; "
                    "Reserven werden nur als Ersatz, nicht zusätzlich umgesetzt."
                    if out["rolle"] == "reserve"
                    else f"Priorität {out['id']} verschieben; Rest passt in beide Budgets."
                ),
            }))
        for inn in ideen:
            if inn["id"] in sel_ids:
                continue
            cand = rest + [inn]
            if _fits(cand, budgets):
                found.append((1, {
                    "typ": "tausch", "entferne": out["id"], "ersetze_durch": inn["id"],
                    "belastung_min": _load(cand, budgets),
                    "begruendung": f"{inn['id']} ersetzt {out['id']}; beide Budgets bleiben eingehalten.",
                }))
    found.sort(key=lambda t: t[0])
    return [a for _, a in found[:4]]


# ---------------------------------------------------------- Plan-Validierung
def validate_plan(plan: dict, eingabe: dict) -> None:
    """Pydantic-Strukturprüfung der KI-Ausgabe. Wirft WorkflowError mit allen gefundenen Fehlern."""
    try:
        PlanSchema.model_validate(plan, context={"eingabe": eingabe})
    except ValidationError as exc:
        raise WorkflowError(
            "KI_AUSGABE_UNGUELTIG",
            "Plan-Ausgabe der KI ist ungültig; nichts wurde gespeichert.",
            422,
            {"fehler": format_validation_errors(exc)},
        ) from exc


# ------------------------------------------------------- Briefing-Validierung
def validate_briefing(b: dict, idea: dict) -> None:
    """Pydantic-Strukturprüfung des Briefings. Wirft WorkflowError mit allen gefundenen Fehlern."""
    try:
        BriefingSchema.model_validate(b, context={"idea": idea})
    except ValidationError as exc:
        raise WorkflowError(
            "KI_AUSGABE_UNGUELTIG",
            "Briefing-Ausgabe der KI ist ungültig.",
            422,
            {"fehler": format_validation_errors(exc)},
        ) from exc

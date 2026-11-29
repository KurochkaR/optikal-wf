"""Kernablauf: Plan, Briefing, Entwurf, Prüfung, Freigabe, simulierte Übergabe.

Persistenz: wahlweise PostgreSQL (via SQLAlchemy/PostgresRepository) oder lokaler JSON-Speicher
(state.json + outbox/ via JsonFileRepository).
Die Freigabe bindet sich an den Inhalts-Hash (Text, Medienreferenz, Kanäle, Termine, Einblendungen).
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from pydantic import ValidationError

from .ai import AIProvider
from .db import create_db_engine
from .domain import Post, State, Variant, WorkflowError, missing_fields
from .planner import check_capacity, validate_briefing, validate_plan
from .report import build_week_report
from .repository import JsonFileRepository, PostgresRepository, WorkflowRepository
from .schemas import HandoverPayloadSchema, InputConfig, format_validation_errors


class Workflow:
    def __init__(
        self,
        data_dir: str | Path | None = None,
        ai: AIProvider | None = None,
        eingabe: dict | None = None,
        now: Callable[[], datetime] | None = None,
        *,
        repository: WorkflowRepository | None = None,
        database_url: str | None = None,
    ):
        if ai is None:
            raise ValueError("AIProvider muss angegeben werden.")
        if eingabe is None:
            raise ValueError("Eingabe muss angegeben werden.")

        try:
            validated_input = InputConfig.model_validate(eingabe)
        except ValidationError as exc:
            raise WorkflowError(
                "VALIDATION",
                "Eingabedaten sind ungültig.",
                422,
                {"fehler": format_validation_errors(exc)},
            ) from exc

        self._engine = None
        self._owns_engine = False
        resolved_dir = Path(data_dir) if data_dir is not None else None

        if repository is not None:
            self.repo: WorkflowRepository = repository
        elif database_url:
            self._engine = create_db_engine(database_url)
            self._owns_engine = True
            self.repo = PostgresRepository(self._engine, data_dir=resolved_dir)
        else:
            if resolved_dir is None:
                resolved_dir = Path("runtime")
            self.repo = JsonFileRepository(resolved_dir)

        self.dir = resolved_dir
        self.outbox = getattr(self.repo, "outbox", (resolved_dir / "outbox") if resolved_dir else None)
        self.state_file = getattr(self.repo, "state_file", (resolved_dir / "state.json") if resolved_dir else None)

        self.ai = ai
        self.eingabe = validated_input.model_dump()
        self.budgets: dict[str, int] = dict(self.eingabe["personenzeiten_min_pro_woche"])
        self.now = now or (lambda: datetime.now(timezone.utc))
        if getattr(self.repo, "initialized", True):
            self.sync_employees()

    def sync_employees(self) -> None:
        with self.repo.transaction():
            self.repo.sync_employees(self.budgets)

    def close(self) -> None:
        if self._owns_engine and self._engine is not None:
            self._engine.dispose()

    def _ts(self) -> str:
        return self.now().isoformat(timespec="seconds")

    def _person(self, name: str) -> str:
        if name not in self.budgets:
            raise WorkflowError("VALIDATION", f"Unbekannte Person '{name}'. Erlaubt: {list(self.budgets)}", 422)
        return name

    def _require_plan(self) -> dict:
        plan = self.repo.get_plan()
        if not plan:
            raise WorkflowError("NICHT_GEFUNDEN", "Es gibt noch keinen Wochenplan (POST /plan/generate).", 404)
        return plan

    @staticmethod
    def _idea(plan: dict, idea_id: str) -> dict:
        for idea in plan["ideen"]:
            if idea["id"] == idea_id:
                return idea
        raise WorkflowError("NICHT_GEFUNDEN", f"Idee {idea_id} existiert nicht.", 404)

    def _require_post(self, idea_id: str, *, for_update: bool = False) -> Post:
        post = self.repo.get_post(idea_id, for_update=for_update)
        if post is None:
            raise WorkflowError("NICHT_GEFUNDEN", f"Kein Entwurf für {idea_id}.", 404)
        return post

    def _log(self, post: Post, event: str, by: str | None = None, **extra) -> None:
        post.history.append({
            "zeit": self._ts(),
            "ereignis": event,
            "von": by,
            "version": post.version,
            "zustand": post.state,
            **extra,
        })

    # ------------------------------------------------------------------ Plan
    def generate_plan(self) -> dict:
        with self.repo.transaction():
            plan = self.ai.generate_plan(copy.deepcopy(self.eingabe))
            validate_plan(plan, self.eingabe)  # wirft bei ungültiger KI-Ausgabe, nichts wird gespeichert
            plan["kapazitaet"] = check_capacity(plan["ideen"], self.budgets)
            self.repo.save_plan(plan)
            return plan

    def get_plan(self) -> dict:
        with self.repo.transaction():
            return self._require_plan()

    def capacity(self, idea_ids: list[str] | None = None) -> dict:
        with self.repo.transaction():
            return check_capacity(self._require_plan()["ideen"], self.budgets, idea_ids)

    # -------------------------------------------------------------- Briefing
    def generate_briefing(self, idea_id: str) -> dict:
        with self.repo.transaction():
            plan = self._require_plan()
            idea = self._idea(plan, idea_id)
            briefing = self.ai.generate_briefing(copy.deepcopy(idea), copy.deepcopy(self.eingabe))
            validate_briefing(briefing, idea)
            self.repo.save_briefing(idea_id, briefing)
            return briefing

    # ---------------------------------------------------------------- Entwurf
    def create_draft(self, idea_id: str) -> dict:
        with self.repo.transaction():
            plan = self._require_plan()
            idea = self._idea(plan, idea_id)
            if self.repo.get_post(idea_id, for_update=True) is not None:
                raise WorkflowError("BEREITS_VORHANDEN", f"Für {idea_id} existiert schon ein Entwurf.", 409)
            briefing = self.repo.get_briefing(idea_id)
            if briefing is None:
                briefing = self.generate_briefing(idea_id)
            variants = {
                v["channel"]: Variant(
                    channel=v["channel"],
                    text=v["text"],
                    media_ref=None,
                    scheduled_at=v["scheduled_at"],
                    overlays=list(v["overlays"]),
                )
                for v in briefing["kanalvarianten"]
            }
            post = Post(idea_id=idea_id, author=idea["owner"], variants=variants)
            self._log(post, "Entwurf aus Briefing erstellt (Medienreferenzen fehlen noch)", idea["owner"])
            # Kapazität sichtbar machen: alle Prioritäten + vorhandene Entwürfe + dieser Beitrag
            existing_posts = self.repo.list_posts()
            active = [i["id"] for i in plan["ideen"] if i["rolle"] == "prio" or i["id"] in existing_posts]
            cap = check_capacity(plan["ideen"], self.budgets, active + [idea_id])
            self.repo.save_post(post)
            result = post.to_dict()
            result["kapazitaetswarnungen"] = cap["warnungen"]
            return result

    def get_post(self, idea_id: str) -> dict:
        with self.repo.transaction():
            return self._require_post(idea_id).to_dict()

    def list_posts(self) -> dict[str, dict]:
        with self.repo.transaction():
            return self.repo.list_posts()

    def edit(self, idea_id: str, editor: str, changes: dict[str, dict]) -> dict:
        """Ändert Inhalte. Jede inhaltliche Änderung nach Prüfung/Freigabe verwirft die Freigabe."""
        with self.repo.transaction():
            self._person(editor)
            post = self._require_post(idea_id, for_update=True)
            if post.state == State.UEBERGEBEN.value:
                raise WorkflowError("EINGEFROREN", "Beitrag wurde bereits übergeben; Änderungen nur als neuer Beitrag.", 409)
            before = post.hash
            for channel, fields in changes.items():
                if channel not in post.variants:
                    raise WorkflowError("VALIDATION", f"Kanal '{channel}' gehört nicht zu diesem Beitrag.", 422)
                for key, value in fields.items():
                    if key not in ("text", "media_ref", "scheduled_at", "overlays"):
                        raise WorkflowError("VALIDATION", f"Feld '{key}' ist nicht änderbar.", 422)
                    try:
                        setattr(post.variants[channel], key, value)
                    except ValidationError as exc:
                        raise WorkflowError(
                            "VALIDATION",
                            f"Ungültige Änderung für '{channel}.{key}'.",
                            422,
                            {"fehler": format_validation_errors(exc)},
                        ) from exc
            if post.hash == before:
                return post.to_dict()
            was = post.state
            post.version += 1
            post.state = State.ENTWURF.value
            post.approval = None
            msg = f"Inhalt geändert (v{post.version})"
            if was in (State.ZUR_PRUEFUNG.value, State.FREIGEGEBEN.value):
                msg += f"; Stand '{was}' verworfen, neue Prüfung und Freigabe erforderlich"
            self._log(post, msg, editor)
            self.repo.save_post(post)
            return post.to_dict()

    def submit(self, idea_id: str, by: str) -> dict:
        with self.repo.transaction():
            self._person(by)
            post = self._require_post(idea_id, for_update=True)
            if post.state != State.ENTWURF.value:
                raise WorkflowError("UNGUELTIGER_ZUSTAND", f"Zur Prüfung nur aus 'entwurf', aktuell '{post.state}'.", 409)
            missing = missing_fields(post.variants)
            if missing:
                raise WorkflowError("UNVOLLSTAENDIG", "Beitrag ist nicht vollständig zugeordnet.", 422, {"fehlend": missing})
            post.state = State.ZUR_PRUEFUNG.value
            self._log(post, "Zur Prüfung eingereicht", by, content_hash=post.hash)
            self.repo.save_post(post)
            return post.to_dict()

    def reject(self, idea_id: str, reviewer: str, comment: str) -> dict:
        with self.repo.transaction():
            self._person(reviewer)
            post = self._require_post(idea_id, for_update=True)
            if post.state != State.ZUR_PRUEFUNG.value:
                raise WorkflowError("UNGUELTIGER_ZUSTAND", f"Ablehnen nur in 'zur_pruefung', aktuell '{post.state}'.", 409)
            post.state = State.ENTWURF.value
            self._log(post, "Zurück in Entwurf", reviewer, kommentar=comment)
            self.repo.save_post(post)
            return post.to_dict()

    def approve(self, idea_id: str, approver: str, content_hash: str) -> dict:
        """Freigabe gilt genau für den übergebenen Inhalts-Hash (= die geprüfte Version)."""
        with self.repo.transaction():
            self._person(approver)
            post = self._require_post(idea_id, for_update=True)
            if post.state != State.ZUR_PRUEFUNG.value:
                raise WorkflowError("UNGUELTIGER_ZUSTAND", f"Freigabe nur in 'zur_pruefung', aktuell '{post.state}'.", 409)
            if approver == post.author:
                raise WorkflowError("EIGENFREIGABE", "Vier-Augen-Prinzip: Autor:in darf nicht selbst freigeben.", 403)
            if content_hash != post.hash:
                raise WorkflowError(
                    "HASH_ABWEICHUNG",
                    "Die Freigabe bezieht sich nicht auf die aktuelle Version.",
                    409,
                    {"aktuell": post.hash, "uebergeben": content_hash},
                )
            missing = missing_fields(post.variants)
            if missing:
                raise WorkflowError("UNVOLLSTAENDIG", "Beitrag ist nicht vollständig zugeordnet.", 422, {"fehlend": missing})
            post.approval = {
                "approver": approver,
                "content_hash": post.hash,
                "version": post.version,
                "approved_at": self._ts(),
                "umfang": "Text, Medienreferenz, Kanäle, Termine, Einblendungen",
            }
            post.state = State.FREIGEGEBEN.value
            self._log(post, "Freigegeben", approver, content_hash=post.hash)
            self.repo.save_post(post)
            return post.to_dict()

    # ---------------------------------------------------- Simulierte Übergabe
    def publish(self, idea_id: str) -> dict:
        """Übergibt GENAU EINMAL an die simulierte Publishing-Schnittstelle (PostgreSQL/outbox/).

        Idempotenzschlüssel = Idee + Inhalts-Hash. Ein zweiter Lauf, auch aus einem anderen Prozess,
        ist ein No-Op. Es wird nichts veröffentlicht.
        """
        with self.repo.transaction():
            post = self._require_post(idea_id, for_update=True)
            key = f"{post.idea_id}-{post.hash[:16]}"
            existing = self.repo.get_handover(key)
            if existing is not None:
                payload, location_ref = existing
                return self._already(post, payload, location_ref)
            if post.state != State.FREIGEGEBEN.value:
                raise WorkflowError(
                    "NICHT_FREIGEGEBEN",
                    f"Übergabe nur aus 'freigegeben', aktuell '{post.state}'.",
                    409,
                    {"zustand": post.state, "fehlend": missing_fields(post.variants)},
                )
            ap = post.approval
            if not ap or ap.get("content_hash") != post.hash:
                raise WorkflowError("HASH_ABWEICHUNG", "Freigabe passt nicht zum aktuellen Inhalt. Neue Prüfung nötig.", 409)
            missing = missing_fields(post.variants)
            if missing:
                raise WorkflowError("UNVOLLSTAENDIG", "Beitrag ist nicht vollständig zugeordnet.", 422, {"fehlend": missing})

            raw_payload = {
                "payload_version": 1,
                "simulated": True,
                "status": "UEBERGEBEN_SIMULIERT",
                "hinweis": "Nur an die simulierte Schnittstelle übergeben. Nichts wurde veröffentlicht.",
                "idempotency_key": key,
                "idea_id": post.idea_id,
                "post_version": post.version,
                "content_hash": post.hash,
                "approval": {"approver": ap["approver"], "approved_at": ap["approved_at"]},
                "handed_over_at": self._ts(),
                "items": [
                    {"channel": c, "text": v.text, "media_ref": v.media_ref, "scheduled_at": v.scheduled_at}
                    for c, v in sorted(post.variants.items())
                ],
            }
            payload = HandoverPayloadSchema.model_validate(raw_payload).model_dump()
            created, persisted_payload, location_ref = self.repo.create_handover_once(key, payload)
            if not created:
                return self._already(post, persisted_payload, location_ref)

            post.state = State.UEBERGEBEN.value
            self._log(post, "An simulierte Schnittstelle übergeben", ap["approver"], idempotency_key=key)
            self.repo.save_post(post)
            return {
                "ok": True,
                "status": "uebergeben_simuliert",
                "neu_uebergeben": True,
                "payload_datei": location_ref,
                "payload": persisted_payload,
            }

    def _already(self, post: Post, payload: dict, location_ref: str) -> dict:
        if post.state != State.UEBERGEBEN.value:  # Absturz zwischen Übergabe und Zustand: reparieren
            post.state = State.UEBERGEBEN.value
            self._log(post, "Zustand nach früherer Übergabe nachgezogen")
        self._log(post, "Erneuter Übergabeversuch ignoriert (bereits übergeben)")
        self.repo.save_post(post)
        return {
            "ok": True,
            "status": "bereits_uebergeben",
            "neu_uebergeben": False,
            "payload_datei": location_ref,
            "payload": payload,
        }

    # ------------------------------------------------------------------ Bericht
    def handovers(self) -> list[dict]:
        with self.repo.transaction():
            return self.repo.list_handovers()

    def weekly_report(self) -> str:
        with self.repo.transaction():
            plan = self._require_plan()
            posts = self.repo.list_posts()
            handovers = self.repo.list_handovers()
            text = build_week_report(
                plan,
                posts,
                handovers,
                self.eingabe,
                self.budgets,
                check_capacity(plan["ideen"], self.budgets),
                self._ts(),
            )
            self.repo.save_report(plan["kw"], text)
            return text

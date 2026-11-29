"""Persistenz-Repositories: Normalisiertes PostgreSQL-Schema (Integer-IDs/FKs) und JSON-Dateispeicher."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import threading
from typing import Iterator, Protocol

from sqlalchemy import Engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .db import check_db_connection, get_session_factory, init_db
from .domain import Post
from .models import (
    ApprovalORM,
    BriefingChannelVariantORM,
    BriefingEquipmentORM,
    BriefingORM,
    BriefingPhaseEffortORM,
    BriefingProductionStepORM,
    BriefingTextOverlayORM,
    BriefingVariantOverlayORM,
    EmployeeORM,
    HandoverItemORM,
    HandoverORM,
    IdeaChannelScheduleORM,
    IdeaEffortORM,
    IdeaInspirationORM,
    PlanIdeaORM,
    PostHistoryEventORM,
    PostORM,
    PostVariantORM,
    PostVariantOverlayORM,
    PostVersionORM,
    WeeklyPlanORM,
    WeeklyReportORM,
)
from .planner import check_capacity


class WorkflowRepository(Protocol):
    backend_name: str

    def is_connected(self) -> bool: ...

    def transaction(self): ...

    def sync_employees(self, budgets: dict[str, int]) -> None: ...

    def get_plan(self) -> dict | None: ...

    def save_plan(self, plan: dict) -> None: ...

    def get_briefing(self, idea_id: str) -> dict | None: ...

    def save_briefing(self, idea_id: str, briefing: dict) -> None: ...

    def get_post(self, idea_id: str, *, for_update: bool = False) -> Post | None: ...

    def list_posts(self) -> dict[str, dict]: ...

    def save_post(self, post: Post) -> None: ...

    def get_handover(self, idempotency_key: str) -> tuple[dict, str] | None: ...

    def create_handover_once(self, idempotency_key: str, payload: dict) -> tuple[bool, dict, str]: ...

    def list_handovers(self) -> list[dict]: ...

    def save_report(self, kw: int, text: str) -> str: ...


class JsonFileRepository:
    """Dateibasierte Persistenz (state.json + outbox/), kompatibel mit Standardbibliothek-Tests."""

    backend_name = "json"

    def __init__(self, data_dir: str | Path):
        self.dir = Path(data_dir)
        self.outbox = self.dir / "outbox"
        self.outbox.mkdir(parents=True, exist_ok=True)
        self.state_file = self.dir / "state.json"
        self._lock = threading.RLock()

    def is_connected(self) -> bool:
        return self.dir.exists()

    @contextmanager
    def transaction(self) -> Iterator[None]:
        with self._lock:
            yield

    def sync_employees(self, budgets: dict[str, int]) -> None:
        return None

    def _read(self) -> dict:
        if not self.state_file.exists():
            return {"plan": None, "briefings": {}, "posts": {}}
        return json.loads(self.state_file.read_text("utf-8"))

    def _write(self, st: dict) -> None:
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(st, ensure_ascii=False, indent=2), "utf-8")
        os.replace(tmp, self.state_file)

    def get_plan(self) -> dict | None:
        return self._read()["plan"]

    def save_plan(self, plan: dict) -> None:
        st = self._read()
        st["plan"] = plan
        self._write(st)

    def get_briefing(self, idea_id: str) -> dict | None:
        return self._read()["briefings"].get(idea_id)

    def save_briefing(self, idea_id: str, briefing: dict) -> None:
        st = self._read()
        st["briefings"][idea_id] = briefing
        self._write(st)

    def get_post(self, idea_id: str, *, for_update: bool = False) -> Post | None:
        raw = self._read()["posts"].get(idea_id)
        return Post.from_dict(raw) if raw is not None else None

    def list_posts(self) -> dict[str, dict]:
        return dict(self._read()["posts"])

    def save_post(self, post: Post) -> None:
        st = self._read()
        st["posts"][post.idea_id] = post.to_dict()
        self._write(st)

    def get_handover(self, idempotency_key: str) -> tuple[dict, str] | None:
        out_file = self.outbox / f"{idempotency_key}.json"
        if not out_file.exists():
            return None
        return json.loads(out_file.read_text("utf-8")), str(out_file)

    def create_handover_once(self, idempotency_key: str, payload: dict) -> tuple[bool, dict, str]:
        out_file = self.outbox / f"{idempotency_key}.json"
        try:
            with open(out_file, "x", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2)
            return True, payload, str(out_file)
        except FileExistsError:
            return False, json.loads(out_file.read_text("utf-8")), str(out_file)

    def list_handovers(self) -> list[dict]:
        return [json.loads(p.read_text("utf-8")) for p in sorted(self.outbox.glob("*.json"))]

    def save_report(self, kw: int, text: str) -> str:
        report_file = self.dir / f"wochenuebersicht_KW{kw}.txt"
        report_file.write_text(text, "utf-8")
        return str(report_file)


class PostgresRepository:
    """Normalisierte PostgreSQL-Persistenz über SQLAlchemy-ORM."""

    backend_name = "postgresql"

    def __init__(self, engine: Engine, data_dir: str | Path | None = None, *, auto_init: bool = True):
        self.engine = engine
        self.dir = Path(data_dir) if data_dir else None
        if self.dir:
            self.dir.mkdir(parents=True, exist_ok=True)
        self._session_factory = get_session_factory(engine)
        self._lock = threading.RLock()
        self._current_session: ContextVar[Session | None] = ContextVar(
            f"pg_session_{id(self)}", default=None
        )
        self.initialized = False
        if auto_init:
            init_db(self.engine)
            self.initialized = True

    def is_connected(self) -> bool:
        return check_db_connection(self.engine)

    @contextmanager
    def transaction(self) -> Iterator[None]:
        with self._lock:
            existing = self._current_session.get()
            if existing is not None:
                yield
                return
            session = self._session_factory()
            token = self._current_session.set(session)
            try:
                yield
                session.commit()
            except Exception:
                session.rollback()
                raise
            finally:
                self._current_session.reset(token)
                session.close()

    def _session(self) -> Session:
        session = self._current_session.get()
        if session is None:
            raise RuntimeError("PostgresRepository-Zugriff außerhalb von transaction().")
        return session

    def _employee_ids_by_name(self) -> dict[str, int]:
        rows = self._session().execute(select(EmployeeORM)).scalars().all()
        return {row.name: row.id for row in rows}

    def _idea_by_code(self, idea_code: str) -> PlanIdeaORM | None:
        return self._session().execute(
            select(PlanIdeaORM).where(PlanIdeaORM.idea_code == idea_code)
        ).scalar_one_or_none()

    def sync_employees(self, budgets: dict[str, int]) -> None:
        s = self._session()
        existing = {
            row.name: row
            for row in s.execute(select(EmployeeORM)).scalars().all()
        }
        for name, budget in budgets.items():
            row = existing.get(name)
            if row is None:
                s.add(EmployeeORM(name=name, weekly_budget_min=budget))
            else:
                row.weekly_budget_min = budget
        s.flush()

    # ------------------------------------------------------------------ Plan
    def get_plan(self) -> dict | None:
        s = self._session()
        plan_row = s.execute(
            select(WeeklyPlanORM).order_by(WeeklyPlanORM.updated_at.desc()).limit(1)
        ).scalar_one_or_none()
        if plan_row is None:
            return None

        ideen = [
            {
                "id": idea.idea_code,
                "rolle": idea.rolle,
                "thema": idea.thema,
                "kanaele": [cs.channel for cs in idea.channel_schedules],
                "format": idea.format,
                "owner": idea.owner.name,
                "supporter": idea.supporter.name,
                "termine": {cs.channel: cs.scheduled_at for cs in idea.channel_schedules},
                "aufwand_min": {ef.employee.name: ef.minutes for ef in idea.efforts},
                "status": idea.status,
                "inspiration_ids": [ins.inspiration_code for ins in idea.inspirations],
                "evidenz": idea.evidenz,
                "begruendung": idea.begruendung,
            }
            for idea in plan_row.ideas
        ]

        employees = s.execute(select(EmployeeORM)).scalars().all()
        budgets = {emp.name: emp.weekly_budget_min for emp in employees}
        result: dict = {
            "kw": plan_row.kw,
            "begruendung": plan_row.begruendung,
            "ideen": ideen,
            "kapazitaet": check_capacity(ideen, budgets) if budgets else {"ok": plan_row.capacity_ok},
        }
        if plan_row.ai_provider is not None:
            result["ki_quelle"] = {
                "anbieter": plan_row.ai_provider,
                "simuliert": plan_row.ai_simulated,
                "hinweis": plan_row.ai_hint,
            }
        return result

    def save_plan(self, plan: dict) -> None:
        s = self._session()
        now = datetime.now(timezone.utc)
        emp_ids = self._employee_ids_by_name()
        ai_meta = plan.get("ki_quelle") or {}
        capacity_ok = bool((plan.get("kapazitaet") or {}).get("ok", True))

        plan_row = s.execute(
            select(WeeklyPlanORM).where(WeeklyPlanORM.kw == plan["kw"])
        ).scalar_one_or_none()
        if plan_row is None:
            plan_row = WeeklyPlanORM(
                kw=plan["kw"],
                begruendung=plan["begruendung"],
                ai_provider=ai_meta.get("anbieter"),
                ai_simulated=bool(ai_meta.get("simuliert", True)),
                ai_hint=ai_meta.get("hinweis"),
                capacity_ok=capacity_ok,
                created_at=now,
                updated_at=now,
            )
            s.add(plan_row)
            s.flush()
        else:
            plan_row.begruendung = plan["begruendung"]
            plan_row.ai_provider = ai_meta.get("anbieter")
            plan_row.ai_simulated = bool(ai_meta.get("simuliert", True))
            plan_row.ai_hint = ai_meta.get("hinweis")
            plan_row.capacity_ok = capacity_ok
            plan_row.updated_at = now

        existing_by_code = {idea.idea_code: idea for idea in plan_row.ideas}
        incoming_codes = {item["id"] for item in plan["ideen"]}
        for stale_code in list(existing_by_code):
            if stale_code not in incoming_codes:
                plan_row.ideas.remove(existing_by_code.pop(stale_code))
        s.flush()

        for pos, item in enumerate(plan["ideen"]):
            idea_row = existing_by_code.get(item["id"])
            if idea_row is None:
                idea_row = PlanIdeaORM(
                    idea_code=item["id"],
                    plan_id=plan_row.id,
                    position=pos,
                    rolle=item["rolle"],
                    thema=item["thema"],
                    format=item["format"],
                    owner_id=emp_ids[item["owner"]],
                    supporter_id=emp_ids[item["supporter"]],
                    status=item["status"],
                    evidenz=item["evidenz"],
                    begruendung=item["begruendung"],
                )
                plan_row.ideas.append(idea_row)
                s.flush()
            else:
                idea_row.position = pos
                idea_row.rolle = item["rolle"]
                idea_row.thema = item["thema"]
                idea_row.format = item["format"]
                idea_row.owner_id = emp_ids[item["owner"]]
                idea_row.supporter_id = emp_ids[item["supporter"]]
                idea_row.status = item["status"]
                idea_row.evidenz = item["evidenz"]
                idea_row.begruendung = item["begruendung"]
                idea_row.channel_schedules.clear()
                idea_row.efforts.clear()
                idea_row.inspirations.clear()
                s.flush()

            for ch_pos, channel in enumerate(item["kanaele"]):
                idea_row.channel_schedules.append(
                    IdeaChannelScheduleORM(
                        idea_id=idea_row.id,
                        channel=channel,
                        position=ch_pos,
                        scheduled_at=item["termine"][channel],
                    )
                )
            for emp_name, minutes in item["aufwand_min"].items():
                idea_row.efforts.append(
                    IdeaEffortORM(idea_id=idea_row.id, employee_id=emp_ids[emp_name], minutes=minutes)
                )
            for ins_pos, insp_code in enumerate(item["inspiration_ids"]):
                idea_row.inspirations.append(
                    IdeaInspirationORM(idea_id=idea_row.id, inspiration_code=insp_code, position=ins_pos)
                )
        s.flush()

    # -------------------------------------------------------------- Briefing
    def get_briefing(self, idea_id: str) -> dict | None:
        idea_row = self._idea_by_code(idea_id)
        if idea_row is None or idea_row.briefing is None:
            return None
        row = idea_row.briefing

        phases: dict[str, dict[str, int]] = {}
        for eff in row.phase_efforts:
            phases.setdefault(eff.phase, {})[eff.employee.name] = eff.minutes

        result: dict = {
            "idea_id": idea_row.idea_code,
            "einstieg": row.einstieg,
            "beitragstext": row.beitragstext,
            "produktionsplan": [
                {
                    "nr": step.nr,
                    "einstellung": step.einstellung,
                    "dauer_s": step.dauer_s,
                    "hinweis": step.hinweis,
                }
                for step in row.production_steps
            ],
            "texteinblendungen": [ov.text for ov in row.text_overlays],
            "titelbild_idee": row.titelbild_idee,
            "termin_einladung": {
                "text": row.termin_einladung_text,
                "link": row.termin_einladung_link,
            },
            "kanalvarianten": [
                {
                    "channel": var.channel,
                    "text": var.text,
                    "overlays": [ov.overlay_text for ov in var.overlays],
                    "scheduled_at": var.scheduled_at,
                    **({"unterschied": var.unterschied} if var.unterschied is not None else {}),
                }
                for var in row.channel_variants
            ],
            "aufwand_phasen": phases,
        }
        if any(v is not None for v in (row.rahmen_format, row.rahmen_ort, row.rahmen_ton)) or row.equipment_items:
            result["rahmen"] = {
                "format": row.rahmen_format,
                "ort": row.rahmen_ort,
                "equipment": [eq.item for eq in row.equipment_items],
                "ton": row.rahmen_ton,
            }
        if row.aufwand_details is not None:
            result["aufwand_details"] = row.aufwand_details
        if row.ai_provider is not None:
            result["ki_quelle"] = {
                "anbieter": row.ai_provider,
                "simuliert": row.ai_simulated,
                "hinweis": row.ai_hint,
            }
        return result

    def save_briefing(self, idea_id: str, briefing: dict) -> None:
        s = self._session()
        now = datetime.now(timezone.utc)
        emp_ids = self._employee_ids_by_name()
        idea_row = self._idea_by_code(idea_id)
        if idea_row is None:
            raise ValueError(f"PlanIdea '{idea_id}' nicht gefunden.")

        rahmen = briefing.get("rahmen") or {}
        invite = briefing["termin_einladung"]
        ai_meta = briefing.get("ki_quelle") or {}

        row = idea_row.briefing
        if row is None:
            row = BriefingORM(
                idea_id=idea_row.id,
                einstieg=briefing["einstieg"],
                beitragstext=briefing["beitragstext"],
                titelbild_idee=briefing["titelbild_idee"],
                termin_einladung_text=invite["text"],
                termin_einladung_link=invite["link"],
                rahmen_format=rahmen.get("format"),
                rahmen_ort=rahmen.get("ort"),
                rahmen_ton=rahmen.get("ton"),
                aufwand_details=briefing.get("aufwand_details"),
                ai_provider=ai_meta.get("anbieter"),
                ai_simulated=bool(ai_meta.get("simuliert", True)),
                ai_hint=ai_meta.get("hinweis"),
                created_at=now,
                updated_at=now,
            )
            s.add(row)
        else:
            row.einstieg = briefing["einstieg"]
            row.beitragstext = briefing["beitragstext"]
            row.titelbild_idee = briefing["titelbild_idee"]
            row.termin_einladung_text = invite["text"]
            row.termin_einladung_link = invite["link"]
            row.rahmen_format = rahmen.get("format")
            row.rahmen_ort = rahmen.get("ort")
            row.rahmen_ton = rahmen.get("ton")
            row.aufwand_details = briefing.get("aufwand_details")
            row.ai_provider = ai_meta.get("anbieter")
            row.ai_simulated = bool(ai_meta.get("simuliert", True))
            row.ai_hint = ai_meta.get("hinweis")
            row.updated_at = now
            row.production_steps.clear()
            row.text_overlays.clear()
            row.equipment_items.clear()
            row.channel_variants.clear()
            row.phase_efforts.clear()
        s.flush()

        for step in briefing["produktionsplan"]:
            row.production_steps.append(
                BriefingProductionStepORM(
                    briefing_id=row.id,
                    nr=step["nr"],
                    einstellung=step["einstellung"],
                    dauer_s=step.get("dauer_s"),
                    hinweis=step.get("hinweis", ""),
                )
            )
        for pos, text in enumerate(briefing["texteinblendungen"]):
            row.text_overlays.append(
                BriefingTextOverlayORM(briefing_id=row.id, position=pos, text=text)
            )
        for pos, eq_item in enumerate(rahmen.get("equipment", [])):
            row.equipment_items.append(
                BriefingEquipmentORM(briefing_id=row.id, position=pos, item=eq_item)
            )
        for pos, var in enumerate(briefing["kanalvarianten"]):
            var_orm = BriefingChannelVariantORM(
                briefing_id=row.id,
                channel=var["channel"],
                position=pos,
                text=var["text"],
                scheduled_at=var["scheduled_at"],
                unterschied=var.get("unterschied"),
            )
            row.channel_variants.append(var_orm)
            s.flush()
            for ov_pos, ov_text in enumerate(var.get("overlays", [])):
                var_orm.overlays.append(
                    BriefingVariantOverlayORM(
                        briefing_variant_id=var_orm.id,
                        position=ov_pos,
                        overlay_text=ov_text,
                    )
                )
        for phase, emp_map in briefing["aufwand_phasen"].items():
            for emp_name, minutes in emp_map.items():
                row.phase_efforts.append(
                    BriefingPhaseEffortORM(
                        briefing_id=row.id,
                        phase=phase,
                        employee_id=emp_ids[emp_name],
                        minutes=minutes,
                    )
                )
        s.flush()

    # ------------------------------------------------------------------ Post
    @staticmethod
    def _post_from_orm(row: PostORM) -> Post:
        variants = {
            v.channel: {
                "channel": v.channel,
                "text": v.text,
                "media_ref": v.media_ref,
                "scheduled_at": v.scheduled_at,
                "overlays": [ov.text for ov in v.overlays],
            }
            for v in row.variants
        }
        active_approvals = [ap for ap in row.approvals if ap.is_active]
        approval_dict = None
        if active_approvals:
            ap = active_approvals[-1]
            approval_dict = {
                "approver": ap.approver.name,
                "content_hash": ap.content_hash,
                "version": ap.version_number,
                "approved_at": ap.approved_at,
                "umfang": ap.umfang,
            }
        history = []
        for ev in row.events:
            entry = {
                "zeit": ev.zeit,
                "ereignis": ev.ereignis,
                "von": ev.actor.name if ev.actor is not None else None,
                "version": ev.version,
                "zustand": ev.zustand,
            }
            if ev.content_hash is not None:
                entry["content_hash"] = ev.content_hash
            if ev.kommentar is not None:
                entry["kommentar"] = ev.kommentar
            if ev.idempotency_key is not None:
                entry["idempotency_key"] = ev.idempotency_key
            history.append(entry)

        return Post.from_dict({
            "idea_id": row.idea.idea_code,
            "author": row.author.name,
            "state": row.state,
            "version": row.current_version,
            "variants": variants,
            "approval": approval_dict,
            "history": history,
        })

    def _post_row_by_idea_code(self, idea_code: str, *, for_update: bool = False) -> PostORM | None:
        stmt = (
            select(PostORM)
            .join(PlanIdeaORM, PostORM.idea_id == PlanIdeaORM.id)
            .where(PlanIdeaORM.idea_code == idea_code)
        )
        if for_update:
            stmt = stmt.with_for_update()
        return self._session().execute(stmt).scalar_one_or_none()

    def get_post(self, idea_id: str, *, for_update: bool = False) -> Post | None:
        row = self._post_row_by_idea_code(idea_id, for_update=for_update)
        return self._post_from_orm(row) if row is not None else None

    def list_posts(self) -> dict[str, dict]:
        rows = (
            self._session()
            .execute(
                select(PostORM)
                .join(PlanIdeaORM, PostORM.idea_id == PlanIdeaORM.id)
                .order_by(PlanIdeaORM.idea_code)
            )
            .scalars()
            .all()
        )
        return {row.idea.idea_code: self._post_from_orm(row).to_dict() for row in rows}

    def save_post(self, post: Post) -> None:
        s = self._session()
        now = datetime.now(timezone.utc)
        emp_ids = self._employee_ids_by_name()
        idea_row = self._idea_by_code(post.idea_id)
        if idea_row is None:
            raise ValueError(f"PlanIdea '{post.idea_id}' nicht gefunden.")
        data = post.to_dict()

        row = s.execute(select(PostORM).where(PostORM.idea_id == idea_row.id)).scalar_one_or_none()
        if row is None:
            row = PostORM(
                idea_id=idea_row.id,
                author_id=emp_ids[data["author"]],
                state=data["state"],
                current_version=data["version"],
                current_content_hash=data["content_hash"],
                created_at=now,
                updated_at=now,
            )
            s.add(row)
        else:
            row.author_id = emp_ids[data["author"]]
            row.state = data["state"]
            row.current_version = data["version"]
            row.current_content_hash = data["content_hash"]
            row.updated_at = now
            row.variants.clear()
        s.flush()

        for channel, v in sorted(post.variants.items()):
            var_orm = PostVariantORM(
                post_id=row.id,
                channel=channel,
                text=v.text,
                media_ref=v.media_ref,
                scheduled_at=v.scheduled_at,
            )
            row.variants.append(var_orm)
            s.flush()
            for pos, ov_text in enumerate(v.overlays):
                var_orm.overlays.append(
                    PostVariantOverlayORM(
                        post_variant_id=var_orm.id,
                        position=pos,
                        text=ov_text,
                    )
                )

        version_row = s.execute(
            select(PostVersionORM).where(
                PostVersionORM.post_id == row.id,
                PostVersionORM.version_number == post.version,
            )
        ).scalar_one_or_none()
        if version_row is None:
            actor_name = (post.history[-1].get("von") if post.history else None) or post.author
            version_row = PostVersionORM(
                post_id=row.id,
                version_number=post.version,
                content_hash=data["content_hash"],
                created_by_id=emp_ids[actor_name],
                created_at=now,
            )
            row.versions.append(version_row)
            s.flush()

        ap = data["approval"]
        if ap is None:
            for existing_ap in row.approvals:
                existing_ap.is_active = False
        else:
            target_version = s.execute(
                select(PostVersionORM).where(
                    PostVersionORM.post_id == row.id,
                    PostVersionORM.version_number == ap["version"],
                )
            ).scalar_one()
            approver_id = emp_ids[ap["approver"]]
            matching = [
                existing_ap
                for existing_ap in row.approvals
                if existing_ap.is_active
                and existing_ap.post_version_id == target_version.id
                and existing_ap.approver_id == approver_id
                and existing_ap.content_hash == ap["content_hash"]
                and existing_ap.approved_at == ap["approved_at"]
            ]
            if not matching:
                for existing_ap in row.approvals:
                    existing_ap.is_active = False
                row.approvals.append(
                    ApprovalORM(
                        post_id=row.id,
                        post_version_id=target_version.id,
                        approver_id=approver_id,
                        version_number=ap["version"],
                        content_hash=ap["content_hash"],
                        approved_at=ap["approved_at"],
                        umfang=ap["umfang"],
                        is_active=True,
                    )
                )

        if len(post.history) < len(row.events):
            row.events.clear()
            s.flush()
        for pos in range(len(row.events), len(post.history)):
            ev = post.history[pos]
            actor_name = ev.get("von")
            row.events.append(
                PostHistoryEventORM(
                    post_id=row.id,
                    position=pos,
                    zeit=ev["zeit"],
                    ereignis=ev["ereignis"],
                    actor_id=emp_ids[actor_name] if actor_name is not None else None,
                    version=ev["version"],
                    zustand=ev["zustand"],
                    content_hash=ev.get("content_hash"),
                    kommentar=ev.get("kommentar"),
                    idempotency_key=ev.get("idempotency_key"),
                )
            )
        s.flush()

    # -------------------------------------------------------------- Übergabe
    @staticmethod
    def _handover_ref(idempotency_key: str) -> str:
        return f"postgres://handovers/{idempotency_key}"

    @staticmethod
    def _handover_to_dict(row: HandoverORM) -> dict:
        return {
            "payload_version": row.payload_version,
            "simulated": row.simulated,
            "status": row.status,
            "hinweis": row.hinweis,
            "idempotency_key": row.idempotency_key,
            "idea_id": row.post.idea.idea_code,
            "post_version": row.post_version,
            "content_hash": row.content_hash,
            "approval": {
                "approver": row.approver.name,
                "approved_at": row.approved_at,
            },
            "handed_over_at": row.handed_over_at,
            "items": [
                {
                    "channel": item.channel,
                    "text": item.text,
                    "media_ref": item.media_ref,
                    "scheduled_at": item.scheduled_at,
                }
                for item in row.items
            ],
        }

    def get_handover(self, idempotency_key: str) -> tuple[dict, str] | None:
        row = self._session().execute(
            select(HandoverORM).where(HandoverORM.idempotency_key == idempotency_key)
        ).scalar_one_or_none()
        if row is None:
            return None
        return self._handover_to_dict(row), self._handover_ref(idempotency_key)

    def create_handover_once(self, idempotency_key: str, payload: dict) -> tuple[bool, dict, str]:
        s = self._session()
        existing = s.execute(
            select(HandoverORM).where(HandoverORM.idempotency_key == idempotency_key)
        ).scalar_one_or_none()
        if existing is not None:
            return False, self._handover_to_dict(existing), self._handover_ref(idempotency_key)

        emp_ids = self._employee_ids_by_name()
        post_row = self._post_row_by_idea_code(payload["idea_id"])
        if post_row is None:
            raise ValueError(f"Post '{payload['idea_id']}' nicht gefunden.")
        version_row = s.execute(
            select(PostVersionORM).where(
                PostVersionORM.post_id == post_row.id,
                PostVersionORM.version_number == payload["post_version"],
            )
        ).scalar_one()
        approval_row = s.execute(
            select(ApprovalORM)
            .where(
                ApprovalORM.post_id == post_row.id,
                ApprovalORM.post_version_id == version_row.id,
                ApprovalORM.is_active.is_(True),
            )
            .order_by(ApprovalORM.id.desc())
            .limit(1)
        ).scalar_one()

        row = HandoverORM(
            idempotency_key=idempotency_key,
            post_id=post_row.id,
            post_version_id=version_row.id,
            approval_id=approval_row.id,
            approver_id=emp_ids[payload["approval"]["approver"]],
            payload_version=payload["payload_version"],
            simulated=payload["simulated"],
            status=payload["status"],
            hinweis=payload["hinweis"],
            post_version=payload["post_version"],
            content_hash=payload["content_hash"],
            approved_at=payload["approval"]["approved_at"],
            handed_over_at=payload["handed_over_at"],
            handed_over_ts=datetime.fromisoformat(payload["handed_over_at"]),
        )
        try:
            with s.begin_nested():
                s.add(row)
                s.flush()
                for item in payload["items"]:
                    row.items.append(
                        HandoverItemORM(
                            handover_id=row.id,
                            channel=item["channel"],
                            text=item["text"],
                            media_ref=item["media_ref"],
                            scheduled_at=item["scheduled_at"],
                        )
                    )
                s.flush()
            return True, self._handover_to_dict(row), self._handover_ref(idempotency_key)
        except IntegrityError:
            existing = s.execute(
                select(HandoverORM).where(HandoverORM.idempotency_key == idempotency_key)
            ).scalar_one()
            return False, self._handover_to_dict(existing), self._handover_ref(idempotency_key)

    def list_handovers(self) -> list[dict]:
        rows = self._session().execute(
            select(HandoverORM).order_by(HandoverORM.handed_over_ts, HandoverORM.idempotency_key)
        ).scalars().all()
        return [self._handover_to_dict(row) for row in rows]

    def save_report(self, kw: int, text: str) -> str:
        s = self._session()
        now = datetime.now(timezone.utc)
        plan_row = s.execute(select(WeeklyPlanORM).where(WeeklyPlanORM.kw == kw)).scalar_one()
        row = s.execute(select(WeeklyReportORM).where(WeeklyReportORM.plan_id == plan_row.id)).scalar_one_or_none()
        if row is None:
            s.add(WeeklyReportORM(plan_id=plan_row.id, content=text, updated_at=now))
        else:
            row.content = text
            row.updated_at = now
        s.flush()
        if self.dir:
            report_file = self.dir / f"wochenuebersicht_KW{kw}.txt"
            report_file.write_text(text, "utf-8")
            return str(report_file)
        return f"postgres://weekly_reports/{kw}"

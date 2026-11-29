"""Tests für Pydantic-Validierung und normalisiertes PostgreSQL-/SQLAlchemy-Schema."""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
import json
import os
import tempfile
import unittest
from pathlib import Path

try:
    from pydantic import ValidationError
    from sqlalchemy import JSON, Integer, select
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.orm import Session
    from app.ai import BASE, MockAIProvider
    from app.db import check_db_connection, create_db_engine, normalize_database_url
    from app.domain import Post, Variant, WorkflowError
    from app.models import (
        ApprovalORM,
        Base,
        EmployeeORM,
        HandoverItemORM,
        HandoverORM,
        PlanIdeaORM,
        PostORM,
        PostVariantORM,
        PostVersionORM,
    )
    from app.planner import validate_briefing, validate_plan
    from app.repository import PostgresRepository
    from app.schemas import EditRequest, InputConfig, VariantChange
    from app.workflow import Workflow
    HAS_DEPS = True
except ImportError:  # pragma: no cover
    HAS_DEPS = False

try:
    from fastapi.testclient import TestClient
    from app.main import create_app
    HAS_FASTAPI = True
except ImportError:  # pragma: no cover
    HAS_FASTAPI = False

FIXED = datetime(2026, 11, 28, 9, 0, tzinfo=timezone(timedelta(hours=1)))


@unittest.skipUnless(HAS_DEPS, "Pydantic/SQLAlchemy nicht installiert")
class TestPydanticValidation(unittest.TestCase):
    def setUp(self):
        self.eingabe = json.loads((BASE / "data" / "input.json").read_text("utf-8"))
        self.mock = MockAIProvider()

    def test_input_config_valid_and_rejects_invalid_budget(self):
        cfg = InputConfig.model_validate(self.eingabe)
        self.assertEqual(cfg.planungswoche.kw, 49)

        bad = copy.deepcopy(self.eingabe)
        bad["personenzeiten_min_pro_woche"]["Person A"] = True
        with self.assertRaises(ValidationError):
            InputConfig.model_validate(bad)

        bad_neg = copy.deepcopy(self.eingabe)
        bad_neg["personenzeiten_min_pro_woche"]["Person A"] = -10
        with self.assertRaises(ValidationError):
            InputConfig.model_validate(bad_neg)

    def test_plan_validation_rejects_missing_timezone_and_bad_evidence(self):
        plan = self.mock.generate_plan(self.eingabe)
        plan["ideen"][0]["termine"]["tiktok"] = "2026-12-01T17:30:00"
        plan["ideen"][1]["evidenz"] = "bestaetigt"
        with self.assertRaises(WorkflowError) as cm:
            validate_plan(plan, self.eingabe)
        self.assertEqual(cm.exception.code, "KI_AUSGABE_UNGUELTIG")
        joined = " ".join(cm.exception.details["fehler"])
        self.assertIn("ISO-Zeitstempel", joined)
        self.assertIn("bestaetigt", joined)

    def test_briefing_validation_rejects_forbidden_word_and_external_link(self):
        plan = self.mock.generate_plan(self.eingabe)
        idea = plan["ideen"][0]
        briefing = self.mock.generate_briefing(idea, self.eingabe)
        briefing["kanalvarianten"][0]["text"] += " Garantiert ohne Risiko!"
        briefing["termin_einladung"]["link"] = "https://evil.example.org/termin"
        with self.assertRaises(WorkflowError) as cm:
            validate_briefing(briefing, idea)
        self.assertEqual(cm.exception.code, "KI_AUSGABE_UNGUELTIG")
        joined = " ".join(cm.exception.details["fehler"])
        self.assertIn("garantiert", joined)
        self.assertIn("example.com", joined)

    def test_variant_and_api_request_validation(self):
        with self.assertRaises(ValidationError):
            Variant(channel="tiktok", text="hi", scheduled_at="2026-12-01T17:30:00")
        with self.assertRaises(ValidationError):
            VariantChange(scheduled_at="ungueltig")
        with self.assertRaises(ValidationError):
            EditRequest(editor="   ", changes={"tiktok": VariantChange(text="ok")})


@unittest.skipUnless(HAS_DEPS, "Pydantic/SQLAlchemy nicht installiert")
class TestDatabaseRepository(unittest.TestCase):
    def setUp(self):
        self.eingabe = json.loads((BASE / "data" / "input.json").read_text("utf-8"))
        self.db_url = os.environ.get("TEST_DATABASE_URL", "sqlite:///:memory:")
        self.engine = create_db_engine(self.db_url)
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = PostgresRepository(self.engine, data_dir=Path(self._tmp.name), auto_init=True)
        self.wf = Workflow(
            data_dir=Path(self._tmp.name),
            ai=MockAIProvider(),
            eingabe=self.eingabe,
            now=lambda: FIXED,
            repository=self.repo,
        )

    def tearDown(self):
        self.engine.dispose()
        self._tmp.cleanup()

    def test_schema_is_fully_normalized_without_json_columns_and_has_integer_pk_fk(self):
        for table in Base.metadata.tables.values():
            pk_cols = list(table.primary_key.columns)
            self.assertEqual(len(pk_cols), 1, f"{table.name} muss genau einen PK haben")
            self.assertEqual(pk_cols[0].name, "id", f"{table.name} PK muss 'id' heißen")
            self.assertIsInstance(pk_cols[0].type, Integer, f"{table.name}.id muss Integer sein")

            for col in table.columns:
                self.assertNotIsInstance(
                    col.type,
                    JSON,
                    f"Spalte {table.name}.{col.name} darf kein JSON-Blob sein",
                )
            for fk in table.foreign_keys:
                self.assertIsInstance(
                    fk.parent.type,
                    Integer,
                    f"FK-Spalte {table.name}.{fk.parent.name} muss Integer sein",
                )
                self.assertIsInstance(
                    fk.column.type,
                    Integer,
                    f"FK-Ziel {fk.column.table.name}.{fk.column.name} muss Integer sein",
                )

        expected_fks = {
            "plan_ideas": {"weekly_plans", "employees"},
            "idea_efforts": {"plan_ideas", "employees"},
            "briefings": {"plan_ideas"},
            "briefing_phase_efforts": {"briefings", "employees"},
            "posts": {"plan_ideas", "employees"},
            "post_variants": {"posts"},
            "post_versions": {"posts", "employees"},
            "approvals": {"posts", "post_versions", "employees"},
            "post_history_events": {"posts", "employees"},
            "handovers": {"posts", "post_versions", "approvals", "employees"},
            "handover_items": {"handovers"},
        }
        for table_name, target_tables in expected_fks.items():
            actual = {fk.column.table.name for fk in Base.metadata.tables[table_name].foreign_keys}
            self.assertTrue(
                target_tables.issubset(actual),
                f"{table_name} fehlen FKs auf {target_tables - actual}",
            )

    def test_normalize_database_url(self):
        self.assertEqual(
            normalize_database_url("postgresql://u:p@db:5432/app"),
            "postgresql+psycopg://u:p@db:5432/app",
        )
        self.assertEqual(
            normalize_database_url("postgres://u:p@db:5432/app"),
            "postgresql+psycopg://u:p@db:5432/app",
        )

    def test_full_relational_workflow_versions_approvals_and_idempotency(self):
        self.assertTrue(check_db_connection(self.engine))
        plan = self.wf.generate_plan()
        self.assertEqual(plan["kw"], 49)
        self.assertEqual(self.wf.get_plan()["ideen"][0]["id"], "W-01")
        # Erneute Plan-Generierung aktualisiert bestehende Relationen sauber
        self.wf.generate_plan()

        briefing = self.wf.generate_briefing("W-01")
        with self.repo.transaction():
            loaded_briefing = self.repo.get_briefing("W-01")
        self.assertEqual(loaded_briefing, briefing)

        self.wf.create_draft("W-01")
        self.wf.edit("W-01", "Person B", {
            "tiktok": {"media_ref": "media/w01_tiktok_v1.mp4"},
            "instagram": {"media_ref": "media/w01_instagram_v1.mp4"},
        })
        self.wf.submit("W-01", "Person B")
        h2 = self.wf.get_post("W-01")["content_hash"]
        self.wf.approve("W-01", "Person A", h2)

        # Nachträgliche Textänderung erzeugt Version 3 und deaktiviert alte Freigabe
        edited = self.wf.edit("W-01", "Person B", {"tiktok": {"text": "Aktualisierter Text für TikTok."}})
        self.assertEqual(edited["version"], 3)
        self.assertIsNone(edited["approval"])
        self.wf.submit("W-01", "Person B")
        h3 = self.wf.get_post("W-01")["content_hash"]
        self.wf.approve("W-01", "Person A", h3)

        r1 = self.wf.publish("W-01")
        r2 = self.wf.publish("W-01")
        self.assertEqual(r1["status"], "uebergeben_simuliert")
        self.assertTrue(r1["neu_uebergeben"])
        self.assertEqual(r2["status"], "bereits_uebergeben")
        self.assertFalse(r2["neu_uebergeben"])
        self.assertEqual(r1["payload"]["post_version"], 3)

        with Session(self.engine) as s:
            employees = s.execute(select(EmployeeORM)).scalars().all()
            ideas = s.execute(select(PlanIdeaORM)).scalars().all()
            versions = s.execute(select(PostVersionORM).order_by(PostVersionORM.version_number)).scalars().all()
            approvals = s.execute(select(ApprovalORM).order_by(ApprovalORM.id)).scalars().all()
            handovers = s.execute(select(HandoverORM)).scalars().all()
            items = s.execute(select(HandoverItemORM)).scalars().all()

            self.assertEqual({e.name for e in employees}, {"Person A", "Person B"})
            self.assertEqual(len(ideas), 5)
            self.assertEqual([v.version_number for v in versions], [1, 2, 3])
            self.assertEqual(len(approvals), 2)
            self.assertFalse(approvals[0].is_active)
            self.assertTrue(approvals[1].is_active)
            self.assertEqual(approvals[1].post_version_id, versions[2].id)
            self.assertEqual(len(handovers), 1)
            self.assertEqual(handovers[0].post_version_id, versions[2].id)
            self.assertEqual(handovers[0].approval_id, approvals[1].id)
            self.assertEqual(len(items), 2)

        report = self.wf.weekly_report()
        self.assertIn("UEBERGEBEN_SIMULIERT", report)

    def test_foreign_key_restrict_prevents_deleting_referenced_employee(self):
        self.wf.generate_plan()
        self.wf.create_draft("W-01")
        with self.assertRaises(IntegrityError):
            with self.repo.transaction():
                s = self.repo._session()
                emp = s.execute(select(EmployeeORM).where(EmployeeORM.name == "Person B")).scalar_one()
                s.delete(emp)
                s.flush()

    def test_tampered_db_post_is_rejected_on_publish(self):
        self.wf.generate_plan()
        self.wf.create_draft("W-01")
        self.wf.edit("W-01", "Person B", {
            "tiktok": {"media_ref": "media/w01_tiktok_v1.mp4"},
            "instagram": {"media_ref": "media/w01_instagram_v1.mp4"},
        })
        self.wf.submit("W-01", "Person B")
        h = self.wf.get_post("W-01")["content_hash"]
        self.wf.approve("W-01", "Person A", h)

        with self.repo.transaction():
            s = self.repo._session()
            post_row = self.repo._post_row_by_idea_code("W-01")
            ig = s.execute(
                select(PostVariantORM).where(
                    PostVariantORM.post_id == post_row.id,
                    PostVariantORM.channel == "instagram",
                )
            ).scalar_one()
            ig.media_ref = None

        with self.assertRaises(WorkflowError) as cm1:
            self.wf.publish("W-01")
        self.assertEqual(cm1.exception.code, "HASH_ABWEICHUNG")

        # Selbst wenn der Freigabe-Hash nachgezogen wird, greift die Vollständigkeitsprüfung
        tampered_post = Post.from_dict(self.wf.get_post("W-01"))
        with self.repo.transaction():
            s = self.repo._session()
            post_row = self.repo._post_row_by_idea_code("W-01")
            ap = s.execute(select(ApprovalORM).where(ApprovalORM.post_id == post_row.id)).scalar_one()
            ap.content_hash = tampered_post.hash

        with self.assertRaises(WorkflowError) as cm2:
            self.wf.publish("W-01")
        self.assertEqual(cm2.exception.code, "UNVOLLSTAENDIG")

    @unittest.skipUnless(HAS_FASTAPI, "FastAPI nicht installiert")
    def test_fastapi_with_db_backend(self):
        db_file = Path(self._tmp.name) / "test.db"
        app = create_app(data_dir=self._tmp.name, database_url=f"sqlite:///{db_file}")
        with TestClient(app) as client:
            health = client.get("/health").json()
            self.assertTrue(health["ok"])
            self.assertEqual(health["database"]["backend"], "postgresql")
            self.assertTrue(health["database"]["connected"])
            self.assertEqual(client.post("/plan/generate").status_code, 200)
            bad = client.patch("/posts/W-01", json={"editor": " ", "changes": {"tiktok": {"text": "x"}}})
            self.assertEqual(bad.status_code, 422)


if __name__ == "__main__":
    unittest.main()

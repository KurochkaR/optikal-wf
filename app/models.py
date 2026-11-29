"""Normalisierte relationale SQLAlchemy-ORM-Modelle mit Integer-PKs und Integer-FKs."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


# ------------------------------------------------------------------ Mitarbeiter
class EmployeeORM(Base):
    __tablename__ = "employees"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), unique=True, nullable=False, index=True)
    weekly_budget_min: Mapped[int] = mapped_column(
        Integer, CheckConstraint("weekly_budget_min >= 0", name="ck_employee_budget_nonneg"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    owned_ideas: Mapped[list["PlanIdeaORM"]] = relationship(
        back_populates="owner", foreign_keys="PlanIdeaORM.owner_id"
    )
    supported_ideas: Mapped[list["PlanIdeaORM"]] = relationship(
        back_populates="supporter", foreign_keys="PlanIdeaORM.supporter_id"
    )
    authored_posts: Mapped[list["PostORM"]] = relationship(
        back_populates="author", foreign_keys="PostORM.author_id"
    )
    approvals: Mapped[list["ApprovalORM"]] = relationship(
        back_populates="approver", foreign_keys="ApprovalORM.approver_id"
    )
    post_versions: Mapped[list["PostVersionORM"]] = relationship(
        back_populates="created_by", foreign_keys="PostVersionORM.created_by_id"
    )


# --------------------------------------------------------------- Wochenplan
class WeeklyPlanORM(Base):
    __tablename__ = "weekly_plans"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    kw: Mapped[int] = mapped_column(
        Integer, CheckConstraint("kw BETWEEN 1 AND 53", name="ck_plan_kw_range"), unique=True, nullable=False, index=True
    )
    begruendung: Mapped[str] = mapped_column(Text, nullable=False)
    ai_provider: Mapped[str | None] = mapped_column(String(200), nullable=True)
    ai_simulated: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    ai_hint: Mapped[str | None] = mapped_column(Text, nullable=True)
    capacity_ok: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )

    ideas: Mapped[list["PlanIdeaORM"]] = relationship(
        back_populates="plan",
        cascade="all, delete-orphan",
        order_by="PlanIdeaORM.position",
    )
    report: Mapped["WeeklyReportORM | None"] = relationship(
        back_populates="plan",
        uselist=False,
        cascade="all, delete-orphan",
    )


class PlanIdeaORM(Base):
    __tablename__ = "plan_ideas"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    idea_code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    plan_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("weekly_plans.id", ondelete="CASCADE"), nullable=False, index=True
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    rolle: Mapped[str] = mapped_column(
        String(16), CheckConstraint("rolle IN ('prio', 'reserve')", name="ck_idea_rolle"), nullable=False
    )
    thema: Mapped[str] = mapped_column(Text, nullable=False)
    format: Mapped[str] = mapped_column(Text, nullable=False)
    owner_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    supporter_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    status: Mapped[str] = mapped_column(
        String(16), CheckConstraint("status IN ('geplant', 'reserve')", name="ck_idea_status"), nullable=False
    )
    evidenz: Mapped[str] = mapped_column(
        String(32),
        CheckConstraint("evidenz IN ('keine', 'einzelfund_unbestaetigt', 'bestaetigt')", name="ck_idea_evidenz"),
        nullable=False,
    )
    begruendung: Mapped[str] = mapped_column(Text, nullable=False)

    plan: Mapped["WeeklyPlanORM"] = relationship(back_populates="ideas")
    owner: Mapped["EmployeeORM"] = relationship(back_populates="owned_ideas", foreign_keys=[owner_id])
    supporter: Mapped["EmployeeORM"] = relationship(back_populates="supported_ideas", foreign_keys=[supporter_id])
    channel_schedules: Mapped[list["IdeaChannelScheduleORM"]] = relationship(
        back_populates="idea", cascade="all, delete-orphan", order_by="IdeaChannelScheduleORM.position"
    )
    efforts: Mapped[list["IdeaEffortORM"]] = relationship(
        back_populates="idea", cascade="all, delete-orphan"
    )
    inspirations: Mapped[list["IdeaInspirationORM"]] = relationship(
        back_populates="idea", cascade="all, delete-orphan", order_by="IdeaInspirationORM.position"
    )
    briefing: Mapped["BriefingORM | None"] = relationship(
        back_populates="idea", uselist=False, cascade="all, delete-orphan"
    )
    post: Mapped["PostORM | None"] = relationship(
        back_populates="idea", uselist=False, cascade="all, delete-orphan"
    )


class IdeaChannelScheduleORM(Base):
    __tablename__ = "idea_channel_schedules"
    __table_args__ = (
        UniqueConstraint("idea_id", "channel", name="uq_idea_channel_schedule"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    idea_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("plan_ideas.id", ondelete="CASCADE"), nullable=False, index=True
    )
    channel: Mapped[str] = mapped_column(String(32), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    scheduled_at: Mapped[str] = mapped_column(String(64), nullable=False)

    idea: Mapped["PlanIdeaORM"] = relationship(back_populates="channel_schedules")


class IdeaEffortORM(Base):
    __tablename__ = "idea_efforts"
    __table_args__ = (
        UniqueConstraint("idea_id", "employee_id", name="uq_idea_effort_emp"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    idea_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("plan_ideas.id", ondelete="CASCADE"), nullable=False, index=True
    )
    employee_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    minutes: Mapped[int] = mapped_column(
        Integer, CheckConstraint("minutes >= 0", name="ck_idea_effort_nonneg"), nullable=False
    )

    idea: Mapped["PlanIdeaORM"] = relationship(back_populates="efforts")
    employee: Mapped["EmployeeORM"] = relationship()


class IdeaInspirationORM(Base):
    __tablename__ = "idea_inspirations"
    __table_args__ = (
        UniqueConstraint("idea_id", "inspiration_code", name="uq_idea_inspiration"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    idea_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("plan_ideas.id", ondelete="CASCADE"), nullable=False, index=True
    )
    inspiration_code: Mapped[str] = mapped_column(String(64), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)

    idea: Mapped["PlanIdeaORM"] = relationship(back_populates="inspirations")


# ------------------------------------------------------------------ Briefings
class BriefingORM(Base):
    __tablename__ = "briefings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    idea_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("plan_ideas.id", ondelete="CASCADE"), unique=True, nullable=False, index=True
    )
    einstieg: Mapped[str] = mapped_column(Text, nullable=False)
    beitragstext: Mapped[str] = mapped_column(Text, nullable=False)
    titelbild_idee: Mapped[str] = mapped_column(Text, nullable=False)
    termin_einladung_text: Mapped[str] = mapped_column(Text, nullable=False)
    termin_einladung_link: Mapped[str] = mapped_column(Text, nullable=False)
    rahmen_format: Mapped[str | None] = mapped_column(Text, nullable=True)
    rahmen_ort: Mapped[str | None] = mapped_column(Text, nullable=True)
    rahmen_ton: Mapped[str | None] = mapped_column(Text, nullable=True)
    aufwand_details: Mapped[str | None] = mapped_column(Text, nullable=True)
    ai_provider: Mapped[str | None] = mapped_column(String(200), nullable=True)
    ai_simulated: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    ai_hint: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )

    idea: Mapped["PlanIdeaORM"] = relationship(back_populates="briefing")
    production_steps: Mapped[list["BriefingProductionStepORM"]] = relationship(
        back_populates="briefing", cascade="all, delete-orphan", order_by="BriefingProductionStepORM.nr"
    )
    text_overlays: Mapped[list["BriefingTextOverlayORM"]] = relationship(
        back_populates="briefing", cascade="all, delete-orphan", order_by="BriefingTextOverlayORM.position"
    )
    equipment_items: Mapped[list["BriefingEquipmentORM"]] = relationship(
        back_populates="briefing", cascade="all, delete-orphan", order_by="BriefingEquipmentORM.position"
    )
    channel_variants: Mapped[list["BriefingChannelVariantORM"]] = relationship(
        back_populates="briefing", cascade="all, delete-orphan", order_by="BriefingChannelVariantORM.position"
    )
    phase_efforts: Mapped[list["BriefingPhaseEffortORM"]] = relationship(
        back_populates="briefing", cascade="all, delete-orphan"
    )


class BriefingProductionStepORM(Base):
    __tablename__ = "briefing_production_steps"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    briefing_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("briefings.id", ondelete="CASCADE"), nullable=False, index=True
    )
    nr: Mapped[int] = mapped_column(Integer, nullable=False)
    einstellung: Mapped[str] = mapped_column(Text, nullable=False)
    dauer_s: Mapped[int | None] = mapped_column(Integer, nullable=True)
    hinweis: Mapped[str] = mapped_column(Text, nullable=False)

    briefing: Mapped["BriefingORM"] = relationship(back_populates="production_steps")


class BriefingTextOverlayORM(Base):
    __tablename__ = "briefing_text_overlays"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    briefing_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("briefings.id", ondelete="CASCADE"), nullable=False, index=True
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)

    briefing: Mapped["BriefingORM"] = relationship(back_populates="text_overlays")


class BriefingEquipmentORM(Base):
    __tablename__ = "briefing_equipment"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    briefing_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("briefings.id", ondelete="CASCADE"), nullable=False, index=True
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    item: Mapped[str] = mapped_column(Text, nullable=False)

    briefing: Mapped["BriefingORM"] = relationship(back_populates="equipment_items")


class BriefingChannelVariantORM(Base):
    __tablename__ = "briefing_channel_variants"
    __table_args__ = (
        UniqueConstraint("briefing_id", "channel", name="uq_briefing_channel_variant"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    briefing_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("briefings.id", ondelete="CASCADE"), nullable=False, index=True
    )
    channel: Mapped[str] = mapped_column(String(32), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    scheduled_at: Mapped[str] = mapped_column(String(64), nullable=False)
    unterschied: Mapped[str | None] = mapped_column(Text, nullable=True)

    briefing: Mapped["BriefingORM"] = relationship(back_populates="channel_variants")
    overlays: Mapped[list["BriefingVariantOverlayORM"]] = relationship(
        back_populates="variant",
        cascade="all, delete-orphan",
        order_by="BriefingVariantOverlayORM.position",
    )


class BriefingVariantOverlayORM(Base):
    __tablename__ = "briefing_variant_overlays"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    briefing_variant_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("briefing_channel_variants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    overlay_text: Mapped[str] = mapped_column(Text, nullable=False)

    variant: Mapped["BriefingChannelVariantORM"] = relationship(back_populates="overlays")


class BriefingPhaseEffortORM(Base):
    __tablename__ = "briefing_phase_efforts"
    __table_args__ = (
        UniqueConstraint("briefing_id", "phase", "employee_id", name="uq_briefing_phase_effort"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    briefing_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("briefings.id", ondelete="CASCADE"), nullable=False, index=True
    )
    phase: Mapped[str] = mapped_column(String(64), nullable=False)
    employee_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    minutes: Mapped[int] = mapped_column(
        Integer, CheckConstraint("minutes >= 0", name="ck_briefing_effort_nonneg"), nullable=False
    )

    briefing: Mapped["BriefingORM"] = relationship(back_populates="phase_efforts")
    employee: Mapped["EmployeeORM"] = relationship()


# ----------------------------------------- Publikationen, Versionen, Freigaben
class PostORM(Base):
    __tablename__ = "posts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    idea_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("plan_ideas.id", ondelete="CASCADE"), unique=True, nullable=False, index=True
    )
    author_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    state: Mapped[str] = mapped_column(
        String(32),
        CheckConstraint("state IN ('entwurf', 'zur_pruefung', 'freigegeben', 'uebergeben')", name="ck_post_state"),
        nullable=False,
        index=True,
    )
    current_version: Mapped[int] = mapped_column(
        Integer, CheckConstraint("current_version >= 1", name="ck_post_version_pos"), nullable=False, default=1
    )
    current_content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )

    idea: Mapped["PlanIdeaORM"] = relationship(back_populates="post")
    author: Mapped["EmployeeORM"] = relationship(back_populates="authored_posts", foreign_keys=[author_id])
    variants: Mapped[list["PostVariantORM"]] = relationship(
        back_populates="post", cascade="all, delete-orphan", order_by="PostVariantORM.channel"
    )
    versions: Mapped[list["PostVersionORM"]] = relationship(
        back_populates="post", cascade="all, delete-orphan", order_by="PostVersionORM.version_number"
    )
    approvals: Mapped[list["ApprovalORM"]] = relationship(
        back_populates="post", cascade="all, delete-orphan", order_by="ApprovalORM.id"
    )
    events: Mapped[list["PostHistoryEventORM"]] = relationship(
        back_populates="post", cascade="all, delete-orphan", order_by="PostHistoryEventORM.position"
    )
    handovers: Mapped[list["HandoverORM"]] = relationship(back_populates="post")


class PostVariantORM(Base):
    __tablename__ = "post_variants"
    __table_args__ = (
        UniqueConstraint("post_id", "channel", name="uq_post_variant_channel"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    post_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("posts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    channel: Mapped[str] = mapped_column(String(32), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    media_ref: Mapped[str | None] = mapped_column(Text, nullable=True)
    scheduled_at: Mapped[str | None] = mapped_column(String(64), nullable=True)

    post: Mapped["PostORM"] = relationship(back_populates="variants")
    overlays: Mapped[list["PostVariantOverlayORM"]] = relationship(
        back_populates="variant",
        cascade="all, delete-orphan",
        order_by="PostVariantOverlayORM.position",
    )


class PostVariantOverlayORM(Base):
    __tablename__ = "post_variant_overlays"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    post_variant_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("post_variants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)

    variant: Mapped["PostVariantORM"] = relationship(back_populates="overlays")


class PostVersionORM(Base):
    __tablename__ = "post_versions"
    __table_args__ = (
        UniqueConstraint("post_id", "version_number", name="uq_post_version_number"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    post_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("posts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    version_number: Mapped[int] = mapped_column(
        Integer, CheckConstraint("version_number >= 1", name="ck_version_num_pos"), nullable=False
    )
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_by_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    post: Mapped["PostORM"] = relationship(back_populates="versions")
    created_by: Mapped["EmployeeORM"] = relationship(
        back_populates="post_versions", foreign_keys=[created_by_id]
    )
    approvals: Mapped[list["ApprovalORM"]] = relationship(back_populates="post_version")
    handovers: Mapped[list["HandoverORM"]] = relationship(back_populates="post_version_ref")


class ApprovalORM(Base):
    __tablename__ = "approvals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    post_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("posts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    post_version_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("post_versions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    approver_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    approved_at: Mapped[str] = mapped_column(String(64), nullable=False)
    umfang: Mapped[str] = mapped_column(Text, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    post: Mapped["PostORM"] = relationship(back_populates="approvals")
    post_version: Mapped["PostVersionORM"] = relationship(back_populates="approvals")
    approver: Mapped["EmployeeORM"] = relationship(back_populates="approvals", foreign_keys=[approver_id])
    handovers: Mapped[list["HandoverORM"]] = relationship(back_populates="approval")


class PostHistoryEventORM(Base):
    __tablename__ = "post_history_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    post_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("posts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    zeit: Mapped[str] = mapped_column(String(64), nullable=False)
    ereignis: Mapped[str] = mapped_column(Text, nullable=False)
    actor_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    zustand: Mapped[str] = mapped_column(String(32), nullable=False)
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    kommentar: Mapped[str | None] = mapped_column(Text, nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True)

    post: Mapped["PostORM"] = relationship(back_populates="events")
    actor: Mapped["EmployeeORM | None"] = relationship(foreign_keys=[actor_id])


# ------------------------------------------------------------------ Übergaben
class HandoverORM(Base):
    __tablename__ = "handovers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), unique=True, nullable=False, index=True)
    post_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("posts.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    post_version_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("post_versions.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    approval_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("approvals.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    approver_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    payload_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    simulated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    status: Mapped[str] = mapped_column(String(64), nullable=False, default="UEBERGEBEN_SIMULIERT")
    hinweis: Mapped[str] = mapped_column(Text, nullable=False)
    post_version: Mapped[int] = mapped_column(Integer, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    approved_at: Mapped[str] = mapped_column(String(64), nullable=False)
    handed_over_at: Mapped[str] = mapped_column(String(64), nullable=False)
    handed_over_ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    post: Mapped["PostORM"] = relationship(back_populates="handovers")
    post_version_ref: Mapped["PostVersionORM"] = relationship(back_populates="handovers")
    approval: Mapped["ApprovalORM"] = relationship(back_populates="handovers")
    approver: Mapped["EmployeeORM"] = relationship(foreign_keys=[approver_id])
    items: Mapped[list["HandoverItemORM"]] = relationship(
        back_populates="handover", cascade="all, delete-orphan", order_by="HandoverItemORM.channel"
    )


class HandoverItemORM(Base):
    __tablename__ = "handover_items"
    __table_args__ = (
        UniqueConstraint("handover_id", "channel", name="uq_handover_item_channel"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    handover_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("handovers.id", ondelete="CASCADE"), nullable=False, index=True
    )
    channel: Mapped[str] = mapped_column(String(32), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    media_ref: Mapped[str] = mapped_column(Text, nullable=False)
    scheduled_at: Mapped[str] = mapped_column(String(64), nullable=False)

    handover: Mapped["HandoverORM"] = relationship(back_populates="items")


class WeeklyReportORM(Base):
    __tablename__ = "weekly_reports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    plan_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("weekly_plans.id", ondelete="CASCADE"), unique=True, nullable=False, index=True
    )
    content: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )

    plan: Mapped["WeeklyPlanORM"] = relationship(back_populates="report")

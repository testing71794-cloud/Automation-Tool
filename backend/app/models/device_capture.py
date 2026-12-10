"""Schema v14 — device-captured screens/locators (QA-approved fallback when Figma has no test IDs).

Policy: Figma defines; a device capture is evidence only. Captures stay ``draft`` until QA approves the
screen mapping; only approved captures may produce ``device_captured`` locators, and a later Figma
TestID for the same element supersedes the device value.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.entities import _project_fk, utcnow


class DeviceCapture(Base):
    __tablename__ = "device_captures"
    __table_args__ = (
        UniqueConstraint("project_id", "capture_key", "page_source_sha256", name="uq_device_capture_identity"),
        Index("ix_device_captures_project_review", "project_id", "review_status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = _project_fk()
    capture_key: Mapped[str] = mapped_column(String(64), nullable=False)
    screen_label: Mapped[str | None] = mapped_column(String(512))
    kind: Mapped[str] = mapped_column(String(32), default="app_screen")
    activity: Mapped[str | None] = mapped_column(String(512))
    app_package: Mapped[str | None] = mapped_column(String(256))
    window_package: Mapped[str | None] = mapped_column(String(256))
    app_version: Mapped[str | None] = mapped_column(String(64))
    device_serial: Mapped[str | None] = mapped_column(String(128))
    device_model: Mapped[str | None] = mapped_column(String(256))
    capture_method: Mapped[str] = mapped_column(String(32), default="agent_walk")
    captured_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    page_source_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    page_source_path: Mapped[str | None] = mapped_column(String(1024))
    screenshot_path: Mapped[str | None] = mapped_column(String(1024))
    screenshot_sha256: Mapped[str | None] = mapped_column(String(64))
    key_text_json: Mapped[str | None] = mapped_column(Text)
    counts_json: Mapped[str | None] = mapped_column(Text)
    gaps_json: Mapped[str | None] = mapped_column(Text)
    navigation_evidence_json: Mapped[str | None] = mapped_column(Text)
    partial: Mapped[bool] = mapped_column(Boolean, default=False)
    os_owned: Mapped[bool] = mapped_column(Boolean, default=False)
    suggested_screen_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("screens.id"), nullable=True)
    mapping_confidence: Mapped[float | None] = mapped_column(Float)
    mapping_status: Mapped[str] = mapped_column(String(32), default="unmapped")
    mapping_candidates_json: Mapped[str | None] = mapped_column(Text)
    element_match_json: Mapped[str | None] = mapped_column(Text)
    qa_clarification_id: Mapped[int | None] = mapped_column(Integer)
    review_status: Mapped[str] = mapped_column(String(32), default="draft", index=True)
    approved_screen_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("screens.id"), nullable=True)
    reviewed_by: Mapped[str | None] = mapped_column(String(320))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    review_note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class DeviceCapturedElement(Base):
    __tablename__ = "device_captured_elements"
    __table_args__ = (Index("ix_device_captured_elements_capture", "project_id", "capture_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = _project_fk()
    capture_id: Mapped[int] = mapped_column(Integer, ForeignKey("device_captures.id"), nullable=False, index=True)
    node_index: Mapped[int | None] = mapped_column(Integer)
    class_name: Mapped[str | None] = mapped_column(String(256))
    package: Mapped[str | None] = mapped_column(String(256))
    resource_id: Mapped[str | None] = mapped_column(String(512))
    content_desc: Mapped[str | None] = mapped_column(Text)
    text: Mapped[str | None] = mapped_column(Text)
    bounds: Mapped[str | None] = mapped_column(String(64))
    clickable: Mapped[bool] = mapped_column(Boolean, default=False)
    scroll_pos: Mapped[str | None] = mapped_column(String(64))
    attrs_json: Mapped[str | None] = mapped_column(Text)
    locator_strategy: Mapped[str | None] = mapped_column(String(32))
    locator_value: Mapped[str | None] = mapped_column(Text)
    stability: Mapped[str] = mapped_column(String(32), default="none")
    os_owned: Mapped[bool] = mapped_column(Boolean, default=False)
    figma_element_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("elements.id"), nullable=True)
    match_status: Mapped[str] = mapped_column(String(16), default="extra")
    locator_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("locators.id"), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="draft")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

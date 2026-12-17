from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _project_fk() -> Mapped[int]:
    return mapped_column(Integer, ForeignKey("projects.id"), nullable=False, index=True)


class Project(Base):
    __tablename__ = "projects"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(256), nullable=False, unique=True)
    slug: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    description: Mapped[str | None] = mapped_column(Text)
    app_package: Mapped[str | None] = mapped_column(String(256))
    bundle_id: Mapped[str | None] = mapped_column(String(256))
    figma_file_url: Mapped[str | None] = mapped_column(String(1024))
    figma_file_key: Mapped[str | None] = mapped_column(String(256))
    is_active: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class TestSuiteImport(Base):
    __tablename__ = "test_suite_imports"
    __table_args__ = (
        UniqueConstraint("project_id", "source_hash", name="uq_import_project_hash"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = _project_fk()
    filename: Mapped[str] = mapped_column(String(512), nullable=False)
    source_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    imported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    test_case_count: Mapped[int] = mapped_column(Integer, default=0)
    element_check_count: Mapped[int] = mapped_column(Integer, default=0)
    requirement_count: Mapped[int] = mapped_column(Integer, default=0)
    e2e_flow_count: Mapped[int] = mapped_column(Integer, default=0)
    notes: Mapped[str | None] = mapped_column(Text)


class TestCase(Base):
    __tablename__ = "test_cases"
    __table_args__ = (
        UniqueConstraint("project_id", "case_id", name="uq_test_cases_project_case"),
        Index("ix_test_cases_project_status", "project_id", "android_status", "ios_status"),
        Index("ix_test_cases_project_approval", "project_id", "approval_status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = _project_fk()
    case_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    module: Mapped[str | None] = mapped_column(String(256), index=True)
    scenario: Mapped[str | None] = mapped_column(String(512))
    title: Mapped[str | None] = mapped_column(String(1024))
    preconditions: Mapped[str | None] = mapped_column(Text)
    steps: Mapped[str | None] = mapped_column(Text)
    test_data: Mapped[str | None] = mapped_column(Text)
    expected_result: Mapped[str | None] = mapped_column(Text)
    test_type: Mapped[str | None] = mapped_column(String(128), index=True)
    priority: Mapped[str | None] = mapped_column(String(64), index=True)
    automation_tag: Mapped[str | None] = mapped_column(String(128))
    dfd_reference: Mapped[str | None] = mapped_column(String(512))
    figma_reference: Mapped[str | None] = mapped_column(Text)
    scope: Mapped[str | None] = mapped_column(Text)
    automation_readiness: Mapped[str | None] = mapped_column(String(128))
    source_trace: Mapped[str | None] = mapped_column(Text)
    serial_no: Mapped[int | None] = mapped_column(Integer)
    dfd_order: Mapped[int | None] = mapped_column(Integer, index=True)
    screen_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("screens.id"), nullable=True, index=True
    )
    sequence_index: Mapped[int | None] = mapped_column(Integer, index=True)
    sequence_source: Mapped[str | None] = mapped_column(String(64))
    sequence_status: Mapped[str | None] = mapped_column(String(32), index=True)
    is_e2e_flow: Mapped[bool] = mapped_column(Boolean, default=False)
    android_status: Mapped[str] = mapped_column(String(32), default="pending", index=True)
    ios_status: Mapped[str] = mapped_column(String(32), default="pending", index=True)
    has_script: Mapped[bool] = mapped_column(Boolean, default=False)
    approval_status: Mapped[str | None] = mapped_column(String(32), default="draft", index=True)
    approved_by: Mapped[str | None] = mapped_column(String(320))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_android_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_ios_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    element_checks: Mapped[list[ElementCheck]] = relationship(back_populates="test_case")
    scripts: Mapped[list[GeneratedScript]] = relationship(back_populates="test_case")
    results: Mapped[list[ExecutionResult]] = relationship(back_populates="test_case")


class ElementCheck(Base):
    __tablename__ = "element_checks"
    __table_args__ = (
        UniqueConstraint("project_id", "check_id", name="uq_element_checks_project_check"),
        ForeignKeyConstraint(
            ["project_id", "case_id"],
            ["test_cases.project_id", "test_cases.case_id"],
            name="fk_element_checks_test_case",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = _project_fk()
    case_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    check_id: Mapped[str] = mapped_column(String(160), nullable=False)
    screen_state: Mapped[str | None] = mapped_column(String(512))
    source_screen_id: Mapped[str | None] = mapped_column(String(128))
    figma_file_key: Mapped[str | None] = mapped_column(String(128))
    frame_node: Mapped[str | None] = mapped_column(String(128))
    component_node: Mapped[str | None] = mapped_column(String(128))
    element_name: Mapped[str | None] = mapped_column(String(512))
    element_type: Mapped[str | None] = mapped_column(String(128))
    expected_copy: Mapped[str | None] = mapped_column(Text)
    expected_state: Mapped[str | None] = mapped_column(Text)
    hierarchy_path: Mapped[str | None] = mapped_column(Text)
    design_bounds: Mapped[str | None] = mapped_column(String(128))
    verification_method: Mapped[str | None] = mapped_column(String(256))
    disposition: Mapped[str | None] = mapped_column(String(128))
    runtime_mapping_status: Mapped[str | None] = mapped_column(String(128))

    test_case: Mapped[TestCase] = relationship(back_populates="element_checks")


class RequirementMapping(Base):
    __tablename__ = "requirement_mappings"
    __table_args__ = (
        UniqueConstraint("project_id", "requirement_code", name="uq_requirement_project_code"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = _project_fk()
    requirement_code: Mapped[str] = mapped_column(String(128), nullable=False)
    requirement_id: Mapped[str | None] = mapped_column(String(128))
    screen: Mapped[str | None] = mapped_column(String(512))
    figma_node: Mapped[str | None] = mapped_column(String(128))
    category: Mapped[str | None] = mapped_column(String(128))
    title: Mapped[str | None] = mapped_column(String(1024))
    description: Mapped[str | None] = mapped_column(Text)
    rule_details: Mapped[str | None] = mapped_column(Text)
    scope: Mapped[str | None] = mapped_column(Text)
    screen_case_ids: Mapped[str | None] = mapped_column(Text)
    manual_case_ids: Mapped[str | None] = mapped_column(Text)
    mapping_status: Mapped[str | None] = mapped_column(String(128))


class Locator(Base):
    __tablename__ = "locators"
    __table_args__ = (
        UniqueConstraint(
            "project_id", "case_id", "element_key", "platform", name="uq_locator_project_identity"
        ),
        Index("ix_locators_project_platform_status", "project_id", "platform", "verification_status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = _project_fk()
    case_id: Mapped[str | None] = mapped_column(String(128), index=True)
    element_key: Mapped[str] = mapped_column(String(256), nullable=False)
    platform: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    strategy: Mapped[str] = mapped_column(String(64), nullable=False)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    screen_state: Mapped[str | None] = mapped_column(String(512))
    page_index: Mapped[int | None] = mapped_column(Integer)
    screen_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("screens.id"), nullable=True, index=True
    )
    observed_content: Mapped[str | None] = mapped_column(Text)
    xml_evidence: Mapped[str | None] = mapped_column(String(512))
    verification_status: Mapped[str] = mapped_column(String(32), default="unverified", index=True)
    last_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    notes: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String(64), default="import")
    figma_file_key: Mapped[str | None] = mapped_column(String(128))
    figma_version_id: Mapped[int | None] = mapped_column(Integer)
    figma_screen_node_id: Mapped[str | None] = mapped_column(String(128))
    figma_element_node_id: Mapped[str | None] = mapped_column(String(128))
    figma_element_name: Mapped[str | None] = mapped_column(String(512))
    provenance_status: Mapped[str | None] = mapped_column(String(32), default="figma_authoritative")
    review_status: Mapped[str | None] = mapped_column(String(32))
    review_replacement_id: Mapped[str | None] = mapped_column(String(256))
    review_notes: Mapped[str | None] = mapped_column(Text)
    reviewed_by: Mapped[str | None] = mapped_column(String(320))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    screen_removed: Mapped[bool | None] = mapped_column(Boolean)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class GeneratedScript(Base):
    __tablename__ = "generated_scripts"
    __table_args__ = (
        UniqueConstraint(
            "project_id", "case_id", "platform", "script_kind", name="uq_script_project_identity"
        ),
        ForeignKeyConstraint(
            ["project_id", "case_id"],
            ["test_cases.project_id", "test_cases.case_id"],
            name="fk_generated_scripts_test_case",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = _project_fk()
    case_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    platform: Mapped[str] = mapped_column(String(16), default="android")
    script_kind: Mapped[str] = mapped_column(String(64), default="functional")
    file_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    syntax_valid: Mapped[bool] = mapped_column(Boolean, default=False)
    syntax_message: Mapped[str | None] = mapped_column(Text)
    semantic_json: Mapped[str | None] = mapped_column(Text)
    generated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    test_case: Mapped[TestCase] = relationship(back_populates="scripts")


class Execution(Base):
    __tablename__ = "executions"
    __table_args__ = (
        Index("ix_executions_project_created", "project_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = _project_fk()
    run_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    platform: Mapped[str] = mapped_column(String(16), index=True)
    device_udid: Mapped[str | None] = mapped_column(String(128))
    device_name: Mapped[str | None] = mapped_column(String(256))
    os_version: Mapped[str | None] = mapped_column(String(64))
    app_package: Mapped[str | None] = mapped_column(String(256))
    appium_url: Mapped[str | None] = mapped_column(String(256))
    status: Mapped[str] = mapped_column(String(32), default="queued", index=True)
    total: Mapped[int] = mapped_column(Integer, default=0)
    passed: Mapped[int] = mapped_column(Integer, default=0)
    failed: Mapped[int] = mapped_column(Integer, default=0)
    blocked: Mapped[int] = mapped_column(Integer, default=0)
    skipped: Mapped[int] = mapped_column(Integer, default=0)
    error_infra: Mapped[int] = mapped_column(Integer, default=0)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    duration_s: Mapped[float | None] = mapped_column(Float)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    preflight_json: Mapped[str | None] = mapped_column(Text)
    log_path: Mapped[str | None] = mapped_column(String(1024))
    report_excel: Mapped[str | None] = mapped_column(String(1024))
    report_html: Mapped[str | None] = mapped_column(String(1024))
    report_junit: Mapped[str | None] = mapped_column(String(1024))
    app_build_path: Mapped[str | None] = mapped_column(String(1024))
    execution_mode: Mapped[str | None] = mapped_column(String(64), default="protected_engine")
    retry_of_run_id: Mapped[str | None] = mapped_column(String(64), index=True)
    reset_strategy: Mapped[str | None] = mapped_column(String(64), default="clean_run_start")
    clean_state_json: Mapped[str | None] = mapped_column(Text)
    batch_id: Mapped[str | None] = mapped_column(String(64), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    project: Mapped[Project] = relationship()
    results: Mapped[list[ExecutionResult]] = relationship(back_populates="execution")


class ExecutionResult(Base):
    __tablename__ = "execution_results"
    __table_args__ = (
        UniqueConstraint("execution_id", "case_id", name="uq_execution_case"),
        Index("ix_execution_results_project_exec_status", "project_id", "execution_id", "status"),
        ForeignKeyConstraint(
            ["project_id", "case_id"],
            ["test_cases.project_id", "test_cases.case_id"],
            name="fk_execution_results_test_case",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = _project_fk()
    execution_id: Mapped[int] = mapped_column(ForeignKey("executions.id"), index=True)
    case_id: Mapped[str] = mapped_column(String(128), index=True)
    status: Mapped[str] = mapped_column(String(32), default="pending", index=True)
    failure_kind: Mapped[str | None] = mapped_column(String(64))
    message: Mapped[str | None] = mapped_column(Text)
    expected: Mapped[str | None] = mapped_column(Text)
    actual: Mapped[str | None] = mapped_column(Text)
    duration_s: Mapped[float | None] = mapped_column(Float)
    screenshot_path: Mapped[str | None] = mapped_column(String(1024))
    page_source_path: Mapped[str | None] = mapped_column(String(1024))
    step_results_json: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    execution: Mapped[Execution] = relationship(back_populates="results")
    test_case: Mapped[TestCase] = relationship(back_populates="results")


class AppConfig(Base):
    __tablename__ = "app_configs"
    __table_args__ = (UniqueConstraint("project_id", "key", name="uq_app_config_project_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = _project_fk()
    key: Mapped[str] = mapped_column(String(128), nullable=False)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class FigmaVersion(Base):
    __tablename__ = "figma_versions"
    __table_args__ = (
        UniqueConstraint(
            "project_id", "file_key", "source_hash", name="uq_figma_version_project_file_hash"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = _project_fk()
    file_key: Mapped[str] = mapped_column(String(256), nullable=False, index=True)
    version_id: Mapped[str | None] = mapped_column(String(128))
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    source_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    export_path: Mapped[str | None] = mapped_column(String(1024))
    notes: Mapped[str | None] = mapped_column(Text)

    screens: Mapped[list[Screen]] = relationship(back_populates="figma_version")


class Screen(Base):
    __tablename__ = "screens"
    __table_args__ = (
        UniqueConstraint("project_id", "screen_code", name="uq_screens_project_code"),
        UniqueConstraint("project_id", "figma_node_id", name="uq_screens_project_figma_node"),
        Index("ix_screens_project_hierarchy", "project_id", "module_name", "flow_order", "screen_order"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = _project_fk()
    figma_version_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("figma_versions.id"), nullable=True, index=True
    )
    screen_code: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    figma_node_id: Mapped[str] = mapped_column(String(256), nullable=False, index=True)
    name: Mapped[str | None] = mapped_column(String(512))
    module_name: Mapped[str | None] = mapped_column(String(256), index=True)
    module_node_id: Mapped[str | None] = mapped_column(String(128))
    flow_name: Mapped[str | None] = mapped_column(String(256), index=True)
    flow_node_id: Mapped[str | None] = mapped_column(String(128))
    flow_order: Mapped[int | None] = mapped_column(Integer)
    screen_order: Mapped[int | None] = mapped_column(Integer)
    design_notes: Mapped[str | None] = mapped_column(Text)
    fingerprint: Mapped[str | None] = mapped_column(Text)
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    removed_by: Mapped[str | None] = mapped_column(String(320))
    removed_reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    figma_version: Mapped[FigmaVersion | None] = relationship(back_populates="screens")
    elements: Mapped[list[Element]] = relationship(back_populates="screen")


class Element(Base):
    __tablename__ = "elements"
    __table_args__ = (
        UniqueConstraint(
            "project_id", "screen_id", "element_key", name="uq_elements_project_screen_key"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = _project_fk()
    screen_id: Mapped[int] = mapped_column(Integer, ForeignKey("screens.id"), nullable=False, index=True)
    element_key: Mapped[str] = mapped_column(String(256), nullable=False)
    figma_component_node: Mapped[str | None] = mapped_column(String(256))
    name: Mapped[str | None] = mapped_column(String(512))
    type: Mapped[str | None] = mapped_column(String(128))
    expected_copy: Mapped[str | None] = mapped_column(Text)
    bounds: Mapped[str | None] = mapped_column(Text)
    screen_removed: Mapped[bool | None] = mapped_column(Boolean)
    excluded_from_ui: Mapped[bool] = mapped_column(Boolean, default=False)
    exclusion_reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    screen: Mapped[Screen] = relationship(back_populates="elements")


class NavFlow(Base):
    __tablename__ = "nav_flows"
    __table_args__ = (
        UniqueConstraint("project_id", "flow_key", name="uq_nav_flows_project_key"),
        Index("ix_nav_flows_project_screens", "project_id", "from_screen_id", "to_screen_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = _project_fk()
    flow_key: Mapped[str] = mapped_column(String(256), nullable=False, index=True)
    from_screen_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("screens.id"), nullable=True, index=True
    )
    to_screen_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("screens.id"), nullable=True, index=True
    )
    steps_json: Mapped[str | None] = mapped_column(Text)
    case_ids_json: Mapped[str | None] = mapped_column(Text)
    screen_removed: Mapped[bool | None] = mapped_column(Boolean)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class Worker(Base):
    __tablename__ = "workers"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id"), nullable=True, index=True
    )
    display_name: Mapped[str] = mapped_column(String(256), nullable=False)
    auth_token_hash: Mapped[str] = mapped_column(String(512), nullable=False)
    capabilities_json: Mapped[str | None] = mapped_column(Text)
    project_permissions_json: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="offline", index=True)
    last_heartbeat: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    devices: Mapped[list["WorkerDevice"]] = relationship(back_populates="worker")


class WorkerDevice(Base):
    __tablename__ = "worker_devices"
    __table_args__ = (UniqueConstraint("udid", name="uq_worker_devices_udid"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    worker_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("workers.id", ondelete="CASCADE"), nullable=False, index=True
    )
    udid: Mapped[str] = mapped_column(String(256), nullable=False, index=True)
    platform: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    device_name: Mapped[str | None] = mapped_column(String(256))
    capabilities_json: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="available", index=True)
    last_heartbeat: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reserved_holder: Mapped[str | None] = mapped_column(String(256), index=True)
    reserved_worker_id: Mapped[str | None] = mapped_column(String(36), index=True)
    reserved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    worker: Mapped[Worker] = relationship(back_populates="devices")


class OrchestrationJob(Base):
    __tablename__ = "orchestration_jobs"

    job_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    project_id: Mapped[int] = _project_fk()
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    handler_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(256), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending", index=True)
    progress_pct: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    stage: Mapped[str | None] = mapped_column(String(128))
    error: Mapped[str | None] = mapped_column(Text)
    result_ref: Mapped[str | None] = mapped_column(String(1024))
    token_budget: Mapped[int | None] = mapped_column(Integer)
    checkpoint_json: Mapped[str | None] = mapped_column(Text)
    termination_reason: Mapped[str | None] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class WorkflowJob(Base):
    """Persistent, resumable end-to-end automation workflow (stages, context, gates in JSON)."""

    __tablename__ = "workflow_jobs"
    __table_args__ = (
        Index("ix_workflow_jobs_project_status", "project_id", "status"),
        Index("ix_workflow_jobs_project_created", "project_id", "created_at"),
    )

    job_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    project_id: Mapped[int] = _project_fk()
    job_type: Mapped[str] = mapped_column(String(64), nullable=False, default="pipeline", index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending", index=True)
    current_stage: Mapped[str | None] = mapped_column(String(64))
    stages_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    context_json: Mapped[str | None] = mapped_column(Text)
    gate_json: Mapped[str | None] = mapped_column(Text)
    idempotency_key: Mapped[str | None] = mapped_column(String(256), index=True)
    message: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str | None] = mapped_column(String(320))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class LocatorEvidence(Base):
    """Device/runtime evidence attached to a locator; verified status requires a row here."""

    __tablename__ = "locator_evidence"
    __table_args__ = (
        Index("ix_locator_evidence_project_locator", "project_id", "locator_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = _project_fk()
    locator_id: Mapped[int] = mapped_column(Integer, ForeignKey("locators.id"), nullable=False, index=True)
    job_id: Mapped[str | None] = mapped_column(String(36), index=True)
    kind: Mapped[str] = mapped_column(String(64), nullable=False)
    result: Mapped[str] = mapped_column(String(32), nullable=False)
    device_udid: Mapped[str | None] = mapped_column(String(128))
    artifact_path: Mapped[str | None] = mapped_column(String(1024))
    detail: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class KnowledgeRecord(Base):
    __tablename__ = "knowledge_records"
    __table_args__ = (UniqueConstraint("seed_key", name="uq_knowledge_seed_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("projects.id"), nullable=True, index=True
    )
    scope: Mapped[str] = mapped_column(String(32), nullable=False, default="global", index=True)
    source: Mapped[str] = mapped_column(String(1024), nullable=False, default="manual")
    version: Mapped[str] = mapped_column(String(64), nullable=False, default="1")
    category: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    summary: Mapped[str | None] = mapped_column(Text)
    approval_status: Mapped[str] = mapped_column(String(32), nullable=False, default="draft", index=True)
    confidence: Mapped[float | None] = mapped_column(Float)
    evidence_ref: Mapped[str | None] = mapped_column(String(1024))
    seed_key: Mapped[str | None] = mapped_column(String(512), nullable=True)
    kb_category: Mapped[str | None] = mapped_column(String(64), index=True)
    evidence_json: Mapped[str | None] = mapped_column(Text)
    applicability_json: Mapped[str | None] = mapped_column(Text)
    dependency_json: Mapped[str | None] = mapped_column(Text)
    revalidation_status: Mapped[str | None] = mapped_column(String(32), default="current")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class Role(Base):
    __tablename__ = "roles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    slug: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    display_name: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(320), nullable=False, unique=True, index=True)
    display_name: Mapped[str] = mapped_column(String(256), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(512), nullable=False)
    platform_role_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("roles.id"), nullable=True, index=True
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class ProjectMembership(Base):
    __tablename__ = "project_memberships"
    __table_args__ = (UniqueConstraint("project_id", "user_id", name="uq_project_membership"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("projects.id"), nullable=False, index=True
    )
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    role_id: Mapped[int] = mapped_column(Integer, ForeignKey("roles.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class DeploymentGateApproval(Base):
    __tablename__ = "deployment_gate_approvals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    gate_number: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    approved_by_user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id"), nullable=False, index=True
    )
    approved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    notes: Mapped[str | None] = mapped_column(Text)
    evidence_ref: Mapped[str | None] = mapped_column(String(1024))


class QAClarification(Base):
    __tablename__ = "qa_clarifications"
    __table_args__ = (
        UniqueConstraint("project_id", "question_key", name="uq_qa_clarification_key"),
        Index("ix_qa_clarifications_project_status", "project_id", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = _project_fk()
    question_key: Mapped[str] = mapped_column(String(256), nullable=False)
    module: Mapped[str | None] = mapped_column(String(256))
    screen_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("screens.id"), nullable=True, index=True)
    figma_node_id: Mapped[str | None] = mapped_column(String(128))
    requirement_ref: Mapped[str | None] = mapped_column(String(256))
    category: Mapped[str] = mapped_column(String(64), nullable=False, default="navigation", index=True)
    question: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str | None] = mapped_column(Text)
    evidence_json: Mapped[str | None] = mapped_column(Text)
    options_json: Mapped[str | None] = mapped_column(Text)
    assigned_to: Mapped[str | None] = mapped_column(String(320))
    priority: Mapped[str] = mapped_column(String(32), nullable=False, default="medium")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="open", index=True)
    answer: Mapped[str | None] = mapped_column(Text)
    answer_meta_json: Mapped[str | None] = mapped_column(Text)
    approved_by: Mapped[str | None] = mapped_column(String(320))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    impacted_json: Mapped[str | None] = mapped_column(Text)
    history_json: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class ExecutionPlan(Base):
    __tablename__ = "execution_plans"
    __table_args__ = (Index("ix_execution_plans_project_created", "project_id", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    plan_id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    project_id: Mapped[int] = _project_fk()
    platform: Mapped[str] = mapped_column(String(16), nullable=False, default="android")
    reset_strategy: Mapped[str] = mapped_column(String(64), nullable=False, default="clean_run_start")
    journeys_json: Mapped[str | None] = mapped_column(Text)
    classifications_json: Mapped[str | None] = mapped_column(Text)
    blocked_cases_json: Mapped[str | None] = mapped_column(Text)
    summary_json: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str | None] = mapped_column(String(320))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class DfdDocument(Base):
    """Project navigation DFD (one logical document, many uploaded versions)."""

    __tablename__ = "dfd_documents"
    __table_args__ = (UniqueConstraint("project_id", "name", name="uq_dfd_documents_project_name"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = _project_fk()
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    current_version_id: Mapped[int | None] = mapped_column(Integer)
    approved_version_id: Mapped[int | None] = mapped_column(Integer)
    created_by: Mapped[str | None] = mapped_column(String(320))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class DfdVersion(Base):
    __tablename__ = "dfd_versions"
    __table_args__ = (
        UniqueConstraint("document_id", "version_no", name="uq_dfd_versions_doc_version"),
        Index("ix_dfd_versions_project_sha", "project_id", "sha256"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = _project_fk()
    document_id: Mapped[int] = mapped_column(Integer, ForeignKey("dfd_documents.id"), nullable=False, index=True)
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    filename: Mapped[str] = mapped_column(String(512), nullable=False)
    file_type: Mapped[str] = mapped_column(String(16), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(128), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    storage_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    sanitize_notes: Mapped[str | None] = mapped_column(Text)
    extraction_status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending", index=True)
    extraction_method: Mapped[str | None] = mapped_column(String(64))
    extraction_json: Mapped[str | None] = mapped_column(Text)
    ai_model: Mapped[str | None] = mapped_column(String(128))
    ai_tokens_in: Mapped[int] = mapped_column(Integer, default=0)
    ai_tokens_out: Mapped[int] = mapped_column(Integer, default=0)
    approval_status: Mapped[str] = mapped_column(String(32), nullable=False, default="draft", index=True)
    approved_by: Mapped[str | None] = mapped_column(String(320))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    uploaded_by: Mapped[str | None] = mapped_column(String(320))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class DfdNavigationEdge(Base):
    __tablename__ = "dfd_navigation_edges"
    __table_args__ = (Index("ix_dfd_edges_project_version", "project_id", "version_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = _project_fk()
    version_id: Mapped[int] = mapped_column(Integer, ForeignKey("dfd_versions.id"), nullable=False, index=True)
    seq: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    source_name: Mapped[str] = mapped_column(String(512), nullable=False)
    target_name: Mapped[str] = mapped_column(String(512), nullable=False)
    action: Mapped[str | None] = mapped_column(String(64))
    direction: Mapped[str | None] = mapped_column(String(16))
    label: Mapped[str | None] = mapped_column(Text)
    edge_type: Mapped[str] = mapped_column(String(32), nullable=False, default="navigation")
    outcome: Mapped[str] = mapped_column(String(16), nullable=False, default="positive")
    condition: Mapped[str | None] = mapped_column(Text)
    is_start: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="extracted", index=True)
    source_screen_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("screens.id"), nullable=True)
    target_screen_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("screens.id"), nullable=True)
    comparison: Mapped[str | None] = mapped_column(String(32), index=True)
    comparison_json: Mapped[str | None] = mapped_column(Text)
    nav_flow_id: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class DfdScreenMapping(Base):
    __tablename__ = "dfd_screen_mappings"
    __table_args__ = (UniqueConstraint("version_id", "normalized_name", name="uq_dfd_mapping_version_name"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = _project_fk()
    version_id: Mapped[int] = mapped_column(Integer, ForeignKey("dfd_versions.id"), nullable=False, index=True)
    dfd_screen_name: Mapped[str] = mapped_column(String(512), nullable=False)
    normalized_name: Mapped[str] = mapped_column(String(512), nullable=False)
    screen_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("screens.id"), nullable=True)
    figma_node_id: Mapped[str | None] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="unmapped", index=True)
    match_rule: Mapped[str | None] = mapped_column(String(128))
    candidates_json: Mapped[str | None] = mapped_column(Text)
    is_pseudo: Mapped[bool] = mapped_column(Boolean, default=False)
    confirmed_by: Mapped[str | None] = mapped_column(String(320))
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AiSuggestion(Base):
    """AI suggestion (QA answer or module suggestion); never applied without explicit QA approval."""

    __tablename__ = "ai_suggestions"
    __table_args__ = (
        UniqueConstraint("project_id", "cache_key", name="uq_ai_suggestions_project_cache"),
        Index("ix_ai_suggestions_project_status", "project_id", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = _project_fk()
    clarification_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("qa_clarifications.id"), nullable=True, index=True
    )
    module: Mapped[str | None] = mapped_column(String(64))
    kind: Mapped[str | None] = mapped_column(String(64))
    target_type: Mapped[str | None] = mapped_column(String(64))
    target_ref: Mapped[str | None] = mapped_column(String(256))
    payload_json: Mapped[str | None] = mapped_column(Text)
    provider: Mapped[str | None] = mapped_column(String(32))
    ai_request_id: Mapped[int | None] = mapped_column(Integer)
    cache_key: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    suggested_answer: Mapped[str | None] = mapped_column(Text)
    suggested_screen_id: Mapped[int | None] = mapped_column(Integer)
    reasoning: Mapped[str | None] = mapped_column(Text)
    confidence: Mapped[float | None] = mapped_column(Float)
    confidence_basis_json: Mapped[str | None] = mapped_column(Text)
    evidence_json: Mapped[str | None] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(String(128))
    tokens_in: Mapped[int] = mapped_column(Integer, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, default=0)
    batch_id: Mapped[str | None] = mapped_column(String(64))
    final_answer: Mapped[str | None] = mapped_column(Text)
    decided_by: Mapped[str | None] = mapped_column(String(320))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AiSetting(Base):
    """Global AI configuration (Schema v13). Secret values are Fernet-encrypted, never returned."""

    __tablename__ = "ai_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    value: Mapped[str | None] = mapped_column(Text)
    is_secret: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_by: Mapped[str | None] = mapped_column(String(320))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class AiRequest(Base):
    """One AI provider call (or cache hit): provider, model, real usage only, sanitized diagnostics."""

    __tablename__ = "ai_requests"
    __table_args__ = (
        Index("ix_ai_requests_project_created", "project_id", "created_at"),
        Index("ix_ai_requests_cache", "cache_key", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("projects.id"), index=True)
    module: Mapped[str] = mapped_column(String(64), nullable=False)
    task: Mapped[str] = mapped_column(String(64), nullable=False)
    provider: Mapped[str | None] = mapped_column(String(32))
    model: Mapped[str | None] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    cache_key: Mapped[str | None] = mapped_column(String(64))
    cache_hit: Mapped[bool] = mapped_column(Boolean, default=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    tokens_in: Mapped[int | None] = mapped_column(Integer)
    tokens_out: Mapped[int | None] = mapped_column(Integer)
    tokens_total: Mapped[int | None] = mapped_column(Integer)
    cost_cents: Mapped[float | None] = mapped_column(Float)
    usage_reported: Mapped[bool] = mapped_column(Boolean, default=False)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    input_bytes: Mapped[int | None] = mapped_column(Integer)
    image_count: Mapped[int] = mapped_column(Integer, default=0)
    response_json: Mapped[str | None] = mapped_column(Text)
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_message: Mapped[str | None] = mapped_column(Text)
    fallback_trail_json: Mapped[str | None] = mapped_column(Text)
    job_id: Mapped[int | None] = mapped_column(Integer)
    actor: Mapped[str | None] = mapped_column(String(320))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AiJob(Base):
    """Async batched AI job with progress, cancellation and resumable recovery."""

    __tablename__ = "ai_jobs"
    __table_args__ = (Index("ix_ai_jobs_project_status", "project_id", "status"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = _project_fk()
    module: Mapped[str] = mapped_column(String(64), nullable=False)
    task: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="queued")
    total: Mapped[int] = mapped_column(Integer, default=0)
    done: Mapped[int] = mapped_column(Integer, default=0)
    params_json: Mapped[str | None] = mapped_column(Text)
    progress_json: Mapped[str | None] = mapped_column(Text)
    result_json: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    created_by: Mapped[str | None] = mapped_column(String(320))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

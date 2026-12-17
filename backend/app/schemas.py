from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field, field_validator


class ProjectOut(BaseModel):
    id: int
    name: str
    slug: str
    description: str | None = None
    app_package: str | None = None
    bundle_id: str | None = None
    figma_file_url: str | None = None
    figma_file_key: str | None = None
    is_active: bool
    created_at: datetime
    counts: dict[str, int] = Field(default_factory=dict)

    class Config:
        from_attributes = True


class ProjectCreate(BaseModel):
    name: str
    description: str | None = None
    app_package: str | None = None
    bundle_id: str | None = None
    figma_file_url: str | None = None
    figma_file_key: str | None = None
    activate: bool = False


class ProjectUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    app_package: str | None = None
    bundle_id: str | None = None
    figma_file_url: str | None = None
    figma_file_key: str | None = None
    archived: bool | None = None


class ClearModuleDataRequest(BaseModel):
    module: str
    confirm: str


class ScreenRemoveRequest(BaseModel):
    screen_ids: list[int]
    reason: str | None = None


class ScreenRestoreRequest(BaseModel):
    screen_ids: list[int]


class ScreenDeletePermanentRequest(BaseModel):
    screen_ids: list[int]
    confirm: str
    include_draft_cases: bool = False


class TestCaseOut(BaseModel):
    id: int
    project_id: int
    case_id: str
    module: str | None = None
    scenario: str | None = None
    title: str | None = None
    preconditions: str | None = None
    steps: str | None = None
    test_data: str | None = None
    expected_result: str | None = None
    test_type: str | None = None
    scenario_type: str | None = None
    priority: str | None = None
    automation_tag: str | None = None
    dfd_reference: str | None = None
    figma_reference: str | None = None
    scope: str | None = None
    automation_readiness: str | None = None
    platform_automation: dict[str, Any] | None = None
    source_trace: str | None = None
    serial_no: int | None = None
    dfd_order: int | None = None
    screen_id: int | None = None
    sequence_index: int | None = None
    sequence_source: str | None = None
    sequence_status: str | None = None
    is_e2e_flow: bool = False
    android_status: str
    ios_status: str
    has_script: bool
    approval_status: str | None = "draft"
    approved_by: str | None = None
    approved_at: datetime | None = None
    last_android_run_at: datetime | None = None
    last_ios_run_at: datetime | None = None
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class TestCaseUpdate(BaseModel):
    title: str | None = None
    module: str | None = None
    scenario: str | None = None
    preconditions: str | None = None
    steps: str | None = None
    test_data: str | None = None
    expected_result: str | None = None
    test_type: str | None = None
    priority: str | None = None
    automation_tag: str | None = None
    automation_readiness: str | None = None
    scope: str | None = None


class TestCaseApproveRequest(BaseModel):
    case_ids: list[str] = Field(default_factory=list)
    approve_all_drafts: bool = False
    approve_all_eligible: bool = False
    platform: str = "android"
    status: str = "approved"
    admin_override_nav_path: bool = False


class TestCaseDeleteRequest(BaseModel):
    """Delete test cases by case_id. Drafts by default; approved / executed need explicit flags."""

    case_ids: list[str] = Field(default_factory=list)
    include_approved: bool = False
    include_with_results: bool = False


class TestCaseGenerateRequest(BaseModel):
    """Generate automation drafts from Screens/Elements + NavFlow.

    dry_run defaults to True (preview only — never inserts).
    When dry_run=False, only new case_ids are INSERTed (never overwrite SENSE-*).
    """

    dry_run: bool = True
    screen_ids: list[int] = Field(default_factory=list)
    limit: int | None = Field(default=None, ge=0)
    categories: list[str] = Field(
        default_factory=lambda: ["navigation", "functional", "ui"],
        description="Case categories to generate per screen.",
    )
    fix_gaps_only: bool = Field(
        default=False,
        description="Only generate cases for inventory categories not already covered.",
    )


class TestCaseCoverageReport(BaseModel):
    proposed: list[str] = Field(default_factory=list)
    covered: list[str] = Field(default_factory=list)
    uncovered: list[str] = Field(default_factory=list)
    duplicates: list[str] = Field(default_factory=list)
    unsupported: list[str] = Field(default_factory=list)
    blocked: list[str] = Field(default_factory=list)
    clarification_required: list[str] = Field(default_factory=list)
    metrics: dict[str, Any] = Field(default_factory=dict)
    dimension_metrics: dict[str, Any] = Field(default_factory=dict)
    dimension_items: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)


class TestCaseGenerateCandidate(BaseModel):
    clarification_required: bool | str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    expected_navigation: list[str] = Field(default_factory=list)
    case_id: str
    category: str | None = None
    module: str | None = None
    flow_id: str | None = None
    flow_sequence: int | None = None
    target_screen: str | None = None
    screen_id: int | None = None
    screen_code: str | None = None
    title: str | None = None
    preconditions: str | None = None
    navigation_steps: list[str] = Field(default_factory=list)
    execution_steps: list[str] = Field(default_factory=list)
    expected_results: list[str] = Field(default_factory=list)
    required_locator_keys: list[str] = Field(default_factory=list)
    android: bool = True
    ios: bool = True
    automation_readiness: str | None = None
    blocked_reason: str | None = None
    automation_feasible: str | None = None
    test_type: str | None = None
    priority: str | None = None
    source_trace: str | None = None
    element_count: int | None = None
    decorative_skipped: int | None = None


class TestCaseGenerationPreview(BaseModel):
    existing_total: int = 0
    existing_active: int = 0
    existing_historical: int = 0
    unchanged_active_cases: int = 0
    new_cases_to_generate: int = 0
    existing_cases_requiring_review: int = 0
    duplicate_candidates_excluded: int = 0
    blocked_by_requirements_or_qa: int = 0
    obsolete_for_review: int = 0
    source_fingerprint_current: str = ""
    source_fingerprint_stored: str | None = None
    source_unchanged_since_last_insert: bool = False


class TestCaseGenerateResult(BaseModel):
    dry_run: bool
    project_id: int
    existing_case_count: int
    existing_active_case_count: int = 0
    generation_preview: TestCaseGenerationPreview | dict[str, Any] = Field(default_factory=dict)
    candidates: list[TestCaseGenerateCandidate] = Field(default_factory=list)
    scenario_qa_clarifications: list[dict[str, Any]] = Field(default_factory=list)
    candidate_count: int = 0
    inserted: int = 0
    skipped_existing: int = 0
    inserted_case_ids: list[str] = Field(default_factory=list)
    skipped_existing_title: int = 0
    skipped_existing_screen: int = 0
    skipped_decorative_only: int = 0
    skipped_no_elements: int = 0
    skipped_gaps_already_covered: int = 0
    skipped_duplicate_inventory: int = 0
    coverage_inventory: dict[str, Any] = Field(default_factory=dict)
    coverage_report: TestCaseCoverageReport | dict[str, Any] = Field(default_factory=dict)
    nav_path: dict[str, Any] | None = None
    tc_seq: dict[str, Any] | None = None
    message: str = ""


class ElementCheckOut(BaseModel):
    id: int
    project_id: int
    case_id: str
    check_id: str
    screen_state: str | None = None
    element_name: str | None = None
    element_type: str | None = None
    expected_copy: str | None = None
    expected_state: str | None = None
    hierarchy_path: str | None = None
    verification_method: str | None = None
    disposition: str | None = None
    runtime_mapping_status: str | None = None

    class Config:
        from_attributes = True


class LocatorOut(BaseModel):
    id: int
    project_id: int
    case_id: str | None = None
    element_key: str
    platform: str
    strategy: str
    value: str
    screen_state: str | None = None
    page_index: int | None = None
    screen_id: int | None = None
    observed_content: str | None = None
    xml_evidence: str | None = None
    verification_status: str
    last_verified_at: datetime | None = None
    notes: str | None = None
    source: str
    figma_file_key: str | None = None
    figma_version_id: int | None = None
    figma_screen_node_id: str | None = None
    figma_element_node_id: str | None = None
    figma_element_name: str | None = None
    provenance_status: str | None = None
    review_status: str | None = None
    review_replacement_id: str | None = None
    review_notes: str | None = None
    reviewed_by: str | None = None
    reviewed_at: datetime | None = None

    class Config:
        from_attributes = True


class AutomationIdFeedbackItem(BaseModel):
    locator_id: int
    decision: str = Field(
        ...,
        description="One of: approved | change_requested | removed | needs_clarification",
    )
    replacement_id: str | None = None
    notes: str | None = None
    create_clarification: bool = False


class AutomationIdFeedbackRequest(BaseModel):
    items: list[AutomationIdFeedbackItem] = Field(default_factory=list)


class LocatorDiscoverRequest(BaseModel):
    platform: str = "android"
    link_screens: bool = True
    map_figma_elements: bool = True
    flag_stale: bool = True


class LocatorCreate(BaseModel):
    case_id: str | None = None
    element_key: str
    platform: str
    strategy: str
    value: str
    screen_state: str | None = None
    page_index: int | None = None
    observed_content: str | None = None
    notes: str | None = None
    verification_status: str = "unverified"
    screen_id: int | None = None


class LocatorUpdate(BaseModel):
    strategy: str | None = None
    value: str | None = None
    notes: str | None = None
    verification_status: str | None = None
    case_id: str | None = None
    element_key: str | None = None
    screen_id: int | None = None


class LocatorImportRequest(BaseModel):
    items: list[LocatorCreate] = Field(default_factory=list)


class LocatorConflictResolveRequest(BaseModel):
    keep_locator_id: int
    deprecate_locator_ids: list[int] = Field(default_factory=list)
    strategy: str | None = None
    value: str | None = None
    notes: str | None = None


class LocatorBulkVerifyRequest(BaseModel):
    locator_ids: list[int] = Field(default_factory=list)
    platform: str = "android"
    device_udid: str | None = None
    appium_url: str | None = None
    app_package: str | None = None
    app_activity: str | None = None
    bundle_id: str | None = None
    dry_run: bool = True
    authorize_device: bool = False


class LocatorRecoverySuggestRequest(BaseModel):
    hierarchy_xml: str
    stale_strategy: str
    stale_value: str
    element_key: str | None = None
    platform: str = "android"


class LocatorRecoveryCandidateOut(BaseModel):
    strategy: str
    value: str
    score: int
    rationale: str
    unique: bool
    hierarchy_path: str | None = None


class LocatorRecoverySuggestResponse(BaseModel):
    stale: dict[str, str | None]
    candidates: list[LocatorRecoveryCandidateOut]
    requires_approval: bool = True
    auto_substitute: bool = False
    disclaimer: str
    parsed_node_count: int


class ScriptOut(BaseModel):
    id: int
    project_id: int
    case_id: str
    platform: str
    script_kind: str
    file_path: str
    content_hash: str
    syntax_valid: bool
    syntax_message: str | None = None
    semantic_json: str | None = None
    generated_at: datetime
    updated_at: datetime
    content: str | None = None
    readiness_status: str = "Generated"
    module: str | None = None
    case_title: str | None = None
    sequence_index: int | None = None
    automation_tag: str | None = None
    manual_only: bool = False
    is_stale: bool = False

    class Config:
        from_attributes = True


class ScriptGenerateRequest(BaseModel):
    case_ids: list[str] = Field(default_factory=list)
    module: str | None = None
    platform: str = "android"
    platforms: list[str] = Field(default_factory=list)
    bulk_all: bool = False
    only_ready: bool = False
    use_page_object_layout: bool = False
    exclude_manual: bool = False


class ScriptUpdateRequest(BaseModel):
    content: str


class ExecutionPrepareRequest(BaseModel):
    scope: str = "selected"  # selected | module | all
    platform: str = "android"
    case_ids: list[str] = Field(default_factory=list)
    script_ids: list[int] = Field(default_factory=list)
    module: str | None = None
    auto_generate_missing: bool = True
    require_approved: bool = True


class ExecutionStartRequest(BaseModel):
    platform: str
    case_ids: list[str] = Field(default_factory=list)
    module: str | None = None
    run_all: bool = False
    device_udid: str | None = None
    appium_url: str | None = None
    app_package: str | None = None
    app_activity: str | None = None
    app_path: str | None = None
    bundle_id: str | None = None


class ScriptAdapterStartRequest(BaseModel):
    platform: str = "android"
    case_ids: list[str] = Field(default_factory=list)
    script_ids: list[int] = Field(default_factory=list)
    module: str | None = None
    run_all: bool = False
    device_udid: str | None = None
    device_udids: list[str] = Field(default_factory=list)
    appium_url: str | None = None
    appium_urls_by_device: dict[str, str] = Field(default_factory=dict)
    app_package: str | None = None
    app_activity: str | None = None
    app_build_path: str | None = None
    bundle_id: str | None = None
    reset_strategy: str = "clean_run_start"
    preserve_state_authorized: bool = False
    auto_generate_scripts: bool = True
    allow_draft: bool = False
    authorize_device: bool = False


class ExecutionRetryRequest(BaseModel):
    statuses: list[str] = Field(default_factory=lambda: ["failed", "blocked", "error"])
    authorize_device: bool = False
    allow_draft: bool = False


class ExecutionOut(BaseModel):
    id: int
    project_id: int
    run_id: str
    platform: str
    device_udid: str | None = None
    device_name: str | None = None
    os_version: str | None = None
    app_package: str | None = None
    appium_url: str | None = None
    status: str
    total: int
    passed: int
    failed: int
    blocked: int
    skipped: int
    error_infra: int
    started_at: datetime | None = None
    finished_at: datetime | None = None
    duration_s: float | None = None
    cancel_requested: bool
    report_excel: str | None = None
    report_html: str | None = None
    report_junit: str | None = None
    app_build_path: str | None = None
    execution_mode: str | None = "protected_engine"
    retry_of_run_id: str | None = None
    batch_id: str | None = None
    created_at: datetime

    class Config:
        from_attributes = True


class ExecutionResultOut(BaseModel):
    id: int
    project_id: int
    execution_id: int
    case_id: str
    status: str
    failure_kind: str | None = None
    message: str | None = None
    expected: str | None = None
    actual: str | None = None
    duration_s: float | None = None
    screenshot_path: str | None = None
    page_source_path: str | None = None
    step_results_json: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None

    class Config:
        from_attributes = True


class LastRunStats(BaseModel):
    """Counts from the most recent execution row for this project (not suite-wide status)."""

    run_id: str | None = None
    status: str | None = None
    platform: str | None = None
    passed: int = 0
    failed: int = 0
    blocked: int = 0
    skipped: int = 0
    infra: int = 0
    total: int = 0
    created_at: datetime | None = None


class DashboardStats(BaseModel):
    project_id: int
    project_name: str
    # Legacy aliases (kept for existing clients)
    total: int = Field(description="Alias of total_cases.")
    automated: int = Field(
        description="Cases with has_script=True. Not the same as runtime-verified."
    )
    pending: int
    passed: int = Field(description="Suite-wide platform status == passed (not last-run only).")
    failed: int
    blocked: int
    skipped: int
    coverage_pct: float = Field(
        description=(
            "Script generation ratio only: scripts_generated / automation_eligible * 100. "
            "Not verified automation coverage."
        )
    )
    pass_rate_pct: float = Field(
        description=(
            "Suite-wide pass rate: passed / (passed+failed+blocked+skipped) * 100. "
            "Denominator excludes pending."
        )
    )
    # Honest pipeline counts
    total_cases: int = Field(description="All test_cases rows for the project.")
    automation_eligible: int = Field(
        description=(
            "Cases not tagged Manual / Manual-QA / Manual-Hardware / Manual-E2E. "
            "Denominator for script_generation_pct."
        )
    )
    scripts_generated: int = Field(
        description="Distinct case_ids with a generated_scripts row for the selected platform."
    )
    scripts_syntax_valid: int = Field(
        description="Distinct case_ids with syntax_valid=True for the selected platform."
    )
    locators_verified_cases: int = Field(
        description="Distinct case_ids with ≥1 locator verification_status=verified."
    )
    cases_with_locators: int = Field(
        description="Distinct case_ids with ≥1 locator row (any verification_status)."
    )
    figma_screens: int = Field(description="screens rows for the project.")
    figma_elements: int = Field(description="elements rows for the project.")
    nav_flows: int = Field(description="nav_flows rows for the project.")
    last_run: LastRunStats = Field(
        default_factory=LastRunStats,
        description="Most recent executions row: passed/failed/blocked/skipped/infra.",
    )
    ratios: dict[str, float] = Field(
        default_factory=dict,
        description="Named percentages; see meta.denominators for each key.",
    )
    meta: dict[str, Any] = Field(
        default_factory=dict,
        description="definitions + denominators for every published metric.",
    )
    connected_devices: list[dict[str, Any]]
    recent_executions: list[ExecutionOut]
    module_results: list[dict[str, Any]]
    trends: list[dict[str, Any]]
    locator_summary: dict[str, int]
    last_updated: datetime = Field(
        description="UTC timestamp when this summary was computed (stable on cache hits)."
    )


class ImportResult(BaseModel):
    project_id: int
    filename: str
    source_hash: str
    duplicate: bool
    test_cases_upserted: int
    element_checks_upserted: int
    requirements_upserted: int
    e2e_flows_upserted: int
    locators_imported: int
    message: str


class DeviceInfo(BaseModel):
    platform: str
    udid: str
    name: str | None = None
    os_version: str | None = None
    status: str
    app_installed: bool | None = None
    details: dict[str, Any] = Field(default_factory=dict)


class HealthCheckItem(BaseModel):
    name: str
    ok: bool
    detail: str
    remediation: str | None = None


class PreflightResult(BaseModel):
    ok: bool
    checks: list[HealthCheckItem]
    devices: list[DeviceInfo]


class HierarchyCaptureRequest(BaseModel):
    platform: str = "android"
    device_udid: str | None = None
    appium_url: str | None = None
    app_package: str | None = None
    app_activity: str | None = None
    bundle_id: str | None = None
    app_path: str | None = None
    authorize_device: bool = False


class VerifyLocatorRequest(BaseModel):
    locator_id: int
    platform: str = "android"
    device_udid: str | None = None
    appium_url: str | None = None
    app_package: str | None = None
    app_activity: str | None = None
    bundle_id: str | None = None


class FigmaVersionOut(BaseModel):
    id: int
    project_id: int
    file_key: str
    version_id: str | None = None
    fetched_at: datetime
    source_hash: str
    export_path: str | None = None
    notes: str | None = None

    class Config:
        from_attributes = True


class FigmaVersionCreate(BaseModel):
    file_key: str
    version_id: str | None = None
    source_hash: str | None = None
    export_path: str | None = None
    notes: str | None = None


class FigmaIngestRequest(BaseModel):
    path: str | None = None
    seed_nav_flows: bool = True
    allow_global_legacy: bool = False


class FigmaIngestResult(BaseModel):
    project_id: int
    source_path: str
    source_kind: str
    archived_path: str
    source_hash: str
    figma_version_id: int
    file_key: str
    version_id: str | None = None
    screens_upserted: int
    elements_upserted: int
    nav_flows: dict[str, Any] | None = None
    classification: dict[str, Any] | None = None
    figma_readiness: dict[str, Any] | None = None
    message: str


class FigmaAccountOut(BaseModel):
    id: str | None = None
    email: str | None = None
    handle: str | None = None
    checked_at: str | None = None


class FigmaConfigOut(BaseModel):
    project_id: int
    figma_file_url: str | None = None
    figma_file_key: str | None = None
    token_configured: bool = False
    token_source: str | None = None
    token_hint: str | None = None
    token_masked: str | None = None
    token_saved_at: str | None = None
    token_expires_at: str | None = None
    token_days_remaining: float | None = None
    token_seconds_remaining: int | None = None
    token_expired: bool = False
    token_validity_days: int = 90
    account: FigmaAccountOut | None = None
    rate_limit_limited: bool = False
    rate_limit_until: str | None = None


class FigmaConfigUpdate(BaseModel):
    figma_file_url: str | None = None
    figma_file_key: str | None = None
    # Optional project-scoped token (prefer env FIGMA_ACCESS_TOKEN). Never returned.
    figma_access_token: str | None = None
    clear_token: bool = False
    clear_rate_limit: bool = False


class FigmaFetchRequest(BaseModel):
    file_url: str | None = None
    file_key: str | None = None
    persist_config: bool = True
    ingest_after_fetch: bool = True
    seed_nav_flows: bool = True
    force_live_fetch: bool = Field(
        default=True,
        description=(
            "Bypass the cached portal rate-limit lock and attempt live Figma. "
            "Default true for explicit Fetch clicks; pipelines may set false."
        ),
    )


class FigmaCheckChangesRequest(BaseModel):
    path: str | None = None
    compare_to: str = Field(
        default="last_export",
        description="last_export | disk | db",
    )


class PipelineRunRequest(BaseModel):
    path: str | None = None
    include_generate_dry_run: bool = True
    resume_job_id: str | None = None
    run_async: bool = True


class OrchestratorJobStart(BaseModel):
    handler_type: str = Field(
        ...,
        description="figma_ingest | figma_check_changes | nav_seed | locator_discover | "
        "test_cases_generate_dry_run | knowledge_list | pipeline_e2e",
    )
    input: dict[str, Any] | None = None
    user_id: int | None = None
    idempotency_key: str | None = None
    token_budget: int | None = None
    run_async: bool = True


class OrchestratorJobOut(BaseModel):
    job_id: str
    project_id: int
    user_id: int | None = None
    handler_type: str
    idempotency_key: str | None = None
    status: str
    progress_pct: float
    stage: str | None = None
    error: str | None = None
    result_ref: str | None = None
    token_budget: int | None = None
    checkpoint: dict[str, Any] = Field(default_factory=dict)
    termination_reason: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    message: str | None = None


class ScreenOut(BaseModel):
    id: int
    project_id: int
    figma_version_id: int | None = None
    screen_code: str
    figma_node_id: str
    name: str | None = None
    fingerprint: str | None = None
    removed_at: datetime | None = None
    removed_by: str | None = None
    removed_reason: str | None = None
    created_at: datetime
    updated_at: datetime
    element_count: int | None = None
    locator_count: int | None = None
    original_name: str | None = None
    display_name: str | None = None
    functional_module: str | None = None
    module_status: str | None = None
    page_name: str | None = None
    module_name: str | None = None
    module_node_id: str | None = None
    flow_name: str | None = None
    flow_node_id: str | None = None
    flow_order: int | None = None
    screen_order: int | None = None
    design_notes: str | None = None

    class Config:
        from_attributes = True


class ElementOut(BaseModel):
    id: int
    project_id: int
    screen_id: int
    element_key: str
    figma_component_node: str | None = None
    name: str | None = None
    type: str | None = None
    expected_copy: str | None = None
    bounds: str | None = None
    preview_url: str | None = None
    preview_field: str | None = None
    text: str | None = None
    excluded_from_ui: bool = False
    exclusion_reason: str | None = None
    created_at: datetime
    updated_at: datetime

    @field_validator("excluded_from_ui", mode="before")
    @classmethod
    def _coerce_excluded_from_ui(cls, v: Any) -> bool:
        return bool(v) if v is not None else False

    class Config:
        from_attributes = True


class ScreenPreviewOut(BaseModel):
    screen_id: int
    figma_node_id: str
    screen_code: str
    name: str | None = None
    export_matched: bool = False
    export_source: str | None = None
    preview_url: str | None = None
    preview_field: str | None = None
    preview_available: bool = False
    preview_unavailable_reason: str | None = None
    prototype_connections: list[dict[str, Any]] = Field(default_factory=list)
    prototype_connections_source: str | None = None
    prototype_connections_note: str | None = None
    elements: list[ElementOut] = Field(default_factory=list)


class NavFlowOut(BaseModel):
    id: int
    project_id: int
    flow_key: str
    from_screen_id: int | None = None
    to_screen_id: int | None = None
    steps_json: str | None = None
    case_ids_json: str | None = None
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class NavFlowCreate(BaseModel):
    flow_key: str
    from_screen_id: int | None = None
    to_screen_id: int | None = None
    steps: Any = Field(default_factory=list)
    case_ids: list[str] = Field(default_factory=list)


class NavFlowGraphNode(BaseModel):
    id: int
    screen_code: str
    name: str | None = None
    figma_node_id: str


class NavFlowGraphEdge(BaseModel):
    id: int = Field(description="nav_flows.id")
    flow_key: str
    from_screen_id: int
    to_screen_id: int
    action: str | None = Field(
        default=None,
        description="From steps_json when present; never inferred beyond stored JSON.",
    )
    evidence: str | None = None
    confidence: str | None = None
    trigger_locator: str | None = None
    path_name: str | None = None
    path_index: int | None = None


class NavFlowGraphOut(BaseModel):
    project_id: int
    nodes: list[NavFlowGraphNode] = Field(default_factory=list)
    edges: list[NavFlowGraphEdge] = Field(default_factory=list)
    unresolved_connections: list[dict[str, Any]] = Field(default_factory=list)
    clarification_required: bool = False
    summary: dict[str, Any] = Field(default_factory=dict)


class WorkflowJobStartRequest(BaseModel):
    stages: list[str] = Field(default_factory=list)
    job_type: str = "end_to_end"
    idempotency_key: str | None = None
    context: dict[str, Any] = Field(default_factory=dict)


class WorkflowJobResumeRequest(BaseModel):
    context_updates: dict[str, Any] = Field(default_factory=dict)


class WorkflowGateApproveRequest(BaseModel):
    approve_draft_cases: bool = False
    authorize_device: bool = False
    device_udid: str | None = None
    app_build_path: str | None = None
    resume: bool = True


class NavFlowClarifyRequest(BaseModel):
    flow_id: int
    to_screen_id: int
    from_screen_id: int | None = None
    trigger_locator: str | None = None


class KnowledgeRecordOut(BaseModel):
    id: int
    project_id: int | None = None
    scope: str
    source: str
    version: str
    category: str
    title: str
    body: str
    summary: str | None = None
    approval_status: str
    confidence: float | None = None
    evidence_ref: str | None = None
    updated_at: datetime

    class Config:
        from_attributes = True


class KnowledgeRecordCreate(BaseModel):
    title: str
    body: str
    category: str = "general"
    summary: str | None = None
    source: str = "manual"
    version: str = "1"
    approval_status: str = "draft"
    confidence: float | None = None
    evidence_ref: str | None = None


class KnowledgeRecordUpdate(BaseModel):
    title: str | None = None
    body: str | None = None
    category: str | None = None
    summary: str | None = None
    approval_status: str | None = None
    confidence: float | None = None
    evidence_ref: str | None = None
    version: str | None = None


class AuthLoginRequest(BaseModel):
    email: str
    password: str


class RoleOut(BaseModel):
    id: int
    slug: str
    display_name: str

    class Config:
        from_attributes = True


class UserOut(BaseModel):
    id: int
    email: str
    display_name: str
    is_active: bool
    platform_role: str | None = None
    platform_role_slug: str | None = None
    created_at: datetime

    class Config:
        from_attributes = True


class UserCreate(BaseModel):
    email: str
    password: str
    display_name: str = ""
    platform_role_slug: str | None = None


class UserUpdate(BaseModel):
    display_name: str | None = None
    is_active: bool | None = None
    platform_role_slug: str | None = None
    new_password: str | None = None


class AuthSessionOut(BaseModel):
    user: UserOut
    role_slug: str | None = None
    role_label: str = ""


class ProjectMembershipOut(BaseModel):
    id: int
    project_id: int
    user_id: int
    user_email: str
    user_display_name: str
    role_slug: str
    role_label: str


class ProjectMembershipCreate(BaseModel):
    user_email: str
    role_slug: str


class ProjectMembershipUpdate(BaseModel):
    role_slug: str


class ReadinessGateOut(BaseModel):
    status: str
    reasons: list[str] = Field(default_factory=list)


class ReadinessOut(BaseModel):
    project_id: int
    project_name: str
    overall_status: str
    gates: dict[str, ReadinessGateOut]
    counts: dict[str, int] = Field(default_factory=dict)


class TraceabilityMatrixOut(BaseModel):
    project_id: int
    project_name: str
    row_count: int
    columns: list[str]
    rows: list[dict[str, Any]] = Field(default_factory=list)


class GenerationReportOut(BaseModel):
    project_id: int
    project_name: str
    source: str
    job: dict[str, Any] = Field(default_factory=dict)
    stats: dict[str, Any] = Field(default_factory=dict)
    coverage: dict[str, Any] = Field(default_factory=dict)
    quality_validation: dict[str, Any] = Field(default_factory=dict)
    models_used: list[str] = Field(default_factory=list)
    tokens: dict[str, Any] = Field(default_factory=dict)
    retries: int = 0
    generated_at: str


class WorkerDeviceRegisterIn(BaseModel):
    udid: str
    platform: str = "android"
    device_name: str | None = None
    capabilities: dict[str, Any] = Field(default_factory=dict)


class WorkerRegisterRequest(BaseModel):
    display_name: str
    worker_id: str | None = None
    owner_user_id: int | None = None
    project_ids: list[int] = Field(default_factory=list)
    capabilities: dict[str, Any] = Field(default_factory=dict)
    devices: list[WorkerDeviceRegisterIn] = Field(default_factory=list)


class WorkerRegisterOut(BaseModel):
    worker_id: str
    auth_token: str
    display_name: str


class WorkerHeartbeatDeviceIn(BaseModel):
    udid: str
    platform: str = "android"
    device_name: str | None = None
    status: str = "available"
    capabilities: dict[str, Any] = Field(default_factory=dict)


class WorkerHeartbeatRequest(BaseModel):
    status: str = "online"
    capabilities: dict[str, Any] | None = None
    devices: list[WorkerHeartbeatDeviceIn] | None = None


class WorkerDeviceReserveRequest(BaseModel):
    holder_id: str


class WorkerDeviceReserveOut(BaseModel):
    udid: str
    worker_id: str
    holder_id: str
    status: str
    reserved_at: datetime | None = None


class WorkerListOut(BaseModel):
    total: int
    items: list[dict[str, Any]] = Field(default_factory=list)


class DeploymentGateOut(BaseModel):
    gate: int
    title: str
    status: str
    evidence: list[str] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)
    approval: dict[str, Any] | None = None


class DeploymentGatesOut(BaseModel):
    app_env: str
    overall_status: str
    gates: list[DeploymentGateOut]
    references: list[str] = Field(default_factory=list)


class DeploymentGateApproveRequest(BaseModel):
    notes: str | None = None
    evidence_ref: str | None = None


class AcceptanceCheckOut(BaseModel):
    id: str
    title: str
    mandatory: bool
    status: str
    evidence: list[str] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)


class AcceptanceChecklistOut(BaseModel):
    overall_status: str
    check_count: int
    mandatory_count: int
    checks: list[AcceptanceCheckOut]
    summary: dict[str, int] = Field(default_factory=dict)


class RequirementMatrixOut(BaseModel):
    version: int
    source: str
    status_legend: list[str] = Field(default_factory=list)
    row_count: int
    columns: list[str]
    summary: dict[str, int] = Field(default_factory=dict)
    rows: list[dict[str, Any]] = Field(default_factory=list)

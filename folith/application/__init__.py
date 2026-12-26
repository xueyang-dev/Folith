"""Application layer — the frontend-neutral interface between UI surfaces and the core.

Architecture phases build it up in layers:

* **Phase 1** — one job configuration contract (:class:`JobConfig`), so Streamlit
  and Qt stop assembling the worker configuration independently.
* **Phase 3** — one application-facing product interface: commands for the
  product actions, canonical job/runtime read models, and the runtime action
  policy.
* **#484** — one typed, permission-tiered operation catalog
  (:mod:`folith.application.operations`) used by CLI and Qt alike:
  read-only, candidate-write (journaled) and dangerous (confirmation-gated).

.. code-block:: text

    Qt  /  Streamlit  /  CLI
              ↓
    folith.application   (command · read model · action policy)
              ↓
    existing core runtime

The layer stays deliberately thin: it delegates every operation to an existing
core function and owns no persistence, no worker, no model routing and no
domain algorithm.  It imports without Streamlit or PySide6.
"""
from folith.application.commands import (
    ApplicationError,
    CommandRejected,
    ImportedDocument,
    JobNotFoundError,
    apply_task_setup,
    cancel_job,
    continue_job,
    delete_job,
    import_document,
    pause_job,
    resume_job,
    retry_job,
    start_job,
)
from folith.application.inspection import (
    DataDirUnusableError,
    job_show_view,
    job_status_view,
    job_usage_view,
    list_jobs_view,
    pin_data_dir,
    resolve_data_dir,
)
from folith.application.job_config import (
    DEFAULT_BATCH_SIZE,
    DEFAULT_MAX_BATCH_CHARS,
    DEFAULT_OCR_BACKEND,
    DEFAULT_OCR_MODE,
    DEFAULT_OCR_QUALITY,
    DEFAULT_PADDLE_MODEL,
    DEFAULT_SEGMENTATION_MODE,
    DEFAULT_TARGET_LANG,
    DEFAULT_TRANSLATION_CONCURRENCY,
    GUI_DEFERRED_TABULAR_MESSAGE,
    GUI_DEFERRED_TABULAR_SUFFIXES,
    GUI_SOURCE_SUFFIXES,
    INTERNAL_CORE_OPTIONS,
    JOB_CONFIG_FIELDS,
    JOB_CONFIG_KWARG_KEYS,
    MAX_SOURCE_BYTES,
    OPTIONAL_REVIEWER_KWARG_KEYS,
    SOURCE_SUFFIXES,
    JobConfig,
    JobConfigError,
    gui_source_suffix_problem,
    is_supported_gui_source,
    is_supported_source,
    normalize_source_suffix,
    source_suffix_problem,
)
from folith.application.read_models import (
    JobRuntimeView,
    JobSummary,
    UNREADABLE_ERROR,
    UNREADABLE_LABEL,
    UNREADABLE_STATUS,
    actions_for_status,
    get_available_actions,
    get_job,
    get_job_runtime,
    job_has_live_worker,
    job_is_active,
    list_jobs,
)
from folith.application.operations import (
    OPERATIONS,
    OPERATION_EXPORT_DELIVERY,
    OPERATION_LOOKUP_TM,
    OPERATION_LOOKUP_TERMS,
    OPERATION_PAUSE_TASK,
    OPERATION_READ_SEGMENTS,
    OPERATION_READ_STATUS,
    OPERATION_START_TASK,
    OPERATION_SUBMIT_CANDIDATES,
    ConfirmationRequiredError,
    OperationContext,
    OperationError,
    OperationSpec,
    Permission,
    UnknownOperationError,
    authorize_operation,
    operation_spec,
    operation_specs,
)
from folith.application.settings import (
    ENVIRONMENT_FALLBACKS,
    LAYERS,
    SECRET_FIELDS,
    EffectiveSettings,
    SettingsSources,
    resolve_effective_settings,
)

__all__ = [
    "ApplicationError",
    "CommandRejected",
    "ConfirmationRequiredError",
    "OPERATIONS",
    "OPERATION_EXPORT_DELIVERY",
    "OPERATION_LOOKUP_TM",
    "OPERATION_LOOKUP_TERMS",
    "OPERATION_PAUSE_TASK",
    "OPERATION_READ_SEGMENTS",
    "OPERATION_READ_STATUS",
    "OPERATION_START_TASK",
    "OPERATION_SUBMIT_CANDIDATES",
    "OperationContext",
    "OperationError",
    "OperationSpec",
    "Permission",
    "UnknownOperationError",
    "DEFAULT_BATCH_SIZE",
    "DEFAULT_MAX_BATCH_CHARS",
    "DEFAULT_OCR_BACKEND",
    "DEFAULT_OCR_MODE",
    "DEFAULT_OCR_QUALITY",
    "DEFAULT_PADDLE_MODEL",
    "DEFAULT_SEGMENTATION_MODE",
    "DEFAULT_TARGET_LANG",
    "DEFAULT_TRANSLATION_CONCURRENCY",
    "DataDirUnusableError",
    "ENVIRONMENT_FALLBACKS",
    "EffectiveSettings",
    "INTERNAL_CORE_OPTIONS",
    "ImportedDocument",
    "JOB_CONFIG_FIELDS",
    "JOB_CONFIG_KWARG_KEYS",
    "LAYERS",
    "GUI_DEFERRED_TABULAR_MESSAGE",
    "GUI_DEFERRED_TABULAR_SUFFIXES",
    "GUI_SOURCE_SUFFIXES",
    "JobConfig",
    "JobConfigError",
    "JobNotFoundError",
    "JobRuntimeView",
    "JobSummary",
    "MAX_SOURCE_BYTES",
    "OPTIONAL_REVIEWER_KWARG_KEYS",
    "SECRET_FIELDS",
    "SOURCE_SUFFIXES",
    "SettingsSources",
    "UNREADABLE_ERROR",
    "UNREADABLE_LABEL",
    "UNREADABLE_STATUS",
    "actions_for_status",
    "apply_task_setup",
    "authorize_operation",
    "cancel_job",
    "continue_job",
    "delete_job",
    "get_available_actions",
    "get_job",
    "get_job_runtime",
    "gui_source_suffix_problem",
    "import_document",
    "is_supported_gui_source",
    "is_supported_source",
    "job_has_live_worker",
    "job_is_active",
    "job_show_view",
    "job_status_view",
    "job_usage_view",
    "list_jobs",
    "list_jobs_view",
    "normalize_source_suffix",
    "operation_spec",
    "operation_specs",
    "pause_job",
    "pin_data_dir",
    "resolve_data_dir",
    "resume_job",
    "resolve_effective_settings",
    "retry_job",
    "source_suffix_problem",
    "start_job",
]

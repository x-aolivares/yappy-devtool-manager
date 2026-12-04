"""Pydantic request/response models for the Region Sync web API.

These are the API contract: FastAPI serves them in OpenAPI and the browser
client (Angular) generates its types from them.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class DbDiffRequest(BaseModel):
    env_a: str
    env_b: str
    schema_name: str
    object_type: str  # "table" | "procedure" | "function"
    object_name: str
    include_deletes: bool = False


class ParamsDiffRequest(BaseModel):
    env_a: str
    env_b: str
    service: str  # "ssm" | "secretsmanager"
    name: str
    include_deletes: bool = False
    with_secret: bool = False


class ApplyParamsRequest(BaseModel):
    env_a: str  # destino
    env_b: str  # origen
    service: str  # "ssm" | "secretsmanager"
    name: str
    new_value: str
    value_type: Literal["String", "StringList", "SecureString"] = "String"
    with_secret: bool = False
    new_secret_value: str = ""
    write_secret: bool = False
    write_param: bool = True
    # El destino de la escritura, y sólo de la escritura: `op="delete"` y el
    # modo `with_secret` van siempre a `env_a` (destino), porque el diff fluye
    # origen -> destino. Ver `routes/params.py`.
    target: str = "a"  # "a" (destino) | "b" (origen)


class ExecuteParamsRequest(BaseModel):
    env_a: str  # destino
    env_b: str  # origen
    service: str  # "ssm" | "secretsmanager"
    op: str = "update"  # "update" | "delete"
    name: str
    new_value: str = ""
    value_type: Literal["String", "StringList", "SecureString"] = "String"
    confirm: bool = False
    with_secret: bool = False
    new_secret_value: str = ""
    write_secret: bool = False
    write_param: bool = True
    # El destino de la escritura, y sólo de la escritura: `op="delete"` y el
    # modo `with_secret` van siempre a `env_a` (destino), porque el diff fluye
    # origen -> destino. Ver `routes/params.py`.
    target: str = "a"  # "a" (destino) | "b" (origen)


class CreateMultiParamsRequest(BaseModel):
    name: str
    value: str = ""
    value_type: Literal["String", "StringList", "SecureString"] = "String"
    service: str = "ssm"
    secret_name: str = ""
    secret_value: str = ""
    envs: list[str] = []
    create_secret: bool = False
    dry_run: bool = False
    confirm: bool = False


class ExecuteRequest(BaseModel):
    env: str
    object_type: str  # "table" | "procedure" | "function" | "script" (SQL libre)
    schema_name: str = ""
    code: str


class CompileRequest(BaseModel):
    """Compile an object from one environment into another (origen -> destino)."""

    env_b: str  # origen
    env_a: str  # destino
    object_type: str  # "table" | "procedure" | "function"
    schema_name: str
    object_name: str


class CompileResponse(BaseModel):
    """The generated script. Compiling never writes: the caller decides whether
    and when to send ``script`` to ``/api/execute/sql``."""

    env_b: str
    env_a: str
    object_type: str
    schema_name: str
    object_name: str
    status: str
    code_a: str | None = None
    code_b: str | None = None
    script: str | None = None
    notes: list[str] = []


class SchemaCompileRequest(BaseModel):
    """Compile a whole schema from one environment into another (origen -> destino).

    The bulk sibling of ``CompileRequest``: one script for every table, stored
    procedure and stored function the origin has in that schema, ordered so MySQL
    accepts it.

    The scope is one of three shapes, in this order:

    1. ``tables``/``procedures``/``functions`` carry an explicit list, because the
       browser showed the user a table with a checkbox per object and they chose.
       An explicit list is the whole scope: the flags below are ignored, since
       they would only widen or narrow what the user just picked.
    2. Otherwise the three flags apply, and all default to ``True`` because "sync
       this schema" means the schema. They exist for a client with no table to
       show, and at least one of them must be on.
    3. An explicit list that is empty is a scope of nothing, which the route
       rejects — it is different from "not given", and reading it as "everything"
       would compile the whole schema the user had just emptied on purpose.
    """

    env_b: str  # origen
    env_a: str  # destino
    schema_name: str
    include_tables: bool = True
    include_procedures: bool = True
    include_functions: bool = True
    #: The objects the user marked, when the request comes from the schema-sync
    #: page. Empty means "not given": fall back to the flags.
    tables: list[str] | None = None
    procedures: list[str] | None = None
    functions: list[str] | None = None


class SchemaCompileResponse(BaseModel):
    """One script for the whole schema. Compiling never writes: the caller decides
    whether and when to send ``script`` to ``/api/execute/sql``.

    ``left_alone`` is the answer to "what happens to the tables that are only in
    the destination": nothing. They are reported so the user sees them before
    running the script, and they never appear in it.
    """

    env_b: str
    env_a: str
    schema_name: str
    status: str
    create_schema: bool
    tables: list[str] = []
    procedures: list[str] = []
    functions: list[str] = []
    left_alone: list[str] = []
    script: str
    notes: list[str] = []


class QueryRequest(BaseModel):
    env: str
    code: str
    limit: int = 500


class QueryResponse(BaseModel):
    env: str
    columns: list[str] = []
    rows: list[dict[str, Any]] = []
    total: int | None = None
    truncated: bool = False
    ms: float = 0.0


class MigrationRequest(BaseModel):
    env_b: str  # origen: de dónde se lee
    env_a: str  # destino: a dónde se escribe
    code: str
    default_schema: str = ""
    dry_run: bool = False
    confirm: bool = False


class MigrationTableInfo(BaseModel):
    """One table of a migration.

    The source table is reported as ``schema``/``table`` rather than
    ``schema_name``/``table_name`` to keep it aligned with the SQL projection it
    came from.
    """

    model_config = ConfigDict(protected_namespaces=())

    schema_name: str
    table_name: str
    alias: str
    target_schema: str
    target_table: str
    select_sql: str
    row_count: int = 0
    replaced: int = 0
    skipped_columns: list[str] = []
    ok: bool = True
    error: str | None = None


class MigrationFunctionInfo(BaseModel):
    """One stored function installed (or only simulated) alongside the rows."""

    name: str
    target_schema: str
    #: False on a dry run: nothing was written, so nothing was installed.
    installed: bool = False
    ok: bool = True
    error: str | None = None


class MigrationResponse(BaseModel):
    env_b: str
    env_a: str
    dry_run: bool
    tables: list[MigrationTableInfo] = []
    functions: list[MigrationFunctionInfo] = []
    notes: list[str] = []
    ok_count: int = 0
    err_count: int = 0


class TableSelectionRequest(BaseModel):
    """One table of a table-list migration and the window to take from it.

    ``date_from``/``date_to`` are inclusive dates, as the person filling the form
    reads them; the half-open bounds they are rendered as are the library's
    business. A ``date_column`` with no dates migrates the whole table, which is
    also what omitting the column does.
    """

    table: str
    date_column: str | None = None
    date_from: date | None = None
    date_to: date | None = None


class TableMigrateRequest(BaseModel):
    """Migrate an explicit list of tables of one schema (origen -> destino).

    The bulk sibling of ``MigrationRequest``: same engine, same response model, and
    the source of each ``SELECT`` is this list instead of a user-written query.
    ``functions`` are stored functions of the same source schema; their definition
    is read from the origin and installed in the destination alongside the rows.
    """

    env_b: str  # origen: de dónde se lee
    env_a: str  # destino: a dónde se escribe
    schema_name: str
    tables: list[TableSelectionRequest]
    functions: list[str] = []
    dry_run: bool = False
    confirm: bool = False


class DateColumnInfo(BaseModel):
    name: str
    type: str


class DateColumnsResponse(BaseModel):
    """The columns a window can be built on, so the picker is not guesswork."""

    env: str
    schema_name: str
    table_name: str
    columns: list[DateColumnInfo] = []


class ReadParamsEntry(BaseModel):
    key: str = ""
    name: str = ""
    is_secret: bool = False


class CreateSessionRequest(BaseModel):
    env_a: str
    env_b: str
    service: str = "ssm"
    keys: list[str] = []
    title: str = ""
    alias: str = ""
    reuse: bool = False


class UpdateSessionItemRequest(BaseModel):
    name: str
    status: str | None = None
    service: str | None = None
    is_secret: bool | None = None
    diff_json: str | None = None
    diff_err: str | None = None
    script: str | None = None
    preview: str | None = None
    notes: str | None = None


class EnvironmentInfo(BaseModel):
    env: str
    region: str | None = None
    profile: str | None = None
    load_error: str | None = None
    """DB_MODE=local: reached directly, no AWS. The client hides it from AWS pages."""
    is_local: bool = False


class EnvironmentsResponse(BaseModel):
    config_dir: str
    override_set: bool
    environments: list[EnvironmentInfo]


class DiffResponse(BaseModel):
    env_a: str
    env_b: str
    object_type: str
    schema_name: str
    object_name: str
    status: str
    code_a: str | None = None
    code_b: str | None = None
    script: str | None = None
    notes: list[str] = []


class StatementResultInfo(BaseModel):
    index: int
    sql: str
    ok: bool
    affected: int | None = None
    ms: float = 0.0
    error: str | None = None


class ExecuteSqlResponse(BaseModel):
    env: str
    object_type: str
    schema_name: str
    results: list[StatementResultInfo] = []
    ok_count: int
    err_count: int


class SchemasResponse(BaseModel):
    env: str
    schemas: list[str] = []


class DbObjectsResponse(BaseModel):
    """The tables, stored procedures or functions of one schema, for the picker.

    Named ``schema_name`` like every other model of this contract: ``schema``
    would shadow the deprecated ``BaseModel.schema`` and warn on import.
    """

    env: str
    schema_name: str
    object_type: str
    objects: list[str] = []


class ParamsDiffResponse(BaseModel):
    env_a: str
    env_b: str
    service: str
    name: str
    status: str
    value_a: str | None = None
    value_b: str | None = None
    value_type_a: str | None = None
    value_type_b: str | None = None
    is_json: bool = False
    changes: list[dict[str, Any]] = []
    patch_value: str | None = None
    script: str | None = None
    notes: list[str] = []
    pair: bool = False
    secret_value_a: str | None = None
    secret_value_b: str | None = None
    secret_changes: list[dict[str, Any]] = []
    secret_patch_value: str | None = None
    param_apply: str | None = None
    secret_apply: str | None = None
    param_status: str = ""
    secret_status: str = ""
    param_needs_write: bool = False
    secret_needs_write: bool = False
    steps: list[dict[str, Any]] = []


class StepCommandInfo(BaseModel):
    step: str
    command: str


class ParamsApplyResponse(BaseModel):
    env_a: str
    env_b: str
    service: str
    name: str
    script: str
    steps: list[StepCommandInfo] = []


class StepResultInfo(BaseModel):
    step: str
    message: str


class ExecuteParamsResponse(BaseModel):
    ok: bool
    message: str
    env_a: str
    env_b: str
    service: str
    op: str
    name: str
    steps: list[StepResultInfo] = []


class MultiResultInfo(BaseModel):
    env: str
    ok: bool
    error: str | None = None
    script: str | None = None
    message: str | None = None


class ParamsMultiResponse(BaseModel):
    name: str
    value_type: str
    create_secret: bool
    dry_run: bool
    results: list[MultiResultInfo]
    ok_count: int
    err_count: int


class ParameterReadInfo(BaseModel):
    env: str
    name: str
    value: str
    value_type: str


class ReadEntryResultInfo(BaseModel):
    env: str = ""
    key: str
    is_secret: bool
    service: str
    value: str | None = None
    value_type: str | None = None
    ok: bool
    error: str | None = None


class ParamsReadResponse(BaseModel):
    envs: list[str] = []
    results: list[ReadEntryResultInfo]
    ok_count: int
    err_count: int


class SessionSummaryInfo(BaseModel):
    id: str
    title: str
    created_at: str
    env_a: str
    env_b: str
    service: str
    item_count: int
    status_counts: dict[str, int]


class SessionItemInfo(BaseModel):
    name: str
    position: int
    service: str
    is_secret: bool
    status: str
    diff_json: str | None = None
    diff_err: str | None = None
    script: str | None = None
    preview: str | None = None
    notes: str | None = None
    visited_at: str | None = None
    applied_at: str | None = None
    updated_at: str | None = None


class SessionDetailResponse(BaseModel):
    id: str
    title: str
    created_at: str
    env_a: str
    env_b: str
    service: str
    status_counts: dict[str, int]
    items: list[SessionItemInfo]


class SessionsListResponse(BaseModel):
    sessions: list[SessionSummaryInfo]


class DeleteResponse(BaseModel):
    ok: bool


class DeploymentsBranchesRequest(BaseModel):
    repo: str = Field(
        ...,
        min_length=1,
        description="Nombre del repo en Bitbucket, sin el workspace. "
        "Ej: yappy-trnxd-backend-payment-aggregator",
    )
    envs: list[str] | None = Field(
        None,
        description="Ambientes a consultar. Vacío o ausente = todos los que estén "
        "en la configuración. Es lo que hace que mirar una región no cueste el "
        "viaje a las otras.",
    )


class DeploymentEnvInfo(BaseModel):
    """One environment. Every field is optional because the chain can stop at any step."""

    env: str
    region: str | None = None
    status: str = Field(
        ...,
        description="ok | not_applicable | no_task_definition | no_container | "
        "ecs_unavailable | no_pipeline_id | circleci_unavailable | bitbucket_unavailable | error",
    )
    task_definition_family: str | None = None
    task_definition_revision: int | None = None
    image: str | None = None
    pipeline_id: int | None = None
    branch: str | None = None
    """Rama desde la que se compiló.

    Para QA/DEV viene directo del pipeline. Para UAT/STG/PROD el pipeline lo
    dispara un tag y no trae rama: se resuelve desde el pipeline que originó el
    tag (`uat-210` → 210) y, si no, cruzando por `revision`."""
    commit: str | None = None
    """SHA del commit. En CircleCI el SHA está en `vcs.revision`; `vcs.commit` es el
    mensaje, no el hash."""
    commit_subject: str | None = None
    tag: str | None = None
    """Tag de despliegue que levantó este pipeline, si lo hubo (`uat-210`)."""
    source_pipeline_id: int | None = None
    """Pipeline de donde sale la rama cuando vino por tag o por revisión."""
    branch_from_pipeline: int | None = None
    pipeline_url: str | None = None
    task_definition_url: str | None = None
    service_url: str | None = None
    bitbucket_branch_url: str | None = None
    version: str | None = None
    """Versión del proyecto (`pom.xml`/`pyproject.toml`) en el commit desplegado.

    Se resuelve con el commit de la fila, no con la punta de la rama: un ambiente
    puede ir una release atrás."""
    message: str | None = None


class DeploymentsBranchesResponse(BaseModel):
    repo: str
    kind: Literal["ecs", "library"] = "ecs"
    group_name: str | None = None
    service_name: str | None = None
    cluster: str | None = None
    task_definition_type: str | None = None
    default_branch: str | None = None
    default_branch_commit: str | None = None
    bitbucket_default_branch_url: str | None = None
    version: str | None = None
    version_source: str | None = None
    language: str | None = None
    environments: list[DeploymentEnvInfo] = []


class DeploymentReposResponse(BaseModel):
    workspace: str = Field(..., description="Workspace de Bitbucket del que se listó.")
    repositories: list[str] = Field(
        ...,
        description="Nombres de repositorio, sin el workspace, ordenados alfabéticamente. "
        "Tiene todos los del workspace, no sólo los de ECS/Fargate.",
    )
    fetched_at: str | None = Field(
        None,
        description="ISO de cuándo se leyó la lista a Bitbucket. `None` sólo cuando "
        "nunca se pudo leer.",
    )
    stale: bool = Field(
        False,
        description="Se pidió actualizar y la consulta a Bitbucket falló: la lista es "
        "la caché vieja, que sirve mejor que un input sin sugerencias.",
    )


class DeploymentFlow(BaseModel):
    id: str
    name: str
    repos: list[str]
    created_at: str
    updated_at: str


class DeploymentFlowUpsert(BaseModel):
    name: str = Field(..., min_length=1)
    repos: list[str] = Field(..., min_length=2)


class DeploymentLibraryInfo(BaseModel):
    repo: str
    default_branch: str
    language: str | None = None
    version: str | None = None
    version_source: str | None = None
    default_branch_commit: str | None = None
    bitbucket_default_branch_url: str | None = None
    error: str | None = None


class DeploymentLibrariesResponse(BaseModel):
    libraries: list[DeploymentLibraryInfo]


class DeploymentFlowsResponse(BaseModel):
    flows: list[DeploymentFlow]


# --- Workflow ----------------------------------------------------------------
# These mirror `application/workflow/models.py` one for one. The API layer holds
# no rules of its own here: if a field is in both, the library decides what it
# means and this file only decides the shape it arrives in.


class WorkflowResourceInfo(BaseModel):
    key: str
    group: str
    name: str
    detail: str
    state: str = Field(
        ...,
        description="down | starting | up | error | dead. `down` means nothing is tracked "
        "for that port at all. `dead` means something was tracked and the process is gone.",
    )
    remote_port: int | None = None
    """Where the traffic goes. Local ones have none: Kafka local listens here."""
    local_port: int | None = None
    pid: int | None = None
    since: float | None = None
    """Unix timestamp of when the process started. The client formats it; the
    server does not know or care about the developer's locale."""
    foreign: bool = False
    """True when something other than this web UI started it. Those rows are drawn
    dashed and a row button will not stop them."""
    browser_url: str | None = None
    log_file: str = ""
    conflict: str | None = None
    fix: str = ""
    """The name of something that would make this start work, when the server knows of
    one. ``kafka_clean_storage`` today. Empty is the common answer, and it is a real
    answer rather than a missing field: most failures have no known remedy, and
    inventing a button for them would be worse than not having one.

    It is a name and not an instruction because the wording belongs to whoever draws
    the button. The browser must not hardcode Kafka's error strings to decide whether
    to offer this — the decision is made where the failure is understood.
    """


class WorkflowPortInfo(BaseModel):
    cluster: str
    port: int
    label: str
    state: str
    pid: int | None = None
    since: float | None = None
    foreign: bool = False
    browser_url: str | None = None
    log_file: str = ""
    conflict: str | None = None


class WorkflowUnattributedInfo(BaseModel):
    """A tracked tunnel that no row can account for.

    Almost always one started before the tracker recorded its port. Shown apart
    rather than guessed at."""
    pid: int
    resource: str
    target: str = ""
    env: str = ""
    log_file: str = ""


class WorkflowStateResponse(BaseModel):
    env: str = Field(
        "",
        description="Empty when the caller asked for no environment at all — the Kafka page, "
        "which is full local and has no environment to name. It used to be the literal "
        "`dev`, which is a real environment: on a machine without an `env.dev` the screen "
        "could not load.",
    )
    cluster: str
    remote_host: str
    generated_at: float
    is_local: bool = Field(
        False,
        description="True when the environment is reached over TCP (`Config.is_local`). "
        "The screen says so instead of drawing AWS tables that have nothing to show: "
        "a local environment has no SSM, no ECS and no Aurora tunnel.",
    )
    catalog_configured: bool = Field(
        True,
        description="False when `CLUSTER_PORTS` is not set. The empty table means different "
        "things depending on this: nobody configured the catalog is an edit to `env.base`, "
        "while this cluster has no ports is a click on the field below.",
    )
    resources: list[WorkflowResourceInfo]
    ports: list[WorkflowPortInfo]
    unattributed: list[WorkflowUnattributedInfo] = []


class WorkflowClustersResponse(BaseModel):
    clusters: list[str]
    domain: str


class WorkflowStartResourceRequest(BaseModel):
    key: str = Field(..., min_length=1, description="Registry key, not the display name.")


class WorkflowStartPortRequest(BaseModel):
    port: int = Field(..., ge=1, le=65535)
    label: str = ""


class WorkflowStopRequest(BaseModel):
    pid: int = Field(..., ge=1)
    allow_foreign: bool = Field(
        False,
        description="Only the screen's explicit \"Parar todo\" sets this, and only after "
        "telling the developer that the reach is wider than the screen.",
    )


class WorkflowActionResponse(BaseModel):
    ok: bool = True
    pid: int | None = None
    port: int | None = None
    state: str | None = None
    password: str | None = None


class WorkflowStopResponse(BaseModel):
    """Parar un proceso. Distinto de "parar todo" a propósito.

    Uno pregunta "¿lo maté?" y contesta un booleano; el otro pregunta "¿qué
    mataste?" y contesta una lista. Meterlos en un mismo modelo obligaba a que uno
    de los dos mintiera, y como los tests llamaban los handlers directo —que no
    pasa por la validación de respuesta de FastAPI— el desajuste no se vio hasta
    que la pantalla lo pidió y le llegó un 500.
    """

    ok: bool = True
    pid: int
    stopped: bool = Field(..., description="False when the pid was no longer tracked.")


class WorkflowStopAllResponse(BaseModel):
    ok: bool = True
    stopped: list[int] = []
    refused: list[dict] = []


class WorkflowCatalogAddRequest(BaseModel):
    port: int = Field(..., ge=1, le=65535)
    label: str = ""


class WorkflowCatalogRenameRequest(BaseModel):
    label: str


class WorkflowCatalogResponse(BaseModel):
    cluster: str
    ports: list[WorkflowPortInfo]


class KafkaAgentStatusResponse(BaseModel):
    ok: bool
    port: int
    brokers: list[str]


class KafkaAgentSmokeRequest(BaseModel):
    topic: str = Field(default="yappy-agent-smoke", min_length=1)
    messages: int = Field(default=1, ge=1, le=100)
    max_polls: int = Field(default=3, ge=1, le=20)
    cleanup: bool = False


class KafkaAgentSmokeCheck(BaseModel):
    name: str
    ok: bool
    status: int | None = None
    detail: str = ""
    elapsed_ms: float = 0.0


class KafkaAgentSmokeResponse(BaseModel):
    ok: bool
    topic: str
    correlation_id: str
    messages: int
    checks: list[KafkaAgentSmokeCheck]
    total_ms: float


class AwsSessionStatusResponse(BaseModel):
    active: bool
    profile: str
    sso_session: str | None = None
    start_url: str | None = None
    expires_at: str | None = None
    expires_in_seconds: int | None = None
    message: str | None = None


class AwsSessionLogoutResponse(BaseModel):
    ok: bool
    message: str | None = None


class AwsSessionLoginStartResponse(BaseModel):
    login_id: str
    verification_uri: str
    verification_uri_complete: str
    user_code: str
    expires_in: int
    profile: str


class AwsSessionLoginPollResponse(BaseModel):
    login_id: str
    status: Literal["pending", "authorized", "expired", "error"]
    active: bool
    profile: str
    expires_at: str | None = None
    message: str | None = None
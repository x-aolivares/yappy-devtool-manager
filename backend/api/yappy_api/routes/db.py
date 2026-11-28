"""Database diff and SQL execution endpoints."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

from yappy_library.adapters.database.connection import SyncError, connect
from yappy_library.application.database.sync import db_objects as obj
from yappy_library.application.database.sync import ddl
from yappy_library.application.database.sync import diff as db_diff
from yappy_library.application.database.sync import exec as syncexec
from yappy_library.application.database.sync import migrate as dbmig
from yappy_library.application.database.sync import query as dbquery
from yappy_library.application.database.sync import schema_sync as dbschema
from yappy_library.application.database.sync import table_migrate as dbtablemig
from ..deps import db_errors, env_config
from ..schemas import (
    CompileRequest,
    CompileResponse,
    DateColumnsResponse,
    DbDiffRequest,
    DbObjectsResponse,
    DiffResponse,
    ExecuteRequest,
    ExecuteSqlResponse,
    MigrationFunctionInfo,
    MigrationRequest,
    MigrationResponse,
    QueryRequest,
    QueryResponse,
    SchemaCompileRequest,
    SchemaCompileResponse,
    SchemasResponse,
    TableMigrateRequest,
)

router = APIRouter(tags=["db"])


def _table_structure(conn, schema: str, name: str):
    return (
        obj.table_columns(conn, schema, name),
        obj.table_indexes(conn, schema, name),
    )


@router.post("/api/db/diff", operation_id="diff_db_object", response_model=DiffResponse)
def api_db_diff(req: DbDiffRequest):
    if req.env_a == req.env_b:
        raise HTTPException(status_code=400, detail="env_a y env_b deben ser distintos")
    if req.object_type not in ("table", "procedure", "function"):
        raise HTTPException(
            status_code=400, detail="object_type debe ser 'table', 'procedure' o 'function'"
        )

    cfg_a = env_config(req.env_a)
    cfg_b = env_config(req.env_b)

    with db_errors():
        with connect(cfg_a) as conn_a, connect(cfg_b) as conn_b:
            schema, name = req.schema_name, req.object_name

            show_routine = {
                "procedure": obj.show_create_procedure,
                "function": obj.show_create_function,
            }.get(req.object_type)
            if show_routine is not None:
                code_a = show_routine(conn_a, schema, name)
                code_b = show_routine(conn_b, schema, name)
                col_ops: list = []
                index_ops: list = []
            else:
                code_a = obj.show_create_table(conn_a, schema, name)
                code_b = obj.show_create_table(conn_b, schema, name)
                cols_a, idx_a = _table_structure(conn_a, schema, name)
                cols_b, idx_b = _table_structure(conn_b, schema, name)
                col_ops, index_ops = db_diff.diff_tables(cols_a, cols_b, idx_a, idx_b)

            # El orden de las ramas importa para el type checker: con
            # `code_b` primero, la rama de "falta en el destino" sabe que
            # `code_b` no es `None`. La lógica es la misma; la forma en que
            # se dice, no.
            if code_b is None:
                if code_a is None:
                    status = "none"
                    script = None
                    notes = ["El objeto no existe en ninguna de las dos regiones."]
                else:
                    status = "missing_in_b"
                    if req.include_deletes:
                        if req.object_type == "function":
                            script = ddl.drop_function_script(schema, name)
                        elif req.object_type == "procedure":
                            script = ddl.drop_procedure_script(schema, name)
                        else:
                            script = ddl.drop_table_script(schema, name)
                        notes = [
                            f"Existe en {req.env_a} (destino) pero no en {req.env_b} (origen) — "
                            "se elimina para que la región destino quede igual a la de origen."
                        ]
                    else:
                        script = None
                        notes = [
                            f"Existe en {req.env_a} (destino) pero no en {req.env_b} (origen) — "
                            "no hay nada que sincronizar (origen → destino). "
                            "Marcá la opción 'Incluir eliminaciones' para generar el DROP."
                        ]
            elif code_a is None:
                status = "missing_in_a"
                if req.object_type == "function":
                    script = ddl.create_function_script(code_b)
                elif req.object_type == "procedure":
                    script = ddl.create_procedure_script(code_b)
                else:
                    script = ddl.create_table_script(code_b)
                notes = [f"Existe solo en {req.env_b} — debe crearse en {req.env_a}."]
            elif (
                obj.normalize_ddl(code_a) == obj.normalize_ddl(code_b)
                and not col_ops
                and not index_ops
            ):
                status = "equal"
                script = None
                notes = ["Sin cambios."]
            else:
                status = "different"
                if req.object_type == "function":
                    script = ddl.replace_function_script(code_b, schema, name)
                    notes = [
                        "La stored function difiere — se regenera con DROP + CREATE, "
                        "el mismo esquema que para los procedures."
                    ]
                elif req.object_type == "procedure":
                    script = ddl.replace_procedure_script(code_b, schema, name)
                    notes = [
                        "El stored procedure difiere — se regenera con "
                        "DROP + CREATE (MySQL no tiene CREATE OR REPLACE "
                        "para procedures)."
                    ]
                else:
                    script = ddl.alter_table_script(schema, name, col_ops, index_ops)
                    if not script:
                        notes = [
                            "El texto del DDL difiere pero la estructura "
                            "(columnas e índices) es idéntica "
                            "(p. ej. contador AUTO_INCREMENT)."
                        ]
                    else:
                        notes = ["La tabla difiere — se aplicaron los cambios de columnas e índices."]

            return {
                "env_a": req.env_a,
                "env_b": req.env_b,
                "object_type": req.object_type,
                "schema_name": schema,
                "object_name": name,
                "status": status,
                "code_a": code_a,
                "code_b": code_b,
                "script": script,
                "notes": notes,
            }


@router.get("/api/db/schemas", operation_id="list_db_schemas", response_model=SchemasResponse)
def api_db_schemas(env: str):
    """List the user schemas of an environment, to feed the schema picker."""
    cfg = env_config(env)
    with db_errors():
        with connect(cfg) as conn:
            return {"env": env, "schemas": obj.list_schemas(conn)}


@router.get("/api/db/objects", operation_id="list_db_objects", response_model=DbObjectsResponse)
def api_db_objects(env: str, schema: str, object_type: str):
    """List the tables, procedures or functions of one schema, for the picker.

    The schema comes from :func:`api_db_schemas`, so it is already free of system
    schemas; the connection cost is the same one that listing schemas paid.
    """
    if object_type not in ("table", "procedure", "function"):
        raise HTTPException(
            status_code=400, detail="object_type debe ser 'table', 'procedure' o 'function'"
        )
    if not schema.strip():
        raise HTTPException(status_code=400, detail="Completa el schema.")

    schema = schema.strip()
    cfg = env_config(env)
    listers = {
        "table": obj.list_tables,
        "procedure": obj.list_procedures,
        "function": obj.list_functions,
    }
    lister = listers[object_type]
    with db_errors():
        with connect(cfg) as conn:
            return {
                "env": env,
                "schema_name": schema,
                "object_type": object_type,
                "objects": lister(conn, schema),
            }


@router.get(
    "/api/db/date-columns", operation_id="list_db_date_columns", response_model=DateColumnsResponse
)
def api_db_date_columns(env: str, schema: str, table: str):
    """List the columns a date window can be built on for one table.

    Read-only, and asked *before* migrating: the picker has to offer the real
    column names instead of asking the user to remember them, and the migration
    validates against the same list, so what this returns and what the migration
    accepts can never disagree.

    A table with no date column answers an empty list instead of an error — that
    is the answer that says "migrate this one whole".
    """
    if not schema.strip():
        raise HTTPException(status_code=400, detail="Completa el schema.")
    if not table.strip():
        raise HTTPException(status_code=400, detail="Completa la tabla.")

    schema, table = schema.strip(), table.strip()
    cfg = env_config(env)
    with db_errors():
        with connect(cfg) as conn:
            columns = obj.date_columns(conn, schema, table)

    return {
        "env": env,
        "schema_name": schema,
        "table_name": table,
        "columns": [{"name": c["COLUMN_NAME"], "type": c.get("DATA_TYPE", "")} for c in columns],
    }


@router.post("/api/execute/sql", operation_id="execute_sql", response_model=ExecuteSqlResponse)
def api_execute_sql(req: ExecuteRequest):
    """Run a SQL/DDL script against an environment.

    This is the only write path: ``/api/compile`` merely generates. ``code`` is
    whatever the user is looking at, so it may be a generated script, an edited
    version of it, or free-form SQL pasted from anywhere.

    ``object_type`` labels the run and is echoed back; nothing branches on it,
    because the splitter runs whatever text it is given. Besides ``table``,
    ``procedure`` and ``function`` it accepts ``script``: the Compile page sends
    it when the SQL comes from the user instead of from an object of a source
    environment, and in that case there is no single object to name — claiming
    ``table`` would just be a lie in the response.
    """
    if req.object_type not in ("table", "procedure", "function", "script"):
        raise HTTPException(
            status_code=400,
            detail="object_type debe ser 'table', 'procedure', 'function' o 'script'",
        )
    if not req.code or not req.code.strip():
        raise HTTPException(status_code=400, detail="El código a ejecutar no puede estar vacío.")

    cfg = env_config(req.env)

    with db_errors():
        results = syncexec.execute_sql(cfg, req.schema_name.strip(), req.code)

    return {
        "env": req.env,
        "object_type": req.object_type,
        "schema_name": req.schema_name,
        "results": [r.__dict__ for r in results],
        "ok_count": sum(1 for r in results if r.ok),
        "err_count": sum(1 for r in results if not r.ok),
    }


@router.post("/api/compile", operation_id="compile_db_object", response_model=CompileResponse)
def api_compile(req: CompileRequest):
    """Generate the script that would take an object from source into destination.

    Nothing is written here: both environments are opened read-only to look at
    them and the script comes back in the response. The caller decides whether to
    send it to ``/api/execute/sql``, possibly after editing it.

    All three object types are a **replace**, not a merge: the source is the
    truth and the script makes the destination look exactly like it. Tables and
    procedures are ``DROP ... IF EXISTS`` + ``CREATE``; functions use the same
    shape for one script that works whether or not the object is already in the
    destination — a script that depended on what it was going to find is a script
    that ends in ``1050`` or ``1305`` halfway through.

    For a table that means ``DROP TABLE`` takes the destination's rows with it.
    There is no non-destructive path left in the UI: whoever wants to keep them
    writes the missing ``ALTER``s by hand and runs only those.

    ``status`` says what is going to happen in the destination:
    ``replace_in_a`` (exists there and is about to be dropped),
    ``missing_in_a`` (does not exist; the ``DROP`` has nothing to do),
    ``different`` (a procedure whose body is regenerated) or ``none`` (the object
    is not in the source, so there is nothing to compile).

    ``code_b`` (source) and ``code_a`` (destination) come back for every branch so
    the caller can show what each side has today.
    """
    if req.env_a == req.env_b:
        raise HTTPException(status_code=400, detail="El origen y el destino deben ser distintos")
    if req.object_type not in ("table", "procedure", "function"):
        raise HTTPException(
            status_code=400, detail="object_type debe ser 'table', 'procedure' o 'function'"
        )
    if not req.schema_name.strip() or not req.object_name.strip():
        raise HTTPException(status_code=400, detail="Completa el schema y el nombre del objeto.")

    cfg_b = env_config(req.env_b)  # origen
    cfg_a = env_config(req.env_a)  # destino
    schema, name = req.schema_name.strip(), req.object_name.strip()
    code_a = None

    with db_errors():
        with connect(cfg_b) as conn_b, connect(cfg_a) as conn_a:
            if req.object_type == "procedure":
                code_b = obj.show_create_procedure(conn_b, schema, name)
                if code_b is None:
                    status, script = "none", None
                    notes = [f"El stored procedure no existe en {req.env_b} (origen)."]
                else:
                    code_a = obj.show_create_procedure(conn_a, schema, name)
                    status, script = "different", ddl.replace_procedure_script(code_b, schema, name)
                    notes = [
                        f"Se recompila {schema}.{name} en {req.env_a} (destino) "
                        f"tomando la definición de {req.env_b} (origen). "
                        "El DROP previo se lleva el procedure anterior, si había uno."
                    ]
            elif req.object_type == "function":
                code_b = obj.show_create_function(conn_b, schema, name)
                if code_b is None:
                    status, script = "none", None
                    notes = [f"La stored function no existe en {req.env_b} (origen)."]
                else:
                    code_a = obj.show_create_function(conn_a, schema, name)
                    status, script = "different", ddl.replace_function_script(code_b, schema, name)
                    notes = [
                        f"Se recompila {schema}.{name} en {req.env_a} (destino) "
                        f"tomando la definición de {req.env_b} (origen). "
                        "El DROP previo se lleva la function anterior, si había una."
                    ]
            else:
                code_b = obj.show_create_table(conn_b, schema, name)
                if code_b is None:
                    status, script = "none", None
                    notes = [f"La tabla no existe en {req.env_b} (origen)."]
                else:
                    code_a = obj.show_create_table(conn_a, schema, name)

                    # Una tabla a la que el destino apunta con una FK no se puede
                    # reemplazar con DROP + CREATE: MySQL rechaza el DROP (3730) y
                    # el CREATE siguiente choca con 1050. Sin este chequeo el
                    # usuario se lleva dos errores y ningún script que funcione,
                    # después de haber aplicado la mitad. Se pregunta acá, mientras
                    # no se ejecutó nada, y se dice qué tabla y constraint bloquean.
                    inbound = obj.inbound_foreign_keys(conn_a, schema, name)
                    if inbound:
                        children = ", ".join(
                            f"{child_schema}.{child_table} ({fk})"
                            for child_schema, child_table, fk in inbound
                        )
                        raise HTTPException(
                            status_code=400,
                            detail=(
                                f"No se puede compilar {schema}.{name} en "
                                f"{req.env_a} (destino): el destino la referencia con "
                                f"{len(inbound)} foreign key(s): {children}. MySQL no "
                                "permite reemplazar una tabla referenciada, y rehacerla "
                                "dejaría a las filas de esas tablas sin padre. Para "
                                "cambiar el esquema sin perder datos hay que escribir "
                                "los ALTER a mano y ejecutar solo esos."
                            ),
                        )

                    # Un solo script para los dos casos: si está, se reemplaza; si
                    # no, el DROP IF EXISTS no tiene nada que borrar.
                    script = ddl.replace_table_script(code_b, schema, name)

                    if code_a is None:
                        status = "missing_in_a"
                        notes = [
                            f"La tabla no existe en {req.env_a} (destino): "
                            f"se crea desde {req.env_b} (origen). "
                            "El DROP inicial no tiene nada que borrar."
                        ]
                    elif obj.normalize_ddl(code_a) == obj.normalize_ddl(code_b):
                        status = "replace_in_a"
                        notes = [
                            f"La tabla de {req.env_a} (destino) ya es idéntica a la del "
                            f"origen, pero igual se reemplaza entera: el script compila "
                            f"la definición de {req.env_b} sin importar qué haya allá. "
                            f"El DROP borra la tabla y todas sus filas en {req.env_a}. "
                            "Para conserving los datos del destino, usá el Diff de base "
                            "de datos, que arma solo los ALTER que faltan."
                        ]
                    else:
                        status = "replace_in_a"
                        notes = [
                            f"Se reemplaza {schema}.{name} en {req.env_a} (destino) con la "
                            f"definición de {req.env_b} (origen). El DROP borra la tabla y "
                            f"todas sus filas en {req.env_a}. Para conservar los datos del "
                            "destino, editá el script y dejá solo los ALTER que faltan."
                        ]

        return {
            "env_b": req.env_b,
            "env_a": req.env_a,
            "object_type": req.object_type,
            "schema_name": schema,
            "object_name": name,
            "status": status,
            "code_a": code_a,
            "code_b": code_b,
            "script": script,
            "notes": notes,
        }


@router.post(
    "/api/compile/schema", operation_id="compile_db_schema", response_model=SchemaCompileResponse
)
def api_compile_schema(req: SchemaCompileRequest):
    """Generate ONE script that replaces a whole schema's objects with the origin's.

    ``/api/compile`` does one table, procedure or function; this does the schema,
    which is the case that only makes sense as a single script: the tables reference
    each other, and MySQL rejects a drop of a parent that a child still points at
    (3730) and a create of a child whose parent does not exist yet. The script is
    therefore ordered twice — drops by the destination's foreign keys, children
    first; creates by the origin's, parents first.

    What it replaces is exactly what the origin has. It does **not** delete what
    only the destination has: those tables come back in ``left_alone`` and the
    script never mentions them. A schema sync makes this environment's copy of the
    origin's objects match; it is not "make the destination a clone".

    Nothing is written here, and this route never calls ``/api/execute/sql``'s
    ``execute_sql``: both environments are opened to be read and the script comes
    back in the response. Nor is the script a transaction — it runs with
    autocommit, so a statement that fails half way leaves the destination
    partially migrated. ``notes`` always carries that warning along with the rest.

    ``status`` is ``schema_sync`` for a schema with something to replace and
    ``none`` when the origin has no tables, procedures or functions in it.
    ``script`` is
    returned in both cases: it is a harmless no-op (the ``CREATE DATABASE``/
    ``USE`` pair), and the caller should not have to special-case it.
    """
    if req.env_a == req.env_b:
        raise HTTPException(status_code=400, detail="El origen y el destino deben ser distintos")
    schema = req.schema_name.strip()
    if not schema:
        raise HTTPException(status_code=400, detail="Completa el schema.")

    # An explicit list is the user's own selection, so the flags do not apply and
    # only the list has to be non-empty. An empty list is a refusal, not a
    # fallback to "everything": they emptied the table on purpose.
    if req.tables is not None or req.procedures is not None or req.functions is not None:
        if not (req.tables or req.procedures or req.functions):
            raise HTTPException(
                status_code=400,
                detail=(
                    "Marcá al menos una tabla, stored procedure o stored function "
                    "para sincronizar."
                ),
            )
    elif not (req.include_tables or req.include_procedures or req.include_functions):
        raise HTTPException(
            status_code=400,
            detail=(
                "Marcá al menos tablas, stored procedures o stored functions para "
                "sincronizar el schema."
            ),
        )

    cfg_b = env_config(req.env_b)  # origen
    cfg_a = env_config(req.env_a)  # destino

    with db_errors():
        with connect(cfg_b) as conn_b, connect(cfg_a) as conn_a:
            schema_plan = dbschema.plan(
                conn_b,
                conn_a,
                schema,
                req.include_tables,
                req.include_procedures,
                only_tables=req.tables,
                only_procedures=req.procedures,
                include_functions=req.include_functions,
                only_functions=req.functions,
            )
            script = dbschema.build_script(conn_b, schema_plan)

        return {
            "env_b": req.env_b,
            "env_a": req.env_a,
            "schema_name": schema,
            "status": (
                "schema_sync"
                if (schema_plan.tables or schema_plan.procedures or schema_plan.functions)
                else "none"
            ),
            "create_schema": schema_plan.create_schema,
            "tables": schema_plan.tables,
            "procedures": schema_plan.procedures,
            "functions": schema_plan.functions,
            "left_alone": schema_plan.left_alone,
            "script": script,
            "notes": schema_plan.notes,
        }


@router.post("/api/query", operation_id="query_db", response_model=QueryResponse)
def api_query(req: QueryRequest):
    """Ejecuta una o varias sentencias legibles y devuelve sus resultados.

    Acepta `SELECT/WITH/SHOW/DESCRIBE/EXPLAIN` y `CALL`. `CALL` es la única
    escritura admitida acá, por el mismo motivo de siempre: correr un stored
    procedure es parte del trabajo de la vista; el resto de escrituras sigue
    rechazado por :func:`dbquery.parse_read_statements`.

    Cada sentencia produce su propio resultado, en orden, para que el frontend
    pueda mostrarlas como pestañas separadas (estilo DBeaver). Los campos
    top-level replican el primer resultado para compatibilidad con clientes
    viejos.
    """
    cfg = env_config(req.env)
    with db_errors():
        results = dbquery.run_queries(cfg, req.code, limit=req.limit)

    items = [
        {
            "label": r.label,
            "sql": r.sql,
            "columns": r.columns,
            "rows": r.rows,
            "total": r.total,
            "truncated": r.truncated,
            "ms": r.ms,
            "error": r.error,
        }
        for r in results
    ]
    first = items[0] if items else {}

    return {
        "env": req.env,
        "columns": first.get("columns", []),
        "rows": first.get("rows", []),
        "total": first.get("total"),
        "truncated": first.get("truncated", False),
        "ms": first.get("ms", 0.0),
        "results": items,
    }


@router.post(
    "/api/migrate", operation_id="migrate_db_data", response_model=MigrationResponse
)
def api_migrate(req: MigrationRequest):
    """Migrate every table involved in a query, honouring its joins and filters.

    The query is expanded into one SELECT per table; each one's rows are copied
    with ``REPLACE INTO``. With ``dry_run`` nothing is written: the response only
    reports how many rows each table would contribute.
    """
    if req.env_a == req.env_b:
        raise HTTPException(status_code=400, detail="El origen y el destino deben ser distintos")
    if not req.dry_run and not req.confirm:
        raise HTTPException(
            status_code=400, detail="La migración requiere confirmación (confirm=true)."
        )

    cfg_b = env_config(req.env_b)  # origen
    cfg_a = env_config(req.env_a)  # destino

    with db_errors():
        plan = dbmig.parse_select(req.code, default_schema=req.default_schema)
        results = dbmig.migrate(cfg_b, cfg_a, plan, dry_run=req.dry_run)

    return {
        "env_b": req.env_b,
        "env_a": req.env_a,
        "dry_run": req.dry_run,
        "tables": [r.to_dict() for r in results],
        "notes": plan.notes,
        "ok_count": sum(1 for r in results if r.ok),
        "err_count": sum(1 for r in results if not r.ok),
    }


@router.post(
    "/api/migrate/tables", operation_id="migrate_db_table_list", response_model=MigrationResponse
)
def api_migrate_tables(req: TableMigrateRequest):
    """Migrate an explicit list of tables of one schema, each with its own window.

    The same engine ``/api/migrate`` uses — :func:`dbmig.migrate` with a plan built
    from a list instead of from a query — so ``REPLACE INTO``, the parent-first
    write order, the column reconciliation and the per-table failure isolation
    behave identically. Only the origin of each ``SELECT`` changes, and the
    response is the same model, so the frontend renders both migrations with one
    component.

    ``functions`` are stored functions of that same source schema: their
    definition is read from the origin and installed in the destination with
    ``DROP FUNCTION IF EXISTS`` + ``CREATE FUNCTION``. A dry run validates them
    and reports what would be installed, but writes nothing.

    Each entry carries an optional window: ``date_column`` plus inclusive
    ``date_from``/``date_to``, a single bound or none both allowed. ``date_column``
    is validated against the source's real DATE/DATETIME/TIMESTAMP columns
    (:func:`dbtablemig.build_plan`) before anything is written, so a typo is a 400
    and never a statement.

    The source is opened twice: once to validate the plan and once to copy. That is
    the price of :func:`dbmig.migrate` owning its own connections, and paying it
    beats duplicating the copy loop to save one.

    ``dry_run`` reads everything and writes nothing, which is the only honest way
    to find out how many rows each table contributes before committing to it.
    """
    if req.env_a == req.env_b:
        raise HTTPException(status_code=400, detail="El origen y el destino deben ser distintos")
    schema = req.schema_name.strip()
    if not schema:
        raise HTTPException(status_code=400, detail="Completa el schema.")
    if not req.tables and not req.functions:
        raise HTTPException(
            status_code=400, detail="Elige al menos una tabla o una stored function para migrar."
        )
    if not req.dry_run and not req.confirm:
        raise HTTPException(
            status_code=400, detail="La migración requiere confirmación (confirm=true)."
        )

    cfg_b = env_config(req.env_b)  # origen
    cfg_a = env_config(req.env_a)  # destino

    with db_errors():
        with connect(cfg_b) as conn_b:
            plan = dbtablemig.build_plan(
                conn_b,
                schema,
                [
                    (sel.table, dbtablemig.TableFilter(sel.date_column, sel.date_from, sel.date_to))
                    for sel in req.tables
                ],
            )
            # Las funciones no tienen filas que copiar: se leen del origen y se
            # instalan en el destino antes de mover nada, con el mismo DROP+CREATE
            # que usa la sincronización de esquema. En dry_run sólo se validan.
            function_results, function_notes = dbtablemig.install_functions(
                conn_b, cfg_a, schema, req.functions, dry_run=req.dry_run
            )
        results = dbmig.migrate(cfg_b, cfg_a, plan, dry_run=req.dry_run) if req.tables else []

    functions = [MigrationFunctionInfo(**r.to_dict()) for r in function_results]
    return {
        "env_b": req.env_b,
        "env_a": req.env_a,
        "dry_run": req.dry_run,
        "tables": [r.to_dict() for r in results],
        "functions": [f.model_dump() for f in functions],
        "notes": plan.notes + function_notes + dbtablemig.missing_parent_notes(results),
        "ok_count": sum(1 for r in results if r.ok) + sum(1 for f in functions if f.ok),
        "err_count": sum(1 for r in results if not r.ok) + sum(1 for f in functions if not f.ok),
    }

"""Persisted deployment flows (SQLite, local only).

A flow is a named list of repositories that the deployments view queries as a
group. Python reads flows to know which repos compose a flow, so this cannot
live in browser localStorage.
"""

from __future__ import annotations

import json
import os
import sqlite3
import uuid
from datetime import datetime
from pathlib import Path

from yappy_library.paths import migrate_backend_resources, project_root

_SCHEMA = """
CREATE TABLE IF NOT EXISTS deployment_flows (
    id         TEXT PRIMARY KEY,
    name       TEXT NOT NULL,
    repos      TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_deployment_flows_name
    ON deployment_flows(name COLLATE NOCASE);
"""


def _db_path() -> Path:
    override = os.environ.get("YAPPY_DEPLOYMENT_FLOWS_DB")
    if override:
        return Path(override)
    root = project_root()
    if (root / "backend").is_dir():
        migrate_backend_resources(root, names=("data",))
        return root / "backend" / "data" / "deployment_flows.db"
    return root / "data" / "deployment_flows.db"


def _connect() -> sqlite3.Connection:
    path = _db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript(_SCHEMA)
    return conn


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _normalize_name(name: str) -> str:
    normalized = str(name or "").strip()
    if not normalized:
        raise ValueError("El nombre del flujo es obligatorio.")
    return normalized


def _normalize_repos(repos: list[str]) -> list[str]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in repos or []:
        repo = str(raw or "").strip()
        if not repo or repo in seen:
            continue
        seen.add(repo)
        cleaned.append(repo)
    if len(cleaned) < 2:
        raise ValueError("Mínimo 2 repositorios para guardar el flujo.")
    return cleaned


def _row_to_flow(row: sqlite3.Row) -> dict:
    try:
        repos = json.loads(row["repos"])
    except json.JSONDecodeError:
        repos = []
    if not isinstance(repos, list):
        repos = []
    return {
        "id": row["id"],
        "name": row["name"],
        "repos": [str(r) for r in repos if str(r).strip()],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def list_flows() -> list[dict]:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT id, name, repos, created_at, updated_at FROM deployment_flows ORDER BY name COLLATE NOCASE, id"
        ).fetchall()
    return [_row_to_flow(row) for row in rows]


def create_flow(name: str, repos: list[str]) -> dict:
    flow_id = f"flow-{uuid.uuid4().hex[:12]}"
    normalized_name = _normalize_name(name)
    normalized_repos = _normalize_repos(repos)
    now = _now()
    with _connect() as conn:
        existing = conn.execute(
            "SELECT id FROM deployment_flows WHERE name = ? COLLATE NOCASE",
            (normalized_name,),
        ).fetchone()
        if existing is not None:
            raise ValueError("Ya existe un flujo con ese nombre.")
        conn.execute(
            """
            INSERT INTO deployment_flows (id, name, repos, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (flow_id, normalized_name, json.dumps(normalized_repos), now, now),
        )
    return get_flow(flow_id)


def get_flow(flow_id: str) -> dict:
    with _connect() as conn:
        row = conn.execute(
            "SELECT id, name, repos, created_at, updated_at FROM deployment_flows WHERE id = ?",
            (flow_id,),
        ).fetchone()
    if row is None:
        raise KeyError(flow_id)
    return _row_to_flow(row)


def update_flow(flow_id: str, name: str, repos: list[str]) -> dict:
    normalized_name = _normalize_name(name)
    normalized_repos = _normalize_repos(repos)
    now = _now()
    with _connect() as conn:
        row = conn.execute("SELECT id FROM deployment_flows WHERE id = ?", (flow_id,)).fetchone()
        if row is None:
            raise KeyError(flow_id)
        duplicate = conn.execute(
            "SELECT id FROM deployment_flows WHERE name = ? COLLATE NOCASE AND id != ?",
            (normalized_name, flow_id),
        ).fetchone()
        if duplicate is not None:
            raise ValueError("Ya existe un flujo con ese nombre.")
        conn.execute(
            """
            UPDATE deployment_flows
            SET name = ?, repos = ?, updated_at = ?
            WHERE id = ?
            """,
            (normalized_name, json.dumps(normalized_repos), now, flow_id),
        )
    return get_flow(flow_id)


def delete_flow(flow_id: str) -> None:
    with _connect() as conn:
        row = conn.execute("SELECT id FROM deployment_flows WHERE id = ?", (flow_id,)).fetchone()
        if row is None:
            raise KeyError(flow_id)
        conn.execute("DELETE FROM deployment_flows WHERE id = ?", (flow_id,))

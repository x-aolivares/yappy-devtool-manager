"""CRUD de flujos de despliegue.

Los flujos son listas con nombre de repositorios que Python necesita leer para
consultar despliegues por grupo, así que se guardan en SQLite local del backend.
"""

from __future__ import annotations

import pytest

from yappy_api import deployment_flows


@pytest.fixture(autouse=True)
def flows_en_temp(monkeypatch, tmp_path):
    monkeypatch.setenv("YAPPY_DEPLOYMENT_FLOWS_DB", str(tmp_path / "deployment_flows.db"))


def _client():
    from fastapi.testclient import TestClient

    from yappy_api.app import app

    return TestClient(app)


def test_crear_listar_actualizar_y_borrar_flujo():
    client = _client()

    created = client.post(
        "/api/deployments/flows",
        json={"name": "Flujo de reversas", "repos": ["repo-a", "repo-b"]},
    )
    assert created.status_code == 200
    flow = created.json()
    assert flow["name"] == "Flujo de reversas"
    assert flow["repos"] == ["repo-a", "repo-b"]
    assert flow["id"].startswith("flow-")

    listed = client.get("/api/deployments/flows")
    assert listed.status_code == 200
    assert [f["id"] for f in listed.json()["flows"]] == [flow["id"]]

    updated = client.put(
        f"/api/deployments/flows/{flow['id']}",
        json={"name": "Flujo de reversas v2", "repos": ["repo-a", "repo-b", "repo-c"]},
    )
    assert updated.status_code == 200
    assert updated.json()["name"] == "Flujo de reversas v2"
    assert updated.json()["repos"] == ["repo-a", "repo-b", "repo-c"]

    deleted = client.delete(f"/api/deployments/flows/{flow['id']}")
    assert deleted.status_code == 200
    assert deleted.json() == {"deleted": True, "id": flow["id"]}
    assert client.get("/api/deployments/flows").json()["flows"] == []


def test_nombre_es_obligatorio_y_unico_sin_importar_mayusculas():
    client = _client()
    first = client.post(
        "/api/deployments/flows",
        json={"name": "Flujo QA", "repos": ["repo-a", "repo-b"]},
    )
    assert first.status_code == 200

    dup = client.post(
        "/api/deployments/flows",
        json={"name": " flujo qa ", "repos": ["repo-b", "repo-c"]},
    )
    assert dup.status_code == 400
    assert "Ya existe" in dup.json()["detail"]

    other = client.post(
        "/api/deployments/flows",
        json={"name": "Otro flujo", "repos": ["repo-a", "repo-b"]},
    ).json()
    rename_dup = client.put(
        f"/api/deployments/flows/{other['id']}",
        json={"name": "FLUJO QA", "repos": ["repo-a", "repo-b"]},
    )
    assert rename_dup.status_code == 400

    blank = client.post("/api/deployments/flows", json={"name": "   ", "repos": ["repo-a", "repo-b"]})
    assert blank.status_code == 400


def test_minimo_dos_repos_y_deduplica():
    client = _client()

    short = client.post("/api/deployments/flows", json={"name": "Corto", "repos": ["repo-a"]})
    assert short.status_code in (400, 422)

    created = client.post(
        "/api/deployments/flows",
        json={"name": "Limpio", "repos": [" repo-a ", "repo-b", "repo-a", "", "repo-b"]},
    )
    assert created.status_code == 200
    assert created.json()["repos"] == ["repo-a", "repo-b"]


def test_flujo_inexistente_da_404():
    client = _client()
    missing = "flow-nope"

    assert client.put(f"/api/deployments/flows/{missing}", json={"name": "N", "repos": ["a", "b"]}).status_code == 404
    assert client.delete(f"/api/deployments/flows/{missing}").status_code == 404


def test_store_lista_por_nombre():
    deployment_flows.create_flow("Zulu", ["r1", "r2"])
    deployment_flows.create_flow("alpha", ["r1", "r2"])

    assert [f["name"] for f in deployment_flows.list_flows()] == ["alpha", "Zulu"]
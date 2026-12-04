"""La fila de un ambiente no se pierde cuando una etapa falla.

El punto de este archivo es que la cadena tiene cuatro saltos y cada uno puede
fallar solo. Lo que ya se resolvió —familia, revisión, pipeline— tiene que
seguir visible cuando el salto que viene después no se pudo dar: si falta el
token de CircleCI, la fila tiene que decir "pipeline 210, rama desconocida", no
volverse una celda en blanco. Una tabla con huecos no se puede comparar.
"""

from __future__ import annotations

import threading
import time

import pytest

from yappy_api.routes import deployments
from yappy_library.application.deployment import ecs_branch
from yappy_library.application.deployment.ecs_branch import DeploymentUnresolved
from yappy_library.config import Config

PARAMETERS = {
    "group_name": "trnxd",
    "service_name": "payment-aggregator",
    "cluster": "capabilities",
}


class _Cfg:
    def __init__(self, **values):
        self.env = values.pop("env", "qa")
        self.profile = values.pop("profile", "base-profile")
        self.region = values.pop("region", "us-west-1")
        self.is_local = values.pop("is_local", False)
        self._values = values

    def get(self, key, default=None):
        return self._values.get(key, default)


@pytest.fixture(autouse=True)
def sin_circleci(monkeypatch):
    """El ECS resuelto y sin token de CircleCI: el corte es siempre la etapa 4.

    Autouse porque todos los tests de la fila necesitan lo mismo para llegar a
    CircleCI, y cada uno repitiendo el monkeypatch duplica el comportamiento
    en dos lugares. Además `_Cfg` no trae CIRCLECI_TOKEN, que es justo lo que
    hace que la última etapa falle con el status que se está probando.
    """
    monkeypatch.setattr(
        ecs_branch,
        "deployed_task_definition",
        lambda cfg, family, service: (39, "ecr/payment-aggregator:build.210"),
    )
    monkeypatch.setattr(Config, "with_env", classmethod(lambda cls, env: _Cfg(env=env)))


def test_sin_token_la_fila_conserva_lo_que_ya_se_resolvio():
    """El motivo del corte es el token, pero familia, revisión y pipeline quedan."""

    row = ecs_branch.environment_deployment("repo", "qa", PARAMETERS)

    assert row["status"] == "circleci_unavailable"
    assert row["task_definition_family"] == "yappy-trnxd-payment-aggregator-qa-family"
    assert row["task_definition_revision"] == 39
    assert row["pipeline_id"] == 210
    assert row["branch"] is None
    assert "CIRCLECI_TOKEN" in row["message"]


def test_una_familia_inexistente_no_inventa_rama(monkeypatch):
    """Sin task definition no hay ni pipeline: la fila dice sólo eso."""

    def _raise(cfg, family, service):
        raise DeploymentUnresolved(
            "no_task_definition", f"ECS no tiene la familia '{family}' en {cfg.region}."
        )

    monkeypatch.setattr(ecs_branch, "deployed_task_definition", _raise)
    monkeypatch.setattr(Config, "with_env", classmethod(lambda cls, env: _Cfg(env=env)))

    row = ecs_branch.environment_deployment("repo", "qa", PARAMETERS)

    assert row["status"] == "no_task_definition"
    assert row["pipeline_id"] is None
    assert row["branch"] is None
    # El mensaje lleva el nombre que se buscó, que es lo que hay que corregir.
    assert "yappy-trnxd-payment-aggregator-qa-family" in row["message"]


def test_una_imagen_sin_tag_de_pipeline_no_inventa_pipeline(monkeypatch):
    monkeypatch.setattr(
        ecs_branch,
        "deployed_task_definition",
        lambda cfg, family, service: (39, "ecr/payment-aggregator:latest"),
    )
    monkeypatch.setattr(Config, "with_env", classmethod(lambda cls, env: _Cfg(env=env)))

    row = ecs_branch.environment_deployment("repo", "qa", PARAMETERS)

    assert row["status"] == "no_pipeline_id"
    assert row["image"] == "ecr/payment-aggregator:latest"
    assert row["pipeline_id"] is None


def test_un_ambiente_local_dice_que_no_aplica(monkeypatch):
    """`local` no tiene ECS: no es un fallo, y se dice para que no parezca un hueco."""

    monkeypatch.setattr(
        Config, "with_env", classmethod(lambda cls, env: _Cfg(env="local", is_local=True))
    )
    monkeypatch.setattr(
        ecs_branch,
        "deployed_task_definition",
        lambda *a: pytest.fail("no debería preguntar a ECS por un ambiente local"),
    )

    row = ecs_branch.environment_deployment("repo", "local", PARAMETERS)

    assert row["status"] == "not_applicable"
    assert row["branch"] is None


def test_cada_ambiente_es_independiente_del_otro(monkeypatch):
    """Un ambiente que falla no puede arrastrar al resto de la tabla."""

    def _por_ambiente(cfg, family, service):
        if "prod" in family:
            raise DeploymentUnresolved("no_task_definition", "no existe en prod")
        return (39, "ecr/payment-aggregator:build.210")

    monkeypatch.setattr(ecs_branch, "deployed_task_definition", _por_ambiente)
    monkeypatch.setattr(Config, "with_env", classmethod(lambda cls, env: _Cfg(env=env)))

    qa = ecs_branch.environment_deployment("repo", "qa", PARAMETERS)
    prod = ecs_branch.environment_deployment("repo", "prod", PARAMETERS)

    assert qa["task_definition_revision"] == 39
    assert qa["status"] == "circleci_unavailable"
    assert prod["status"] == "no_task_definition"


def test_la_region_de_la_fila_viene_de_la_config_del_ambiente(monkeypatch):
    monkeypatch.setattr(
        Config,
        "with_env",
        classmethod(lambda cls, env: _Cfg(env=env, region="us-west-2" if env == "prod" else "us-west-1")),
    )

    assert ecs_branch.environment_deployment("repo", "prod", PARAMETERS)["region"] == "us-west-2"
    assert ecs_branch.environment_deployment("repo", "qa", PARAMETERS)["region"] == "us-west-1"


def test_la_version_se_lee_en_el_commit_desplegado(monkeypatch):
    """La fila de un ambiente lleva la versión del proyecto en *su* commit.

    Leerla de la punta de la rama diría la versión que todavía no se desplegó: un
    ambiente puede ir una release atrás.
    """
    monkeypatch.setattr(
        ecs_branch,
        "pipeline_source",
        lambda cfg, repo, pid: {"branch": "release/1.2", "commit": "abc1234"},
    )
    seen: dict[str, str] = {}

    def _version(repo, ref, cfg, language="JAVA"):
        seen["ref"] = ref
        return "9.10.1"

    monkeypatch.setattr(ecs_branch, "read_project_version", _version)

    row = ecs_branch.environment_deployment(
        "repo", "qa", PARAMETERS, cfg=_Cfg(env="qa", CIRCLECI_TOKEN="t")
    )

    assert row["status"] == "ok"
    assert row["version"] == "9.10.1"
    assert seen["ref"] == "abc1234"


# --- el filtro de ambientes de la ruta -----------------------------------------


def _known(monkeypatch, envs, locals_=()):
    monkeypatch.setattr(Config, "known_environments", classmethod(lambda cls: list(envs)))
    monkeypatch.setattr(
        Config, "with_env", classmethod(lambda cls, env: _Cfg(env=env, is_local=env in locals_))
    )


def test_sin_filtro_pregunta_a_todos_los_ambientes_de_config(monkeypatch):
    _known(monkeypatch, ["dev", "qa", "uat", "local"], locals_=["local"])

    assert deployments._aws_environments() == ["dev", "qa", "uat"]


def test_el_filtro_deja_solo_lo_pedido(monkeypatch):
    """Mirar UAT no debería pagar el viaje a us-west-2 ni a us-east-1."""
    _known(monkeypatch, ["dev", "qa", "uat"])

    assert deployments._aws_environments(["uat"]) == ["uat"]


def test_el_filtro_respeta_el_orden_pedido(monkeypatch):
    """La tabla sale en el orden en que se preguntaron, no en el de la config."""
    _known(monkeypatch, ["dev", "qa", "uat"])

    assert deployments._aws_environments(["uat", "dev"]) == ["uat", "dev"]


def test_un_ambiente_pedido_que_no_existe_entra_para_que_la_fila_lo_diga(monkeypatch):
    """Ignorarlo en silencio haría creer que ese ambiente no tiene nada."""
    _known(monkeypatch, ["dev", "qa"])

    assert deployments._aws_environments(["qa", "stgp"]) == ["qa", "stgp"]


def test_un_ambiente_local_pedido_se_sigue_excluyendo(monkeypatch):
    """Aunque lo pidan, `local` no tiene ECS: la fila lo dice, no le pregunta."""
    _known(monkeypatch, ["qa", "local"], locals_=["local"])

    assert deployments._aws_environments(["qa", "local"]) == ["qa"]


def test_un_filtro_vacio_es_todos_no_ninguno(monkeypatch):
    """`envs: []` tiene que significar lo mismo que no mandar el campo."""
    _known(monkeypatch, ["dev", "qa"])

    assert deployments._aws_environments([]) == ["dev", "qa"]


# --- el recorrido de la tabla ----------------------------------------------
#
# Cada fila puede ser un describe_task_definition más hasta 5 páginas de
# pipelines de CircleCI (`_branch_from_revision`), así que una fila lenta
# multiplicaba por el número de ambientes. Estos tests fijan que se lean en
# paralelo sin perder el orden en que se pidieron.


@pytest.fixture
def sin_bitbucket(monkeypatch):
    """Sin red: el parameters.json se resuelve antes de tocar ECS o CircleCI."""
    monkeypatch.setattr(
        ecs_branch,
        "read_circleci_parameters",
        lambda repo, cfg: dict(PARAMETERS),
    )


def test_las_filas_se_leen_en_paralelo(sin_bitbucket, monkeypatch):
    """Una barrera falla si las filas vuelven a ser secuenciales."""
    _known(monkeypatch, ["dev", "qa", "uat"])
    barrier = threading.Barrier(3, timeout=5)

    def _row(repo, env, parameters, cfg=None):
        barrier.wait()  # sólo se desbloquea si las tres llegaron juntas
        return {"env": env, "status": "ok"}

    monkeypatch.setattr(ecs_branch, "environment_deployment", _row)

    report = ecs_branch.deployment_report("repo", ["dev", "qa", "uat"])

    assert [r["env"] for r in report["environments"]] == ["dev", "qa", "uat"]


def test_la_tabla_sale_en_el_orden_pedido_aunque_termine_al_reves(sin_bitbucket, monkeypatch):
    """`pool.map` conserva el orden de `envs`, que es como se dibuja la tabla."""
    _known(monkeypatch, ["dev", "qa", "uat"])

    def _row(repo, env, parameters, cfg=None):
        # uat tarda más que dev: termina después, pero igual va antes en la tabla.
        if env == "uat":
            time.sleep(0.15)
        return {"env": env, "status": "ok"}

    monkeypatch.setattr(ecs_branch, "environment_deployment", _row)

    report = ecs_branch.deployment_report("repo", ["uat", "dev", "qa"])

    assert [r["env"] for r in report["environments"]] == ["uat", "dev", "qa"]


def test_la_config_se_resuelve_una_vez_por_fila(monkeypatch):
    """`_aws_environments` ya la había resuelto para filtrar; no hay que releerla.

    Leer los archivos de configuración dos veces por ambiente no era el problema
    de velocidad, pero sí era trabajo de más que no decía por qué estaba.
    """
    cfg = _Cfg(env="qa")
    calls = []
    monkeypatch.setattr(
        Config, "with_env", classmethod(lambda cls, env: calls.append(env) or cfg)
    )
    monkeypatch.setattr(
        ecs_branch,
        "deployed_task_definition",
        lambda cfg, family, service: (39, "ecr/x:build.210"),
    )

    row = ecs_branch.environment_deployment("repo", "qa", PARAMETERS, cfg=cfg)

    assert row["status"] == "circleci_unavailable"
    assert calls == [], "se resolvió la config aunque ya se le pasó una"


def test_las_urls_se_construyen_con_lo_ya_resuelto(sin_circleci, monkeypatch):
    """Pipeline y task def se pueden linkear sin esperar a CircleCI."""
    monkeypatch.setattr(
        Config,
        "with_env",
        classmethod(lambda cls, env: _Cfg(env=env, region="us-west-1")),
    )

    row = ecs_branch.environment_deployment("repo", "qa", PARAMETERS)

    assert row["pipeline_url"] == (
        "https://app.circleci.com/pipelines/bb/bg-ti/repo/210"
    )
    assert row["task_definition_url"] == (
        "https://us-west-1.console.aws.amazon.com/ecs/v2/task-definitions/"
        "yappy-trnxd-payment-aggregator-qa-family/39?region=us-west-1"
    )
    # Sin CIRCLECI_TOKEN no se resuelve la rama, así que no hay link a Bitbucket.
    assert row["bitbucket_branch_url"] is None


def test_la_rama_conocida_genera_el_link_de_bitbucket(sin_circleci, monkeypatch):
    monkeypatch.setattr(
        Config,
        "with_env",
        classmethod(lambda cls, env: _Cfg(env=env, CIRCLECI_TOKEN="t")),
    )
    monkeypatch.setattr(
        ecs_branch,
        "pipeline_source",
        lambda cfg, repo, pipeline_id: {
            "branch": "feature/rev-router-fix",
            "commit": "abc1234",
            "commit_subject": "fix",
            "tag": None,
            "source_pipeline_id": None,
            "branch_from_pipeline": None,
        },
    )

    row = ecs_branch.environment_deployment("repo", "qa", PARAMETERS)

    assert row["status"] == "ok"
    assert row["bitbucket_branch_url"] == (
        "https://bitbucket.org/bg-ti/repo/src/abc1234/?at=feature%2Frev-router-fix"
    )


def test_el_link_usa_el_repo_real_de_bitbucket_del_pipeline(sin_circleci, monkeypatch):
    """El proyecto de CircleCI puede llamarse distinto al repo de Bitbucket."""
    monkeypatch.setattr(
        Config,
        "with_env",
        classmethod(lambda cls, env: _Cfg(env=env, CIRCLECI_TOKEN="t")),
    )
    monkeypatch.setattr(
        ecs_branch,
        "_pipeline",
        lambda repo, slug, token, pid: {
            "vcs": {
                "target_repository_url": "https://bitbucket.org/bg-ti/repo-interbanking",
                "revision": "98c64984e84d",
                "branch": "release/REP-330049",
            }
        },
    )

    row = ecs_branch.environment_deployment("repo", "qa", PARAMETERS)

    assert row["bitbucket_branch_url"] == (
        "https://bitbucket.org/bg-ti/repo-interbanking/src/98c64984e84d/"
        "?at=release%2FREP-330049"
    )


class _Paginator:
    def __init__(self, pages):
        self._pages = pages

    def paginate(self, **_):
        return iter(self._pages)


class _FakeEcs:
    def get_paginator(self, name):
        return _Paginator(
            {
                "list_clusters": [
                    {"clusterArns": ["arn:aws:ecs:us-west-1:1:cluster/otro-qa-cluster"]},
                    {
                        "clusterArns": [
                            "arn:aws:ecs:us-west-1:1:cluster/"
                            "yappy-commons-capabilities-infra-qa-cluster"
                        ]
                    },
                ],
                "list_services": [
                    {
                        "serviceArns": [
                            "arn:aws:ecs:us-west-1:1:service/c/yappy-trnxd-otro-qa-Svc-1",
                            "arn:aws:ecs:us-west-1:1:service/c/"
                            "yappy-trnxd-payment-aggregator-qa-ServiceBlueGreen-422ZTiE0lGuY",
                        ]
                    }
                ],
            }[name]
        )


def test_el_link_del_servicio_apunta_a_la_salud_en_la_consola(monkeypatch):
    monkeypatch.setattr(ecs_branch.aws_clients, "client_for_cfg", lambda svc, cfg: _FakeEcs())

    url = ecs_branch.service_health_url(_Cfg(env="qa", region="us-west-1"), PARAMETERS, "qa")

    assert url == (
        "https://us-west-1.console.aws.amazon.com/ecs/v2/clusters/"
        "yappy-commons-capabilities-infra-qa-cluster/services/"
        "yappy-trnxd-payment-aggregator-qa-ServiceBlueGreen-422ZTiE0lGuY/health"
        "?region=us-west-1"
    )


def test_sin_acceso_a_ecs_el_link_del_servicio_es_none(monkeypatch):
    def boom(svc, cfg):
        raise RuntimeError("sin credenciales")

    monkeypatch.setattr(ecs_branch.aws_clients, "client_for_cfg", boom)

    assert ecs_branch.service_health_url(_Cfg(env="qa"), PARAMETERS, "qa") is None

"""El switch AWS_MODE (real/emulator) llega a boto3 y a la AWS CLI.

Antes de esta clave, el endpoint sólo se resolvía para los clientes boto3: el
perfil `localstack` activaba 4566 en `aws_clients.endpoint_for`, pero `sts`,
`ssm start-session` y `rds generate-db-auth-token` se invocaban por subprocess
sin `--endpoint-url` y seguían pegándole a AWS real. Estos tests fijan que el
modo llegue a esos tres caminos y que el default `real` no cambie nada.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from yappy_library.adapters import aws_clients, process_tracker, processes
from yappy_library.adapters.database import credentials
from yappy_library.config import (
    AWS_MODE_EMULATOR,
    AWS_MODE_REAL,
    Config,
    aws_mode,
)


def _cfg(**values) -> Config:
    base = {
        "AWS_PROFILE": "base-profile",
        "AWS_REGION": "us-west-2",
        "AWS_HOST": "db.example.com",
        "AWS_INSTANCE": "i-123",
    }
    base.update(values)
    return Config._from_values(base)


@pytest.fixture(autouse=True)
def _cache_y_avisos(monkeypatch):
    processes._aws_cmd.cache_clear()
    aws_clients.clear_cache()
    monkeypatch.setattr(processes, "warn", lambda msg: None)
    monkeypatch.setattr(aws_clients, "warn", lambda msg: None)
    yield
    # Dos tests reemplazan `_aws_cmd` con una lambda: el bonito sería que el
    # monkeypatch lo restaurara antes del yield, pero el fixture se ejecuta
    # después. Sólo el original tiene `cache_clear`.
    if hasattr(processes._aws_cmd, "cache_clear"):
        processes._aws_cmd.cache_clear()
    aws_clients.clear_cache()


# --- resolución de la clave ---------------------------------------------------


def test_sin_la_clave_es_real():
    assert aws_mode(_cfg()) == AWS_MODE_REAL


@pytest.mark.parametrize("raw", ["EMULATOR", "  emulator  ", "Emulator"])
def test_el_valor_se_normaliza(raw):
    assert aws_mode(_cfg(AWS_MODE=raw)) == AWS_MODE_EMULATOR


def test_un_valor_desconocido_falla_en_la_resolucion_estricta():
    with pytest.raises(ValueError, match="AWS_MODE"):
        aws_mode(_cfg(AWS_MODE="localstack"))


def test_un_valor_desconocido_degrada_a_real():
    assert aws_clients.resolved_aws_mode(_cfg(AWS_MODE="emulador")) == AWS_MODE_REAL


def test_un_doble_sin_get_tambien_resuelve_real():
    assert aws_mode(SimpleNamespace(profile="base")) == AWS_MODE_REAL


def test_un_ambiente_puede_overridear_el_base(tmp_path, monkeypatch):
    """`env.base=real` + `env.devemu=emulator`: el real queda intacto."""
    monkeypatch.setattr(Config, "_config_dir", tmp_path)
    (tmp_path / "env.base").write_text("AWS_MODE=real\n", encoding="utf-8")
    (tmp_path / "env.devemu").write_text("AWS_MODE=emulator\n", encoding="utf-8")

    assert aws_mode(Config.with_env("devemu")) == AWS_MODE_EMULATOR
    assert aws_mode(Config.with_env("base")) == AWS_MODE_REAL
    assert aws_mode(Config()) == AWS_MODE_REAL


# --- endpoint -----------------------------------------------------------------


def test_real_no_inventa_endpoint():
    assert aws_clients.endpoint_for(_cfg()) is None


def test_emulator_implica_4566():
    assert aws_clients.endpoint_for(_cfg(AWS_MODE="emulator")) == "http://localhost:4566"


def test_emulator_respeta_un_endpoint_explicito():
    cfg = _cfg(AWS_MODE="emulator", AWS_ENDPOINT_URL="http://127.0.0.1:4566")
    assert aws_clients.endpoint_for(cfg) == "http://127.0.0.1:4566"


def test_real_respeta_un_endpoint_explicito():
    cfg = _cfg(AWS_ENDPOINT_URL="http://localhost:4566")
    assert aws_clients.endpoint_for(cfg) == "http://localhost:4566"


def test_el_perfil_localstack_sigue_implicando_4566_en_modo_real():
    cfg = _cfg(AWS_PROFILE="localstack")
    assert aws_clients.endpoint_for(cfg) == "http://localhost:4566"


# --- la CLI -------------------------------------------------------------------


def test_la_cli_no_recibe_endpoint_en_modo_real():
    assert processes.aws_cli_endpoint_args(_cfg()) == []


def test_la_cli_recibe_endpoint_en_modo_emulator():
    assert processes.aws_cli_endpoint_args(_cfg(AWS_MODE="emulator")) == [
        "--endpoint-url", "http://localhost:4566",
    ]


def test_la_cli_recibe_el_endpoint_del_vps():
    cfg = _cfg(AWS_MODE="emulator", AWS_ENDPOINT_URL="http://127.0.0.1:4566")
    assert processes.aws_cli_endpoint_args(cfg) == [
        "--endpoint-url", "http://127.0.0.1:4566",
    ]


def test_el_tunel_ssm_pasa_el_flag_global(monkeypatch):
    capturado: list[list[str]] = []
    monkeypatch.setattr(
        processes.BaseCommand,
        "popen",
        lambda self, cmd, **kw: capturado.append(cmd) or SimpleNamespace(pid=1),
    )
    monkeypatch.setattr(processes, "_aws_cmd", lambda: ["aws"])
    monkeypatch.setattr(process_tracker, "track_process", lambda **kw: None)

    processes.BaseCommand().ssm_tunnel(
        instance="i-123", port=3306, local_port=8100,
        region="us-west-2", profile="localstack",
        cfg=_cfg(AWS_MODE="emulator"),
    )

    assert capturado[0][:3] == ["aws", "--endpoint-url", "http://localhost:4566"]
    assert capturado[0][3] == "ssm"


def test_el_tunel_de_un_ambiente_real_no_cambia(monkeypatch):
    capturado: list[list[str]] = []
    monkeypatch.setattr(
        processes.BaseCommand,
        "popen",
        lambda self, cmd, **kw: capturado.append(cmd) or SimpleNamespace(pid=1),
    )
    monkeypatch.setattr(processes, "_aws_cmd", lambda: ["aws"])
    monkeypatch.setattr(process_tracker, "track_process", lambda **kw: None)

    processes.BaseCommand().ssm_tunnel(
        instance="i-123", port=3306, local_port=8100,
        region="us-west-2", profile="base-profile", cfg=_cfg(),
    )

    assert capturado[0][1] == "ssm"


def test_el_token_de_rds_pasa_el_flag(monkeypatch):
    cfg = _cfg(AWS_MODE="emulator")
    capturado: list[list[str]] = []
    monkeypatch.setattr(credentials, "_aws_cmd", lambda mode: ["aws"])
    monkeypatch.setattr(
        credentials.subprocess,
        "run",
        lambda cmd, **kw: capturado.append(cmd)
        or SimpleNamespace(returncode=0, stdout="token\n", stderr=""),
    )

    assert credentials.generate_token(cfg) == "token"
    assert capturado[0][:3] == ["aws", "--endpoint-url", "http://localhost:4566"]
    assert capturado[0][3] == "rds"

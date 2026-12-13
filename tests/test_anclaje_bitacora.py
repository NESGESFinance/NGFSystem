"""Fase 6.4 — anclaje de la bitácora con raíz SHA-256 (AC-38)."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from conftest import Entorno, cfg_pruebas
from ngfs.estados import Rol
from ngfs.modelos import EventoAuditoria


@pytest.fixture
def env_anclaje(tmp_path: Path) -> Entorno:
    e = Entorno(cfg_pruebas(anclajes_dir=str(tmp_path)))
    for nombre, rol in [("sol", Rol.SOLICITANTE), ("aud", Rol.AUDITOR), ("adm", Rol.ADMINISTRADOR)]:
        e.usuario(nombre, rol)
    return e


def _periodo() -> dict[str, str]:
    ahora = datetime.now(UTC)
    return {"desde": (ahora - timedelta(hours=1)).isoformat(), "hasta": (ahora + timedelta(hours=1)).isoformat()}


def test_genera_anclaje_con_merkle_root(env_anclaje: Entorno, tmp_path: Path) -> None:
    env = env_anclaje
    env.crear_expediente()
    with env.sesion() as s:
        hashes = [ev.hash for ev in s.execute(select(EventoAuditoria).order_by(EventoAuditoria.secuencia)).scalars()]
    assert env.cliente.post("/reportes/anclaje-bitacora", json=_periodo(), headers=env.h("sol")).status_code == 403
    r = env.cliente.post("/reportes/anclaje-bitacora", json=_periodo(), headers=env.h("aud"))
    assert r.status_code == 201, r.text
    anclaje = r.json()
    # el login del auditor es posterior a la consulta de hashes pero anterior al anclaje
    with env.sesion() as s:
        eventos = s.execute(select(EventoAuditoria).order_by(EventoAuditoria.secuencia)).scalars().all()
        incluidos = [ev.hash for ev in eventos if ev.accion != "ANCLAJE_BITACORA_GENERADO"]
        assert any(ev.accion == "ANCLAJE_BITACORA_GENERADO" for ev in eventos)
    assert hashes == incluidos[: len(hashes)]
    assert anclaje["num_entradas"] == len(incluidos)
    assert anclaje["merkle_root"] == hashlib.sha256("".join(incluidos).encode()).hexdigest()
    archivo = Path(anclaje["archivo_json"])
    assert archivo.parent == tmp_path and archivo.exists()
    assert json.loads(archivo.read_text())["merkle_root"] == anclaje["merkle_root"]
    listado = env.cliente.get("/reportes/anclajes", headers=env.h("adm")).json()
    assert [a["id"] for a in listado] == [anclaje["id"]]


def test_verificar_anclaje_valido(env_anclaje: Entorno) -> None:
    env = env_anclaje
    env.crear_expediente()
    anclaje = env.cliente.post("/reportes/anclaje-bitacora", json=_periodo(), headers=env.h("adm")).json()
    env.crear_expediente(titulo="Otro expediente posterior al anclaje")  # no altera el tramo anclado
    url = f"/reportes/anclajes/{anclaje['id']}/verificar"
    v = env.cliente.get(url, headers=env.h("aud")).json()
    assert v["valido"] is True and v["discrepancias"] == 0
    assert v["merkle_root_calculado"] == v["merkle_root_almacenado"] == anclaje["merkle_root"]
    Path(anclaje["archivo_json"]).write_text(json.dumps({"merkle_root": "f" * 64}))
    v = env.cliente.get(url, headers=env.h("aud")).json()
    assert v["valido"] is False and v["archivo_json_coincide"] is False and v["discrepancias"] >= 1


def test_anclaje_sin_entradas_error(env_anclaje: Entorno) -> None:
    cuerpo = {"desde": "2020-01-01T00:00:00+00:00", "hasta": "2020-01-02T00:00:00+00:00"}
    r = env_anclaje.cliente.post("/reportes/anclaje-bitacora", json=cuerpo, headers=env_anclaje.h("aud"))
    assert r.status_code == 422
    assert env_anclaje.cliente.get("/reportes/anclajes", headers=env_anclaje.h("aud")).json() == []

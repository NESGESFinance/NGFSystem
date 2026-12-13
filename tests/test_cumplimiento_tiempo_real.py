"""Fase 6.1 — verificación de cumplimiento en tiempo real (AC-36)."""

from __future__ import annotations

import json

from sqlalchemy import select

from conftest import Entorno, cfg_pruebas
from ngfs.cumplimiento import CUMPLE, DECLARATIVO, PARCIAL, PENDIENTE, verificar_criterio_en_tiempo_real
from ngfs.modelos import EventoAuditoria

URL = "/reportes/cumplimiento-tiempo-real"
AUTOMATIZADOS = {"AC-01", "AC-02", "AC-03", "AC-04", "AC-07", "AC-08", "AC-30", "AC-32", "AC-34", "AC-35"}


def test_verificacion_cumplimiento_devuelve_resultados(env: Entorno) -> None:
    r = env.cliente.get(URL, headers=env.h("aud"))
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["total_criterios"] == len(data["resultados"])
    assert data["cumple"] + data["parcial"] + data["pendiente"] + data["declarativo"] == data["total_criterios"]
    assert r.headers["X-NGFS-Reporte-SHA256"] == data["hash_contenido"]
    por_id = {x["criterio"]: x for x in data["resultados"]}
    assert AUTOMATIZADOS <= set(por_id)
    for clave in ("criterio", "estado", "resultado", "detalle", "timestamp"):
        assert clave in por_id["AC-01"]
    for ac in ("AC-01", "AC-03", "AC-04", "AC-30", "AC-34", "AC-35"):
        assert por_id[ac]["estado"] == CUMPLE, por_id[ac]
        assert por_id[ac]["resultado"] is True
    assert por_id["AC-05"]["estado"] == DECLARATIVO and por_id["AC-05"]["resultado"] is None
    assert por_id["AC-05"]["detalle"]
    assert not any(f"AC-{n}" in por_id for n in range(16, 30))
    with env.sesion() as s:
        ev = s.execute(select(EventoAuditoria).where(
            EventoAuditoria.accion == "VERIFICACION_CUMPLIMIENTO_TIEMPO_REAL")).scalars().all()
    assert len(ev) == 1 and json.loads(ev[0].datos)["sha256"] == data["hash_contenido"]


def test_check_ac01_bitacora_vacia_falla() -> None:
    e = Entorno(cfg_pruebas())
    with e.sesion() as s:
        r = verificar_criterio_en_tiempo_real("AC-01", s)
    assert r["criterio"] == "AC-01"
    assert r["estado"] == PENDIENTE and r["resultado"] is False


def test_check_ac01_con_entradas_cumple(env: Entorno) -> None:
    env.h("adm")  # el inicio de sesión genera la primera entrada de la bitácora
    with env.sesion() as s:
        r = verificar_criterio_en_tiempo_real("AC-01", s)
    assert r["estado"] == CUMPLE and r["resultado"] is True


def test_check_ac07_secret_key_corta_falla(env: Entorno) -> None:
    with env.sesion() as s:
        r = verificar_criterio_en_tiempo_real("AC-07", s, cfg_pruebas(jwt_secreto="corto"))
        ok = verificar_criterio_en_tiempo_real("AC-07", s, cfg_pruebas())
    assert r["resultado"] is False and r["estado"] != CUMPLE
    assert ok["estado"] == CUMPLE


def test_check_ac32_sin_clave_parcial(env: Entorno) -> None:
    with env.sesion() as s:
        r = verificar_criterio_en_tiempo_real("AC-32", s, cfg_pruebas())
    assert r["estado"] == PARCIAL and r["resultado"] is False


def test_endpoint_solo_auditor_admin(env: Entorno) -> None:
    for usuario in ("sol", "ana", "cum", "com"):
        assert env.cliente.get(URL, headers=env.h(usuario)).status_code == 403
    assert env.cliente.get(URL).status_code == 401
    for usuario in ("aud", "adm"):
        assert env.cliente.get(URL, headers=env.h(usuario)).status_code == 200

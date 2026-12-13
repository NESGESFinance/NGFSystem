"""Fase 6.2 — ciclo de vida de las alertas de brecha (AC-39)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select

from conftest import Entorno
from ngfs.modelos import EventoAuditoria

NOTAS = "Credenciales rotadas y acceso revocado; informe enviado al regulador."


def _alerta(env: Entorno) -> int:
    cuerpo = {"descripcion": "Acceso no autorizado detectado en el almacén de documentos cifrados.",
              "severidad": "ALTA", "sistemas_afectados": ["ngfs-api"],
              "fecha_deteccion": (datetime.now(UTC) - timedelta(hours=1)).isoformat()}
    r = env.cliente.post("/reportes/alerta-brecha", json=cuerpo, headers=env.h("adm"))
    assert r.status_code == 201, r.text
    return int(r.json()["id"])


def _patch(env: Entorno, alerta_id: int, usuario: str = "adm", **cuerpo: Any) -> Any:
    return env.cliente.patch(f"/reportes/alertas-brechas/{alerta_id}/estado", json=cuerpo, headers=env.h(usuario))


def _eventos(env: Entorno) -> list[EventoAuditoria]:
    with env.sesion() as s:
        consulta = select(EventoAuditoria).where(EventoAuditoria.accion == "ALERTA_BRECHA_ACTUALIZADA")
        return list(s.execute(consulta.order_by(EventoAuditoria.id)).scalars())


def test_transicion_registrada_a_en_investigacion(env: Entorno) -> None:
    aid = _alerta(env)
    r = _patch(env, aid, estado="EN_INVESTIGACION")
    assert r.status_code == 200, r.text
    assert r.json()["estado"] == "EN_INVESTIGACION" and r.json()["fecha_resolucion"] is None
    ev = _eventos(env)
    assert len(ev) == 1
    datos = json.loads(ev[0].datos)
    assert datos["estado_anterior"] == "REGISTRADA" and datos["estado_nuevo"] == "EN_INVESTIGACION"


def test_transicion_en_investigacion_a_resuelta_con_notas(env: Entorno) -> None:
    aid = _alerta(env)
    assert _patch(env, aid, estado="EN_INVESTIGACION").status_code == 200
    assert _patch(env, aid, estado="RESUELTA").status_code == 422
    assert _patch(env, aid, estado="RESUELTA", notas_resolucion="corta").status_code == 422
    r = _patch(env, aid, estado="RESUELTA", notas_resolucion=NOTAS)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["estado"] == "RESUELTA" and data["notas_resolucion"] == NOTAS
    assert data["fecha_resolucion"] is not None
    listado = env.cliente.get("/reportes/alertas-brechas", headers=env.h("adm")).json()
    assert any(a["id"] == aid and a["estado"] == "RESUELTA" for a in listado)
    ev = _eventos(env)
    assert [json.loads(e.datos)["estado_nuevo"] for e in ev] == ["EN_INVESTIGACION", "RESUELTA"]
    assert json.loads(ev[-1].datos)["estado_anterior"] == "EN_INVESTIGACION"


def test_resuelta_no_puede_transicionar(env: Entorno) -> None:
    aid = _alerta(env)
    assert _patch(env, aid, estado="RESUELTA", notas_resolucion=NOTAS).status_code == 200
    assert _patch(env, aid, estado="EN_INVESTIGACION").status_code == 409
    assert _patch(env, aid, estado="RESUELTA", notas_resolucion=NOTAS).status_code == 409
    assert _patch(env, 9999, estado="EN_INVESTIGACION").status_code == 404


def test_sin_rol_rechazado(env: Entorno) -> None:
    aid = _alerta(env)
    for usuario in ("sol", "ana", "cum", "com", "aud"):
        assert _patch(env, aid, usuario=usuario, estado="EN_INVESTIGACION").status_code == 403
    assert env.cliente.patch(f"/reportes/alertas-brechas/{aid}/estado", json={"estado": "RESUELTA"}).status_code == 401
    assert _eventos(env) == []

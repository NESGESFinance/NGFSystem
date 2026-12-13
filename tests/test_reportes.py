"""Fase 5 — reportes regulatorios (AC-34) y alertas de brecha con plazo de 72 h (AC-35)."""

from __future__ import annotations

import csv
import hashlib
import io
import json
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, text

from conftest import Entorno
from ngfs.auditoria import json_canonico
from ngfs.modelos import EventoAuditoria

HOY = datetime.now(UTC).date().isoformat()


def _alerta(env: Entorno, usuario: str = "adm", **extra: Any) -> Any:
    cuerpo: dict[str, Any] = {
        "descripcion": "Acceso no autorizado detectado en el almacén de documentos cifrados.",
        "severidad": "ALTA", "sistemas_afectados": ["ngfs-api", "almacen-documentos"],
        "fecha_deteccion": (datetime.now(UTC) - timedelta(hours=2)).isoformat(),
    }
    cuerpo.update(extra)
    return env.cliente.post("/reportes/alerta-brecha", json=cuerpo, headers=env.h(usuario))


def _eventos(env: Entorno, accion: str) -> list[EventoAuditoria]:
    with env.sesion() as s:
        return list(s.execute(select(EventoAuditoria).where(EventoAuditoria.accion == accion)).scalars())


def test_reporte_actividad_auditor_ok(env: Entorno) -> None:
    exp_id = env.crear_expediente()["id"]
    assert env.transicion(exp_id, "sol", "enviar").status_code == 200
    r = env.cliente.get("/reportes/actividad", params={"desde": HOY, "hasta": HOY}, headers=env.h("aud"))
    assert r.status_code == 200, r.text
    rep = r.json()
    assert rep["expedientes"]["total"] == 1 and sum(rep["expedientes"]["por_estado"].values()) == 1
    assert rep["expedientes"]["creados_en_periodo"] == 1
    assert rep["transiciones"]["total"] == 1 and rep["transiciones"]["por_accion"] == {"enviar": 1}
    assert rep["usuarios"]["activos"] == 7 and rep["usuarios"]["con_actividad_en_periodo"] >= 2
    assert set(rep["votaciones"]) >= {"APROBADA", "RECHAZADA", "EXPIRADA"}
    assert {"subidos", "documentos_verificados_por_hash"} <= set(rep["documentos"])
    # el hash declarado corresponde al contenido y queda registrado en la bitácora
    sin_hash = {k: v for k, v in rep.items() if k != "hash_contenido"}
    assert rep["hash_contenido"] == hashlib.sha256(json_canonico(sin_hash).encode()).hexdigest()
    assert r.headers["X-NGFS-Reporte-SHA256"] == rep["hash_contenido"]
    evento = _eventos(env, "REPORTE_GENERADO")[-1]
    assert json.loads(evento.datos)["sha256"] == rep["hash_contenido"]
    # formato CSV
    r_csv = env.cliente.get("/reportes/actividad", params={"formato": "csv"}, headers=env.h("adm"))
    assert r_csv.status_code == 200 and r_csv.headers["content-type"].startswith("text/csv")
    filas = list(csv.DictReader(io.StringIO(r_csv.text)))
    assert set(filas[0]) == {"seccion", "metrica", "valor"}
    assert {"seccion": "transiciones", "metrica": "total", "valor": "1"} in filas
    # rango inválido
    assert env.cliente.get("/reportes/actividad", params={"desde": HOY, "hasta": "2020-01-01"},
                           headers=env.h("aud")).status_code == 422


def test_reporte_actividad_sin_rol_rechazado(env: Entorno) -> None:
    for usuario in ("sol", "ana", "cum", "com"):
        for ruta in ("/reportes/actividad", "/reportes/cumplimiento", "/reportes/bitacora", "/reportes/alertas-brechas"):
            assert env.cliente.get(ruta, headers=env.h(usuario)).status_code == 403, (usuario, ruta)
    assert env.cliente.get("/reportes/actividad").status_code == 401
    assert _eventos(env, "REPORTE_GENERADO") == []


def test_reporte_cumplimiento_incluye_todos_criterios(env: Entorno) -> None:
    r = env.cliente.get("/reportes/cumplimiento", headers=env.h("aud"))
    assert r.status_code == 200, r.text
    rep = r.json()
    ids = {c["id"] for c in rep["criterios"]}
    esperados = {f"AC-{n:02d}" for n in [*range(1, 16), *range(30, 34)]}
    assert esperados <= ids and not any(f"AC-{n}" in ids for n in range(16, 30))
    for c in rep["criterios"]:
        assert c["estado"] in {"CUMPLE", "PARCIAL", "PENDIENTE"}
        assert c["fecha_ultima_verificacion"] and c["referencia_normativa"]
        assert any(n in " ".join(c["referencia_normativa"]) for n in ("MiCA", "GDPR", "ISO27001", "NIST"))
    assert sum(rep["totales"].values()) == len(rep["criterios"]) and rep["modo"] == "declarativo"
    # resumen UASI opcional: con el adaptador desactivado no rompe el reporte
    r2 = env.cliente.get("/reportes/cumplimiento", params={"resumen_uasi": "true"}, headers=env.h("adm")).json()
    assert r2["resumen_uasi"]["disponible"] is False
    r_csv = env.cliente.get("/reportes/cumplimiento", params={"formato": "csv"}, headers=env.h("aud"))
    filas = list(csv.DictReader(io.StringIO(r_csv.text)))
    assert {f["id"] for f in filas} == ids
    assert len(_eventos(env, "REPORTE_GENERADO")) == 3


def test_reporte_bitacora_verifica_integridad_cadena(env: Entorno) -> None:
    exp_id = env.crear_expediente()["id"]
    otro = env.crear_expediente(titulo="Otro expediente de prueba")["id"]
    env.transicion(exp_id, "sol", "enviar")
    r = env.cliente.get("/reportes/bitacora", params={"desde": HOY, "hasta": HOY}, headers=env.h("aud")).json()
    assert r["integridad_verificada"] is True and r["total_entradas"] >= 4
    entradas = r["entradas"]
    for previa, actual in zip(entradas, entradas[1:], strict=False):
        assert actual["hash_anterior"] == previa["hash"] and actual["secuencia"] == previa["secuencia"] + 1
    assert all(e["verificada"] for e in entradas)
    # filtro por expediente: solo sus entradas, pero la integridad se verifica sobre todo el tramo
    filtrado = env.cliente.get("/reportes/bitacora", params={"expediente_id": exp_id}, headers=env.h("adm")).json()
    assert filtrado["integridad_verificada"] is True
    assert {e["entidad_id"] for e in filtrado["entradas"]} == {str(exp_id)} and str(otro) != str(exp_id)
    # manipulación con SQL directo (tras eliminar los triggers) → integridad_verificada = False
    with env.sesion() as s:
        s.execute(text("DROP TRIGGER ngfs_auditoria_no_update"))
        s.execute(text("UPDATE eventos_auditoria SET datos = '{\"hacia\":\"aprobado\"}' WHERE accion = 'transicion'"))
        s.commit()
    r = env.cliente.get("/reportes/bitacora", headers=env.h("aud")).json()
    assert r["integridad_verificada"] is False and r["primer_error_secuencia"] is not None
    assert any(not e["verificada"] for e in r["entradas"])
    r_csv = env.cliente.get("/reportes/bitacora", params={"formato": "csv"}, headers=env.h("aud"))
    assert r_csv.status_code == 200 and "hash_anterior" in r_csv.text.splitlines()[0]


def test_alerta_brecha_registrada_calcula_plazo(env: Entorno) -> None:
    deteccion = datetime.now(UTC) - timedelta(hours=80)
    r = _alerta(env, severidad="MEDIA", fecha_deteccion=deteccion.isoformat())
    assert r.status_code == 201, r.text
    a = r.json()
    assert a["estado"] == "REGISTRADA" and a["severidad"] == "MEDIA"
    assert datetime.fromisoformat(a["plazo_72h"]) == deteccion + timedelta(hours=72)
    assert a["dentro_plazo"] is False  # notificada 80 h después de la detección
    assert datetime.fromisoformat(a["fecha_notificacion"]) > datetime.fromisoformat(a["plazo_72h"])
    ev = _eventos(env, "ALERTA_BRECHA_REGISTRADA")
    assert len(ev) == 1 and json.loads(ev[0].datos)["dentro_plazo"] is False
    # validaciones: descripción corta, severidad inválida, rol no administrador
    assert _alerta(env, descripcion="muy corta").status_code == 422
    assert _alerta(env, severidad="EXTREMA").status_code == 422
    assert _alerta(env, sistemas_afectados=[]).status_code == 422
    assert _alerta(env, usuario="aud").status_code == 403
    assert _alerta(env, usuario="cum").status_code == 403


def test_alerta_brecha_critica_dentro_plazo(env: Entorno) -> None:
    r = _alerta(env, severidad="CRITICA", fecha_deteccion=(datetime.now(UTC) - timedelta(hours=1)).isoformat())
    assert r.status_code == 201, r.text
    a = r.json()
    assert a["severidad"] == "CRITICA" and a["dentro_plazo"] is True
    assert datetime.fromisoformat(a["fecha_notificacion"]) <= datetime.fromisoformat(a["plazo_72h"])


def test_listado_alertas_auditor(env: Entorno) -> None:
    assert env.cliente.get("/reportes/alertas-brechas", headers=env.h("aud")).json() == []
    ids = [_alerta(env, severidad=s).json()["id"] for s in ("BAJA", "CRITICA")]
    r = env.cliente.get("/reportes/alertas-brechas", headers=env.h("aud"))
    assert r.status_code == 200
    listado = r.json()
    assert {a["id"] for a in listado} == set(ids)
    assert all({"plazo_72h", "dentro_plazo", "sistemas_afectados", "notificado_por_id"} <= set(a) for a in listado)
    assert env.cliente.get("/reportes/alertas-brechas", headers=env.h("adm")).status_code == 200

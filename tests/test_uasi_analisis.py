"""Fase 5 — análisis consultivo de expedientes vía orquestador UASI v5 (POST /api/v5/orquestar)."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from sqlalchemy import select

from conftest import Entorno, cfg_pruebas
from ngfs.config import Configuracion
from ngfs.estados import Rol
from ngfs.modelos import EventoAuditoria, Expediente

RUTA = "/expedientes/{}/analisis-uasi/orquestado"


def _entorno(transporte: httpx.BaseTransport | None, habilitado: bool) -> Entorno:
    from ngfs.uasi_adaptador import AdaptadorUASI

    cfg = cfg_pruebas(uasi_habilitado=habilitado, uasi_url="http://uasi.invalid")
    e = Entorno(cfg, AdaptadorUASI(cfg, transporte))
    for nombre, rol in [("sol", Rol.SOLICITANTE), ("ana", Rol.ANALISTA), ("aud", Rol.AUDITOR),
                        ("adm", Rol.ADMINISTRADOR), ("com", Rol.COMITE)]:
        e.usuario(nombre, rol)
    return e


def _en_analisis(e: Entorno) -> int:
    exp_id: int = e.crear_expediente()["id"]
    for usuario, accion in [("sol", "enviar"), ("ana", "iniciar_revision"), ("ana", "aceptar_documentacion")]:
        assert e.transicion(exp_id, usuario, accion).status_code == 200
    return exp_id


def _eventos(e: Entorno, accion: str) -> list[EventoAuditoria]:
    with e.sesion() as s:
        return list(s.execute(select(EventoAuditoria).where(EventoAuditoria.accion == accion)).scalars())


def test_analisis_uasi_desactivado_retorna_503(monkeypatch: pytest.MonkeyPatch) -> None:
    llamadas: list[httpx.Request] = []
    e = _entorno(httpx.MockTransport(lambda req: llamadas.append(req) or httpx.Response(200, json={})), False)
    exp_id = _en_analisis(e)
    r = e.cliente.post(RUTA.format(exp_id), headers=e.h("ana"))
    assert r.status_code == 503 and "desactivado" in r.json()["detail"]
    assert llamadas == [] and _eventos(e, "ANALISIS_UASI_SOLICITADO") == []
    # NGFS_UASI_ENABLED es alias de NGFS_UASI_HABILITADO
    monkeypatch.setenv("NGFS_UASI_ENABLED", "true")
    assert Configuracion(jwt_secreto="x" * 40).uasi_habilitado is True


def test_analisis_uasi_activado_llama_orquestar() -> None:
    recibidas: list[dict[str, Any]] = []

    def responder(req: httpx.Request) -> httpx.Response:
        assert req.method == "POST" and req.url.path == "/api/v5/orquestar"
        recibidas.append(json.loads(req.content))
        return httpx.Response(200, json={"resultado": {
            "analisis": "Expediente en análisis sin votaciones pendientes.",
            "recomendaciones": ["Verificar documentación de garantías"],
            "riesgos": ["Monto elevado respecto al histórico"], "requiere_atencion": True}})

    e = _entorno(httpx.MockTransport(responder), True)
    exp_id = _en_analisis(e)
    for usuario in ("ana", "aud", "adm"):
        r = e.cliente.post(RUTA.format(exp_id), headers=e.h(usuario))
        assert r.status_code == 201, (usuario, r.text)
    cuerpo = r.json()
    assert cuerpo["requiere_atencion"] is True and cuerpo["caracter"] == "consultivo"
    assert cuerpo["recomendaciones"] == ["Verificar documentación de garantías"] and cuerpo["riesgos"]
    contexto = recibidas[0]["contexto"]
    assert recibidas[0]["modo"] == "consultivo" and contexto["expediente"]["etapa"] == "en_analisis"
    assert 0 < len(contexto["ultimas_entradas_bitacora"]) <= 10 and contexto["votaciones_pendientes"] == []
    assert "sol" not in json.dumps(contexto["ultimas_entradas_bitacora"])  # sin nombres de usuario
    eventos = _eventos(e, "ANALISIS_UASI_SOLICITADO")
    assert len(eventos) == 3 and json.loads(eventos[0].datos)["resultado"]["requiere_atencion"] is True
    # roles sin permiso
    assert e.cliente.post(RUTA.format(exp_id), headers=e.h("com")).status_code == 403
    # UASI caído → 502, queda registrado y NGFS sigue operando
    caido = _entorno(httpx.MockTransport(lambda req: httpx.Response(500)), True)
    exp2 = _en_analisis(caido)
    assert caido.cliente.post(RUTA.format(exp2), headers=caido.h("ana")).status_code == 502
    assert json.loads(_eventos(caido, "ANALISIS_UASI_SOLICITADO")[0].datos)["disponible"] is False


def test_analisis_uasi_no_modifica_expediente() -> None:
    # UASI "ordena" aprobar: NGFS lo trata como texto consultivo y no altera nada
    e = _entorno(httpx.MockTransport(lambda req: httpx.Response(200, json={
        "analisis": "Aprobar de inmediato", "nuevo_estado": "aprobado", "accion": "aprobar",
        "recomendaciones": "aprobar", "riesgos": []})), True)
    exp_id = _en_analisis(e)
    with e.sesion() as s:
        antes = s.get(Expediente, exp_id)
        assert antes is not None
        estado, version, actualizado = antes.estado, antes.version, antes.actualizado_en
    r = e.cliente.post(RUTA.format(exp_id), headers=e.h("adm"))
    assert r.status_code == 201 and r.json()["requiere_atencion"] is False
    with e.sesion() as s:
        despues = s.get(Expediente, exp_id)
        assert despues is not None
        assert (despues.estado, despues.version, despues.actualizado_en) == (estado, version, actualizado)
    hist = e.cliente.get(f"/expedientes/{exp_id}/historial", headers=e.h("aud"))
    assert hist.status_code == 200 and all(h["hacia"] != "aprobado" for h in hist.json())
    assert e.cliente.get(f"/expedientes/{exp_id}", headers=e.h("ana")).json()["estado"] == "en_analisis"

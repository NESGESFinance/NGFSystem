"""Fase 6.3 — firma múltiple de documentos con HMAC-SHA256 (AC-37)."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from cryptography.fernet import Fernet
from sqlalchemy import select

from conftest import Entorno, cfg_pruebas
from ngfs.estados import Rol
from ngfs.firmas_documento import calcular_firma
from ngfs.modelos import EventoAuditoria, FirmaDocumento


def _documento(env: Entorno) -> dict[str, Any]:
    exp = env.crear_expediente()
    r = env.cliente.post(f"/expedientes/{exp['id']}/documentos",
                         files={"archivo": ("estados.pdf", b"%PDF-1.4 balance auditado", "application/pdf")},
                         headers=env.h("sol"))
    assert r.status_code == 201, r.text
    assert env.transicion(exp["id"], "sol", "enviar").status_code == 200  # visible para los revisores
    doc: dict[str, Any] = r.json()
    return doc


def _firmar(env: Entorno, doc_id: int, usuario: str, comentario: str | None = None) -> Any:
    cuerpo = {"comentario": comentario} if comentario else None
    return env.cliente.post(f"/documentos/{doc_id}/firmar", json=cuerpo, headers=env.h(usuario))


def test_firmar_documento_crea_firma(env: Entorno) -> None:
    doc = _documento(env)
    r = _firmar(env, doc["id"], "com", "Conforme con el balance.")
    assert r.status_code == 201, r.text
    firma = r.json()
    assert firma["rol_firmante"] == "comite" and firma["verified"] is True
    assert firma["comentario"] == "Conforme con el balance." and len(firma["firma_hmac"]) == 64
    assert _firmar(env, doc["id"], "sol").status_code == 403
    assert _firmar(env, doc["id"], "ana").status_code == 403
    assert _firmar(env, 9999, "com").status_code == 404
    with env.sesion() as s:
        ev = s.execute(select(EventoAuditoria).where(EventoAuditoria.accion == "DOCUMENTO_FIRMADO")).scalars().all()
    assert len(ev) == 1 and json.loads(ev[0].datos)["sha256"] == doc["sha256"]


def test_firma_hmac_verificable() -> None:
    cfg = cfg_pruebas(doc_encryption_key=Fernet.generate_key().decode())
    env = Entorno(cfg)
    for nombre, rol in [("sol", Rol.SOLICITANTE), ("aud", Rol.AUDITOR)]:
        env.usuario(nombre, rol)
    doc = _documento(env)  # documento cifrado: la firma exige descifrar y comprobar el SHA-256
    firma = _firmar(env, doc["id"], "aud").json()
    esperado = calcular_firma(doc["id"], firma["firmante_id"], doc["sha256"],
                              datetime.fromisoformat(firma["timestamp_firma"]), cfg)
    assert firma["firma_hmac"] == esperado
    assert env.cliente.get(f"/documentos/{doc['id']}/firmas", headers=env.h("aud")).json()[0]["verified"] is True
    with env.sesion() as s:  # manipulación directa en BD → la firma deja de verificar
        f = s.execute(select(FirmaDocumento)).scalar_one()
        f.firma_hmac = "0" * 64
        s.commit()
    assert env.cliente.get(f"/documentos/{doc['id']}/firmas", headers=env.h("aud")).json()[0]["verified"] is False


def test_documento_completo_con_dos_roles(env: Entorno) -> None:
    doc = _documento(env)
    url = f"/documentos/{doc['id']}/estado-firma"
    assert env.cliente.get(url, headers=env.h("com")).json()["completo"] is False
    assert _firmar(env, doc["id"], "com").status_code == 201
    estado = env.cliente.get(url, headers=env.h("com")).json()
    assert estado["completo"] is False and estado["total_firmas"] == 1
    assert _firmar(env, doc["id"], "cum").status_code == 201
    estado = env.cliente.get(url, headers=env.h("aud")).json()
    assert estado["completo"] is True and estado["firmas_validas"] == 2
    assert estado["roles_firmantes"] == ["comite", "cumplimiento"]


def test_doble_firma_mismo_usuario_rechazada(env: Entorno) -> None:
    doc = _documento(env)
    assert _firmar(env, doc["id"], "adm").status_code == 201
    assert _firmar(env, doc["id"], "adm").status_code == 409
    firmas = env.cliente.get(f"/documentos/{doc['id']}/firmas", headers=env.h("adm")).json()
    assert len(firmas) == 1

"""Anclaje externo de la bitácora — prueba de concepto (Fase 6).

Para un período ``[desde, hasta)`` se recalcula el hash de cada entrada de la bitácora (a partir de su contenido, no
del valor almacenado) y se obtiene ``merkle_root = SHA-256(concatenación ordenada por secuencia de esos hashes)``.

Nota: pese al nombre del campo (``merkle_root``, fijado por la especificación), es una raíz por concatenación, no un
árbol de Merkle: no permite pruebas de inclusión de una entrada individual. El "anclaje externo" se simula guardando
el registro en ``anclajes_bitacora`` y en un archivo JSON (``NGFS_ANCLAJES_DIR``, por defecto ``/tmp/anclajes``) que
podría remitirse a un tercero o a una cadena de bloques en una fase posterior.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ngfs.auditoria import _campos, calcular_hash, json_canonico
from ngfs.config import Configuracion
from ngfs.crypto.firmas import clave_firmas
from ngfs.modelos import EventoAuditoria


class AnclajeError(Exception):
    def __init__(self, detalle: str, codigo: int) -> None:
        super().__init__(detalle)
        self.codigo = codigo


@dataclass(frozen=True)
class CalculoRaiz:
    merkle_root: str | None
    num_entradas: int
    entradas_alteradas: list[int]


def utc(valor: datetime) -> datetime:
    return valor.replace(tzinfo=UTC) if valor.tzinfo is None else valor.astimezone(UTC)


def calcular_raiz(db: Session, desde: datetime, hasta: datetime) -> CalculoRaiz:
    """Raíz SHA-256 de las entradas con ``desde <= marca_tiempo < hasta`` (hashes recalculados)."""
    eventos = db.execute(select(EventoAuditoria).where(
        EventoAuditoria.marca_tiempo >= utc(desde).isoformat(), EventoAuditoria.marca_tiempo < utc(hasta).isoformat())
        .order_by(EventoAuditoria.secuencia)).scalars().all()
    if not eventos:
        return CalculoRaiz(None, 0, [])
    recalculados = [calcular_hash(_campos(ev)) for ev in eventos]
    alteradas = [ev.secuencia for ev, h in zip(eventos, recalculados, strict=True) if h != ev.hash]
    return CalculoRaiz(hashlib.sha256("".join(recalculados).encode("ascii")).hexdigest(), len(eventos), alteradas)


def generar_anclaje_periodo(desde: datetime, hasta: datetime, db: Session, *, firmado_por: str = "sistema",
                            cfg: Configuracion | None = None) -> dict[str, Any]:
    """Calcula el registro de anclaje del período. ``hasta`` se limita al instante actual para que el anclaje sea
    reproducible (las entradas posteriores, incluido el propio evento de anclaje, quedan fuera)."""
    ahora = datetime.now(UTC)
    desde, hasta = utc(desde), min(utc(hasta), ahora)
    if desde >= hasta:
        raise AnclajeError("El período es vacío: 'desde' debe ser anterior a 'hasta' (y al instante actual).", 422)
    calculo = calcular_raiz(db, desde, hasta)
    if calculo.merkle_root is None:
        raise AnclajeError("No hay entradas de bitácora en el período indicado: no hay nada que anclar.", 422)
    if calculo.entradas_alteradas:
        raise AnclajeError(f"La bitácora está alterada en las secuencias {calculo.entradas_alteradas[:10]}: no se "
                           "ancla un tramo comprometido.", 409)
    registro: dict[str, Any] = {
        "sistema": "NESGESFinance (NGFS)",
        "periodo_desde": desde.isoformat(), "periodo_hasta": hasta.isoformat(),
        "num_entradas": calculo.num_entradas, "merkle_root": calculo.merkle_root,
        "algoritmo": "SHA-256(concatenación ordenada por secuencia de los hashes recalculados)",
        "timestamp_anclaje": ahora.isoformat(), "firmado_por": firmado_por,
    }
    if cfg is not None:
        registro["sello_hmac"] = hmac.new(clave_firmas(cfg), json_canonico(registro).encode("utf-8"),
                                          hashlib.sha256).hexdigest()
    return registro


def ruta_archivo(cfg: Configuracion, merkle_root: str) -> Path:
    nombre = hashlib.sha256(merkle_root.encode("ascii")).hexdigest()
    return Path(cfg.anclajes_dir) / f"anclaje_{nombre}.json"


def escribir_archivo(cfg: Configuracion, registro: dict[str, Any]) -> Path:
    ruta = ruta_archivo(cfg, str(registro["merkle_root"]))
    try:
        ruta.parent.mkdir(parents=True, exist_ok=True)
        ruta.write_text(json.dumps(registro, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    except OSError as exc:
        raise AnclajeError(f"No se pudo escribir el archivo de anclaje ({exc.__class__.__name__}).", 500) from exc
    return ruta


def leer_raiz_archivo(ruta: str) -> str | None:
    try:
        datos = json.loads(Path(ruta).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    raiz = datos.get("merkle_root") if isinstance(datos, dict) else None
    return raiz if isinstance(raiz, str) else None

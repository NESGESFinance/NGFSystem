"""Reportes regulatorios de NESGESFinance (Fase 5).

Lógica de construcción de los reportes (sin dependencias HTTP); las rutas viven en ``ngfs.api.rutas_reportes``.

* :func:`reporte_actividad` — actividad operacional en un período.
* :data:`CATALOGO_CUMPLIMIENTO` — estado *declarativo* de los criterios de aceptación (no ejecuta comprobaciones
  en tiempo real; eso corresponde a la Fase 6).
* :func:`exportar_bitacora` — entradas de la bitácora de un período con verificación de la cadena SHA-256.

Las referencias normativas son orientativas (mapeo de diseño, no dictamen jurídico).
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ngfs.auditoria import GENESIS, _campos, calcular_hash, json_canonico
from ngfs.modelos import Documento, EventoAuditoria, Expediente, HistorialTransicion, Usuario, VotacionDecision

FECHA_VERIFICACION = "2026-12-13"
DIAS_POR_DEFECTO = 30


def _ac(id_: str, tipo: str, titulo: str, tests: str, normas: list[str], estado: str = "CUMPLE",
        nota: str = "") -> dict[str, Any]:
    return {"id": id_, "tipo": tipo, "titulo": titulo, "estado": estado, "fecha_ultima_verificacion": FECHA_VERIFICACION,
            "referencia_normativa": normas, "tests": tests, "nota": nota}


CATALOGO_CUMPLIMIENTO: list[dict[str, Any]] = [
    _ac("AC-01", "Funcional", "Creación de expedientes por el Solicitante con código único", "test_ac01_*",
        ["MiCA art. 68 (registro de operaciones)", "ISO27001 A.5.33"]),
    _ac("AC-02", "Funcional", "Recorrido de las 8 etapas con historial", "test_ac02_*",
        ["MiCA art. 68", "ISO27001 A.5.33"]),
    _ac("AC-03", "Funcional", "Rechazo de transiciones no definidas (409)", "test_ac03_*",
        ["ISO27001 A.8.28", "NIST SP 800-53 SI-10"]),
    _ac("AC-04", "Gobernanza", "Decisiones con confirmación humana y justificación", "test_ac04_*",
        ["MiCA art. 68 (gobernanza)", "GDPR art. 22"]),
    _ac("AC-05", "Gobernanza", "Solo Comité decide; segregación de funciones", "test_ac05_*",
        ["ISO27001 A.5.3", "NIST SP 800-53 AC-5"]),
    _ac("AC-06", "Seguridad", "Matriz RBAC rol × etapa × acción sincronizada con docs", "test_ac06_*",
        ["ISO27001 A.5.15", "NIST SP 800-53 AC-3"]),
    _ac("AC-07", "Seguridad", "Visibilidad restringida del Solicitante y borradores", "test_ac07_*",
        ["GDPR art. 5.1.f", "ISO27001 A.8.3"]),
    _ac("AC-08", "Seguridad", "Auditor de solo lectura", "test_ac08_*", ["ISO27001 A.5.15", "NIST SP 800-53 AC-6"]),
    _ac("AC-09", "Seguridad", "Autenticación bcrypt + JWT con expiración y revocación", "test_ac09_*",
        ["ISO27001 A.8.5", "NIST SP 800-63B"]),
    _ac("AC-10", "Seguridad", "Bloqueo temporal tras intentos fallidos", "test_ac10_*",
        ["NIST SP 800-53 AC-7", "ISO27001 A.8.5"]),
    _ac("AC-11", "Integridad", "Bitácora encadenada SHA-256 de cada acción relevante", "test_ac11_*",
        ["MiCA art. 68", "ISO27001 A.8.15", "NIST SP 800-53 AU-9"]),
    _ac("AC-12", "Integridad", "Verificación de la cadena y detección de manipulación", "test_ac12_*",
        ["ISO27001 A.8.15", "NIST SP 800-53 AU-9"]),
    _ac("AC-13", "Integridad", "Bitácora de solo inserción (ORM + triggers BD)", "test_ac13_*, test_pg_bitacora_inmutable",
        ["ISO27001 A.8.15", "NIST SP 800-53 AU-9"], "PARCIAL",
        "Verificado en SQLite; la prueba de triggers en PostgreSQL es opcional y no se ejecutó en este entorno."),
    _ac("AC-14", "Integridad", "Documentos registrados por huella SHA-256 y verificables", "test_ac14_*",
        ["ISO27001 A.8.24", "NIST SP 800-53 SI-7"]),
    _ac("AC-15", "Gobernanza IA", "Adaptador UASI v5 opcional, consultivo y aislado", "test_ac15_*",
        ["GDPR art. 22", "NIST AI RMF 1.0"]),
    _ac("AC-30", "Gobernanza", "Decisiones colegiadas por quórum", "test_ac30_*", ["MiCA art. 68 (gobernanza)",
                                                                                    "ISO27001 A.5.3"]),
    _ac("AC-31", "Integridad", "Votos firmados con HMAC-SHA256 verificables", "test_ac31_*",
        ["ISO27001 A.8.24", "NIST FIPS 198-1"]),
    _ac("AC-32", "Seguridad", "Cifrado Fernet de documentos en reposo", "test_ac32_*",
        ["GDPR art. 32", "ISO27001 A.8.24"]),
    _ac("AC-33", "Seguridad", "JWT RS256 con JWKS público", "test_ac33_*", ["ISO27001 A.8.24", "NIST SP 800-57"]),
    _ac("AC-34", "Cumplimiento", "Reportes regulatorios (actividad, cumplimiento, bitácora) con hash", "test_reportes.py",
        ["MiCA art. 68", "ISO27001 A.5.35", "NIST SP 800-53 AU-6"]),
    _ac("AC-35", "Cumplimiento", "Registro de alertas de brecha con plazo de 72 h", "test_reportes.py",
        ["GDPR art. 33", "ISO27001 A.5.24", "NIST SP 800-61"]),
    _ac("AC-36", "Cumplimiento", "Verificación de cumplimiento en tiempo real", "test_cumplimiento_tiempo_real.py",
        ["ISO27001 A.5.36", "NIST SP 800-53 CA-7"]),
    _ac("AC-37", "Integridad", "Firma múltiple de documentos con HMAC-SHA256", "test_firmas_documento.py",
        ["ISO27001 A.8.24", "NIST FIPS 198-1", "MiCA art. 68"]),
    _ac("AC-38", "Integridad", "Anclaje externo de la bitácora (prueba de concepto)", "test_anclaje_bitacora.py",
        ["ISO27001 A.8.15", "NIST SP 800-53 AU-10"], "PARCIAL",
        "Raíz SHA-256 guardada en BD y archivo JSON local; falta el envío a un tercero o cadena de bloques."),
    _ac("AC-39", "Cumplimiento", "Gestión completa del ciclo de vida de alertas de brecha", "test_alertas_estado.py",
        ["GDPR art. 33.5", "ISO27001 A.5.26", "NIST SP 800-61"]),
]


# --------------------------------------------------------------------------- utilidades
def rango_utc(desde: date | None, hasta: date | None) -> tuple[datetime, datetime]:
    """Convierte [desde, hasta] (fechas inclusivas, UTC) en [inicio, fin) de tipo datetime."""
    hasta = hasta or datetime.now(UTC).date()
    desde = desde or (hasta - timedelta(days=DIAS_POR_DEFECTO))
    if desde > hasta:
        raise ValueError("'desde' no puede ser posterior a 'hasta'.")
    return datetime.combine(desde, time.min, UTC), datetime.combine(hasta + timedelta(days=1), time.min, UTC)


def hash_contenido(reporte: dict[str, Any]) -> str:
    """SHA-256 del JSON canónico del reporte (sin el propio campo ``hash_contenido``)."""
    cuerpo = {k: v for k, v in reporte.items() if k != "hash_contenido"}
    return hashlib.sha256(json_canonico(cuerpo).encode("utf-8")).hexdigest()


def a_csv(filas: list[dict[str, Any]]) -> str:
    salida = io.StringIO()
    columnas: list[str] = []
    for fila in filas:
        columnas.extend(k for k in fila if k not in columnas)
    escritor = csv.DictWriter(salida, fieldnames=columnas or ["vacio"], lineterminator="\n")
    escritor.writeheader()
    for fila in filas:
        escritor.writerow({k: json_canonico(v) if isinstance(v, (dict, list)) else v for k, v in fila.items()})
    return salida.getvalue()


def _contar_por(sesion: Session, columna: Any, *condiciones: Any) -> dict[str, int]:
    consulta = select(columna, func.count()).where(*condiciones).group_by(columna)
    return {str(k): int(n) for k, n in sesion.execute(consulta).all()}


# --------------------------------------------------------------------------- actividad
def reporte_actividad(sesion: Session, inicio: datetime, fin: datetime) -> dict[str, Any]:
    ini_iso, fin_iso = inicio.isoformat(), fin.isoformat()
    en_periodo_ev = (EventoAuditoria.marca_tiempo >= ini_iso, EventoAuditoria.marca_tiempo < fin_iso)
    votaciones = _contar_por(sesion, VotacionDecision.estado_votacion, VotacionDecision.fecha_apertura >= inicio,
                             VotacionDecision.fecha_apertura < fin)
    docs = sesion.execute(
        select(func.count(Documento.id), func.coalesce(func.sum(Documento.tamano_bytes), 0),
               func.count(Documento.id).filter(Documento.cifrado.is_(True)))
        .where(Documento.creado_en >= inicio, Documento.creado_en < fin)
    ).one()
    descargas = sesion.execute(
        select(func.count(EventoAuditoria.id), func.count(func.distinct(EventoAuditoria.entidad_id)))
        .where(EventoAuditoria.accion == "documento_descargado", *en_periodo_ev)
    ).one()
    transiciones = _contar_por(sesion, HistorialTransicion.accion, HistorialTransicion.creado_en >= inicio,
                               HistorialTransicion.creado_en < fin)
    return {
        "tipo": "actividad",
        "periodo": {"desde": inicio.date().isoformat(), "hasta": (fin - timedelta(days=1)).date().isoformat()},
        "generado_en": datetime.now(UTC).isoformat(),
        "expedientes": {
            "por_estado": _contar_por(sesion, Expediente.estado),
            "total": int(sesion.execute(select(func.count(Expediente.id))).scalar_one()),
            "creados_en_periodo": int(sesion.execute(select(func.count(Expediente.id)).where(
                Expediente.creado_en >= inicio, Expediente.creado_en < fin)).scalar_one()),
        },
        "transiciones": {"total": sum(transiciones.values()), "por_accion": transiciones},
        "usuarios": {
            "activos": int(sesion.execute(select(func.count(Usuario.id)).where(Usuario.activo.is_(True))).scalar_one()),
            "con_actividad_en_periodo": int(sesion.execute(
                select(func.count(func.distinct(EventoAuditoria.actor_id)))
                .where(EventoAuditoria.actor_id.is_not(None), *en_periodo_ev)).scalar_one()),
        },
        "votaciones": {
            "total": sum(votaciones.values()),
            **{e: votaciones.get(e, 0) for e in ("ABIERTA", "APROBADA", "RECHAZADA", "EXPIRADA")},
        },
        "documentos": {
            "subidos": int(docs[0]), "bytes_subidos": int(docs[1]), "cifrados": int(docs[2]),
            "verificaciones_hash_en_descarga": int(descargas[0]),
            "documentos_verificados_por_hash": int(descargas[1]),
        },
        "eventos_bitacora_en_periodo": int(sesion.execute(
            select(func.count(EventoAuditoria.id)).where(*en_periodo_ev)).scalar_one()),
    }


def filas_actividad(reporte: dict[str, Any]) -> list[dict[str, Any]]:
    """Aplana el reporte de actividad a filas ``seccion, metrica, valor`` para CSV."""
    filas: list[dict[str, Any]] = []
    for seccion in ("expedientes", "transiciones", "usuarios", "votaciones", "documentos"):
        for metrica, valor in reporte[seccion].items():
            if isinstance(valor, dict):
                filas.extend({"seccion": seccion, "metrica": f"{metrica}.{k}", "valor": v} for k, v in valor.items())
            else:
                filas.append({"seccion": seccion, "metrica": metrica, "valor": valor})
    filas.append({"seccion": "bitacora", "metrica": "eventos_en_periodo", "valor": reporte["eventos_bitacora_en_periodo"]})
    return filas


# --------------------------------------------------------------------------- bitácora
def _afecta_expediente(ev: EventoAuditoria, datos: Any, expediente_id: int) -> bool:
    if ev.entidad_tipo == "expediente" and ev.entidad_id == str(expediente_id):
        return True
    return isinstance(datos, dict) and datos.get("expediente_id") == expediente_id


def exportar_bitacora(sesion: Session, inicio: datetime, fin: datetime,
                      expediente_id: int | None = None) -> dict[str, Any]:
    """Exporta la bitácora del período verificando la cadena SHA-256.

    La continuidad se verifica sobre TODO el tramo de secuencias del período (también cuando se filtra por
    expediente) y se enlaza con el evento inmediatamente anterior al período (o con ``GENESIS``).
    """
    ini_iso, fin_iso = inicio.isoformat(), fin.isoformat()
    limites = sesion.execute(select(func.min(EventoAuditoria.secuencia), func.max(EventoAuditoria.secuencia))
                             .where(EventoAuditoria.marca_tiempo >= ini_iso, EventoAuditoria.marca_tiempo < fin_iso)).one()
    eventos: list[EventoAuditoria] = []
    if limites[0] is not None:
        eventos = list(sesion.execute(select(EventoAuditoria).where(
            EventoAuditoria.secuencia >= limites[0], EventoAuditoria.secuencia <= limites[1])
            .order_by(EventoAuditoria.secuencia)).scalars())
    integra, primer_error, detalle = True, None, "Cadena íntegra en el período."
    anterior: str | None = None
    if eventos:
        primero = eventos[0].secuencia
        previo = sesion.execute(select(EventoAuditoria.hash).where(EventoAuditoria.secuencia == primero - 1)).scalar()
        anterior = GENESIS if primero == 1 else previo
    entradas: list[dict[str, Any]] = []
    esperado = eventos[0].secuencia if eventos else 0
    for ev in eventos:
        motivo = ""
        if ev.secuencia != esperado:
            motivo = f"Secuencia discontinua: se esperaba {esperado}."
        elif anterior is None:
            motivo = "No existe el evento previo al período: no se puede enlazar la cadena."
        elif ev.hash_anterior != anterior:
            motivo = "hash_anterior no coincide con el hash de la entrada previa."
        elif calcular_hash(_campos(ev)) != ev.hash:
            motivo = "El contenido de la entrada fue alterado (hash recalculado no coincide)."
        if motivo and integra:
            integra, primer_error, detalle = False, ev.secuencia, motivo
        anterior, esperado = ev.hash, ev.secuencia + 1
        try:
            datos: Any = json.loads(ev.datos)
        except ValueError:
            datos = ev.datos
        if expediente_id is not None and not _afecta_expediente(ev, datos, expediente_id):
            continue
        entradas.append({"secuencia": ev.secuencia, "marca_tiempo": ev.marca_tiempo, "actor_id": ev.actor_id,
                         "actor": ev.actor, "accion": ev.accion, "entidad_tipo": ev.entidad_tipo,
                         "entidad_id": ev.entidad_id, "datos": datos, "hash_anterior": ev.hash_anterior,
                         "hash": ev.hash, "verificada": not motivo})
    return {
        "tipo": "bitacora",
        "periodo": {"desde": inicio.date().isoformat(), "hasta": (fin - timedelta(days=1)).date().isoformat()},
        "expediente_id": expediente_id,
        "generado_en": datetime.now(UTC).isoformat(),
        "algoritmo": "SHA-256 encadenado (hash_anterior → hash)",
        "eventos_verificados": len(eventos),
        "total_entradas": len(entradas),
        "integridad_verificada": integra,
        "primer_error_secuencia": primer_error,
        "detalle_integridad": detalle,
        "entradas": entradas,
    }

"""Reportes regulatorios, alertas de brecha y análisis UASI v5 orquestado (Fase 5)."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import JSONResponse, Response
from sqlalchemy import select

from ngfs import rbac
from ngfs.api.dependencias import SesionDep, UsuarioDep, cargar_expediente, como_utc, exigir_global, obtener_uasi
from ngfs.auditoria import registrar_evento
from ngfs.esquemas import (
    AlertaBrechaCrear,
    AlertaBrechaSalida,
    AnalisisUASIOrquestado,
    EstadoBrecha,
    EstadoVotacion,
    FormatoReporte,
)
from ngfs.modelos import AlertaBrecha, AnalisisConsultivo, EventoAuditoria, Usuario, VotacionDecision
from ngfs.reportes import (
    CATALOGO_CUMPLIMIENTO,
    a_csv,
    exportar_bitacora,
    filas_actividad,
    hash_contenido,
    rango_utc,
    reporte_actividad,
)
from ngfs.uasi_adaptador import AdaptadorUASI, UASIDesactivado, UASINoDisponible

router = APIRouter(tags=["reportes regulatorios"])
UASIDep = Annotated[AdaptadorUASI, Depends(obtener_uasi)]
FormatoDep = Annotated[FormatoReporte, Query(description="json | csv")]
PLAZO_NOTIFICACION = timedelta(hours=72)


def _rango(desde: date | None, hasta: date | None) -> tuple[datetime, datetime]:
    try:
        return rango_utc(desde, hasta)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc


def _emitir(sesion: SesionDep, usuario: Usuario, reporte: dict[str, Any], formato: FormatoReporte,
            filas: list[dict[str, Any]], parametros: dict[str, Any]) -> Response:
    """Sella el reporte con su SHA-256, lo registra en la bitácora (REPORTE_GENERADO) y lo serializa."""
    reporte["hash_contenido"] = hash_contenido(reporte)
    registrar_evento(sesion, actor=usuario, accion="REPORTE_GENERADO", entidad_tipo="reporte",
                     entidad_id=reporte["tipo"],
                     datos={"tipo": reporte["tipo"], "formato": formato.value, "parametros": parametros,
                            "sha256": reporte["hash_contenido"]})
    sesion.commit()
    cabeceras = {"X-NGFS-Reporte-SHA256": reporte["hash_contenido"]}
    if formato == FormatoReporte.CSV:
        cabeceras["Content-Disposition"] = f'attachment; filename="ngfs_reporte_{reporte["tipo"]}.csv"'
        return Response(content=a_csv(filas), media_type="text/csv; charset=utf-8", headers=cabeceras)
    return JSONResponse(reporte, headers=cabeceras)


@router.get("/reportes/actividad", summary="Reporte de actividad operacional")
def reporte_de_actividad(usuario: UsuarioDep, sesion: SesionDep, desde: date | None = None, hasta: date | None = None,
                         formato: FormatoDep = FormatoReporte.JSON) -> Response:
    exigir_global(usuario, rbac.VER_REPORTES)
    inicio, fin = _rango(desde, hasta)
    reporte = reporte_actividad(sesion, inicio, fin)
    return _emitir(sesion, usuario, reporte, formato, filas_actividad(reporte), reporte["periodo"])


@router.get("/reportes/cumplimiento", summary="Estado declarativo de los criterios de aceptación")
def reporte_de_cumplimiento(usuario: UsuarioDep, sesion: SesionDep, uasi: UASIDep,
                            formato: FormatoDep = FormatoReporte.JSON, resumen_uasi: bool = False) -> Response:
    exigir_global(usuario, rbac.VER_REPORTES)
    criterios = [dict(c) for c in CATALOGO_CUMPLIMIENTO]
    totales = {e: sum(1 for c in criterios if c["estado"] == e) for e in ("CUMPLE", "PARCIAL", "PENDIENTE")}
    reporte: dict[str, Any] = {
        "tipo": "cumplimiento", "generado_en": datetime.now(UTC).isoformat(), "modo": "declarativo",
        "nota": "Estado declarado a partir de la suite de pruebas; la verificación en tiempo real es la Fase 6. "
                "Las referencias normativas son orientativas.",
        "totales": totales, "criterios": criterios,
    }
    if resumen_uasi:  # opcional y consultivo: nunca hace fallar el reporte
        try:
            reporte["resumen_uasi"] = uasi.generar_informe_cumplimiento(criterios)
        except (UASIDesactivado, UASINoDisponible) as exc:
            reporte["resumen_uasi"] = {"disponible": False, "motivo": str(exc)}
    filas = [{**c, "referencia_normativa": "; ".join(c["referencia_normativa"])} for c in criterios]
    return _emitir(sesion, usuario, reporte, formato, filas, {"resumen_uasi": resumen_uasi})


@router.get("/reportes/bitacora", summary="Exportación de la bitácora con verificación de integridad")
def reporte_de_bitacora(usuario: UsuarioDep, sesion: SesionDep, desde: date | None = None, hasta: date | None = None,
                        expediente_id: int | None = None, formato: FormatoDep = FormatoReporte.JSON) -> Response:
    exigir_global(usuario, rbac.VER_REPORTES)
    inicio, fin = _rango(desde, hasta)
    reporte = exportar_bitacora(sesion, inicio, fin, expediente_id)
    parametros = {**reporte["periodo"], "expediente_id": expediente_id,
                  "integridad_verificada": reporte["integridad_verificada"]}
    return _emitir(sesion, usuario, reporte, formato, reporte["entradas"], parametros)


def _salida_alerta(a: AlertaBrecha) -> AlertaBrechaSalida:
    return AlertaBrechaSalida(
        id=a.id, descripcion=a.descripcion, severidad=a.severidad, sistemas_afectados=list(a.sistemas_afectados),
        fecha_deteccion=como_utc(a.fecha_deteccion) or a.fecha_deteccion,
        fecha_notificacion=como_utc(a.fecha_notificacion) or a.fecha_notificacion,
        notificado_por_id=a.notificado_por_id, estado=a.estado, plazo_72h=como_utc(a.plazo_72h) or a.plazo_72h,
        dentro_plazo=a.dentro_plazo, notas_resolucion=a.notas_resolucion,
        fecha_resolucion=como_utc(a.fecha_resolucion),
    )


@router.post("/reportes/alerta-brecha", response_model=AlertaBrechaSalida, status_code=201,
             summary="Registrar una brecha de seguridad (plazo de notificación de 72 h)")
def registrar_alerta_brecha(datos: AlertaBrechaCrear, usuario: UsuarioDep, sesion: SesionDep) -> AlertaBrechaSalida:
    exigir_global(usuario, rbac.REGISTRAR_ALERTA_BRECHA)
    deteccion = como_utc(datos.fecha_deteccion) or datos.fecha_deteccion
    ahora = datetime.now(UTC)
    if deteccion > ahora + timedelta(minutes=5):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "La fecha de detección no puede ser futura.")
    sistemas = [s.strip() for s in datos.sistemas_afectados if s.strip()]
    if not sistemas:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Indique al menos un sistema afectado.")
    plazo = deteccion + PLAZO_NOTIFICACION
    alerta = AlertaBrecha(descripcion=datos.descripcion.strip(), severidad=datos.severidad.value,
                          sistemas_afectados=sistemas, fecha_deteccion=deteccion, fecha_notificacion=ahora,
                          notificado_por_id=usuario.id, estado=EstadoBrecha.REGISTRADA.value, plazo_72h=plazo,
                          dentro_plazo=ahora <= plazo)
    sesion.add(alerta)
    sesion.flush()
    registrar_evento(sesion, actor=usuario, accion="ALERTA_BRECHA_REGISTRADA", entidad_tipo="alerta_brecha",
                     entidad_id=alerta.id,
                     datos={"severidad": alerta.severidad, "sistemas_afectados": sistemas,
                            "fecha_deteccion": deteccion.isoformat(), "plazo_72h": plazo.isoformat(),
                            "dentro_plazo": alerta.dentro_plazo})
    sesion.commit()
    return _salida_alerta(alerta)


@router.get("/reportes/alertas-brechas", response_model=list[AlertaBrechaSalida],
            summary="Listado de alertas de brecha registradas")
def listar_alertas_brechas(usuario: UsuarioDep, sesion: SesionDep) -> list[AlertaBrechaSalida]:
    exigir_global(usuario, rbac.VER_REPORTES)
    alertas = sesion.execute(select(AlertaBrecha).order_by(AlertaBrecha.fecha_notificacion.desc(), AlertaBrecha.id.desc()))
    return [_salida_alerta(a) for a in alertas.scalars()]


# --------------------------------------------------------------------------- análisis UASI v5 orquestado
@router.post("/expedientes/{expediente_id}/analisis-uasi/orquestado", response_model=AnalisisUASIOrquestado,
             status_code=201, tags=["uasi"], summary="Análisis consultivo del expediente vía orquestador UASI v5")
def analisis_uasi_orquestado(expediente_id: int, usuario: UsuarioDep, sesion: SesionDep,
                             uasi: UASIDep) -> AnalisisUASIOrquestado:
    exigir_global(usuario, rbac.ANALISIS_UASI_ORQUESTADO)
    exp = cargar_expediente(sesion, usuario, expediente_id)
    if not uasi.habilitado:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE,
                            "El análisis UASI v5 está desactivado (NGFS_UASI_ENABLED=false).")
    eventos = sesion.execute(
        select(EventoAuditoria).where(EventoAuditoria.entidad_tipo == "expediente",
                                      EventoAuditoria.entidad_id == str(exp.id))
        .order_by(EventoAuditoria.secuencia.desc()).limit(10)).scalars().all()
    votaciones = sesion.execute(select(VotacionDecision).where(
        VotacionDecision.expediente_id == exp.id,
        VotacionDecision.estado_votacion == EstadoVotacion.ABIERTA.value)).scalars().all()
    contexto: dict[str, Any] = {  # sin nombres de usuario ni datos personales del solicitante
        "expediente": {"id": exp.id, "codigo": exp.codigo, "etapa": exp.estado, "version": exp.version},
        "ultimas_entradas_bitacora": [{"secuencia": e.secuencia, "marca_tiempo": e.marca_tiempo, "accion": e.accion,
                                       "datos": json.loads(e.datos)} for e in reversed(eventos)],
        "votaciones_pendientes": [{"id": v.id, "transicion_objetivo": v.transicion_objetivo,
                                   "quorum_requerido": v.quorum_requerido,
                                   "fecha_cierre_previsto": (como_utc(v.fecha_cierre_previsto)
                                                             or v.fecha_cierre_previsto).isoformat()}
                                  for v in votaciones],
    }
    estado_previo, version_previa = exp.estado, exp.version
    try:
        resultado = uasi.analizar_expediente(exp.id, contexto)
    except UASIDesactivado as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc
    except UASINoDisponible as exc:
        sesion.rollback()
        registrar_evento(sesion, actor=usuario, accion="ANALISIS_UASI_SOLICITADO", entidad_tipo="expediente",
                         entidad_id=exp.id, datos={"disponible": False, "motivo": str(exc)})
        sesion.commit()
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    if exp.estado != estado_previo or exp.version != version_previa:  # salvaguarda de aislamiento
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "Violación de aislamiento del adaptador UASI.")
    analisis = AnalisisConsultivo(expediente_id=exp.id, solicitado_por_id=usuario.id, disponible=True,
                                  resultado={"origen": "orquestador_v5", **resultado})
    sesion.add(analisis)
    sesion.flush()
    registrar_evento(sesion, actor=usuario, accion="ANALISIS_UASI_SOLICITADO", entidad_tipo="expediente",
                     entidad_id=exp.id, datos={"analisis_id": analisis.id, "disponible": True, "resultado": resultado})
    sesion.commit()
    return AnalisisUASIOrquestado(analisis_id=analisis.id, expediente_id=exp.id, **resultado)

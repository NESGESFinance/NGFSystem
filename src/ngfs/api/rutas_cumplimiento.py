"""Cumplimiento avanzado (Fase 6): verificación en tiempo real, ciclo de vida de alertas de brecha, firma múltiple
de documentos y anclaje externo de la bitácora."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from ngfs import rbac
from ngfs.anclaje_bitacora import (
    AnclajeError,
    calcular_raiz,
    escribir_archivo,
    generar_anclaje_periodo,
    leer_raiz_archivo,
)
from ngfs.api.dependencias import CfgDep, SesionDep, UsuarioDep, cargar_expediente, como_utc, exigir_global
from ngfs.api.rutas_reportes import _salida_alerta
from ngfs.auditoria import registrar_evento
from ngfs.cumplimiento import verificar_todos
from ngfs.esquemas import (
    AlertaBrechaCambioEstado,
    AlertaBrechaSalida,
    AnclajeCrear,
    AnclajeSalida,
    EstadoBrecha,
    EstadoFirmaDocumento,
    FirmaDocumentoCrear,
    FirmaDocumentoSalida,
    VerificacionAnclaje,
)
from ngfs.firmas_documento import (
    ROLES_DISTINTOS_REQUERIDOS,
    DocumentoNoVerificable,
    calcular_firma,
    contenido_verificado,
    documento_completo,
    verificar_firma,
)
from ngfs.modelos import AlertaBrecha, AnclajeBitacora, Documento, FirmaDocumento, Usuario
from ngfs.reportes import hash_contenido

router = APIRouter(tags=["cumplimiento avanzado"])
LONGITUD_MINIMA_NOTAS = 10
TRANSICIONES_ALERTA: dict[str, frozenset[str]] = {
    EstadoBrecha.REGISTRADA.value: frozenset({EstadoBrecha.EN_INVESTIGACION.value, EstadoBrecha.RESUELTA.value}),
    EstadoBrecha.EN_INVESTIGACION.value: frozenset({EstadoBrecha.RESUELTA.value}),
    EstadoBrecha.RESUELTA.value: frozenset(),  # terminal
}


def _dt(valor: datetime) -> datetime:
    return como_utc(valor) or valor


# --------------------------------------------------------------------------- 6.1 cumplimiento en tiempo real
@router.get("/reportes/cumplimiento-tiempo-real", summary="Verificación programática de los criterios de aceptación")
def cumplimiento_tiempo_real(request: Request, usuario: UsuarioDep, sesion: SesionDep, cfg: CfgDep) -> JSONResponse:
    exigir_global(usuario, rbac.VER_REPORTES)
    # El esquema OpenAPI es la vista pública y estable de las rutas registradas (FastAPI recientes envuelven los
    # routers incluidos en objetos sin atributo ``path`` dentro de ``app.routes``).
    rutas = {str(p) for p in request.app.openapi().get("paths", {})}
    informe = verificar_todos(sesion, cfg, rutas)
    informe["hash_contenido"] = hash_contenido(informe)
    registrar_evento(sesion, actor=usuario, accion="VERIFICACION_CUMPLIMIENTO_TIEMPO_REAL", entidad_tipo="reporte",
                     entidad_id="cumplimiento-tiempo-real",
                     datos={"sha256": informe["hash_contenido"], "cumple": informe["cumple"],
                            "parcial": informe["parcial"], "pendiente": informe["pendiente"],
                            "declarativo": informe["declarativo"]})
    sesion.commit()
    return JSONResponse(informe, headers={"X-NGFS-Reporte-SHA256": informe["hash_contenido"]})


# --------------------------------------------------------------------------- 6.2 ciclo de vida de alertas
@router.patch("/reportes/alertas-brechas/{alerta_id}/estado", response_model=AlertaBrechaSalida,
              summary="Cambiar el estado de una alerta de brecha (RESUELTA es terminal)")
def cambiar_estado_alerta(alerta_id: int, datos: AlertaBrechaCambioEstado, usuario: UsuarioDep,
                          sesion: SesionDep) -> AlertaBrechaSalida:
    exigir_global(usuario, rbac.GESTIONAR_ALERTA_BRECHA)
    alerta = sesion.get(AlertaBrecha, alerta_id)
    if alerta is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Alerta de brecha no encontrada.")
    anterior = alerta.estado
    if datos.estado not in TRANSICIONES_ALERTA.get(anterior, frozenset()):
        detalle = ("La alerta está RESUELTA (estado terminal) y no admite cambios." if anterior == "RESUELTA"
                   else f"Transición no permitida: {anterior} → {datos.estado}.")
        raise HTTPException(status.HTTP_409_CONFLICT, detalle)
    notas = (datos.notas_resolucion or "").strip()
    if datos.estado == EstadoBrecha.RESUELTA.value:
        if len(notas) < LONGITUD_MINIMA_NOTAS:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT,
                                f"Para resolver la alerta, notas_resolucion es obligatoria (≥{LONGITUD_MINIMA_NOTAS} "
                                "caracteres).")
        alerta.notas_resolucion = notas
        alerta.fecha_resolucion = datetime.now(UTC)
    elif notas:
        alerta.notas_resolucion = notas
    alerta.estado = datos.estado
    registrar_evento(sesion, actor=usuario, accion="ALERTA_BRECHA_ACTUALIZADA", entidad_tipo="alerta_brecha",
                     entidad_id=alerta.id,
                     datos={"estado_anterior": anterior, "estado_nuevo": alerta.estado, "notas_resolucion": notas or None,
                            "fecha_resolucion": alerta.fecha_resolucion.isoformat() if alerta.fecha_resolucion else None})
    sesion.commit()
    return _salida_alerta(alerta)


# --------------------------------------------------------------------------- 6.3 firma múltiple de documentos
def _cargar_documento(sesion: SesionDep, usuario: Usuario, documento_id: int) -> Documento:
    doc = sesion.get(Documento, documento_id)
    if doc is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Documento no encontrado.")
    try:
        cargar_expediente(sesion, usuario, doc.expediente_id)
    except HTTPException as exc:  # no revelar documentos de expedientes no visibles
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Documento no encontrado.") from exc
    return doc


def _firmas(sesion: SesionDep, doc: Documento) -> list[FirmaDocumento]:
    consulta = select(FirmaDocumento).where(FirmaDocumento.documento_id == doc.id).order_by(FirmaDocumento.id)
    return list(sesion.execute(consulta).scalars())


def _salida_firma(f: FirmaDocumento, doc: Documento, cfg: CfgDep) -> FirmaDocumentoSalida:
    return FirmaDocumentoSalida(id=f.id, documento_id=f.documento_id, firmante_id=f.firmante_id,
                                rol_firmante=f.rol_firmante, timestamp_firma=_dt(f.timestamp_firma),
                                firma_hmac=f.firma_hmac, comentario=f.comentario, verified=verificar_firma(f, doc, cfg))


@router.post("/documentos/{documento_id}/firmar", response_model=FirmaDocumentoSalida, status_code=201,
             tags=["documentos"], summary="Firmar un documento (HMAC-SHA256 sobre su huella verificada)")
def firmar_documento(documento_id: int, usuario: UsuarioDep, sesion: SesionDep, cfg: CfgDep,
                     datos: FirmaDocumentoCrear | None = None) -> FirmaDocumentoSalida:
    exigir_global(usuario, rbac.FIRMAR_DOCUMENTO)
    doc = _cargar_documento(sesion, usuario, documento_id)
    ya = select(FirmaDocumento.id).where(FirmaDocumento.documento_id == doc.id, FirmaDocumento.firmante_id == usuario.id)
    if sesion.execute(ya).first() is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Ya firmó este documento.")
    try:
        contenido_verificado(doc, cfg)
    except DocumentoNoVerificable as exc:
        raise HTTPException(exc.codigo, str(exc)) from exc
    marca = datetime.now(UTC)
    comentario: str | None = None
    if datos is not None and datos.comentario:
        comentario = datos.comentario.strip() or None
    firma = FirmaDocumento(documento_id=doc.id, firmante_id=usuario.id, rol_firmante=usuario.rol, timestamp_firma=marca,
                           firma_hmac=calcular_firma(doc.id, usuario.id, doc.sha256, marca, cfg), comentario=comentario)
    sesion.add(firma)
    try:
        sesion.flush()
    except IntegrityError as exc:  # UNIQUE (documento_id, firmante_id) ante firmas simultáneas
        sesion.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Ya firmó este documento.") from exc
    registrar_evento(sesion, actor=usuario, accion="DOCUMENTO_FIRMADO", entidad_tipo="documento", entidad_id=doc.id,
                     datos={"expediente_id": doc.expediente_id, "firmante_id": usuario.id, "rol_firmante": usuario.rol,
                            "sha256": doc.sha256, "firma_hmac": firma.firma_hmac})
    sesion.commit()
    return _salida_firma(firma, doc, cfg)


@router.get("/documentos/{documento_id}/firmas", response_model=list[FirmaDocumentoSalida], tags=["documentos"])
def listar_firmas(documento_id: int, usuario: UsuarioDep, sesion: SesionDep, cfg: CfgDep) -> list[FirmaDocumentoSalida]:
    doc = _cargar_documento(sesion, usuario, documento_id)
    return [_salida_firma(f, doc, cfg) for f in _firmas(sesion, doc)]


@router.get("/documentos/{documento_id}/estado-firma", response_model=EstadoFirmaDocumento, tags=["documentos"])
def estado_firma(documento_id: int, usuario: UsuarioDep, sesion: SesionDep, cfg: CfgDep) -> EstadoFirmaDocumento:
    doc = _cargar_documento(sesion, usuario, documento_id)
    salidas = [_salida_firma(f, doc, cfg) for f in _firmas(sesion, doc)]
    roles_validos = {s.rol_firmante for s in salidas if s.verified}
    return EstadoFirmaDocumento(
        documento_id=doc.id, sha256=doc.sha256, total_firmas=len(salidas),
        firmas_validas=sum(1 for s in salidas if s.verified), roles_firmantes=sorted(roles_validos),
        firmantes=[{"firmante_id": s.firmante_id, "rol_firmante": s.rol_firmante,
                    "timestamp_firma": s.timestamp_firma.isoformat(), "verified": s.verified} for s in salidas],
        completo=documento_completo(roles_validos), firmas_requeridas_roles_distintos=ROLES_DISTINTOS_REQUERIDOS,
    )


# --------------------------------------------------------------------------- 6.4 anclaje de bitácora
def _salida_anclaje(a: AnclajeBitacora) -> AnclajeSalida:
    return AnclajeSalida(id=a.id, periodo_desde=_dt(a.periodo_desde), periodo_hasta=_dt(a.periodo_hasta),
                         num_entradas=a.num_entradas, merkle_root=a.merkle_root,
                         timestamp_anclaje=_dt(a.timestamp_anclaje), generado_por_id=a.generado_por_id,
                         archivo_json=a.archivo_json)


@router.post("/reportes/anclaje-bitacora", response_model=AnclajeSalida, status_code=201,
             summary="Anclar un tramo de la bitácora (raíz SHA-256 + archivo JSON)")
def crear_anclaje(datos: AnclajeCrear, usuario: UsuarioDep, sesion: SesionDep, cfg: CfgDep) -> AnclajeSalida:
    exigir_global(usuario, rbac.ANCLAR_BITACORA)
    try:
        registro = generar_anclaje_periodo(datos.desde, datos.hasta, sesion, firmado_por=usuario.usuario, cfg=cfg)
    except AnclajeError as exc:
        raise HTTPException(exc.codigo, str(exc)) from exc
    previo = sesion.execute(select(AnclajeBitacora.id).where(
        AnclajeBitacora.merkle_root == registro["merkle_root"])).scalar_one_or_none()
    if previo is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, f"Ese tramo ya está anclado con la misma raíz (anclaje #{previo}).")
    try:
        ruta = escribir_archivo(cfg, registro)
    except AnclajeError as exc:
        raise HTTPException(exc.codigo, str(exc)) from exc
    anclaje = AnclajeBitacora(periodo_desde=datetime.fromisoformat(registro["periodo_desde"]),
                              periodo_hasta=datetime.fromisoformat(registro["periodo_hasta"]),
                              num_entradas=registro["num_entradas"], merkle_root=registro["merkle_root"],
                              timestamp_anclaje=datetime.fromisoformat(registro["timestamp_anclaje"]),
                              generado_por_id=usuario.id, archivo_json=str(ruta))
    sesion.add(anclaje)
    sesion.flush()
    registrar_evento(sesion, actor=usuario, accion="ANCLAJE_BITACORA_GENERADO", entidad_tipo="anclaje_bitacora",
                     entidad_id=anclaje.id,
                     datos={"merkle_root": anclaje.merkle_root, "num_entradas": anclaje.num_entradas,
                            "periodo_desde": registro["periodo_desde"], "periodo_hasta": registro["periodo_hasta"],
                            "archivo_json": str(ruta)})
    sesion.commit()
    return _salida_anclaje(anclaje)


@router.get("/reportes/anclajes", response_model=list[AnclajeSalida])
def listar_anclajes(usuario: UsuarioDep, sesion: SesionDep) -> list[AnclajeSalida]:
    exigir_global(usuario, rbac.ANCLAR_BITACORA)
    anclajes = sesion.execute(select(AnclajeBitacora).order_by(AnclajeBitacora.id.desc())).scalars()
    return [_salida_anclaje(a) for a in anclajes]


@router.get("/reportes/anclajes/{anclaje_id}/verificar", response_model=VerificacionAnclaje)
def verificar_anclaje(anclaje_id: int, usuario: UsuarioDep, sesion: SesionDep) -> VerificacionAnclaje:
    exigir_global(usuario, rbac.ANCLAR_BITACORA)
    anclaje = sesion.get(AnclajeBitacora, anclaje_id)
    if anclaje is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Anclaje no encontrado.")
    calculo = calcular_raiz(sesion, _dt(anclaje.periodo_desde), _dt(anclaje.periodo_hasta))
    detalle: list[str] = []
    if calculo.merkle_root != anclaje.merkle_root:
        detalle.append("La raíz recalculada no coincide con la almacenada.")
    if calculo.num_entradas != anclaje.num_entradas:
        detalle.append(f"Número de entradas distinto: {calculo.num_entradas} ahora frente a {anclaje.num_entradas} "
                       "al anclar.")
    if calculo.entradas_alteradas:
        detalle.append(f"Entradas cuyo contenido ya no coincide con su hash: {calculo.entradas_alteradas[:20]}.")
    archivo_ok = leer_raiz_archivo(anclaje.archivo_json) == anclaje.merkle_root
    if not archivo_ok:
        detalle.append("El archivo JSON de anclaje no existe o su merkle_root no coincide.")
    return VerificacionAnclaje(
        anclaje_id=anclaje.id, valido=not detalle, merkle_root_calculado=calculo.merkle_root,
        merkle_root_almacenado=anclaje.merkle_root, num_entradas_calculado=calculo.num_entradas,
        num_entradas_almacenado=anclaje.num_entradas, archivo_json_coincide=archivo_ok, discrepancias=len(detalle),
        detalle=detalle or ["Anclaje válido: la bitácora del período no ha cambiado."],
    )

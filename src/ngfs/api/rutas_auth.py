"""Autenticación (login JWT) y gestión de usuarios."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Response, status
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel
from sqlalchemy import delete, select

from ngfs import mfa, rbac
from ngfs.api.dependencias import (
    CfgDep,
    ClaimsDep,
    SesionDep,
    UsuarioDep,
    UsuarioMfaPendienteDep,
    como_utc,
    exigir_global,
)
from ngfs.auditoria import registrar_evento
from ngfs.crypto.claves_jwt import jwks
from ngfs.crypto.documentos import DocumentoCifradoError
from ngfs.esquemas import MfaCodigo, MfaEstadoSalida, MfaSetupSalida, Token, UsuarioCrear, UsuarioSalida
from ngfs.estados import Rol
from ngfs.modelos import TokenRevocado, Usuario
from ngfs.seguridad import (
    PasswordDebil,
    TokenEmitido,
    emitir_token,
    hashear_password,
    validar_password,
    verificar_password,
)

router = APIRouter()

# Hash ficticio para igualar el tiempo de respuesta cuando el usuario no existe.
_HASH_FICTICIO = hashear_password("ngfs-hash-ficticio-0000")


@router.post("/auth/login", response_model=Token, tags=["autenticación"])
def login(form: Annotated[OAuth2PasswordRequestForm, Depends()], sesion: SesionDep, cfg: CfgDep) -> Token:
    credenciales_invalidas = HTTPException(
        status.HTTP_401_UNAUTHORIZED, "Usuario o contraseña incorrectos.", headers={"WWW-Authenticate": "Bearer"}
    )
    usuario = sesion.execute(select(Usuario).where(Usuario.usuario == form.username)).scalar_one_or_none()
    if usuario is None:
        verificar_password(form.password, _HASH_FICTICIO)
        raise credenciales_invalidas
    ahora = datetime.now(UTC)
    bloqueo = como_utc(usuario.bloqueado_hasta)
    if bloqueo and bloqueo > ahora:
        raise HTTPException(status.HTTP_423_LOCKED, "Cuenta bloqueada temporalmente por intentos fallidos.")
    if not usuario.activo or not verificar_password(form.password, usuario.password_hash):
        usuario.intentos_fallidos += 1
        datos: dict[str, object] = {"intentos": usuario.intentos_fallidos}
        if usuario.intentos_fallidos >= cfg.max_intentos_login:
            usuario.bloqueado_hasta = ahora + timedelta(minutes=cfg.minutos_bloqueo)
            usuario.intentos_fallidos = 0
            datos["bloqueado_hasta"] = usuario.bloqueado_hasta.isoformat()
        registrar_evento(sesion, actor=usuario, accion="login_fallido", entidad_tipo="usuario",
                         entidad_id=usuario.id, datos=datos)
        sesion.commit()
        raise credenciales_invalidas
    usuario.intentos_fallidos = 0
    usuario.bloqueado_hasta = None
    if usuario.mfa_activo:
        # Primer factor correcto: token de corta duración que solo sirve para POST /auth/mfa/verificar.
        registrar_evento(sesion, actor=usuario, accion="login", entidad_tipo="usuario", entidad_id=usuario.id,
                         datos={"mfa_pendiente": True})
        sesion.commit()
        pendiente = emitir_token(cfg, usuario_id=usuario.id, usuario=usuario.usuario, rol=usuario.rol,
                                 extra={"mfa_pendiente": True}, minutos=cfg.mfa_minutos_token_pendiente)
        return _a_token(pendiente, ahora, mfa_pendiente=True)
    registrar_evento(sesion, actor=usuario, accion="login", entidad_tipo="usuario", entidad_id=usuario.id)
    sesion.commit()
    return _a_token(emitir_token(cfg, usuario_id=usuario.id, usuario=usuario.usuario, rol=usuario.rol), ahora)


def _a_token(emitido: TokenEmitido, ahora: datetime, *, mfa_pendiente: bool = False) -> Token:
    minutos = max(1, math.ceil((emitido.expira_en - ahora).total_seconds() / 60))
    return Token(access_token=emitido.token, expira_en_minutos=minutos, renovable_hasta=emitido.sesion_hasta,
                 mfa_pendiente=mfa_pendiente)


def _revocar(sesion: SesionDep, claims: dict[str, Any], usuario: Usuario) -> None:
    ahora = datetime.now(UTC)
    # Limpieza: los tokens ya caducados no necesitan seguir en la lista de revocados.
    sesion.execute(delete(TokenRevocado).where(TokenRevocado.expira_en < ahora))
    sesion.add(TokenRevocado(jti=str(claims["jti"]), usuario_id=usuario.id,
                             expira_en=datetime.fromtimestamp(int(claims["exp"]), UTC)))


@router.get("/auth/jwks", tags=["autenticación"])
def obtener_jwks(cfg: CfgDep) -> dict[str, list[dict[str, str]]]:
    """JSON Web Key Set con la clave pública RS256 para verificación externa (vacío si se usa HS256)."""
    return jwks(cfg)


@router.get("/auth/yo", response_model=UsuarioSalida, tags=["autenticación"])
def yo(usuario: UsuarioDep) -> Usuario:
    return usuario


@router.post("/auth/logout", status_code=204, tags=["autenticación"])
def logout(usuario: UsuarioDep, claims: ClaimsDep, sesion: SesionDep) -> Response:
    """Revoca el token actual: deja de ser válido de inmediato aunque no haya caducado."""
    _revocar(sesion, claims, usuario)
    registrar_evento(sesion, actor=usuario, accion="logout", entidad_tipo="usuario", entidad_id=usuario.id)
    sesion.commit()
    return Response(status_code=204)


@router.post("/auth/renovar", response_model=Token, tags=["autenticación"])
def renovar(usuario: UsuarioDep, claims: ClaimsDep, sesion: SesionDep, cfg: CfgDep) -> Token:
    """Rota el token: emite uno nuevo y revoca el actual. La sesión no supera ``jwt_horas_sesion_maxima``."""
    ahora = datetime.now(UTC)
    inicio = datetime.fromtimestamp(int(claims["ses"]), UTC)
    if inicio + timedelta(hours=cfg.jwt_horas_sesion_maxima) <= ahora:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "La sesión alcanzó su duración máxima; inicie sesión de nuevo.",
                            headers={"WWW-Authenticate": "Bearer"})
    _revocar(sesion, claims, usuario)
    extra = {"mfa_verificado": True} if claims.get("mfa_verificado") is True else None
    nuevo = emitir_token(cfg, usuario_id=usuario.id, usuario=usuario.usuario, rol=usuario.rol, inicio_sesion=inicio,
                         extra=extra)
    registrar_evento(sesion, actor=usuario, accion="token_renovado", entidad_tipo="usuario", entidad_id=usuario.id)
    sesion.commit()
    return _a_token(nuevo, ahora)


# --------------------------------------------------------------------------- MFA / TOTP (Fase 7)
def _secreto_mfa(usuario: Usuario, cfg: CfgDep) -> str:
    if not usuario.mfa_secreto:
        raise HTTPException(status.HTTP_409_CONFLICT, "No hay secreto MFA: ejecute antes POST /auth/mfa/setup.")
    try:
        return mfa.recuperar_secreto(usuario.mfa_secreto, cfg)
    except DocumentoCifradoError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE,
                            "No se puede descifrar el secreto MFA (revise NGFS_DOC_ENCRYPTION_KEY).") from exc


def _estado_mfa(usuario: Usuario, aviso: str = "") -> MfaEstadoSalida:
    return MfaEstadoSalida(usuario_id=usuario.id, mfa_activo=usuario.mfa_activo,
                           mfa_fecha_activacion=como_utc(usuario.mfa_fecha_activacion), aviso=aviso)


@router.post("/auth/mfa/setup", response_model=MfaSetupSalida, tags=["autenticación"],
             summary="Generar el secreto TOTP y su código QR (MFA aún inactivo)")
def mfa_setup(usuario: UsuarioDep, sesion: SesionDep, cfg: CfgDep) -> MfaSetupSalida:
    if usuario.mfa_activo:
        raise HTTPException(status.HTTP_409_CONFLICT, "MFA ya está activo; desactívelo antes de reconfigurarlo.")
    secreto = mfa.generar_secreto()
    uri = mfa.uri_otpauth(secreto, usuario.usuario, cfg.mfa_emisor)
    usuario.mfa_secreto = mfa.proteger_secreto(secreto, cfg)
    registrar_evento(sesion, actor=usuario, accion="MFA_CONFIGURADO", entidad_tipo="usuario", entidad_id=usuario.id,
                     datos={"secreto_cifrado": usuario.mfa_secreto.startswith(mfa.PREFIJO_CIFRADO)})
    sesion.commit()
    aviso = ("Escanee el QR con su app de autenticación y confirme con POST /auth/mfa/activar. El secreto solo se "
             "muestra ahora.")
    if not cfg.doc_encryption_key:
        aviso += " Atención: sin NGFS_DOC_ENCRYPTION_KEY el secreto se guarda sin cifrar."
    return MfaSetupSalida(secreto=secreto, uri_otpauth=uri, qr_png_base64=mfa.qr_png_base64(uri),
                          emisor=cfg.mfa_emisor, aviso=aviso)


@router.post("/auth/mfa/activar", response_model=MfaEstadoSalida, tags=["autenticación"],
             summary="Activar MFA confirmando un código TOTP")
def mfa_activar(datos: MfaCodigo, usuario: UsuarioDep, sesion: SesionDep, cfg: CfgDep) -> MfaEstadoSalida:
    if usuario.mfa_activo:
        raise HTTPException(status.HTTP_409_CONFLICT, "MFA ya está activo.")
    secreto = _secreto_mfa(usuario, cfg)
    if not mfa.verificar_codigo(secreto, datos.codigo):
        registrar_evento(sesion, actor=usuario, accion="MFA_FALLIDO", entidad_tipo="usuario", entidad_id=usuario.id,
                         datos={"fase": "activacion"})
        sesion.commit()
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Código TOTP incorrecto.")
    usuario.mfa_activo = True
    usuario.mfa_fecha_activacion = datetime.now(UTC)
    registrar_evento(sesion, actor=usuario, accion="MFA_ACTIVADO", entidad_tipo="usuario", entidad_id=usuario.id)
    sesion.commit()
    return _estado_mfa(usuario, "MFA activo. Los tokens actuales dejan de valer: inicie sesión de nuevo y verifique el "
                                "código en POST /auth/mfa/verificar.")


@router.post("/auth/mfa/verificar", response_model=Token, tags=["autenticación"],
             summary="Segundo factor: canjea el token mfa_pendiente por uno con mfa_verificado")
def mfa_verificar(datos: MfaCodigo, usuario: UsuarioMfaPendienteDep, claims: ClaimsDep, sesion: SesionDep,
                  cfg: CfgDep) -> Token:
    ahora = datetime.now(UTC)
    bloqueo = como_utc(usuario.bloqueado_hasta)
    if bloqueo and bloqueo > ahora:
        raise HTTPException(status.HTTP_423_LOCKED, "Cuenta bloqueada temporalmente por intentos fallidos.")
    if not usuario.mfa_activo:
        raise HTTPException(status.HTTP_409_CONFLICT, "La cuenta no tiene MFA activo; inicie sesión de nuevo.")
    secreto = _secreto_mfa(usuario, cfg)
    if not mfa.verificar_codigo(secreto, datos.codigo):
        usuario.intentos_fallidos += 1
        registro: dict[str, object] = {"fase": "inicio_sesion", "intentos": usuario.intentos_fallidos}
        if usuario.intentos_fallidos >= cfg.max_intentos_login:  # mismo bloqueo que la contraseña
            usuario.bloqueado_hasta = ahora + timedelta(minutes=cfg.minutos_bloqueo)
            usuario.intentos_fallidos = 0
            registro["bloqueado_hasta"] = usuario.bloqueado_hasta.isoformat()
            _revocar(sesion, claims, usuario)
        registrar_evento(sesion, actor=usuario, accion="MFA_FALLIDO", entidad_tipo="usuario", entidad_id=usuario.id,
                         datos=registro)
        sesion.commit()
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Código TOTP incorrecto.",
                            headers={"WWW-Authenticate": "Bearer"})
    usuario.intentos_fallidos = 0
    _revocar(sesion, claims, usuario)  # el token mfa_pendiente es de un solo uso
    inicio = datetime.fromtimestamp(int(claims["ses"]), UTC)
    nuevo = emitir_token(cfg, usuario_id=usuario.id, usuario=usuario.usuario, rol=usuario.rol, inicio_sesion=inicio,
                         extra={"mfa_verificado": True})
    registrar_evento(sesion, actor=usuario, accion="MFA_VERIFICADO", entidad_tipo="usuario", entidad_id=usuario.id)
    sesion.commit()
    return _a_token(nuevo, ahora)


@router.delete("/auth/mfa/desactivar", response_model=MfaEstadoSalida, tags=["autenticación"],
               summary="Desactivar MFA (el propio usuario o un administrador para cualquier usuario)")
def mfa_desactivar(usuario: UsuarioDep, sesion: SesionDep, usuario_id: int | None = None) -> MfaEstadoSalida:
    objetivo = usuario
    if usuario_id is not None and usuario_id != usuario.id:
        exigir_global(usuario, rbac.GESTIONAR_USUARIOS)
        encontrado = sesion.get(Usuario, usuario_id)
        if encontrado is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Usuario no encontrado.")
        objetivo = encontrado
    if not objetivo.mfa_activo and not objetivo.mfa_secreto:
        raise HTTPException(status.HTTP_409_CONFLICT, "El usuario no tiene MFA configurado.")
    estaba_activo = objetivo.mfa_activo
    objetivo.mfa_activo = False
    objetivo.mfa_secreto = None
    objetivo.mfa_fecha_activacion = None
    registrar_evento(sesion, actor=usuario, accion="MFA_DESACTIVADO", entidad_tipo="usuario", entidad_id=objetivo.id,
                     datos={"usuario_objetivo": objetivo.usuario, "por_administrador": objetivo.id != usuario.id,
                            "estaba_activo": estaba_activo})
    sesion.commit()
    return _estado_mfa(objetivo)


def crear_usuario(sesion: SesionDep, datos: UsuarioCrear, longitud_minima: int, actor: Usuario | None) -> Usuario:
    """Lógica compartida por la API y el script de administración."""
    try:
        validar_password(datos.password, longitud_minima)
    except PasswordDebil as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    if sesion.execute(select(Usuario).where(Usuario.usuario == datos.usuario)).scalar_one_or_none():
        raise HTTPException(status.HTTP_409_CONFLICT, "El nombre de usuario ya existe.")
    nuevo = Usuario(usuario=datos.usuario, nombre=datos.nombre, password_hash=hashear_password(datos.password),
                    rol=datos.rol.value)
    sesion.add(nuevo)
    sesion.flush()
    registrar_evento(sesion, actor=actor, accion="usuario_creado", entidad_tipo="usuario", entidad_id=nuevo.id,
                     datos={"usuario": nuevo.usuario, "rol": nuevo.rol})
    sesion.commit()
    return nuevo


@router.post("/usuarios", response_model=UsuarioSalida, status_code=201, tags=["usuarios"])
def alta_usuario(datos: UsuarioCrear, usuario: UsuarioDep, sesion: SesionDep, cfg: CfgDep) -> Usuario:
    exigir_global(usuario, rbac.GESTIONAR_USUARIOS)
    return crear_usuario(sesion, datos, cfg.longitud_minima_password, usuario)


@router.get("/usuarios", response_model=list[UsuarioSalida], tags=["usuarios"])
def listar_usuarios(usuario: UsuarioDep, sesion: SesionDep) -> list[Usuario]:
    exigir_global(usuario, rbac.GESTIONAR_USUARIOS)
    return list(sesion.execute(select(Usuario).order_by(Usuario.id)).scalars())


class UsuarioActualizar(BaseModel):
    rol: Rol | None = None
    activo: bool | None = None


@router.patch("/usuarios/{usuario_id}", response_model=UsuarioSalida, tags=["usuarios"])
def actualizar_usuario(usuario_id: int, datos: UsuarioActualizar, usuario: UsuarioDep, sesion: SesionDep) -> Usuario:
    exigir_global(usuario, rbac.GESTIONAR_USUARIOS)
    objetivo = sesion.get(Usuario, usuario_id)
    if objetivo is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Usuario no encontrado.")
    if objetivo.id == usuario.id:
        raise HTTPException(status.HTTP_409_CONFLICT, "Un administrador no puede modificar su propio rol o estado.")
    cambios: dict[str, dict[str, object]] = {}
    if datos.rol is not None and datos.rol.value != objetivo.rol:
        cambios["rol"] = {"antes": objetivo.rol, "despues": datos.rol.value}
        objetivo.rol = datos.rol.value
    if datos.activo is not None and datos.activo != objetivo.activo:
        cambios["activo"] = {"antes": objetivo.activo, "despues": datos.activo}
        objetivo.activo = datos.activo
    if cambios:
        registrar_evento(sesion, actor=usuario, accion="usuario_actualizado", entidad_tipo="usuario",
                         entidad_id=objetivo.id, datos=cambios)
    sesion.commit()
    return objetivo

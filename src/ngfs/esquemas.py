"""Esquemas Pydantic de entrada/salida de la API."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from ngfs.estados import Rol


class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"  # noqa: S105 - tipo de token OAuth2, no es un secreto
    expira_en_minutos: int
    renovable_hasta: datetime | None = Field(
        default=None, description="Límite absoluto de la sesión: después hay que volver a iniciar sesión.",
    )
    mfa_pendiente: bool = Field(
        default=False, description="true si la cuenta tiene MFA: el token solo sirve para POST /auth/mfa/verificar.",
    )


class UsuarioCrear(BaseModel):
    usuario: str = Field(pattern=r"^[A-Za-z0-9_.@\-]{3,64}$")
    nombre: str = Field(default="", max_length=200)
    password: str = Field(min_length=8, max_length=128)
    rol: Rol


class UsuarioSalida(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    usuario: str
    nombre: str
    rol: str
    activo: bool
    mfa_activo: bool = False


class ExpedienteCrear(BaseModel):
    titulo: str = Field(min_length=3, max_length=200)
    descripcion: str = Field(default="", max_length=10_000)
    monto_solicitado: Decimal | None = Field(default=None, ge=0, max_digits=20, decimal_places=2)
    moneda: str = Field(default="USD", pattern=r"^[A-Z]{3,8}$")


class ExpedienteEditar(BaseModel):
    titulo: str | None = Field(default=None, min_length=3, max_length=200)
    descripcion: str | None = Field(default=None, max_length=10_000)
    monto_solicitado: Decimal | None = Field(default=None, ge=0, max_digits=20, decimal_places=2)
    moneda: str | None = Field(default=None, pattern=r"^[A-Z]{3,8}$")
    version_esperada: int | None = Field(
        default=None, ge=1, description="Concurrencia optimista: si se indica y no coincide con la versión actual → 409.",
    )


class ExpedienteSalida(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    codigo: str
    titulo: str
    descripcion: str
    monto_solicitado: Decimal | None
    moneda: str
    estado: str
    etapa: int
    etapa_nombre: str
    solicitante_id: int
    creado_en: datetime
    actualizado_en: datetime
    version: int


class SolicitudTransicion(BaseModel):
    accion: str = Field(min_length=1, max_length=64)
    justificacion: str = Field(default="", max_length=5_000)
    confirmacion_humana: bool = Field(
        default=False,
        description="Obligatorio en transiciones de decisión: confirma que una persona revisó y decide.",
    )
    version_esperada: int | None = Field(
        default=None, ge=1, description="Concurrencia optimista: si se indica y no coincide con la versión actual → 409.",
    )


class TransicionDisponible(BaseModel):
    accion: str
    hacia: str
    decision_humana: bool
    requiere_justificacion: bool
    descripcion: str


class HistorialSalida(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    accion: str
    desde: str
    hacia: str
    actor_id: int
    justificacion: str
    decision_humana: bool
    creado_en: datetime


class DocumentoSalida(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    expediente_id: int
    nombre: str
    tipo_mime: str
    tamano_bytes: int
    sha256: str
    subido_por_id: int
    etapa: str
    creado_en: datetime
    cifrado: bool = False


class VerificacionDocumento(BaseModel):
    documento_id: int
    coincide: bool
    sha256_registrado: str
    sha256_recibido: str


class EventoSalida(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    secuencia: int
    marca_tiempo: str
    actor_id: int | None
    actor: str
    accion: str
    entidad_tipo: str
    entidad_id: str
    datos: str
    hash_anterior: str
    hash: str


class VerificacionCadena(BaseModel):
    integra: bool
    eventos_verificados: int
    primer_error_secuencia: int | None
    detalle: str


class AnalisisSalida(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    expediente_id: int
    solicitado_por_id: int
    disponible: bool
    resultado: dict[str, Any]
    creado_en: datetime


# --------------------------------------------------------------------------- decisiones colegiadas (Fase 4)
class EstadoVotacion(StrEnum):
    ABIERTA = "ABIERTA"
    APROBADA = "APROBADA"
    RECHAZADA = "RECHAZADA"
    EXPIRADA = "EXPIRADA"


class DecisionVoto(StrEnum):
    FAVOR = "FAVOR"
    CONTRA = "CONTRA"
    ABSTENCION = "ABSTENCION"


class VotacionCrear(BaseModel):
    transicion_objetivo: str = Field(min_length=1, max_length=64, description="Acción de decisión: aprobar | rechazar")
    quorum_requerido: int = Field(default=2, ge=2, le=50, description="Votos FAVOR necesarios para ejecutar la transición")
    duracion_horas: int = Field(default=72, ge=1, le=720, description="Plazo hasta fecha_cierre_previsto")


class VotoEmitir(BaseModel):
    decision: DecisionVoto
    justificacion: str = Field(min_length=10, max_length=5_000)
    confirmacion_humana: bool = Field(default=False, description="Obligatorio: confirma que una persona emite el voto.")


class VotacionCerrar(BaseModel):
    justificacion: str = Field(min_length=10, max_length=5_000)


class VotoSalida(BaseModel):
    id: int
    votante_id: int
    decision: str
    justificacion: str
    timestamp_voto: datetime
    firma_voto: str | None
    verified: bool = Field(description="True si la firma HMAC-SHA256 del voto es válida con la clave actual")


class ConteoVotos(BaseModel):
    favor: int
    contra: int
    abstencion: int


class VotacionSalida(BaseModel):
    id: int
    expediente_id: int
    transicion_objetivo: str
    iniciador_id: int
    estado_votacion: str
    quorum_requerido: int
    fecha_apertura: datetime
    fecha_cierre_previsto: datetime
    fecha_cierre_real: datetime | None
    justificacion_cierre: str | None
    conteo: ConteoVotos
    votos: list[VotoSalida]


# --------------------------------------------------------------------------- reportes y alertas de brecha (Fase 5)
class FormatoReporte(StrEnum):
    JSON = "json"
    CSV = "csv"


class SeveridadBrecha(StrEnum):
    BAJA = "BAJA"
    MEDIA = "MEDIA"
    ALTA = "ALTA"
    CRITICA = "CRITICA"


class EstadoBrecha(StrEnum):
    REGISTRADA = "REGISTRADA"
    EN_INVESTIGACION = "EN_INVESTIGACION"
    RESUELTA = "RESUELTA"


class AlertaBrechaCrear(BaseModel):
    descripcion: str = Field(min_length=20, max_length=10_000)
    severidad: SeveridadBrecha
    sistemas_afectados: list[str] = Field(min_length=1, max_length=100)
    fecha_deteccion: datetime = Field(description="Momento de detección (ISO 8601; sin zona se asume UTC)")


class AlertaBrechaSalida(BaseModel):
    id: int
    descripcion: str
    severidad: str
    sistemas_afectados: list[str]
    fecha_deteccion: datetime
    fecha_notificacion: datetime
    notificado_por_id: int
    estado: str
    plazo_72h: datetime
    dentro_plazo: bool
    notas_resolucion: str | None = None
    fecha_resolucion: datetime | None = None


class AnalisisUASIOrquestado(BaseModel):
    analisis_id: int
    expediente_id: int
    analisis: str
    recomendaciones: list[str]
    riesgos: list[str]
    requiere_atencion: bool
    caracter: str
    aviso: str


# --------------------------------------------------------------------------- cumplimiento avanzado (Fase 6)
class AlertaBrechaCambioEstado(BaseModel):
    estado: Literal["EN_INVESTIGACION", "RESUELTA"]
    notas_resolucion: str | None = Field(default=None, max_length=10_000,
                                         description="Obligatorias (≥10 caracteres) al pasar a RESUELTA")


class FirmaDocumentoCrear(BaseModel):
    comentario: str | None = Field(default=None, max_length=2_000)


class FirmaDocumentoSalida(BaseModel):
    id: int
    documento_id: int
    firmante_id: int
    rol_firmante: str
    timestamp_firma: datetime
    firma_hmac: str
    comentario: str | None
    verified: bool = Field(description="True si la HMAC coincide con el documento y la clave actuales")


class EstadoFirmaDocumento(BaseModel):
    documento_id: int
    sha256: str
    total_firmas: int
    firmas_validas: int
    roles_firmantes: list[str]
    firmantes: list[dict[str, Any]]
    completo: bool = Field(description="Al menos 2 firmas válidas de roles distintos")
    firmas_requeridas_roles_distintos: int = 2


class AnclajeCrear(BaseModel):
    desde: datetime
    hasta: datetime


class AnclajeSalida(BaseModel):
    id: int
    periodo_desde: datetime
    periodo_hasta: datetime
    num_entradas: int
    merkle_root: str
    timestamp_anclaje: datetime
    generado_por_id: int
    archivo_json: str
    ots_estado: str = "NO_CONFIGURADO"


class VerificacionAnclaje(BaseModel):
    anclaje_id: int
    valido: bool
    merkle_root_calculado: str | None
    merkle_root_almacenado: str
    num_entradas_calculado: int
    num_entradas_almacenado: int
    archivo_json_coincide: bool
    discrepancias: int
    detalle: list[str]


# --------------------------------------------------------------------------- Fase 7: anclaje (Merkle y OTS)
class PasoPruebaMerkle(BaseModel):
    hash: str
    posicion: Literal["izq", "der"]


class PruebaMerkleSalida(BaseModel):
    anclaje_id: int
    secuencia: int
    hash_entrada: str
    merkle_proof: list[PasoPruebaMerkle]
    merkle_root: str
    valida: bool


class OTSSalida(BaseModel):
    anclaje_id: int
    merkle_root: str
    ots_estado: str
    ots_token_base64: str | None
    calendario: str | None
    explicacion: str


# --------------------------------------------------------------------------- Fase 7: MFA/TOTP
class MfaCodigo(BaseModel):
    codigo: str = Field(pattern=r"^\d{6}$", description="Código TOTP de 6 dígitos")


class MfaSetupSalida(BaseModel):
    secreto: str
    uri_otpauth: str
    qr_png_base64: str
    emisor: str
    aviso: str


class MfaEstadoSalida(BaseModel):
    usuario_id: int
    mfa_activo: bool
    mfa_fecha_activacion: datetime | None
    aviso: str = ""


# --------------------------------------------------------------------------- Fase 7: Travel Rule
TipoParteTravelRule = Literal["ORIGINADOR", "BENEFICIARIO"]
TipoDocumentoTravelRule = Literal["CEDULA", "PASAPORTE", "RUC", "OTRO"]
EstadoKyc = Literal["NO_INICIADO", "PENDIENTE", "VERIFICADO", "RECHAZADO"]


class TravelRuleCrear(BaseModel):
    tipo: TipoParteTravelRule
    nombre_completo: str = Field(min_length=2, max_length=200)
    numero_documento: str = Field(min_length=3, max_length=64)
    tipo_documento: TipoDocumentoTravelRule
    pais_emision: str = Field(pattern=r"^[A-Z]{2}$", description="ISO 3166-1 alfa-2")
    direccion: str | None = Field(default=None, max_length=500)
    vasp_origen: str = Field(min_length=2, max_length=200)
    vasp_destino: str = Field(min_length=2, max_length=200)
    importe: Decimal = Field(gt=0, max_digits=18, decimal_places=8)
    moneda: str = Field(pattern=r"^[A-Z0-9]{2,10}$")
    fecha_operacion: datetime = Field(description="ISO 8601; sin zona se asume UTC")


class TravelRuleSalida(BaseModel):
    id: int
    expediente_id: int
    tipo: str
    nombre_completo: str
    numero_documento: str
    tipo_documento: str
    pais_emision: str
    direccion: str | None
    vasp_origen: str
    vasp_destino: str
    importe: Decimal
    moneda: str
    fecha_operacion: datetime
    estado_kyc: str
    hash_datos: str
    integro: bool = Field(description="hash_datos coincide con el recalculado a partir de los datos almacenados")
    registrado_por_id: int
    creado_en: datetime
    fecha_verificacion_kyc: datetime | None

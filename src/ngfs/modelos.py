"""Modelos ORM de NGFS."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    LargeBinary,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    event,
    false,
)
from sqlalchemy.orm import Mapped, Mapper, mapped_column

from ngfs.db import Base


def ahora() -> datetime:
    return datetime.now(UTC)


class Usuario(Base):
    __tablename__ = "usuarios"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    usuario: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    nombre: Mapped[str] = mapped_column(String(200), default="")
    password_hash: Mapped[str] = mapped_column(String(100))
    rol: Mapped[str] = mapped_column(String(32))
    activo: Mapped[bool] = mapped_column(Boolean, default=True)
    intentos_fallidos: Mapped[int] = mapped_column(Integer, default=0)
    bloqueado_hasta: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=ahora)
    # MFA/TOTP (Fase 7). El secreto se guarda cifrado con Fernet ("fernet:...") si hay NGFS_DOC_ENCRYPTION_KEY.
    mfa_secreto: Mapped[str | None] = mapped_column(Text, nullable=True)
    mfa_activo: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    mfa_fecha_activacion: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Expediente(Base):
    __tablename__ = "expedientes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    codigo: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    titulo: Mapped[str] = mapped_column(String(200))
    descripcion: Mapped[str] = mapped_column(Text, default="")
    monto_solicitado: Mapped[Decimal | None] = mapped_column(Numeric(20, 2), nullable=True)
    moneda: Mapped[str] = mapped_column(String(8), default="USD")
    estado: Mapped[str] = mapped_column(String(32), index=True)
    solicitante_id: Mapped[int] = mapped_column(ForeignKey("usuarios.id"), index=True)
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=ahora)
    actualizado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=ahora, onupdate=ahora)
    # Control de concurrencia optimista: SQLAlchemy incrementa la versión en cada UPDATE y, si otra
    # transacción ya la cambió, el UPDATE no afecta filas y se lanza StaleDataError (→ HTTP 409).
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")

    __mapper_args__ = {"version_id_col": version}


class HistorialTransicion(Base):
    __tablename__ = "historial_transiciones"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    expediente_id: Mapped[int] = mapped_column(ForeignKey("expedientes.id"), index=True)
    accion: Mapped[str] = mapped_column(String(64))
    desde: Mapped[str] = mapped_column(String(32))
    hacia: Mapped[str] = mapped_column(String(32))
    actor_id: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    justificacion: Mapped[str] = mapped_column(Text, default="")
    decision_humana: Mapped[bool] = mapped_column(Boolean, default=False)
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=ahora)


class Documento(Base):
    """Documento adjunto registrado por su huella SHA-256 calculada sobre el contenido ORIGINAL.

    Desde v0.3 el contenido se conserva en ``contenido``: cifrado con Fernet si hay ``NGFS_DOC_ENCRYPTION_KEY``
    (``cifrado=True``, ``clave_doc_id`` = huella de la clave) o en claro en caso contrario. Los documentos de
    v0.1/v0.2 solo tienen la huella (``contenido`` nulo).
    """

    __tablename__ = "documentos"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    expediente_id: Mapped[int] = mapped_column(ForeignKey("expedientes.id"), index=True)
    nombre: Mapped[str] = mapped_column(String(255))
    tipo_mime: Mapped[str] = mapped_column(String(128), default="application/octet-stream")
    tamano_bytes: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    subido_por_id: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    etapa: Mapped[str] = mapped_column(String(32))
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=ahora)
    contenido: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True, deferred=True)
    cifrado: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    clave_doc_id: Mapped[str | None] = mapped_column(String(64), nullable=True)


class VotacionDecision(Base):
    """Votación colegiada sobre una transición de decisión de un expediente (Fase 4)."""

    __tablename__ = "votaciones_decision"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    expediente_id: Mapped[int] = mapped_column(ForeignKey("expedientes.id"), index=True)
    transicion_objetivo: Mapped[str] = mapped_column(String(64))
    iniciador_id: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    estado_votacion: Mapped[str] = mapped_column(String(16), index=True)  # ABIERTA | APROBADA | RECHAZADA | EXPIRADA
    quorum_requerido: Mapped[int] = mapped_column(Integer, default=2)
    fecha_apertura: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=ahora)
    fecha_cierre_previsto: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    fecha_cierre_real: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    justificacion_cierre: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Concurrencia optimista: evita que un voto y un cierre simultáneos cierren la votación dos veces.
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")

    __mapper_args__ = {"version_id_col": version}


class VotoIndividual(Base):
    """Voto de un miembro con firma HMAC-SHA256. Un usuario solo puede votar una vez por votación."""

    __tablename__ = "votos_individuales"
    __table_args__ = (UniqueConstraint("votacion_id", "votante_id", name="uq_voto_votacion_votante"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    votacion_id: Mapped[int] = mapped_column(ForeignKey("votaciones_decision.id"), index=True)
    votante_id: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    decision: Mapped[str] = mapped_column(String(16))  # FAVOR | CONTRA | ABSTENCION
    justificacion: Mapped[str] = mapped_column(Text)
    timestamp_voto: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=ahora)
    firma_voto: Mapped[str | None] = mapped_column(String(64), nullable=True)


class AlertaBrecha(Base):
    """Alerta de brecha de seguridad (Fase 5). ``plazo_72h`` = detección + 72 h (referencia: RGPD art. 33)."""

    __tablename__ = "alertas_brechas"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    descripcion: Mapped[str] = mapped_column(Text)
    severidad: Mapped[str] = mapped_column(String(16), index=True)  # BAJA | MEDIA | ALTA | CRITICA
    sistemas_afectados: Mapped[list[str]] = mapped_column(JSON, default=list)
    fecha_deteccion: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    fecha_notificacion: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=ahora)
    notificado_por_id: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    estado: Mapped[str] = mapped_column(String(24), index=True)  # REGISTRADA | EN_INVESTIGACION | RESUELTA
    plazo_72h: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    dentro_plazo: Mapped[bool] = mapped_column(Boolean)
    # Fase 6: gestión del ciclo de vida (REGISTRADA → EN_INVESTIGACION → RESUELTA, terminal)
    notas_resolucion: Mapped[str | None] = mapped_column(Text, nullable=True)
    fecha_resolucion: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class FirmaDocumento(Base):
    """Firma HMAC-SHA256 de un documento por un usuario (Fase 6). Un usuario firma cada documento una sola vez."""

    __tablename__ = "firmas_documento"
    __table_args__ = (UniqueConstraint("documento_id", "firmante_id", name="uq_firma_documento_firmante"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    documento_id: Mapped[int] = mapped_column(ForeignKey("documentos.id"), index=True)
    firmante_id: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    rol_firmante: Mapped[str] = mapped_column(String(32))
    timestamp_firma: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=ahora)
    firma_hmac: Mapped[str] = mapped_column(String(64))
    comentario: Mapped[str | None] = mapped_column(Text, nullable=True)


class AnclajeBitacora(Base):
    """Anclaje (prueba de concepto) de un tramo de la bitácora mediante una raíz SHA-256 (Fase 6)."""

    __tablename__ = "anclajes_bitacora"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    periodo_desde: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    periodo_hasta: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    num_entradas: Mapped[int] = mapped_column(Integer)
    merkle_root: Mapped[str] = mapped_column(String(64), unique=True)
    timestamp_anclaje: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=ahora)
    generado_por_id: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    archivo_json: Mapped[str] = mapped_column(String(500))
    # OpenTimestamps (Fase 7, prueba de concepto): respuesta del calendario en base64 y estado del sello.
    ots_token: Mapped[str | None] = mapped_column(Text, nullable=True)
    ots_estado: Mapped[str] = mapped_column(String(20), default="NO_CONFIGURADO", server_default="NO_CONFIGURADO")


class RegistroTravelRule(Base):
    """Datos de originador/beneficiario de una transferencia de criptoactivos (Travel Rule, Fase 7).

    ``hash_datos`` = SHA-256 del JSON canónico de los datos identificativos y de la operación (ver
    ``ngfs.travel_rule.calcular_hash_datos``); ``estado_kyc`` queda fuera del hash porque evoluciona.
    """

    __tablename__ = "registros_travel_rule"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    expediente_id: Mapped[int] = mapped_column(ForeignKey("expedientes.id"), index=True)
    tipo: Mapped[str] = mapped_column(String(16))
    nombre_completo: Mapped[str] = mapped_column(String(200))
    numero_documento: Mapped[str] = mapped_column(String(64))
    tipo_documento: Mapped[str] = mapped_column(String(16))
    pais_emision: Mapped[str] = mapped_column(String(2), index=True)
    direccion: Mapped[str | None] = mapped_column(String(500), nullable=True)
    vasp_origen: Mapped[str] = mapped_column(String(200))
    vasp_destino: Mapped[str] = mapped_column(String(200))
    importe: Mapped[Decimal] = mapped_column(Numeric(18, 8))
    moneda: Mapped[str] = mapped_column(String(10))
    fecha_operacion: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    estado_kyc: Mapped[str] = mapped_column(String(16), default="NO_INICIADO", index=True)
    hash_datos: Mapped[str] = mapped_column(String(64))
    registrado_por_id: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=ahora)
    fecha_verificacion_kyc: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AnalisisConsultivo(Base):
    """Resultado consultivo del adaptador UASI. Nunca altera el estado del expediente."""

    __tablename__ = "analisis_consultivos"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    expediente_id: Mapped[int] = mapped_column(ForeignKey("expedientes.id"), index=True)
    solicitado_por_id: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    disponible: Mapped[bool] = mapped_column(Boolean)
    resultado: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=ahora)


class EventoAuditoria(Base):
    """Evento de la bitácora encadenada por SHA-256. Solo inserción (append-only)."""

    __tablename__ = "eventos_auditoria"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    secuencia: Mapped[int] = mapped_column(Integer, unique=True, index=True)
    marca_tiempo: Mapped[str] = mapped_column(String(40))
    actor_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    actor: Mapped[str] = mapped_column(String(64))
    accion: Mapped[str] = mapped_column(String(64), index=True)
    entidad_tipo: Mapped[str] = mapped_column(String(32))
    entidad_id: Mapped[str] = mapped_column(String(64))
    datos: Mapped[str] = mapped_column(Text)  # JSON canónico
    hash_anterior: Mapped[str] = mapped_column(String(64))
    hash: Mapped[str] = mapped_column(String(64), unique=True)


class TokenRevocado(Base):
    """Identificadores (jti) de tokens revocados por cierre de sesión o renovación."""

    __tablename__ = "tokens_revocados"

    jti: Mapped[str] = mapped_column(String(64), primary_key=True)
    usuario_id: Mapped[int] = mapped_column(ForeignKey("usuarios.id"), index=True)
    expira_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    revocado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=ahora)


# ---------------------------------------------------------------------------
# Inmutabilidad de la bitácora a nivel de base de datos (además del ORM).
# Los triggers impiden UPDATE/DELETE incluso con SQL directo. Se crean tanto con
# ``create_all`` (desarrollo/pruebas) como en la migración Alembic inicial.
# ---------------------------------------------------------------------------
MENSAJE_INMUTABLE = "NGFS: la bitacora de auditoria es inmutable"

DDL_SQLITE = [
    f"""CREATE TRIGGER IF NOT EXISTS ngfs_auditoria_no_update BEFORE UPDATE ON eventos_auditoria
        BEGIN SELECT RAISE(ABORT, '{MENSAJE_INMUTABLE}'); END""",
    f"""CREATE TRIGGER IF NOT EXISTS ngfs_auditoria_no_delete BEFORE DELETE ON eventos_auditoria
        BEGIN SELECT RAISE(ABORT, '{MENSAJE_INMUTABLE}'); END""",
]

DDL_POSTGRESQL = [
    f"""CREATE OR REPLACE FUNCTION ngfs_bloquear_auditoria() RETURNS trigger AS $$
        BEGIN RAISE EXCEPTION '{MENSAJE_INMUTABLE}'; END; $$ LANGUAGE plpgsql""",
    "DROP TRIGGER IF EXISTS ngfs_auditoria_inmutable ON eventos_auditoria",
    """CREATE TRIGGER ngfs_auditoria_inmutable BEFORE UPDATE OR DELETE ON eventos_auditoria
        FOR EACH ROW EXECUTE FUNCTION ngfs_bloquear_auditoria()""",
    "DROP TRIGGER IF EXISTS ngfs_auditoria_no_truncate ON eventos_auditoria",
    """CREATE TRIGGER ngfs_auditoria_no_truncate BEFORE TRUNCATE ON eventos_auditoria
        FOR EACH STATEMENT EXECUTE FUNCTION ngfs_bloquear_auditoria()""",
]


def sentencias_inmutabilidad(dialecto: str) -> list[str]:
    if dialecto == "sqlite":
        return DDL_SQLITE
    if dialecto == "postgresql":
        return DDL_POSTGRESQL
    return []


@event.listens_for(EventoAuditoria.__table__, "after_create")
def _crear_triggers(_tabla: Any, conexion: Any, **_kw: Any) -> None:
    for sentencia in sentencias_inmutabilidad(conexion.dialect.name):
        conexion.exec_driver_sql(sentencia)


class BitacoraInmutableError(Exception):
    """Se intentó modificar o borrar un evento de auditoría."""


@event.listens_for(EventoAuditoria, "before_update")
def _bloquear_update(_mapper: Mapper[Any], _conn: Any, _obj: EventoAuditoria) -> None:
    raise BitacoraInmutableError("La bitácora de auditoría es inmutable: no se permiten modificaciones.")


@event.listens_for(EventoAuditoria, "before_delete")
def _bloquear_delete(_mapper: Mapper[Any], _conn: Any, _obj: EventoAuditoria) -> None:
    raise BitacoraInmutableError("La bitácora de auditoría es inmutable: no se permiten borrados.")

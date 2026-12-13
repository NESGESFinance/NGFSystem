"""Firma múltiple de documentos con HMAC-SHA256 (Fase 6).

``firma_hmac = HMAC-SHA256(clave, f"{documento_id}:{firmante_id}:{hash_documento}:{timestamp_firma}")`` donde la clave
es ``NGFS_FIRMA_KEY`` (o la derivada de ``NGFS_JWT_SECRETO``, igual que los votos) y ``timestamp_firma`` se normaliza a
ISO 8601 UTC con microsegundos. Antes de firmar se comprueba que el contenido almacenado (descifrado si procede)
coincide con la huella SHA-256 registrada. Es un sello de integridad del servidor, no una firma electrónica
cualificada del firmante.
"""

from __future__ import annotations

import hashlib
import hmac
from datetime import datetime

from ngfs.config import Configuracion
from ngfs.crypto.documentos import DocumentoCifradoError, descifrar_documento, identificador_clave
from ngfs.crypto.firmas import clave_firmas, normalizar_marca
from ngfs.modelos import Documento, FirmaDocumento

ROLES_DISTINTOS_REQUERIDOS = 2


class DocumentoNoVerificable(Exception):
    """El contenido del documento no está disponible o no coincide con su huella SHA-256."""

    def __init__(self, detalle: str, codigo: int) -> None:
        super().__init__(detalle)
        self.codigo = codigo


def contenido_verificado(doc: Documento, cfg: Configuracion) -> bytes:
    """Devuelve el contenido original del documento tras descifrarlo y comprobar su SHA-256."""
    contenido = doc.contenido
    if contenido is None:
        raise DocumentoNoVerificable("El documento solo tiene la huella registrada (v0.1/v0.2): no se puede verificar "
                                     "su contenido para firmarlo.", 409)
    if doc.cifrado:
        if not cfg.doc_encryption_key:
            raise DocumentoNoVerificable("El documento está cifrado y no hay clave de descifrado configurada.", 503)
        if doc.clave_doc_id and doc.clave_doc_id != identificador_clave(cfg.doc_encryption_key):
            raise DocumentoNoVerificable("El documento se cifró con otra clave: no se puede descifrar.", 503)
        try:
            contenido = descifrar_documento(contenido, cfg.doc_encryption_key)
        except DocumentoCifradoError as exc:
            raise DocumentoNoVerificable("No se pudo descifrar el documento: contenido alterado o clave "
                                         "incorrecta.", 409) from exc
    if hashlib.sha256(contenido).hexdigest() != doc.sha256:
        raise DocumentoNoVerificable("Integridad comprometida: el contenido no coincide con la huella SHA-256 "
                                     "registrada. No se puede firmar.", 409)
    return contenido


def mensaje_firma(documento_id: int, firmante_id: int, hash_documento: str, timestamp_firma: datetime) -> bytes:
    return f"{documento_id}:{firmante_id}:{hash_documento}:{normalizar_marca(timestamp_firma)}".encode()


def calcular_firma(documento_id: int, firmante_id: int, hash_documento: str, timestamp_firma: datetime,
                   cfg: Configuracion) -> str:
    mensaje = mensaje_firma(documento_id, firmante_id, hash_documento, timestamp_firma)
    return hmac.new(clave_firmas(cfg), mensaje, hashlib.sha256).hexdigest()


def verificar_firma(firma: FirmaDocumento, doc: Documento, cfg: Configuracion) -> bool:
    """La firma es válida si la HMAC coincide con la huella ACTUAL del documento y la clave vigente."""
    esperada = calcular_firma(firma.documento_id, firma.firmante_id, doc.sha256, firma.timestamp_firma, cfg)
    return firma.documento_id == doc.id and hmac.compare_digest(esperada, firma.firma_hmac)


def documento_completo(roles_validos: set[str]) -> bool:
    return len(roles_validos) >= ROLES_DISTINTOS_REQUERIDOS

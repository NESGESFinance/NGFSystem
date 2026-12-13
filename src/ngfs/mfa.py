"""Segundo factor de autenticación TOTP (RFC 6238) — Fase 7.

El secreto base32 se guarda en ``usuarios.mfa_secreto``. Si hay ``NGFS_DOC_ENCRYPTION_KEY`` se cifra con Fernet y se
almacena con el prefijo ``fernet:``; si no, se guarda en claro con el prefijo ``plano:`` (aviso en la respuesta).
"""

from __future__ import annotations

import base64
import io

import pyotp
import qrcode  # type: ignore[import-untyped]

from ngfs.config import Configuracion
from ngfs.crypto.documentos import cifrar_documento, descifrar_documento

PREFIJO_CIFRADO = "fernet:"
PREFIJO_PLANO = "plano:"
VENTANA_VALIDEZ = 1  # ±1 intervalo de 30 s para tolerar desfases de reloj


def generar_secreto() -> str:
    return pyotp.random_base32()


def uri_otpauth(secreto: str, usuario: str, emisor: str) -> str:
    return pyotp.TOTP(secreto).provisioning_uri(name=usuario, issuer_name=emisor)


def qr_png_base64(uri: str) -> str:
    imagen = qrcode.make(uri)
    bufer = io.BytesIO()
    imagen.save(bufer)
    return base64.b64encode(bufer.getvalue()).decode("ascii")


def proteger_secreto(secreto: str, cfg: Configuracion) -> str:
    if cfg.doc_encryption_key:
        cifrado = cifrar_documento(secreto.encode("ascii"), cfg.doc_encryption_key)
        return PREFIJO_CIFRADO + cifrado.decode("ascii")
    return PREFIJO_PLANO + secreto


def recuperar_secreto(almacenado: str, cfg: Configuracion) -> str:
    """Lanza ``DocumentoCifradoError`` si el secreto está cifrado y la clave falta o no coincide."""
    if almacenado.startswith(PREFIJO_CIFRADO):
        token = almacenado.removeprefix(PREFIJO_CIFRADO).encode("ascii")
        return descifrar_documento(token, cfg.doc_encryption_key).decode("ascii")
    return almacenado.removeprefix(PREFIJO_PLANO)


def verificar_codigo(secreto: str, codigo: str) -> bool:
    return bool(pyotp.TOTP(secreto).verify(codigo, valid_window=VENTANA_VALIDEZ))

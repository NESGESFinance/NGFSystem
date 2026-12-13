"""Verificación de cumplimiento en tiempo real (Fase 6).

Complementa el catálogo declarativo de ``ngfs.reportes`` con comprobaciones programáticas contra la base de datos,
la configuración y la aplicación en ejecución. Cada criterio devuelve::

    {criterio, titulo, tipo_verificacion, estado, resultado, detalle, timestamp, referencia_normativa}

Estados: ``CUMPLE`` (comprobación superada), ``PARCIAL`` (funciona con una salvedad, p. ej. cifrado desactivado),
``PENDIENTE`` (la comprobación falla) y ``DECLARATIVO`` (no automatizable en ejecución: se remite a la suite de
pruebas; ``resultado`` es ``None``). AC-16..AC-29 están reservados para el Plan de Endurecimiento Fase 2 y no existen
como criterios, por lo que no se evalúan.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import inspect, select, text
from sqlalchemy.orm import Session

from ngfs import rbac
from ngfs.auditoria import GENESIS, _campos, calcular_hash, verificar_cadena
from ngfs.config import Configuracion, obtener_configuracion
from ngfs.crypto.claves_jwt import material_jwt
from ngfs.estados import ESTADOS_FINALES, TRANSICIONES, Estado, Rol
from ngfs.modelos import EventoAuditoria
from ngfs.reportes import CATALOGO_CUMPLIMIENTO

CUMPLE, PARCIAL, PENDIENTE, DECLARATIVO = "CUMPLE", "PARCIAL", "PENDIENTE", "DECLARATIVO"
ALGORITMOS_JWT_VALIDOS = frozenset({"HS256", "RS256"})
LONGITUD_MINIMA_SECRETO = 32
RUTAS_REPORTES_ESPERADAS = frozenset({
    "/reportes/actividad", "/reportes/cumplimiento", "/reportes/bitacora", "/reportes/alerta-brecha",
    "/reportes/alertas-brechas",
})

MOTIVOS_DECLARATIVOS: dict[str, str] = {
    "AC-05": "La segregación de funciones depende de cada decisión concreta; se valida con test_ac05_*.",
    "AC-06": "La correspondencia matriz RBAC ↔ documentación se valida en CI (test_docs_sincronizadas_con_codigo).",
    "AC-09": "Requiere ejercitar el flujo de autenticación (tokens falsificados/expirados); cubierto por test_ac09_*.",
    "AC-10": "Requiere provocar intentos fallidos de inicio de sesión; cubierto por test_ac10_*.",
    "AC-11": "Exige ejecutar cada tipo de acción y comprobar su evento; cubierto por test_ac11_*.",
    "AC-12": "La detección de manipulación exige alterar datos deliberadamente; cubierto por test_ac12_* "
             "(la verificación de la cadena se ejecuta en AC-02).",
    "AC-13": "Probar la inmutabilidad requiere intentar UPDATE/DELETE reales; cubierto por test_ac13_* (y opcionalmente "
             "PostgreSQL). La presencia de los triggers se comprueba en AC-02.",
    "AC-14": "Requiere subir y verificar archivos; cubierto por test_ac14_*.",
    "AC-15": "El aislamiento del adaptador UASI se valida con dobles de prueba HTTP; cubierto por test_ac15_*.",
    "AC-31": "La validez de cada firma de voto se expone por votación (campo verified); cubierto por test_ac31_*.",
    "AC-33": "La firma RS256 y la publicación JWKS se validan generando y verificando tokens; cubierto por test_ac33_*.",
}

Comprobacion = Callable[[Session, Configuracion, set[str]], tuple[str, str]]


# --------------------------------------------------------------------------- utilidades
def _tablas(db: Session) -> set[str]:
    return set(inspect(db.get_bind()).get_table_names())


def _columnas(db: Session, tabla: str) -> set[str]:
    return {c["name"] for c in inspect(db.get_bind()).get_columns(tabla)}


def _triggers_bitacora(db: Session) -> set[str]:
    dialecto = db.get_bind().dialect.name
    if dialecto == "sqlite":
        filas = db.execute(text("SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name = 'eventos_auditoria'"))
    elif dialecto == "postgresql":
        filas = db.execute(text("SELECT tgname FROM pg_trigger WHERE tgrelid = 'eventos_auditoria'::regclass "
                                "AND NOT tgisinternal"))
    else:
        return set()
    return {str(f[0]) for f in filas}


def _tabla_existe(tabla: str, nombre: str) -> Comprobacion:
    def comprobar(db: Session, _cfg: Configuracion, _rutas: set[str]) -> tuple[str, str]:
        if tabla in _tablas(db):
            return CUMPLE, f"La tabla '{tabla}' ({nombre}) existe en el esquema de la base de datos."
        return PENDIENTE, f"La tabla '{tabla}' ({nombre}) no existe: aplique las migraciones (ngfs migrar)."
    return comprobar


# --------------------------------------------------------------------------- comprobaciones
def _ac01(db: Session, _cfg: Configuracion, _rutas: set[str]) -> tuple[str, str]:
    primero = db.execute(select(EventoAuditoria).order_by(EventoAuditoria.secuencia).limit(1)).scalar_one_or_none()
    if primero is None:
        return PENDIENTE, "La bitácora está vacía: no hay evidencia de actividad trazada."
    if primero.secuencia != 1 or primero.hash_anterior != GENESIS:
        return PENDIENTE, "La cadena no arranca en GENESIS (secuencia 1, hash_anterior = 64 ceros)."
    if calcular_hash(_campos(primero)) != primero.hash:
        return PENDIENTE, "El hash del primer evento no coincide con su contenido."
    return CUMPLE, "La bitácora tiene entradas y la cadena arranca correctamente en GENESIS."


def _ac02(db: Session, _cfg: Configuracion, _rutas: set[str]) -> tuple[str, str]:
    # La bitácora no tiene updated_at: la inmutabilidad se comprueba recalculando toda la cadena y verificando que
    # los triggers que impiden UPDATE/DELETE siguen instalados.
    resultado = verificar_cadena(db)
    if not resultado.integra:
        return PENDIENTE, f"Cadena alterada en la secuencia {resultado.primer_error_secuencia}: {resultado.detalle}"
    dialecto = db.get_bind().dialect.name
    triggers = _triggers_bitacora(db)
    esperados = {"sqlite": {"ngfs_auditoria_no_update", "ngfs_auditoria_no_delete"},
                 "postgresql": {"ngfs_auditoria_inmutable", "ngfs_auditoria_no_truncate"}}.get(dialecto, set())
    if esperados and not esperados <= triggers:
        return PARCIAL, (f"Cadena íntegra ({resultado.eventos_verificados} eventos) pero faltan triggers de "
                         f"inmutabilidad: {sorted(esperados - triggers)}.")
    return CUMPLE, (f"Cadena íntegra ({resultado.eventos_verificados} eventos recalculados) y triggers de "
                    f"inmutabilidad presentes ({dialecto}).")


def _ac03(_db: Session, _cfg: Configuracion, _rutas: set[str]) -> tuple[str, str]:
    sin_salida = [e.value for e in Estado if e not in ESTADOS_FINALES and not any(t.desde == e for t in TRANSICIONES)]
    huerfanos = [e.value for e in Estado if not any(e in (t.desde, t.hacia) for t in TRANSICIONES)]
    if sin_salida or huerfanos:
        return PENDIENTE, f"Estados sin transición de salida: {sin_salida}; estados inalcanzables: {huerfanos}."
    return CUMPLE, (f"Los {len(Estado)} estados participan en la máquina ({len(TRANSICIONES)} transiciones); todos los "
                    f"no finales tienen salida (finales: {sorted(e.value for e in ESTADOS_FINALES)}).")


def _ac04(_db: Session, _cfg: Configuracion, _rutas: set[str]) -> tuple[str, str]:
    sin_acciones = []
    for rol in Rol:
        de_etapa = any(rbac.MATRIZ[rol][e] for e in Estado)
        global_ = any(rol in roles for roles in rbac.ACCIONES_GLOBALES.values())
        transicion = any(rol in t.roles for t in TRANSICIONES)
        if not (de_etapa or global_ or transicion):
            sin_acciones.append(rol.value)
    if sin_acciones:
        return PENDIENTE, f"Roles sin ninguna acción asignada: {sin_acciones}."
    return CUMPLE, f"Los {len(Rol)} roles definidos en RBAC tienen al menos una acción asignada."


def _ac07(_db: Session, cfg: Configuracion, _rutas: set[str]) -> tuple[str, str]:
    if cfg.jwt_algoritmo not in ALGORITMOS_JWT_VALIDOS:
        return PENDIENTE, f"Algoritmo JWT configurado no válido: {cfg.jwt_algoritmo}."
    algoritmo = material_jwt(cfg).algoritmo
    if algoritmo not in ALGORITMOS_JWT_VALIDOS:
        return PENDIENTE, f"Algoritmo JWT efectivo no válido: {algoritmo}."
    if len(cfg.jwt_secreto) < LONGITUD_MINIMA_SECRETO:
        return PENDIENTE, (f"NGFS_JWT_SECRETO tiene {len(cfg.jwt_secreto)} caracteres (mínimo "
                           f"{LONGITUD_MINIMA_SECRETO}); también se usa para derivar la clave de firmas.")
    return CUMPLE, f"Secreto JWT de {len(cfg.jwt_secreto)} caracteres y algoritmo efectivo {algoritmo}."


def _ac08(_db: Session, cfg: Configuracion, _rutas: set[str]) -> tuple[str, str]:
    general, login = cfg.limite_peticiones_minuto, cfg.limite_login_minuto
    if general > 0 and login > 0:
        return CUMPLE, f"Limitación de peticiones activa: {general}/min general y {login}/min en login (ventana 60 s)."
    return PENDIENTE, (f"Limitación de peticiones desactivada (NGFS_LIMITE_PETICIONES_MINUTO={general}, "
                       f"NGFS_LIMITE_LOGIN_MINUTO={login}).")


def _ac32(_db: Session, cfg: Configuracion, _rutas: set[str]) -> tuple[str, str]:
    if cfg.doc_encryption_key:
        return CUMPLE, "NGFS_DOC_ENCRYPTION_KEY configurada y válida: los documentos nuevos se cifran con Fernet."
    return PARCIAL, ("El cifrado está implementado pero NGFS_DOC_ENCRYPTION_KEY no está configurada: los documentos "
                     "nuevos se guardan en claro.")


def _rutas_presentes(esperadas: Iterable[str], nombre: str) -> Comprobacion:
    esperadas = frozenset(esperadas)

    def comprobar(_db: Session, _cfg: Configuracion, rutas: set[str]) -> tuple[str, str]:
        faltan = sorted(esperadas - rutas)
        if faltan:
            return PENDIENTE, f"Endpoints de {nombre} no registrados en la aplicación: {faltan}."
        return CUMPLE, f"Los {len(esperadas)} endpoints de {nombre} están registrados en la aplicación."
    return comprobar


def _ac37(db: Session, cfg: Configuracion, rutas: set[str]) -> tuple[str, str]:
    estado, detalle = _tabla_existe("firmas_documento", "firmas de documentos")(db, cfg, rutas)
    if estado != CUMPLE:
        return estado, detalle
    if not cfg.firma_key:
        return PARCIAL, detalle + " NGFS_FIRMA_KEY no está definida: la clave HMAC se deriva de NGFS_JWT_SECRETO."
    return CUMPLE, detalle + " Clave HMAC dedicada (NGFS_FIRMA_KEY) configurada."


def _ac38(db: Session, cfg: Configuracion, rutas: set[str]) -> tuple[str, str]:
    estado, detalle = _tabla_existe("anclajes_bitacora", "anclajes de bitácora")(db, cfg, rutas)
    if estado != CUMPLE:
        return estado, detalle
    directorio = Path(cfg.anclajes_dir)
    padre = directorio if directorio.exists() else directorio.parent
    if not padre.exists() or not padre.is_dir():
        return PARCIAL, detalle + f" El directorio de anclajes '{directorio}' no es accesible."
    return CUMPLE, detalle + f" Directorio de anclajes: '{directorio}'."


def _ac39(db: Session, _cfg: Configuracion, _rutas: set[str]) -> tuple[str, str]:
    if "alertas_brechas" not in _tablas(db):
        return PENDIENTE, "La tabla 'alertas_brechas' no existe."
    faltan = sorted({"notas_resolucion", "fecha_resolucion"} - _columnas(db, "alertas_brechas"))
    if faltan:
        return PENDIENTE, f"Faltan columnas de resolución en 'alertas_brechas': {faltan} (migración 0005)."
    return CUMPLE, "La tabla 'alertas_brechas' admite el ciclo REGISTRADA → EN_INVESTIGACION → RESUELTA."


COMPROBACIONES: dict[str, Comprobacion] = {
    "AC-01": _ac01,
    "AC-02": _ac02,
    "AC-03": _ac03,
    "AC-04": _ac04,
    "AC-07": _ac07,
    "AC-08": _ac08,
    "AC-30": _tabla_existe("votaciones_decision", "votaciones colegiadas"),
    "AC-32": _ac32,
    "AC-34": _rutas_presentes(RUTAS_REPORTES_ESPERADAS, "reportes regulatorios"),
    "AC-35": _tabla_existe("alertas_brechas", "alertas de brecha"),
    "AC-36": _rutas_presentes({"/reportes/cumplimiento-tiempo-real"}, "verificación en tiempo real"),
    "AC-37": _ac37,
    "AC-38": _ac38,
    "AC-39": _ac39,
}

_CATALOGO = {c["id"]: c for c in CATALOGO_CUMPLIMIENTO}


def _rutas_por_defecto() -> set[str]:
    from ngfs.api import rutas_cumplimiento, rutas_reportes  # importación diferida (evita ciclos)

    rutas = [*rutas_reportes.router.routes, *rutas_cumplimiento.router.routes]
    return {str(getattr(r, "path", "")) for r in rutas}


def verificar_criterio_en_tiempo_real(criterio_id: str, db: Session, cfg: Configuracion | None = None,
                                      rutas: Iterable[str] | None = None) -> dict[str, Any]:
    """Ejecuta la comprobación del criterio. ``rutas`` = rutas registradas en la app (por defecto, las del router)."""
    criterio_id = criterio_id.strip().upper()
    if criterio_id not in _CATALOGO:
        raise ValueError(f"Criterio desconocido: {criterio_id}.")
    catalogo = _CATALOGO[criterio_id]
    base: dict[str, Any] = {"criterio": criterio_id, "titulo": catalogo["titulo"],
                            "referencia_normativa": catalogo["referencia_normativa"]}
    comprobacion = COMPROBACIONES.get(criterio_id)
    if comprobacion is None:
        motivo = MOTIVOS_DECLARATIVOS.get(criterio_id, "Sin comprobación programática en ejecución.")
        return {**base, "tipo_verificacion": "DECLARATIVA", "estado": DECLARATIVO, "resultado": None,
                "estado_declarado": catalogo["estado"], "detalle": f"{motivo} Pruebas: {catalogo['tests']}.",
                "timestamp": datetime.now(UTC).isoformat()}
    cfg = cfg or obtener_configuracion()
    conjunto_rutas = set(rutas) if rutas is not None else _rutas_por_defecto()
    try:
        estado, detalle = comprobacion(db, cfg, conjunto_rutas)
    except Exception as exc:  # noqa: BLE001 - un check roto se informa como PENDIENTE, nunca tumba el reporte
        estado, detalle = PENDIENTE, f"La comprobación falló con {exc.__class__.__name__}: {exc}"
    return {**base, "tipo_verificacion": "AUTOMATICA", "estado": estado, "resultado": estado == CUMPLE,
            "detalle": detalle, "timestamp": datetime.now(UTC).isoformat()}


def verificar_todos(db: Session, cfg: Configuracion, rutas: Iterable[str]) -> dict[str, Any]:
    conjunto = set(rutas)
    resultados = [verificar_criterio_en_tiempo_real(c["id"], db, cfg, conjunto) for c in CATALOGO_CUMPLIMIENTO]
    contar = {e: sum(1 for r in resultados if r["estado"] == e) for e in (CUMPLE, PARCIAL, PENDIENTE, DECLARATIVO)}
    return {
        "timestamp_verificacion": datetime.now(UTC).isoformat(),
        "total_criterios": len(resultados),
        "automatizados": len(resultados) - contar[DECLARATIVO],
        "cumple": contar[CUMPLE], "parcial": contar[PARCIAL], "pendiente": contar[PENDIENTE],
        "declarativo": contar[DECLARATIVO],
        "resultados": resultados,
    }

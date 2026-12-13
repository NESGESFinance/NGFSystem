"""Adaptador OPCIONAL y aislado hacia UASI v5 (sandbox consultivo).

Garantías de diseño:
  * Desactivado por defecto (``NGFS_UASI_HABILITADO=false``).
  * Solo devuelve análisis/recomendaciones consultivas; no tiene acceso a la sesión
    de base de datos ni a la máquina de estados, por lo que no puede cambiar estados.
  * Defensivo: cualquier error (red, tiempo de espera, respuesta no JSON, etc.) se
    convierte en un resultado ``disponible=False``; nunca propaga excepciones.
  * Solo envía un resumen mínimo del expediente (sin datos personales del solicitante).

Fase 5 añade dos métodos sobre el orquestador de UASI v5 (``POST /api/v5/orquestar``,
configurable con ``NGFS_UASI_RUTA_ORQUESTAR``):
  * :meth:`AdaptadorUASI.analizar_expediente` — análisis consultivo del estado de un expediente.
  * :meth:`AdaptadorUASI.generar_informe_cumplimiento` — resumen ejecutivo de los criterios AC.
Ambos reciben el contexto ya preparado por NGFS (el adaptador sigue sin acceso a la base de datos) y
lanzan :class:`UASIDesactivado` / :class:`UASINoDisponible` para que la API responda 503 / 502.

Nota: el contrato de ``/api/v5/orquestar`` se ha supuesto (cuerpo ``{origen, tarea, prompt, contexto}``);
la normalización de la respuesta es tolerante (campos en la raíz, bajo ``resultado`` o texto en ``respuesta``)
y debe validarse con el equipo de UASI v5.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

import httpx

from ngfs.config import Configuracion

log = logging.getLogger("ngfs.uasi")

AVISO_CONSULTIVO = (
    "Resultado consultivo generado por un sistema automatizado. No constituye una decisión: "
    "toda transición de estado requiere revisión y aprobación humana en NGFS."
)


@dataclass
class ResultadoUASI:
    disponible: bool
    motivo: str = ""
    recomendaciones: dict[str, Any] = field(default_factory=dict)

    def como_dict(self) -> dict[str, Any]:
        return {
            "disponible": self.disponible,
            "motivo": self.motivo,
            "recomendaciones": self.recomendaciones,
            "caracter": "consultivo",
            "aviso": AVISO_CONSULTIVO,
        }


class UASIError(Exception):
    """Error del orquestador UASI v5 (los métodos de Fase 5 lo propagan; ``analizar`` nunca lo hace)."""


class UASIDesactivado(UASIError):
    """El adaptador está desactivado por configuración."""


class UASINoDisponible(UASIError):
    """UASI no respondió, devolvió un error HTTP o un formato inesperado."""


def _lista_textos(valor: Any) -> list[str]:
    if isinstance(valor, list):
        return [str(x) for x in valor if str(x).strip()][:50]
    if isinstance(valor, str) and valor.strip():
        return [valor.strip()]
    return []


def _datos_resultado(cuerpo: dict[str, Any]) -> dict[str, Any]:
    """Los campos pueden venir en la raíz o anidados bajo ``resultado``."""
    anidado = cuerpo.get("resultado")
    return anidado if isinstance(anidado, dict) else cuerpo


def normalizar_analisis(cuerpo: dict[str, Any]) -> dict[str, Any]:
    """Lleva la respuesta del orquestador a ``{analisis, recomendaciones, riesgos, requiere_atencion}``."""
    datos = _datos_resultado(cuerpo)
    analisis = datos.get("analisis") or datos.get("respuesta") or cuerpo.get("respuesta") or ""
    if not isinstance(analisis, str):
        analisis = str(analisis)
    riesgos = _lista_textos(datos.get("riesgos"))
    atencion = datos.get("requiere_atencion")
    return {
        "analisis": analisis[:20_000],
        "recomendaciones": _lista_textos(datos.get("recomendaciones")),
        "riesgos": riesgos,
        "requiere_atencion": atencion if isinstance(atencion, bool) else bool(riesgos),
    }


class AdaptadorUASI:
    def __init__(self, cfg: Configuracion, transporte: httpx.BaseTransport | None = None) -> None:
        self._cfg = cfg
        self._transporte = transporte

    @property
    def habilitado(self) -> bool:
        return self._cfg.uasi_habilitado

    def analizar(self, resumen_expediente: dict[str, Any]) -> ResultadoUASI:
        if not self.habilitado:
            return ResultadoUASI(False, "Adaptador UASI desactivado (NGFS_UASI_HABILITADO=false).")
        cabeceras = {"Authorization": f"Bearer {self._cfg.uasi_token}"} if self._cfg.uasi_token else {}
        try:
            with httpx.Client(
                base_url=self._cfg.uasi_url,
                timeout=self._cfg.uasi_timeout_segundos,
                transport=self._transporte,
                headers=cabeceras,
            ) as cliente:
                resp = cliente.post(self._cfg.uasi_ruta_analisis, json={"origen": "NGFS", "expediente": resumen_expediente})
                resp.raise_for_status()
                cuerpo = resp.json()
            if not isinstance(cuerpo, dict):
                return ResultadoUASI(False, "Respuesta de UASI con formato inesperado.")
            return ResultadoUASI(True, "", cuerpo)
        except Exception as exc:  # noqa: BLE001 - el adaptador nunca debe romper NGFS
            log.warning("Adaptador UASI no disponible: %s", exc.__class__.__name__)
            return ResultadoUASI(False, f"UASI no disponible ({exc.__class__.__name__}).")

    # ------------------------------------------------------------------ Fase 5: orquestador UASI v5
    def _orquestar(self, tarea: str, prompt: str, contexto: dict[str, Any]) -> dict[str, Any]:
        if not self.habilitado:
            raise UASIDesactivado("Adaptador UASI desactivado (NGFS_UASI_ENABLED / NGFS_UASI_HABILITADO = false).")
        cabeceras = {"Authorization": f"Bearer {self._cfg.uasi_token}"} if self._cfg.uasi_token else {}
        try:
            with httpx.Client(base_url=self._cfg.uasi_url, timeout=self._cfg.uasi_timeout_segundos,
                              transport=self._transporte, headers=cabeceras) as cliente:
                resp = cliente.post(self._cfg.uasi_ruta_orquestar, json={
                    "origen": "NESGESFinance/NGFS", "tarea": tarea, "modo": "consultivo",
                    "prompt": prompt, "contexto": contexto,
                })
                resp.raise_for_status()
                cuerpo = resp.json()
        except Exception as exc:  # noqa: BLE001 - cualquier fallo se traduce en UASINoDisponible
            log.warning("Orquestador UASI no disponible: %s", exc.__class__.__name__)
            raise UASINoDisponible(f"UASI no disponible ({exc.__class__.__name__}).") from exc
        if not isinstance(cuerpo, dict):
            raise UASINoDisponible("Respuesta del orquestador UASI con formato inesperado.")
        return cuerpo

    def analizar_expediente(self, expediente_id: int, contexto: dict[str, Any]) -> dict[str, Any]:
        """Análisis consultivo de un expediente. ``contexto`` lo prepara NGFS: etapa actual, últimas 10 entradas de
        la bitácora (sin nombres de usuario) y votaciones pendientes. Nunca modifica datos."""
        prompt = (
            "Eres un asistente consultivo de cumplimiento para NESGESFinance. Analiza el estado del expediente "
            f"#{expediente_id} descrito en 'contexto' (etapa actual, últimas entradas de la bitácora y votaciones "
            "pendientes). Responde SOLO en JSON con las claves: analisis (texto), recomendaciones (lista de textos), "
            "riesgos (lista de textos) y requiere_atencion (booleano). No tomes decisiones: toda decisión es humana."
        )
        resultado = normalizar_analisis(self._orquestar("analisis_expediente", prompt, contexto))
        return {**resultado, "caracter": "consultivo", "aviso": AVISO_CONSULTIVO}

    def generar_informe_cumplimiento(self, criterios: list[dict[str, Any]]) -> dict[str, Any]:
        """Resumen ejecutivo en lenguaje natural del estado de los criterios de aceptación."""
        prompt = (
            "Redacta un resumen ejecutivo en español, para la dirección y el oficial de cumplimiento, del estado de "
            "los criterios de aceptación de 'contexto.criterios' (CUMPLE/PARCIAL/PENDIENTE y referencias normativas). "
            "Responde en JSON con las claves: resumen_ejecutivo (texto) y puntos_de_atencion (lista de textos)."
        )
        cuerpo = self._orquestar("informe_cumplimiento", prompt, {"criterios": criterios})
        datos = _datos_resultado(cuerpo)
        resumen = datos.get("resumen_ejecutivo") or datos.get("respuesta") or cuerpo.get("respuesta") or ""
        return {"resumen_ejecutivo": str(resumen)[:20_000],
                "puntos_de_atencion": _lista_textos(datos.get("puntos_de_atencion")),
                "caracter": "consultivo", "aviso": AVISO_CONSULTIVO}

# Hoja de ruta de implementación — NESGESFinance (7 fases)

> Documento de planificación. La fase 1, la parte técnica de la 3, el núcleo de la 4, el primer bloque de la 5 y el bloque de cumplimiento avanzado de la 6 están implementados; el resto son **propuestas**. Las fechas
> se fijarán con el equipo de NESGESFinance.

| Fase | Nombre | Objetivo | Entregables principales | Estado |
|---|---|---|---|---|
| 1 | Prototipo funcional (v0.1) | Validar el modelo de gestión y auditoría | Máquina de estados de 8 etapas, RBAC, autenticación bcrypt+JWT, bitácora SHA-256 encadenada, documentos por hash, adaptador UASI aislado y desactivado, criterios AC-01…AC-15 (borrador), tests | ✅ Completada en este repositorio |
| 2 | Validación funcional y de gobernanza | Revisar el prototipo con el negocio | Validación de etapas, roles y matriz RBAC con Cumplimiento y Comité; criterios de aceptación definitivos; glosario; política de retención documental | ⏳ Pendiente |
| 3 | Endurecimiento técnico | Preparar el núcleo para entornos reales | Migraciones (Alembic), PostgreSQL como base por defecto en despliegue, bloqueo de UPDATE/DELETE de la bitácora a nivel de BD (triggers/permisos), control de concurrencia optimista, limitación de peticiones, registro estructurado, tokens de refresco/revocación | 🟡 Implementada en v0.2 (excepto PostgreSQL como base por defecto del entorno de desarrollo; Docker no verificado) |
| 4 | Gobernanza avanzada | Reflejar la toma de decisiones real | Decisiones colegiadas del Comité (quórum, votos, conflictos de interés), firmas electrónicas de actas, almacenamiento cifrado de documentos (además de la huella), notificaciones | 🟡 v0.3.0-dev: quórum, votos firmados (HMAC), cifrado Fernet y JWT RS256/JWKS. Pendiente: conflictos de interés, actas firmadas, notificaciones |
| 5 | Integración UASI v5 (sandbox) | Análisis consultivo controlado | Contrato de API acordado con UASI v5 para análisis de expedientes, pruebas en entorno aislado, evaluación de sesgos y explicabilidad, registro del modelo/versión usado en cada análisis. Siempre consultivo y con supervisión humana. Ampliada con reportes regulatorios y alertas de brecha | 🟡 EN PROGRESO (v0.4.0-dev: reportes de actividad, cumplimiento y bitácora con sello SHA-256; alertas de brecha con plazo de 72 h; análisis consultivo vía `POST /api/v5/orquestar` con contrato supuesto, pendiente de validar con UASI v5) |
| 6 | Integración con el ecosistema NESGESFinance | Conectar NGFS con el resto de componentes | Integración con NESGESFinanceTrust, anclaje periódico de la raíz de la bitácora (p. ej. OpenTimestamps, como en UASI v5), interfaz web para los roles, enlace a la documentación oficial. Ampliada con cumplimiento avanzado | 🟡 EN PROGRESO (v0.5.0-dev: verificación de cumplimiento en tiempo real, firma múltiple de documentos, anclaje de la bitácora con raíz SHA-256 y archivo JSON local —publicación externa pendiente—, ciclo de vida de alertas de brecha. Pendiente: NESGESFinanceTrust, OpenTimestamps, interfaz web) |
| 7 | Auditoría externa y puesta en producción | Operar con garantías | Auditoría de seguridad independiente, pruebas de penetración, revisión legal/regulatoria (Ecuador y EE. UU.), plan de continuidad, despliegue productivo y monitoreo | ⏳ Pendiente |

## Principios transversales

- **Supervisión humana obligatoria**: ningún componente automatizado decide sobre un expediente.
- **Transparencia radical**: cada cambio queda en la bitácora verificable.
- **Mínimo privilegio** y segregación de funciones.
- **Sin promesas financieras**: el token NGF·BTC·AM (Rune #208,645) es exclusivamente de utilidad y gobernanza; NGFS
  no lo gestiona en v0.1 y no se presenta como instrumento de inversión.

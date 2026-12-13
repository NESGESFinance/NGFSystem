"""Registros Travel Rule (originador/beneficiario) con huella SHA-256 de los datos (Fase 7).

Revisión: 0010
Anterior: 0009
Fecha: 2026-12-13
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

TZ = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "registros_travel_rule",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("expediente_id", sa.Integer(), sa.ForeignKey("expedientes.id"), nullable=False),
        sa.Column("tipo", sa.String(16), nullable=False),
        sa.Column("nombre_completo", sa.String(200), nullable=False),
        sa.Column("numero_documento", sa.String(64), nullable=False),
        sa.Column("tipo_documento", sa.String(16), nullable=False),
        sa.Column("pais_emision", sa.String(2), nullable=False),
        sa.Column("direccion", sa.String(500), nullable=True),
        sa.Column("vasp_origen", sa.String(200), nullable=False),
        sa.Column("vasp_destino", sa.String(200), nullable=False),
        sa.Column("importe", sa.Numeric(18, 8), nullable=False),
        sa.Column("moneda", sa.String(10), nullable=False),
        sa.Column("fecha_operacion", TZ, nullable=False),
        sa.Column("estado_kyc", sa.String(16), nullable=False),
        sa.Column("hash_datos", sa.String(64), nullable=False),
        sa.Column("registrado_por_id", sa.Integer(), sa.ForeignKey("usuarios.id"), nullable=False),
        sa.Column("creado_en", TZ, nullable=False),
        sa.Column("fecha_verificacion_kyc", TZ, nullable=True),
    )
    op.create_index("ix_registros_travel_rule_expediente_id", "registros_travel_rule", ["expediente_id"])
    op.create_index("ix_registros_travel_rule_pais_emision", "registros_travel_rule", ["pais_emision"])
    op.create_index("ix_registros_travel_rule_fecha_operacion", "registros_travel_rule", ["fecha_operacion"])
    op.create_index("ix_registros_travel_rule_estado_kyc", "registros_travel_rule", ["estado_kyc"])


def downgrade() -> None:
    op.drop_table("registros_travel_rule")

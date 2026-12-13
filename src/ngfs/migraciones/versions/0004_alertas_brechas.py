"""Alertas de brecha de seguridad con plazo de 72 h (Fase 5).

Revisión: 0004
Anterior: 0003
Fecha: 2026-12-13
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

TZ = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "alertas_brechas",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("descripcion", sa.Text(), nullable=False),
        sa.Column("severidad", sa.String(16), nullable=False),
        sa.Column("sistemas_afectados", sa.JSON(), nullable=False),
        sa.Column("fecha_deteccion", TZ, nullable=False),
        sa.Column("fecha_notificacion", TZ, nullable=False),
        sa.Column("notificado_por_id", sa.Integer(), sa.ForeignKey("usuarios.id"), nullable=False),
        sa.Column("estado", sa.String(24), nullable=False),
        sa.Column("plazo_72h", TZ, nullable=False),
        sa.Column("dentro_plazo", sa.Boolean(), nullable=False),
    )
    op.create_index("ix_alertas_brechas_severidad", "alertas_brechas", ["severidad"])
    op.create_index("ix_alertas_brechas_estado", "alertas_brechas", ["estado"])


def downgrade() -> None:
    op.drop_index("ix_alertas_brechas_estado", table_name="alertas_brechas")
    op.drop_index("ix_alertas_brechas_severidad", table_name="alertas_brechas")
    op.drop_table("alertas_brechas")

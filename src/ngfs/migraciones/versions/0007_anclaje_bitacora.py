"""Anclaje externo (prueba de concepto) de tramos de la bitácora (Fase 6).

Revisión: 0007
Anterior: 0006
Fecha: 2026-12-13
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

TZ = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "anclajes_bitacora",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("periodo_desde", TZ, nullable=False),
        sa.Column("periodo_hasta", TZ, nullable=False),
        sa.Column("num_entradas", sa.Integer(), nullable=False),
        sa.Column("merkle_root", sa.String(64), nullable=False),
        sa.Column("timestamp_anclaje", TZ, nullable=False),
        sa.Column("generado_por_id", sa.Integer(), sa.ForeignKey("usuarios.id"), nullable=False),
        sa.Column("archivo_json", sa.String(500), nullable=False),
        sa.UniqueConstraint("merkle_root"),
    )


def downgrade() -> None:
    op.drop_table("anclajes_bitacora")

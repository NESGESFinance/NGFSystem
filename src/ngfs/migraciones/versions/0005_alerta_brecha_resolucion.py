"""Ciclo de vida de las alertas de brecha: notas y fecha de resolución (Fase 6).

Revisión: 0005
Anterior: 0004
Fecha: 2026-12-13
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("alertas_brechas", sa.Column("notas_resolucion", sa.Text(), nullable=True))
    op.add_column("alertas_brechas", sa.Column("fecha_resolucion", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("alertas_brechas") as lote:
        lote.drop_column("fecha_resolucion")
        lote.drop_column("notas_resolucion")

"""Sello OpenTimestamps (prueba de concepto) de los anclajes de bitácora (Fase 7).

Revisión: 0009
Anterior: 0008
Fecha: 2026-12-13
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("anclajes_bitacora", sa.Column("ots_token", sa.Text(), nullable=True))
    op.add_column("anclajes_bitacora", sa.Column("ots_estado", sa.String(20), nullable=False,
                                                 server_default="NO_CONFIGURADO"))


def downgrade() -> None:
    with op.batch_alter_table("anclajes_bitacora") as lote:
        lote.drop_column("ots_estado")
        lote.drop_column("ots_token")

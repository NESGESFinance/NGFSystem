"""MFA/TOTP por usuario: secreto (cifrado si hay clave), indicador de activación y fecha (Fase 7).

Revisión: 0008
Anterior: 0007
Fecha: 2026-12-13
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("usuarios", sa.Column("mfa_secreto", sa.Text(), nullable=True))
    op.add_column("usuarios", sa.Column("mfa_activo", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("usuarios", sa.Column("mfa_fecha_activacion", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("usuarios") as lote:
        lote.drop_column("mfa_fecha_activacion")
        lote.drop_column("mfa_activo")
        lote.drop_column("mfa_secreto")

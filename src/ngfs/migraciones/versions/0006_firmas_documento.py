"""Firma múltiple de documentos con HMAC-SHA256 (Fase 6).

Revisión: 0006
Anterior: 0005
Fecha: 2026-12-13
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "firmas_documento",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("documento_id", sa.Integer(), sa.ForeignKey("documentos.id"), nullable=False),
        sa.Column("firmante_id", sa.Integer(), sa.ForeignKey("usuarios.id"), nullable=False),
        sa.Column("rol_firmante", sa.String(32), nullable=False),
        sa.Column("timestamp_firma", sa.DateTime(timezone=True), nullable=False),
        sa.Column("firma_hmac", sa.String(64), nullable=False),
        sa.Column("comentario", sa.Text(), nullable=True),
        sa.UniqueConstraint("documento_id", "firmante_id", name="uq_firma_documento_firmante"),
    )
    op.create_index("ix_firmas_documento_documento_id", "firmas_documento", ["documento_id"])


def downgrade() -> None:
    op.drop_index("ix_firmas_documento_documento_id", table_name="firmas_documento")
    op.drop_table("firmas_documento")

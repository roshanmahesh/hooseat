"""reservation hold_id; idempotency_key optional for EXPIRED rows

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-14 18:25:47.440813

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0002'
down_revision: Union[str, Sequence[str], None] = '0001'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('reservations', sa.Column('hold_id', sa.String(length=64), nullable=True))
    op.alter_column('reservations', 'idempotency_key',
               existing_type=sa.VARCHAR(length=255),
               nullable=True)
    op.create_unique_constraint(op.f('uq_reservations_hold_id'), 'reservations', ['hold_id'])
    op.create_check_constraint(
        op.f('ck_reservations_idempotency_key_required'),
        'reservations',
        "status = 'EXPIRED' OR idempotency_key IS NOT NULL",
    )


def downgrade() -> None:
    op.drop_constraint(op.f('ck_reservations_idempotency_key_required'), 'reservations', type_='check')
    op.drop_constraint(op.f('uq_reservations_hold_id'), 'reservations', type_='unique')
    # EXPIRED rows have no key and could not satisfy NOT NULL; they are metrics only.
    op.execute("DELETE FROM reservations WHERE idempotency_key IS NULL")
    op.alter_column('reservations', 'idempotency_key',
               existing_type=sa.VARCHAR(length=255),
               nullable=False)
    op.drop_column('reservations', 'hold_id')

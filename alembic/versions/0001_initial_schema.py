"""initial schema

Revision ID: 0001
Revises:
Create Date: 2026-12-13 21:13:00.034926

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0001'
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('libraries',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(length=200), nullable=False),
    sa.Column('address', sa.String(length=300), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_libraries')),
    sa.UniqueConstraint('name', name=op.f('uq_libraries_name'))
    )
    op.create_table('users',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('email', sa.String(length=320), nullable=False),
    sa.Column('hashed_password', sa.String(length=255), nullable=False),
    sa.Column('full_name', sa.String(length=200), nullable=True),
    sa.Column('is_active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_users')),
    sa.UniqueConstraint('email', name=op.f('uq_users_email'))
    )
    op.create_table('floors',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('library_id', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(length=100), nullable=False),
    sa.Column('level', sa.Integer(), nullable=False),
    sa.ForeignKeyConstraint(['library_id'], ['libraries.id'], name=op.f('fk_floors_library_id_libraries'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_floors')),
    sa.UniqueConstraint('library_id', 'level', name=op.f('uq_floors_library_id_level'))
    )
    op.create_index(op.f('ix_floors_library_id'), 'floors', ['library_id'], unique=False)
    op.create_table('seats',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('floor_id', sa.Integer(), nullable=False),
    sa.Column('label', sa.String(length=20), nullable=False),
    sa.Column('x', sa.Integer(), nullable=False),
    sa.Column('y', sa.Integer(), nullable=False),
    sa.Column('has_outlet', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('is_window', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('is_quiet_zone', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.ForeignKeyConstraint(['floor_id'], ['floors.id'], name=op.f('fk_seats_floor_id_floors'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_seats')),
    sa.UniqueConstraint('floor_id', 'label', name=op.f('uq_seats_floor_id_label'))
    )
    op.create_index(op.f('ix_seats_floor_id'), 'seats', ['floor_id'], unique=False)
    op.create_table('reservations',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('user_id', sa.Integer(), nullable=False),
    sa.Column('seat_id', sa.Integer(), nullable=False),
    sa.Column('slot_start', sa.DateTime(timezone=True), nullable=False),
    sa.Column('slot_end', sa.DateTime(timezone=True), nullable=False),
    sa.Column('status', sa.Enum('CONFIRMED', 'CANCELLED', 'EXPIRED', name='reservation_status'), nullable=False),
    sa.Column('idempotency_key', sa.String(length=255), nullable=False),
    sa.Column('cancelled_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("slot_end - slot_start <= interval '4 hours'", name=op.f('ck_reservations_max_duration')),
    sa.CheckConstraint('extract(epoch from slot_end) % 1800 = 0', name=op.f('ck_reservations_end_aligned')),
    sa.CheckConstraint('extract(epoch from slot_start) % 1800 = 0', name=op.f('ck_reservations_start_aligned')),
    sa.CheckConstraint('slot_end > slot_start', name=op.f('ck_reservations_end_after_start')),
    sa.ForeignKeyConstraint(['seat_id'], ['seats.id'], name=op.f('fk_reservations_seat_id_seats'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_reservations_user_id_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_reservations')),
    sa.UniqueConstraint('user_id', 'idempotency_key', name=op.f('uq_reservations_user_id_idempotency_key'))
    )
    op.create_index(op.f('ix_reservations_seat_id'), 'reservations', ['seat_id'], unique=False)
    op.create_index(op.f('ix_reservations_user_id'), 'reservations', ['user_id'], unique=False)
    op.create_table('reservation_slots',
    sa.Column('reservation_id', sa.Integer(), nullable=False),
    sa.Column('slot_start', sa.DateTime(timezone=True), nullable=False),
    sa.Column('seat_id', sa.Integer(), nullable=False),
    sa.CheckConstraint('extract(epoch from slot_start) % 1800 = 0', name=op.f('ck_reservation_slots_start_aligned')),
    sa.ForeignKeyConstraint(['reservation_id'], ['reservations.id'], name=op.f('fk_reservation_slots_reservation_id_reservations'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['seat_id'], ['seats.id'], name=op.f('fk_reservation_slots_seat_id_seats'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('reservation_id', 'slot_start', name=op.f('pk_reservation_slots')),
    sa.UniqueConstraint('seat_id', 'slot_start', name=op.f('uq_reservation_slots_seat_id_slot_start'))
    )


def downgrade() -> None:
    op.drop_table('reservation_slots')
    op.drop_index(op.f('ix_reservations_user_id'), table_name='reservations')
    op.drop_index(op.f('ix_reservations_seat_id'), table_name='reservations')
    op.drop_table('reservations')
    op.drop_index(op.f('ix_seats_floor_id'), table_name='seats')
    op.drop_table('seats')
    op.drop_index(op.f('ix_floors_library_id'), table_name='floors')
    op.drop_table('floors')
    op.drop_table('users')
    op.drop_table('libraries')
    # create_table created the enum type implicitly, but drop_table does not
    # remove it; without this a downgrade -> upgrade cycle fails.
    sa.Enum(name='reservation_status').drop(op.get_bind(), checkfirst=True)

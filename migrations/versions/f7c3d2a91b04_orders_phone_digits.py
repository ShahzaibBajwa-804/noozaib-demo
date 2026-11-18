"""orders.phone_digits: indexed digits-only phone for the welcome-offer lookup

Revision ID: f7c3d2a91b04
Revises: e4a1b9c07d52
Create Date: 2026-10-04 11:00:00.000000

Adds a nullable, indexed column and backfills it from the existing `phone` values
(digits only - the same normalisation the application uses). Reversible: downgrade drops
the index and the column; nothing else changes.
"""
import re

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'f7c3d2a91b04'
down_revision = 'e4a1b9c07d52'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('orders', schema=None) as batch_op:
        batch_op.add_column(sa.Column('phone_digits', sa.String(length=30), nullable=True))
        batch_op.create_index(batch_op.f('ix_orders_phone_digits'), ['phone_digits'], unique=False)

    bind = op.get_bind()
    orders = sa.table('orders', sa.column('id', sa.Integer), sa.column('phone', sa.String), sa.column('phone_digits', sa.String))
    rows = bind.execute(sa.select(orders.c.id, orders.c.phone)).fetchall()
    for order_id, phone in rows:
        digits = re.sub(r"\D", "", phone or "")[:30] or None
        bind.execute(orders.update().where(orders.c.id == order_id).values(phone_digits=digits))


def downgrade():
    with op.batch_alter_table('orders', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_orders_phone_digits'))
        batch_op.drop_column('phone_digits')

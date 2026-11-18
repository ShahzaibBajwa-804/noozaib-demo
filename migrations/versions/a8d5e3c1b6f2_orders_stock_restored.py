"""orders.stock_restored: marks that a cancelled order's units were returned to stock

Revision ID: a8d5e3c1b6f2
Revises: f7c3d2a91b04
Create Date: 2026-10-04 15:00:00.000000

Adds one NOT NULL boolean (default false) so cancelling an order returns its units to stock
exactly once. Existing rows get false: legacy cancelled orders are NOT restored retroactively.
Reversible: downgrade drops the column.
"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'a8d5e3c1b6f2'
down_revision = 'f7c3d2a91b04'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('orders', schema=None) as batch_op:
        batch_op.add_column(sa.Column('stock_restored', sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade():
    with op.batch_alter_table('orders', schema=None) as batch_op:
        batch_op.drop_column('stock_restored')

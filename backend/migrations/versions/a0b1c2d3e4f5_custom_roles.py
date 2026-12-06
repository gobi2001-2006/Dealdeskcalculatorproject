"""custom_roles

Revision ID: a0b1c2d3e4f5
Revises: f9a0b1c2d3e4
Create Date: 2026-12-06 10:00:00.000000

Lets an Admin add roles (Admin -> Approval Workflow -> Add role). Until now roles.code was limited
by a CHECK to the eight fixed codes. The CHECK is replaced by a format rule: a lower-case code of
2-50 characters. Every existing code satisfies it. No row is changed.

Downgrade restores the fixed list; it fails while Admin-created roles still exist (delete them first).
"""

from typing import Sequence, Union

from alembic import op

revision: str = "a0b1c2d3e4f5"
down_revision: Union[str, Sequence[str], None] = "f9a0b1c2d3e4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

FIXED_CODES = "'admin', 'pricing_desk', 'presales', 'sales_lead', 'business_head', 'cfo', 'legal', 'ccxo'"

_DROP_CODE_CHECKS = """
DO $$
DECLARE r record;
BEGIN
    FOR r IN SELECT conname FROM pg_constraint
             WHERE conrelid = 'roles'::regclass AND contype = 'c'
               AND pg_get_constraintdef(oid) ILIKE '%code%'
    LOOP
        EXECUTE format('ALTER TABLE roles DROP CONSTRAINT %I', r.conname);
    END LOOP;
END $$;
"""


def upgrade() -> None:
    op.execute(_DROP_CODE_CHECKS)
    op.execute(
        "ALTER TABLE roles ADD CONSTRAINT ck_roles_ck_roles_code_allowed "
        "CHECK (code = lower(code) AND length(code) BETWEEN 2 AND 50)"
    )


def downgrade() -> None:
    op.execute(_DROP_CODE_CHECKS)
    op.execute(f"ALTER TABLE roles ADD CONSTRAINT ck_roles_ck_roles_code_allowed CHECK (code IN ({FIXED_CODES}))")

"""Offline schema and Alembic migration tests for Phase 1 Forgot Password changes."""

from __future__ import annotations

import io
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker

import app.models as models_pkg
from app.db.base import Base
from app.models.governance import User
from app.models.password_reset import PasswordResetToken

BACKEND_ROOT = Path(__file__).resolve().parent.parent
ALEMBIC_INI = str(BACKEND_ROOT / "alembic.ini")


def test_password_reset_model_and_user_token_version_registered():
    assert "PasswordResetToken" in models_pkg.__all__
    assert "password_reset_tokens" in Base.metadata.tables

    prt = Base.metadata.tables["password_reset_tokens"]
    cols = {c.name: c for c in prt.columns}
    assert set(cols) == {"id", "user_id", "token_hash", "expires_at", "used_at", "revoked_at", "created_at"}
    assert cols["token_hash"].type.length == 64
    assert not cols["user_id"].nullable
    assert not cols["token_hash"].nullable
    assert not cols["expires_at"].nullable
    assert cols["used_at"].nullable
    assert cols["revoked_at"].nullable
    assert not cols["created_at"].nullable

    assert prt.primary_key.name == "pk_password_reset_tokens"
    uq_names = {c.name for c in prt.constraints}
    assert "uq_password_reset_tokens_token_hash" in uq_names

    fks = list(prt.foreign_keys)
    assert len(fks) == 1
    assert fks[0].column.table.name == "users"
    assert fks[0].column.name == "id"
    assert fks[0].ondelete == "CASCADE"

    idx_map = {ix.name: [c.name for c in ix.columns] for ix in prt.indexes}
    assert idx_map["ix_password_reset_tokens_user_id"] == ["user_id"]
    assert idx_map["ix_password_reset_tokens_user_open"] == ["user_id", "used_at", "revoked_at"]

    users_tbl = Base.metadata.tables["users"]
    assert "token_version" in users_tbl.columns
    tv_col = users_tbl.columns["token_version"]
    assert not tv_col.nullable
    assert str(tv_col.server_default.arg) == "1"


def test_sqlite_ddl_and_defaults_for_password_reset():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    insp = inspect(engine)
    assert "password_reset_tokens" in insp.get_table_names()

    Session = sessionmaker(bind=engine)
    with Session() as db:
        u = User(email="reset.schema@example.test", full_name="Reset Schema", password_hash="x")
        db.add(u)
        db.commit()
        db.refresh(u)
        assert u.token_version == 1

        prt = PasswordResetToken(
            user_id=u.id,
            token_hash="a" * 64,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=30),
        )
        db.add(prt)
        db.commit()
        db.refresh(prt)
        assert prt.used_at is None
        assert prt.revoked_at is None
        assert prt.created_at is not None


def test_alembic_single_head_and_offline_sql():
    cfg = Config(ALEMBIC_INI)
    cfg.set_main_option("script_location", str(BACKEND_ROOT / "migrations"))
    sd = ScriptDirectory.from_config(cfg)
    heads = sd.get_heads()
    # a0b1c2d3e4f5 (custom roles) follows the password-reset revision.
    assert heads == ["a0b1c2d3e4f5"]
    assert sd.get_revision("a0b1c2d3e4f5").down_revision == "f9a0b1c2d3e4"

    rev = sd.get_revision("f9a0b1c2d3e4")
    assert rev is not None
    assert rev.down_revision == "f8a9b0c1d2e3"

    buf = io.StringIO()
    with redirect_stdout(buf):
        command.upgrade(cfg, "f8a9b0c1d2e3:f9a0b1c2d3e4", sql=True)
    sql_out = buf.getvalue()
    assert "ALTER TABLE users ADD COLUMN token_version INTEGER DEFAULT 1 NOT NULL" in sql_out
    assert "CREATE TABLE password_reset_tokens" in sql_out
    assert "uq_password_reset_tokens_token_hash" in sql_out
    assert "ix_password_reset_tokens_user_id" in sql_out
    assert "ix_password_reset_tokens_user_open" in sql_out

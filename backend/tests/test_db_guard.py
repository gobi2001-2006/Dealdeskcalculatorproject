"""Regression tests for the pytest PostgreSQL test database isolation guard."""

from __future__ import annotations

import os

import pytest

from tests import conftest as root_conftest


def test_accepts_exact_local_dealdesk_test(monkeypatch):
    url = "postgresql+psycopg://postgres:pw@127.0.0.1:5433/dealdesk_test"
    monkeypatch.setenv("TEST_DATABASE_URL", url)
    assert root_conftest._validated_test_url() == url

    localhost_url = "postgresql+psycopg://postgres@localhost:5433/dealdesk_test"
    monkeypatch.setenv("TEST_DATABASE_URL", localhost_url)
    assert root_conftest._validated_test_url() == localhost_url


@pytest.mark.parametrize(
    "bad_url",
    [
        "postgresql+psycopg://postgres:pw@127.0.0.1:5433/dealdesk_local",
        "postgresql+psycopg://postgres:pw@127.0.0.1:5433/dealdesk_other_test",
        "postgresql+psycopg://postgres:pw@127.0.0.1:5433/dealdesk_test_copy",
        "postgresql+psycopg://user:pw@ep-example.neon.tech/dealdesk_test?sslmode=require",
        "postgresql+psycopg://user:pw@ep-example.neon.tech/dealdeskdb?sslmode=require",
    ],
)
def test_rejects_non_dealdesk_test_or_remote_urls(monkeypatch, bad_url):
    monkeypatch.setenv("TEST_DATABASE_URL", bad_url)
    with pytest.raises(RuntimeError, match="dealdesk_test"):
        root_conftest._validated_test_url()


def test_pins_database_url_when_test_url_unset(monkeypatch):
    monkeypatch.delenv("TEST_DATABASE_URL", raising=False)
    assert root_conftest._validated_test_url() is None
    if not os.environ.get("TEST_DATABASE_URL"):
        assert os.environ.get("DATABASE_URL") == root_conftest._UNREACHABLE_URL

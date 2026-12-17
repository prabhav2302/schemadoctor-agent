"""Shared fixtures: an isolated copy of the toy DB per test session."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session", autouse=True)
def _isolated_target_db(tmp_path_factory: pytest.TempPathFactory):
    """Seed a fresh database in a temp dir so tests never touch data/shop.db."""
    from data.seed_toy_db import build

    tmp = tmp_path_factory.mktemp("db")
    db_path = tmp / "shop.db"
    build(db_path)
    # fetch_slow_query_log reads the committed JSON in data/; keep cwd at repo root.
    os.chdir(ROOT)
    os.environ["SCHEMADOCTOR_TARGET_DB"] = str(db_path)
    os.environ.setdefault("GOOGLE_CLOUD_PROJECT", "test-project")
    os.environ.setdefault("GOOGLE_GENAI_USE_VERTEXAI", "true")
    from schemadoctor.config import get_settings

    get_settings.cache_clear()
    yield
    shutil.rmtree(tmp, ignore_errors=True)


@pytest.fixture
def fresh_target_db(tmp_path: Path):
    """Function-scoped throwaway DB for tests that mutate the schema."""
    from data.seed_toy_db import build
    from schemadoctor.config import get_settings

    previous = os.environ["SCHEMADOCTOR_TARGET_DB"]
    db_path = tmp_path / "shop_mut.db"
    build(db_path)
    os.environ["SCHEMADOCTOR_TARGET_DB"] = str(db_path)
    get_settings.cache_clear()
    yield db_path
    os.environ["SCHEMADOCTOR_TARGET_DB"] = previous
    get_settings.cache_clear()

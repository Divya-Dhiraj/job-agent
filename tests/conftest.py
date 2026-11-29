import shutil
from pathlib import Path

import pytest

from jobagent import config, db

FIXTURE_CONFIG = Path(__file__).parent / "fixtures" / "config"


@pytest.fixture(autouse=True)
def temp_db(tmp_path, monkeypatch):
    """Every test gets its own SQLite file; never touches data/jobagent.db."""
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "test.db")
    db.engine.cache_clear()
    yield tmp_path / "test.db"
    db.engine.cache_clear()


@pytest.fixture(autouse=True)
def test_config(tmp_path, monkeypatch):
    """Every test gets its own copy of a made-up person's settings (config + answer bank) — never the real user's,
    so tests pass on any computer and never change your own settings."""
    cfg = tmp_path / "config"
    cfg.mkdir()
    for name in config.PERSONAL_CONFIGS:
        shutil.copy(FIXTURE_CONFIG / f"{name}.yaml", cfg / f"{name}.yaml")
    monkeypatch.setattr(config, "CONFIG_DIR", cfg)
    from jobagent import profile_schema
    bank = tmp_path / "answer_bank.yaml"
    shutil.copy(FIXTURE_CONFIG / "answer_bank.yaml", bank)
    monkeypatch.setattr(profile_schema, "ANSWER_BANK_PATH", bank)
    config.load.cache_clear()
    yield cfg
    config.load.cache_clear()

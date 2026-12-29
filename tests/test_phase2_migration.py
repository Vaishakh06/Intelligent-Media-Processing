import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from alembic.script import ScriptDirectory
from alembic.config import Config


def test_migration_chain_valid():
    """Verify Alembic migration chain is valid (no missing revisions)."""
    config = Config("alembic.ini")
    script_dir = ScriptDirectory.from_config(config)
    revisions = list(script_dir.walk_revisions())
    assert len(revisions) >= 1
    heads = script_dir.get_heads()
    assert "0002_add_rq_job_id" in heads


def test_migration_has_upgrade_downgrade():
    """Verify migration module has upgrade and downgrade functions."""
    config = Config("alembic.ini")
    script_dir = ScriptDirectory.from_config(config)
    revision = script_dir.get_revision("0001_initial")
    assert revision is not None
    assert revision.down_revision is None
    assert hasattr(revision.module, "upgrade")
    assert hasattr(revision.module, "downgrade")


def test_alembic_ini_uses_env_var():
    """Verify alembic.ini references DATABASE_URL environment variable."""
    with open("alembic.ini") as f:
        content = f.read()
    assert "DATABASE_URL" in content

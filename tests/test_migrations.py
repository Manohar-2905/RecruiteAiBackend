import io
from pathlib import Path

from alembic import command
from alembic.config import Config


def test_offline_migration_generates_forced_rls_and_tenant_constraints():
    output = io.StringIO()
    config = Config(str(Path(__file__).parents[1] / "alembic.ini"), output_buffer=output)
    command.upgrade(config, "head", sql=True)
    sql = output.getvalue()
    assert "ALTER TABLE candidates FORCE ROW LEVEL SECURITY" in sql
    assert "ALTER TABLE proposals FORCE ROW LEVEL SECURITY" in sql
    assert "current_setting('app.user_id', true)" in sql
    assert "FOREIGN KEY(org_id, candidate_id) REFERENCES candidates (org_id, id)" in sql
    assert "CREATE TABLE rate_buckets" in sql

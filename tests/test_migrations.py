import os
import subprocess
import sys
from pathlib import Path

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect

from app import models  # noqa: F401
from app.db import Base


def test_migrations_match_models_and_round_trip(tmp_path):
    url = f'sqlite:///{tmp_path / "migration.db"}'
    env = {**os.environ, 'DATABASE_URL': url}
    root = Path(__file__).resolve().parents[1]
    def alembic(*args):
        subprocess.run([sys.executable, '-m', 'alembic', *args], cwd=root, env=env, check=True, capture_output=True, text=True)
    alembic('upgrade', 'head')
    engine = create_engine(url)
    try:
        assert 'alembic_version' in inspect(engine).get_table_names()
        assert set(inspect(engine).get_table_names()) == set(Base.metadata.tables) | {'alembic_version'}
        with engine.connect() as connection:
            assert compare_metadata(MigrationContext.configure(connection), Base.metadata) == []
        alembic('downgrade', 'base')
        assert inspect(engine).get_table_names() == ['alembic_version']
        alembic('upgrade', 'head')
    finally:
        engine.dispose()


def test_application_identity_migration_preserves_existing_records(tmp_path):
    from sqlalchemy import text
    url = f'sqlite:///{tmp_path / "adoption.db"}'
    env = {**os.environ, 'DATABASE_URL': url}
    root = Path(__file__).resolve().parents[1]
    def alembic(*args):
        subprocess.run([sys.executable, '-m', 'alembic', *args], cwd=root, env=env, check=True, capture_output=True, text=True)
    alembic('upgrade', '0004')
    engine = create_engine(url)
    try:
        with engine.begin() as connection:
            connection.execute(text("INSERT INTO organizations (id, name, created_at) VALUES ('o', 'Legacy', CURRENT_TIMESTAMP)"))
            connection.execute(text("INSERT INTO projects (id, organization_id, name, slug, api_enabled, created_at) VALUES ('p', 'o', 'Legacy', 'legacy', true, CURRENT_TIMESTAMP)"))
            connection.execute(text("INSERT INTO collections (id, project_id, name, schema_json, created_at) VALUES ('c', 'p', 'notes', '{}', CURRENT_TIMESTAMP)"))
            connection.execute(text("INSERT INTO records (id, project_id, collection_id, data, raw_size_bytes, stored_size_bytes, shard_key, created_at, updated_at) VALUES ('r', 'p', 'c', '{\"title\":\"preserved\"}', 21, 21, 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"))
        alembic('upgrade', 'head')
        with engine.connect() as connection:
            assert connection.execute(text('SELECT app_auth_enabled FROM projects')).scalar_one() == 0
            assert connection.execute(text('SELECT app_users_enabled FROM collections')).scalar_one() == 0
            record = connection.execute(text('SELECT data, app_user_id FROM records')).one()
            assert 'preserved' in record[0] and record[1] is None
        alembic('downgrade', '0004')
        with engine.connect() as connection:
            assert 'preserved' in connection.execute(text('SELECT data FROM records')).scalar_one()
        alembic('upgrade', 'head')
    finally:
        engine.dispose()

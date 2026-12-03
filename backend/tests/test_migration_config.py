from alembic import command
from sqlalchemy.engine import make_url

from backend.app.infrastructure.config import resolve_database_url
from backend.app.infrastructure.persistence.database import _alembic_config


def test_encoded_credentials_survive_composition_and_offline_migration(capsys):
    password = "example @%/+:"
    url = resolve_database_url({"POSTGRES_USER": "test user", "POSTGRES_PASSWORD": password})
    assert make_url(url).password == password
    assert make_url(url).username == "test user"

    config = _alembic_config(url)
    command.upgrade(config, "head", sql=True)
    output = capsys.readouterr()
    assert "CREATE TABLE workspaces" in output.out
    assert "example" not in output.out + output.err

"""Restore a pending FIXTURE payment into a fresh database and finish it in new CLI processes."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from psycopg import pq
from psycopg.conninfo import conninfo_to_dict
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from tests.isolated_postgres import temporary_database


def cli(database_url: str, *args: str):
    env = dict(os.environ, DATABASE_URL=database_url, PAYMENTOPS_SOURCE="FIXTURE", PAYMENTOPS_ALLOW_PAID_AI="0",
               PAYMENTOPS_TEST_READS="0", PAYMENTOPS_TEST_WRITES="0", PAYMENTOPS_AUTO_MIGRATE="0")
    result = subprocess.run(
        [sys.executable, "-m", "backend.app.presentation.cli", *args],
        env=env, check=True, stdout=subprocess.PIPE, text=True,
    )
    return json.loads(result.stdout)


def archive_tool(database_url: str, program: str, archive: Path, container: str | None):
    url = make_url(database_url)
    options = conninfo_to_dict(url.set(drivername="postgresql").render_as_string(hide_password=False))
    variables = {opt.keyword.decode(): opt.envvar.decode() for opt in pq.Conninfo.get_defaults() if opt.envvar}
    database = options.pop("dbname")
    connection_env = {variables[key]: value for key, value in options.items()}
    cmd = []
    if container:
        cmd = ["docker", "exec", "-i"]
        for key in connection_env:
            cmd.extend(["--env", key])
        cmd.append(container)
    cmd.extend([program, "--dbname", database])
    env = os.environ | connection_env
    if program == "pg_dump":
        with archive.open("wb") as output:
            subprocess.run(cmd + ["--format=custom"], stdout=output, env=env, check=True)
    else:
        with archive.open("rb") as input_file:
            subprocess.run(cmd + ["--exit-on-error"], stdin=input_file, env=env, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--postgres-container", help="Run matching PostgreSQL client tools inside the test DB container")
    args = parser.parse_args()
    admin = os.environ.get("TEST_DATABASE_URL")
    if not admin:
        raise SystemExit("Set TEST_DATABASE_URL to a test connection with CREATEDB.")
    with temporary_database(admin) as source, temporary_database(admin) as target, TemporaryDirectory() as directory:
        cli(source, "migrate")
        cli(source, "seed")
        action = cli(source, "approve", "--case-id", "ob:BR-1042:full", "--revision", "2", "--amount-minor", "690000")
        selector = ("--action-id", action["action_id"])
        cli(source, "execute", *selector)
        pending = cli(source, "overview")
        assert pending["actions"][0]["status"] == "pending" and pending["metrics"]["recovered_minor"] == 0
        dump = Path(directory) / "fixture.dump"
        archive_tool(source, "pg_dump", dump, args.postgres_container)
        archive_tool(target, "pg_restore", dump, args.postgres_container)
        assert cli(target, "overview")["actions"] == pending["actions"]
        cli(target, "execute", *selector)
        cli(target, "settle", *selector)
        assert cli(target, "overview")["metrics"]["recovered_minor"] == 0
        cli(target, "verify", *selector)
        cli(target, "verify", *selector)
        final = cli(target, "overview")
        assert final["metrics"]["recovered_minor"] == 690000 and final["metrics"]["recovered_count"] == 1
        assert cli(target, "overview", "--profile", "workshop")["metrics"]["recovered_minor"] == 0
        engine = create_engine(target)
        try:
            with engine.connect() as conn:
                assert conn.scalar(text("SELECT count(*) FROM fixture_payments")) == 1
        finally:
            engine.dispose()
    print("Restored pending payment verified once for 6900 RUB. Workshop total 0 RUB.")


if __name__ == "__main__":
    main()

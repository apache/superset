# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.
"""Creates one metadata database per pytest-xdist worker for the integration
tests (PostgreSQL only).

Builds ``<database>_template`` from scratch (the schemas ``setup-postgres``
creates, then ``superset db upgrade``, ``superset init`` and
``superset load-test-users`` against it), then clones it into
``<database>_gw0`` ... ``<database>_gw<N-1>`` with ``CREATE DATABASE ...
TEMPLATE``. PostgreSQL refuses to copy a database other sessions are
connected to, so the template is a database of its own rather than the base
one, which the Celery worker started by CI keeps a connection to.

Usage: python scripts/integration_test_databases.py <workers>
Reads the base URI from SUPERSET__SQLALCHEMY_DATABASE_URI.
"""

from __future__ import annotations

import os
import subprocess
import sys

from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL

from superset.databases.utils import make_url_safe

# Created empty by setup-postgres in .github/workflows/bashlib.sh; SQL Lab
# tests write into them.
SCHEMAS = ("sqllab_test_db", "admin_database")


def _recreate_database(admin_url: URL, name: str, template: str | None) -> None:
    engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        clause = f' TEMPLATE "{template}"' if template else ""
        conn.execute(text(f'CREATE DATABASE "{name}"{clause}'))
    engine.dispose()


def main(workers: int) -> None:
    base = make_url_safe(os.environ["SUPERSET__SQLALCHEMY_DATABASE_URI"])
    if base.get_backend_name() != "postgresql":
        sys.exit("Per-worker test databases are only supported on PostgreSQL.")
    database = base.database or ""
    admin = base.set(database="postgres")
    template = f"{database}_template"

    _recreate_database(admin, template, None)
    template_url = base.set(database=template)
    engine = create_engine(template_url)
    with engine.begin() as conn:
        for schema in SCHEMAS:
            conn.execute(text(f"CREATE SCHEMA {schema}"))
    engine.dispose()

    env = {
        **os.environ,
        "SUPERSET__SQLALCHEMY_DATABASE_URI": template_url.render_as_string(
            hide_password=False
        ),
    }
    for command in (["db", "upgrade"], ["init"], ["load-test-users"]):
        subprocess.run(["superset", *command], env=env, check=True)  # noqa: S603, S607

    for index in range(workers):
        _recreate_database(admin, f"{database}_gw{index}", template)
    print(f"Created {workers} worker database(s) from {template}")


if __name__ == "__main__":
    main(int(sys.argv[1]))

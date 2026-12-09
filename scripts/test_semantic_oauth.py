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

"""Run OAuth row-lock regressions in a dedicated, disposable CI database."""

import os
import subprocess
import sys

from sqlalchemy import create_engine, text

from superset.databases.utils import make_url_safe


def main() -> int:
    """Provision an isolated schema so fixtures cannot drop application tables."""
    url = make_url_safe(os.environ["SL_OAUTH_ADMIN_DATABASE_URI"].strip())
    engine = create_engine(url, isolation_level="AUTOCOMMIT")
    if engine.dialect.name not in {"postgresql", "mysql"}:
        raise ValueError("OAuth row-lock CI requires PostgreSQL or MySQL")
    database = "sl_oauth_tests"
    with engine.connect() as connection:
        connection.execute(text(f"CREATE DATABASE {database}"))
    try:
        return subprocess.run(  # noqa: S603
            [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "--disable-warnings",
                "-n",
                "0",
                "tests/unit_tests/semantic_layers/oauth2_client_test.py",
                "tests/unit_tests/semantic_layers/oauth2_validation_test.py",
                "tests/unit_tests/migrations/test_extension_storage_store.py",
            ],
            env={
                **os.environ,
                "SL_OAUTH_TEST_DATABASE_URI": url.set(
                    database=database
                ).render_as_string(hide_password=False),
            },
            check=False,
        ).returncode
    finally:
        with engine.connect() as connection:
            connection.execute(text(f"DROP DATABASE {database}"))
        engine.dispose()


if __name__ == "__main__":
    sys.exit(main())

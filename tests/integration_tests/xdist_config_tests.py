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
"""Per-worker DB URIs for running the integration tests under pytest-xdist."""

import pytest

# superset_test_config is `# type: ignore` as a whole, so mypy can't see it.
from tests.integration_tests.superset_test_config import (  # type: ignore[attr-defined]
    xdist_worker_uris,
)

SQLITE_METADATA = "sqlite:////tmp/superset.db?check_same_thread=true"
SQLITE_EXAMPLES = "sqlite:////tmp/examples.db?check_same_thread=true"
POSTGRES = "postgresql://superset:superset@localhost:5432/superset"
MYSQL = "mysql://superset:superset@localhost:3306/superset"


def test_sqlite_files_get_a_copy_per_worker() -> None:
    assert xdist_worker_uris(SQLITE_METADATA, SQLITE_EXAMPLES, "gw1") == (
        "sqlite:////tmp/superset_gw1.db?check_same_thread=true",
        "sqlite:////tmp/examples_gw1.db?check_same_thread=true",
    )


def test_relative_sqlite_path_is_refused() -> None:
    # Flask-SQLAlchemy would open it under the instance folder, while the
    # migrations and the examples engine use the CWD.
    with pytest.raises(RuntimeError, match="absolute path"):
        xdist_worker_uris("sqlite:///test.db", SQLITE_EXAMPLES, "gw0")
    with pytest.raises(RuntimeError, match="absolute path"):
        xdist_worker_uris(SQLITE_METADATA, "sqlite:///examples.db", "gw0")


@pytest.mark.parametrize(
    "metadata_uri, examples_uri",
    [
        # Workers would all write the same metadata rows.
        (POSTGRES, POSTGRES),
        (MYSQL, MYSQL),
        # Mixed backends: SQLite metadata, but every worker would share one
        # examples DB, so one worker's teardown drops tables another uses.
        (SQLITE_METADATA, POSTGRES),
        (SQLITE_METADATA, MYSQL),
        # Nothing on disk to copy.
        ("sqlite://", "sqlite://"),
        (SQLITE_METADATA, "sqlite:///:memory:"),
    ],
)
def test_unisolated_backends_are_refused(metadata_uri: str, examples_uri: str) -> None:
    with pytest.raises(RuntimeError, match="file-based SQLite"):
        xdist_worker_uris(metadata_uri, examples_uri, "gw0")

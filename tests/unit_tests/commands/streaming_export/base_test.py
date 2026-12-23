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
"""Unit tests for the shared streaming CSV export helpers."""

import codecs
from typing import Any

import pytest
from pytest_mock import MockerFixture
from sqlalchemy.exc import OperationalError

from superset.commands.streaming_export.base import (
    _is_customer_caused_db_error,
    BaseStreamingCSVExportCommand,
    encode_csv_stream,
)


def test_encode_csv_stream_writes_bom_once() -> None:
    """utf-8-sig writes a single BOM at the start, not one per chunk."""
    chunks = ["name;city\r\n", "Müller;Köln\r\n", "Weiß;Zürich\r\n"]

    data = b"".join(encode_csv_stream(chunks, "utf-8-sig"))

    assert data.startswith(codecs.BOM_UTF8)
    assert data.count(codecs.BOM_UTF8) == 1
    assert data == codecs.BOM_UTF8 + "".join(chunks).encode("utf-8")


def test_encode_csv_stream_skips_empty_chunks() -> None:
    """Empty chunks don't produce empty byte chunks in the response body."""
    encoded = list(encode_csv_stream(["", "a,b\r\n", ""], "utf-8"))

    assert encoded == [b"a,b\r\n"]


@pytest.mark.parametrize("encoding", ["utf-8", "latin-1", "cp1252", "utf-16"])
def test_encode_csv_stream_uses_configured_encoding(encoding: str) -> None:
    """The streamed bytes match encoding the whole file in one go."""
    chunks = ["name,city\r\n", "Müller,Köln\r\n"]

    data = b"".join(encode_csv_stream(chunks, encoding))

    assert data == "".join(chunks).encode(encoding)


def test_is_customer_caused_db_error_matches_account_suspension() -> None:
    """A Snowflake billing-suspension error is flagged as customer-caused."""
    ex = OperationalError(
        "SELECT 1",
        {},
        Exception(
            "000666 (57014): Your account is suspended due to lack of payment method."
        ),
    )

    assert _is_customer_caused_db_error(ex) is True


def test_is_customer_caused_db_error_ignores_other_db_errors() -> None:
    """A generic DBAPI error is not flagged as customer-caused."""
    ex = OperationalError("SELECT 1", {}, Exception("connection reset by peer"))

    assert _is_customer_caused_db_error(ex) is False


def test_is_customer_caused_db_error_ignores_non_dbapi_errors() -> None:
    """Non-DBAPIError exceptions (e.g. plain bugs) are never flagged."""
    assert _is_customer_caused_db_error(ValueError("boom")) is False


class _FailingExportCommand(BaseStreamingCSVExportCommand):
    def validate(self) -> None:
        pass

    def _get_sql_and_database(self) -> tuple[str, Any, str | None, str | None]:
        return "SELECT 1", None, None, None

    def _get_row_limit(self) -> int | None:
        return None


@pytest.mark.parametrize(
    "message, expected_level",
    [
        (
            "000666 (57014): Your account is suspended due to lack of payment method.",
            "warning",
        ),
        (
            "000604 (57014): SQL execution canceled: Statement reached its "
            "statement or warehouse timeout of 300 second(s) and was canceled.",
            "warning",
        ),
        ("connection reset by peer", "error"),
    ],
)
def test_csv_generator_log_level_depends_on_error_cause(
    mocker: MockerFixture, message: str, expected_level: str
) -> None:
    """Customer-caused DB errors log at WARNING, other errors at ERROR."""
    mocker.patch("superset.commands.streaming_export.base._reload_detached_acting_user")
    logger = mocker.patch("superset.commands.streaming_export.base.logger")
    command = _FailingExportCommand()
    mocker.patch.object(
        command,
        "_execute_query_and_stream",
        side_effect=OperationalError("SELECT 1", {}, Exception(message)),
    )

    output = "".join(command.run()())

    assert output.startswith("__STREAM_ERROR__")
    other_level = "error" if expected_level == "warning" else "warning"
    assert getattr(logger, expected_level).call_count == 2
    getattr(logger, other_level).assert_not_called()

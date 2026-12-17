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
from __future__ import annotations

import codecs
import re
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask
from pytest_mock import MockerFixture

from superset.app import SupersetApp
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import SupersetSecurityException


def _disposition_filename(form_filename: str | None) -> str:
    """Return the filename rendered into a streaming CSV Content-Disposition."""
    from superset.sqllab.api import SqlLabRestApi

    app = Flask(__name__)
    app.config["CSV_EXPORT"] = {"encoding": "utf-8"}
    with (
        app.app_context(),
        patch("superset.sqllab.api.StreamingSqlResultExportCommand") as command_cls,
    ):
        command = command_cls.return_value
        command.run.return_value = lambda: iter([""])
        response = SqlLabRestApi._create_streaming_csv_response(
            MagicMock(), client_id="abc123", filename=form_filename
        )
    disposition = response.headers["Content-Disposition"]
    match = re.search(r'filename="([^"]*)"', disposition)
    assert match is not None, disposition
    return match.group(1)


def test_streaming_csv_sanitizes_user_filename() -> None:
    """A path-y / header-injecting filename is sanitized before the header."""
    filename = _disposition_filename('../../etc/pa"ss\r\nSet-Cookie: x.csv')

    for bad in ("/", "\\", '"', "\r", "\n", ".."):
        assert bad not in filename


def test_streaming_csv_preserves_normal_filename() -> None:
    """A normal filename passes through unchanged."""
    assert _disposition_filename("my_results.csv") == "my_results.csv"


def test_streaming_csv_falls_back_when_filename_empty() -> None:
    """An all-unsafe filename collapses to the generated default, not empty."""
    filename = _disposition_filename("///")

    assert filename.startswith("sqllab_abc123_")
    assert filename.endswith(".csv")


def test_streaming_csv_body_uses_csv_export_encoding() -> None:
    """The streamed body honors CSV_EXPORT encoding, writing the BOM once."""
    from superset.sqllab.api import SqlLabRestApi

    chunks = ["name;city\r\n", "Müller;Köln\r\n"]
    app = Flask(__name__)
    app.config["CSV_EXPORT"] = {"encoding": "utf-8-sig", "sep": ";"}
    with (
        app.app_context(),
        patch("superset.sqllab.api.StreamingSqlResultExportCommand") as command_cls,
    ):
        command = command_cls.return_value
        command.run.return_value = lambda: iter(chunks)
        response = SqlLabRestApi._create_streaming_csv_response(
            MagicMock(), client_id="abc123", filename="results.csv"
        )
        body = b"".join(response.iter_encoded())

    assert body == codecs.BOM_UTF8 + "".join(chunks).encode("utf-8")


def test_format_sql_template_params_filters(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    ``_filters`` in the format request's ``template_params`` reach
    ``filter_values``, as they do when the query is run.
    """
    from sqlalchemy.dialects import postgresql

    database = mocker.MagicMock()
    database.backend = "postgresql"
    database.db_engine_spec.engine = "postgresql"
    database.get_dialect.return_value = postgresql.dialect()
    mocker.patch(
        "superset.sqllab.api.DatabaseDAO.find_by_id",
        return_value=database,
    )
    mocker.patch("superset.sqllab.api.security_manager.raise_for_access")

    response = client.post(
        "/api/v1/sqllab/format_sql/",
        json={
            "sql": (
                "SELECT * FROM sales "
                "WHERE region IN {{ filter_values('region') | where_in }}"
            ),
            "database_id": 1,
            "template_params": (
                '{"_filters": [{"col": "region", "op": "IN", "val": ["North"]}]}'
            ),
        },
    )

    assert response.status_code == 200
    assert "region IN ('North')" in response.json["result"]


def test_format_sql_checks_access_before_rendering(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Partition-macro tables must be checked before Jinja rendering, as those
    macros run statements against the database upon rendering (everything
    else is checked on the rendered text).
    """
    database = mocker.MagicMock()
    database.db_engine_spec.engine = "presto"
    mocker.patch(
        "superset.sqllab.api.DatabaseDAO.find_by_id",
        return_value=database,
    )
    from superset.jinja_context import PrestoTemplateProcessor

    mocker.patch(
        "superset.jinja_context.get_template_processor",
        side_effect=lambda database: PrestoTemplateProcessor(database=database),
    )
    process_template = mocker.patch.object(PrestoTemplateProcessor, "process_template")
    raise_for_access = mocker.patch(
        "superset.sqllab.api.security_manager.raise_for_access",
        side_effect=SupersetSecurityException(
            SupersetError(
                error_type=SupersetErrorType.TABLE_SECURITY_ACCESS_ERROR,
                message="You need access to the following tables: `s.t`",
                level=ErrorLevel.ERROR,
            )
        ),
    )

    response = client.post(
        "/api/v1/sqllab/format_sql/",
        json={
            "sql": "SELECT '{{ presto.latest_partition('s.t') }}'",
            "database_id": 1,
            "template_params": '{"foo": "bar"}',
        },
    )

    assert response.status_code == 403
    raise_for_access.assert_called_once()
    assert raise_for_access.call_args.kwargs["force_dataset_match"] is True
    assert raise_for_access.call_args.kwargs["allow_editorship"] is False
    assert raise_for_access.call_args.kwargs["reject_unscoped_sql"] is True
    process_template.assert_not_called()


REASON_REQUIRED = "A reason is required to download data."


def _export_result() -> dict[str, Any]:
    query = MagicMock()
    query.name = "my query"
    return {"query": query, "data": "a,b\n1,2\n", "count": 1}


def test_export_csv_requires_download_reason(
    app: SupersetApp,
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """With the setting on the GET export is refused (400) until a reason is sent."""
    mocker.patch.dict(app.config, {"REQUIRE_DOWNLOAD_REASON": True})
    command_cls = mocker.patch("superset.sqllab.api.SqlResultExportCommand")
    command_cls.return_value.run.return_value = _export_result()

    response = client.get("/api/v1/sqllab/export/abc/")
    assert response.status_code == 400
    assert response.json["errors"][0]["message"] == REASON_REQUIRED
    command_cls.assert_not_called()

    response = client.get("/api/v1/sqllab/export/abc/?download_reason=WP-1")
    assert response.status_code == 200
    command_cls.assert_called_once_with(client_id="abc")


def test_export_csv_without_reason_when_setting_off(
    app: SupersetApp,
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    mocker.patch.dict(app.config, {"REQUIRE_DOWNLOAD_REASON": False})
    command_cls = mocker.patch("superset.sqllab.api.SqlResultExportCommand")
    command_cls.return_value.run.return_value = _export_result()

    response = client.get("/api/v1/sqllab/export/abc/")
    assert response.status_code == 200
    command_cls.assert_called_once_with(client_id="abc")


def test_export_streaming_requires_download_reason(
    app: SupersetApp,
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """The POST streaming export accepts the reason as a form field."""
    mocker.patch.dict(app.config, {"REQUIRE_DOWNLOAD_REASON": True})
    command_cls = mocker.patch("superset.sqllab.api.StreamingSqlResultExportCommand")
    command_cls.return_value.run.return_value = lambda: iter(["a,b\n"])

    response = client.post(
        "/api/v1/sqllab/export_streaming/", data={"client_id": "abc"}
    )
    assert response.status_code == 400
    assert response.json["errors"][0]["message"] == REASON_REQUIRED
    command_cls.assert_not_called()

    response = client.post(
        "/api/v1/sqllab/export_streaming/",
        data={"client_id": "abc", "download_reason": "WP-1"},
    )
    assert response.status_code == 200
    command_cls.assert_called_once()


def test_format_sql_skips_dataset_match_when_disabled(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """SQL formatting follows ``SQLLAB_REQUIRE_DATASET_MATCH``.

    Editorship stays excluded when the flag is off. Dropping
    ``allow_editorship=False`` fails this assertion.
    """
    from flask import current_app

    database = mocker.MagicMock()
    database.db_engine_spec.engine = "presto"
    mocker.patch(
        "superset.sqllab.api.DatabaseDAO.find_by_id",
        return_value=database,
    )
    processor = mocker.MagicMock()
    processor.process_template.side_effect = lambda sql, **_kwargs: sql
    processor.env.parse.return_value.find_all.return_value = []
    mocker.patch(
        "superset.jinja_context.get_template_processor",
        return_value=processor,
    )
    raise_for_access = mocker.patch(
        "superset.sqllab.api.security_manager.raise_for_access",
    )

    with patch.dict(current_app.config, {"SQLLAB_REQUIRE_DATASET_MATCH": False}):
        response = client.post(
            "/api/v1/sqllab/format_sql/",
            json={
                "sql": "SELECT 1",
                "database_id": 1,
                "template_params": '{"foo": "bar"}',
            },
        )

    assert response.status_code == 200
    assert raise_for_access.call_args.kwargs["force_dataset_match"] is False
    assert raise_for_access.call_args.kwargs["allow_editorship"] is False
    assert raise_for_access.call_args.kwargs["reject_unscoped_sql"] is True


@pytest.mark.parametrize(
    "template_params",
    [
        "[1, 2]",
        "5",
        '"abc"',
        "true",
        "null",
    ],
)
def test_format_sql_non_dict_template_params(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
    template_params: str,
) -> None:
    """Non-dict JSON template_params must not cause a 500 TypeError."""
    database = mocker.MagicMock()
    database.db_engine_spec.engine = "presto"
    mocker.patch(
        "superset.sqllab.api.DatabaseDAO.find_by_id",
        return_value=database,
    )
    raise_for_access = mocker.patch(
        "superset.sqllab.api.security_manager.raise_for_access",
    )
    get_template_processor = mocker.patch(
        "superset.sqllab.api.get_template_processor",
    )

    response = client.post(
        "/api/v1/sqllab/format_sql/",
        json={
            "sql": "SELECT 1",
            "database_id": 1,
            "template_params": template_params,
        },
    )

    assert response.status_code == 200
    raise_for_access.assert_not_called()
    get_template_processor.assert_not_called()


def test_format_sql_reports_a_render_time_template_error(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    An expression the template cannot evaluate is reported, not crashed on.

    ``{{ ('abc'|int(default=none)) + 1 }}`` is how the docs say to coerce a
    parameter, and the ``None`` arrives whenever that parameter is absent.
    Before ``process_template``'s render step answered such a failure with a
    template error, the raw ``TypeError`` left this route as a 500. It gets
    the 422 a failing macro gets here.
    """
    from superset.jinja_context import JinjaTemplateProcessor
    from superset.models.core import Database

    database = Database(id=1, database_name="my_database", sqlalchemy_uri="sqlite://")
    mocker.patch(
        "superset.sqllab.api.DatabaseDAO.find_by_id",
        return_value=database,
    )
    mocker.patch("superset.sqllab.api.security_manager.raise_for_access")
    mocker.patch(
        "superset.jinja_context.get_template_processor",
        return_value=JinjaTemplateProcessor(database=database),
    )

    response = client.post(
        "/api/v1/sqllab/format_sql/",
        json={
            "sql": "SELECT {{ ('abc'|int(default=none)) + 1 }}",
            "database_id": 1,
            "template_params": '{"foo": "bar"}',
        },
    )

    assert response.status_code == 422
    assert "Jinja2 template error (TypeError)" in response.json["errors"][0]["message"]


def test_format_sql_checks_and_formats_one_render(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    The template is rendered once, the access check receives that rendered
    text, and the same text is what gets formatted, even when the template
    renders differently from one call to the next.
    """
    from superset.sql.parse import SQLScript

    database = mocker.MagicMock()
    database.db_engine_spec.engine = "sqlite"
    mocker.patch(
        "superset.sqllab.api.DatabaseDAO.find_by_id",
        return_value=database,
    )
    get_template_processor = mocker.patch(
        "superset.jinja_context.get_template_processor"
    )
    processor = get_template_processor.return_value
    processor.env.parse.return_value.find_all.return_value = []
    processor.process_template.side_effect = ["SELECT 1", "SELECT 2"]
    raise_for_access = mocker.patch(
        "superset.sqllab.api.security_manager.raise_for_access"
    )

    response = client.post(
        "/api/v1/sqllab/format_sql/",
        json={
            "sql": "SELECT {{ n }}",
            "database_id": 1,
            "template_params": '{"n": 1}',
        },
    )

    assert response.status_code == 200
    assert response.json["result"] == SQLScript("SELECT 1", "sqlite").format()
    processor.process_template.assert_called_once_with("SELECT {{ n }}", n=1)
    raise_for_access.assert_called_once_with(
        database=database,
        sql="SELECT {{ n }}",
        catalog=None,
        schema=None,
        template_params={"n": 1},
        force_dataset_match=True,
        allow_editorship=False,
        reject_unscoped_sql=True,
        rendered_sql="SELECT 1",
    )


def test_export_csv_non_ascii_query_name(
    app: SupersetApp,
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """Non-ASCII SQL Lab query names emit an ASCII fallback and RFC 5987 filename*."""
    mocker.patch.dict(app.config, {"REQUIRE_DOWNLOAD_REASON": False})
    export_result = _export_result()
    export_result["query"].name = "Résumé"
    command_cls = mocker.patch("superset.sqllab.api.SqlResultExportCommand")
    command_cls.return_value.run.return_value = export_result

    response = client.get("/api/v1/sqllab/export/abc/")
    assert response.status_code == 200
    assert response.headers["Content-Disposition"] == (
        "attachment; filename=\"Resume.csv\"; filename*=UTF-8''R%C3%A9sum%C3%A9.csv"
    )


@pytest.mark.parametrize("engine", ["doris", "pydoris"])
def test_format_sql_doris_sample_variance(
    client: Any, full_api_access: None, engine: str
) -> None:
    """View query formatting must preserve the guarded sample aggregate."""
    sql = (
        "SELECT CASE WHEN COUNT(`sales amount`) < 2 THEN NULL "
        "ELSE VAR_SAMP(`sales amount`) END AS `sample variance` FROM sales"
    )

    response = client.post(
        "/api/v1/sqllab/format_sql/", json={"sql": sql, "engine": engine}
    )

    assert response.status_code == 200
    assert " ".join(response.json["result"].split()) == sql

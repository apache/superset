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
import logging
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
        side_effect=lambda database: PrestoTemplateProcessor(database),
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


def _post_execute_with_access_failure(
    mocker: MockerFixture, client: Any, failure: Exception
) -> tuple[Any, MagicMock]:
    """Post a query whose access check raises ``failure``; nothing is run."""
    from superset.commands.sql_lab.execute import ExecuteSqlCommand
    from superset.sqllab.api import SqlLabRestApi

    mocker.patch("superset.commands.sql_lab.execute.db")
    execution_context = MagicMock()
    execution_context.template_params = {}
    execution_context.database.db_engine_spec.engine = "sqlite"
    query_dao = MagicMock()
    query_dao.find_one_or_none.return_value = None
    access_validator = MagicMock()
    access_validator.validate.side_effect = failure
    sql_query_render = MagicMock()
    sql_query_render.render.return_value = "SELECT * FROM secret_payroll"
    sql_json_executor = MagicMock()
    command = ExecuteSqlCommand(
        execution_context=execution_context,
        query_dao=query_dao,
        database_dao=MagicMock(),
        access_validator=access_validator,
        sql_query_render=sql_query_render,
        sql_json_executor=sql_json_executor,
        execution_context_convertor=MagicMock(),
        sqllab_ctas_no_limit_flag=False,
    )
    mocker.patch.object(SqlLabRestApi, "_create_sql_json_command", return_value=command)

    response = client.post(
        "/api/v1/sqllab/execute/",
        json={"database_id": 1, "sql": "SELECT * FROM secret_payroll"},
    )
    return response, sql_json_executor


def test_execute_answers_a_table_access_denial_with_403(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    A query of a table the user may not read is answered with 403 and the
    access check's own error, unchanged, not a 500, and nothing runs.
    """
    from superset import security_manager
    from superset.sql.parse import Table

    denial = SupersetSecurityException(
        security_manager.get_table_access_error_object({Table("secret_payroll")})
    )

    response, sql_json_executor = _post_execute_with_access_failure(
        mocker, client, denial
    )

    assert response.status_code == 403
    assert response.json == {"errors": [denial.error.to_dict()]}
    sql_json_executor.execute.assert_not_called()


def test_execute_keeps_other_access_check_failures_as_500(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """A failure of the access check that is not a denial is not a 403."""
    response, sql_json_executor = _post_execute_with_access_failure(
        mocker, client, RuntimeError("unexpected")
    )

    assert response.status_code == 500
    sql_json_executor.execute.assert_not_called()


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
        return_value=JinjaTemplateProcessor(database),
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


def _post_execute_with_template(
    mocker: MockerFixture,
    client: Any,
    sql: str,
    sqlalchemy_uri: str = "sqlite://",
    access_validator: Any = None,
) -> tuple[Any, MagicMock]:
    """Post ``sql`` through a real template render; nothing is run."""
    from superset.commands.sql_lab.execute import ExecuteSqlCommand
    from superset.jinja_context import get_template_processor
    from superset.models.core import Database
    from superset.sqllab.api import SqlLabRestApi
    from superset.sqllab.query_render import SqlQueryRenderImpl

    mocker.patch("superset.commands.sql_lab.execute.db")
    database = Database(id=1, database_name="db", sqlalchemy_uri=sqlalchemy_uri)
    execution_context = MagicMock()
    execution_context.template_params = {}
    execution_context.allowed_partition_tables = None
    query = execution_context.query
    query.sql = sql
    query.database = database
    query.catalog = None
    query.schema = None
    execution_context.create_query.return_value = query
    query_dao = MagicMock()
    query_dao.find_one_or_none.return_value = None
    sql_json_executor = MagicMock()
    command = ExecuteSqlCommand(
        execution_context=execution_context,
        query_dao=query_dao,
        database_dao=MagicMock(),
        access_validator=access_validator or MagicMock(),
        sql_query_render=SqlQueryRenderImpl(get_template_processor),
        sql_json_executor=sql_json_executor,
        execution_context_convertor=MagicMock(),
        sqllab_ctas_no_limit_flag=False,
    )
    mocker.patch.object(SqlLabRestApi, "_create_sql_json_command", return_value=command)
    mocker.patch(
        "superset.jinja_context.feature_flag_manager.is_feature_enabled",
        return_value=True,
    )
    # ``_validate`` reads the flag through its own import.
    mocker.patch(
        "superset.sqllab.query_render.is_feature_enabled",
        return_value=True,
    )

    response = client.post(
        "/api/v1/sqllab/execute/",
        json={"database_id": 1, "sql": sql},
    )
    return response, sql_json_executor


@pytest.mark.parametrize(
    "sql, message",
    [
        # A missing key or index in an expression (``LookupError``).
        ('SELECT {{ "{a}".format() }}', "Jinja2 template error (KeyError)"),
        # A filter given the wrong kind of value (``ValueError``).
        ("SELECT {{ 5|to_datetime }}", "Jinja2 template error (ValueError)"),
        # Arithmetic on a coerced parameter that is absent (``TypeError``).
        (
            "SELECT {{ ('abc'|int(default=none)) + 1 }}",
            "Jinja2 template error (TypeError)",
        ),
        # An attribute of an undefined variable (jinja's ``UndefinedError``).
        ("SELECT {{ missing.attr }}", "malformed template parameters"),
    ],
)
def test_execute_answers_a_template_error_with_400(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
    sql: str,
    message: str,
) -> None:
    """
    A template that fails to render is the query's mistake, so execute answers
    it with a 400 that carries the template error, as the validate endpoint
    and MCP ``execute_sql`` do, not a 500. Nothing runs.
    """
    response, sql_json_executor = _post_execute_with_template(mocker, client, sql)

    assert response.status_code == 400
    error = response.json["errors"][0]
    assert error["error_type"] == SupersetErrorType.INVALID_TEMPLATE_PARAMS_ERROR
    assert message in error["message"]
    sql_json_executor.execute.assert_not_called()


def test_execute_template_error_message_has_no_double_brace_hint(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    A render failure carries its own message; the double-brace hint is for
    malformed parameters and would not fit it.
    """
    response, _ = _post_execute_with_template(
        mocker, client, "SELECT {{ 5|to_datetime }}"
    )

    assert response.status_code == 400
    message = response.json["errors"][0]["message"]
    assert "Jinja2 template error (ValueError)" in message
    assert "double braces" not in message


def test_execute_answers_a_missing_template_parameter_with_400(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """An undefined template parameter is a 400 that names the parameter."""
    response, sql_json_executor = _post_execute_with_template(
        mocker, client, "SELECT * FROM t WHERE state = '{{ missing }}'"
    )

    assert response.status_code == 400
    error = response.json["errors"][0]
    assert error["error_type"] == SupersetErrorType.MISSING_TEMPLATE_PARAMS_ERROR
    assert error["extra"]["undefined_parameters"] == ["missing"]
    assert error["extra"]["issue_codes"][0]["code"] == 1006
    sql_json_executor.execute.assert_not_called()


@pytest.mark.parametrize(
    "sql, status, error_type",
    [
        # Too many parts: refused by the name parser (``SupersetParseError``).
        (
            "SELECT * FROM t WHERE ds = '{{ presto.latest_partition('a.b.c.d') }}'",
            422,
            SupersetErrorType.INVALID_SQL_ERROR,
        ),
        # A catalog part: refused by the partition macro (``ValueError``).
        (
            "SELECT * FROM t WHERE ds = '{{ presto.latest_partition('c.s.t') }}'",
            400,
            SupersetErrorType.INVALID_TEMPLATE_PARAMS_ERROR,
        ),
    ],
)
def test_execute_answers_a_bad_partition_table_name_with_4xx(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
    sql: str,
    status: int,
    error_type: SupersetErrorType,
) -> None:
    """A partition macro given a table name it can't use is a 4xx, not a 500."""
    response, sql_json_executor = _post_execute_with_template(
        mocker, client, sql, sqlalchemy_uri="presto://localhost/hive"
    )

    assert response.status_code == status
    assert response.json["errors"][0]["error_type"] == error_type
    sql_json_executor.execute.assert_not_called()


def test_execute_keeps_an_internal_template_error_at_500(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    A failure inside the template engine itself (the compile step's catch-all)
    is a server problem, so it stays a 500 rather than joining the 400s.
    """
    mocker.patch(
        "jinja2.Environment.from_string",
        side_effect=RuntimeError("engine failure"),
    )

    response, sql_json_executor = _post_execute_with_template(
        mocker, client, "SELECT 1"
    )

    assert response.status_code == 500
    # The engine's own message reaches the response, so a render that swallowed
    # the failure and went on to some other 500 would not pass.
    assert response.json["errors"][0]["message"].startswith(
        "Internal Jinja2 template error (RuntimeError)"
    )
    sql_json_executor.execute.assert_not_called()


def test_execute_answers_an_unsupported_macro_return_value_with_400(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    A macro whose return value can't be serialized is refused by
    ``safe_proxy`` as a template error, so execute answers it with a 400.
    """
    from superset.jinja_context import ExtraCache

    def url_param(self: ExtraCache, *args: Any, **kwargs: Any) -> list[object]:
        return [object()]

    mocker.patch.object(ExtraCache, "url_param", url_param)

    response, sql_json_executor = _post_execute_with_template(
        mocker, client, "SELECT '{{ url_param('foo') }}'"
    )

    assert response.status_code == 400
    error = response.json["errors"][0]
    assert error["error_type"] == SupersetErrorType.INVALID_TEMPLATE_PARAMS_ERROR
    assert "Unsupported return value for method url_param" in error["message"]
    sql_json_executor.execute.assert_not_called()


def test_render_falls_back_to_the_raw_sql_for_an_undefined_template_function(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    A call to a function the template context doesn't have (a dbt-style
    ``ref(...)``, say) is not a render failure: ``render`` hands back the
    query's own SQL, trimmed, rather than raising.
    """
    from superset.jinja_context import get_template_processor
    from superset.models.core import Database
    from superset.sqllab.query_render import SqlQueryRenderImpl

    mocker.patch(
        "superset.jinja_context.feature_flag_manager.is_feature_enabled",
        return_value=True,
    )
    execution_context = MagicMock()
    execution_context.template_params = {}
    execution_context.allowed_partition_tables = None
    query = execution_context.query
    query.sql = "SELECT * FROM {{ ref('orders') }};"
    query.database = Database(id=1, database_name="db", sqlalchemy_uri="sqlite://")
    query.catalog = None
    query.schema = None

    rendered = SqlQueryRenderImpl(get_template_processor).render(execution_context)

    assert rendered == "SELECT * FROM {{ ref('orders') }}"


def test_execute_answers_a_missing_dataset_with_400(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    ``dataset()`` given the id of a dataset that does not exist is a 400 that
    carries the macro's message, not a 500. Nothing runs.
    """
    mocker.patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=None)

    response, sql_json_executor = _post_execute_with_template(
        mocker, client, "SELECT * FROM {{ dataset(99999) }}"
    )

    assert response.status_code == 400
    error = response.json["errors"][0]
    assert error["error_type"] == SupersetErrorType.INVALID_TEMPLATE_PARAMS_ERROR
    assert "Dataset 99999 not found!" in error["message"]
    assert "double braces" not in error["message"]
    sql_json_executor.execute.assert_not_called()


def test_execute_answers_an_ambiguous_dataset_name_with_400(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    ``get_dataset_id()`` given a name that more than one dataset has is a 400
    that carries the macro's message, like a name no dataset has. Nothing runs.
    """
    from sqlalchemy.orm.exc import MultipleResultsFound

    mocker.patch(
        "superset.daos.dataset.DatasetDAO.get_table_by_catalog_schema_and_name",
        side_effect=MultipleResultsFound(),
    )

    response, sql_json_executor = _post_execute_with_template(
        mocker, client, "SELECT {{ get_dataset_id('orders') }}"
    )

    assert response.status_code == 400
    error = response.json["errors"][0]
    assert error["error_type"] == SupersetErrorType.INVALID_TEMPLATE_PARAMS_ERROR
    assert "Multiple datasets named 'orders' match the criteria" in error["message"]
    assert "double braces" not in error["message"]
    sql_json_executor.execute.assert_not_called()


DEEPLY_NESTED_TEMPLATES = {
    # Too deep for the template parser (``RecursionError``), first in the scan
    # for partition macros and then in the compile step.
    "parentheses": "SELECT {{ " + "(" * 200 + "1" + ")" * 200 + " }}",
    "macro calls": "SELECT {{ " + "abs(" * 200 + "1" + ")" * 200 + " }}",
    "lists": "SELECT {{ " + "[" * 200 + "1" + "]" * 200 + " }}",
    # Too deep for the Python code generated from the template: its limit on
    # indentation levels, and its limit on nested blocks.
    "if blocks": "SELECT 1 " + "{% if true %}" * 200 + "x" + "{% endif %}" * 200,
    "for blocks": "SELECT 1 " + "{% for i in [1] %}" * 60 + "x" + "{% endfor %}" * 60,
}


@pytest.mark.parametrize(
    "sql",
    DEEPLY_NESTED_TEMPLATES.values(),
    ids=DEEPLY_NESTED_TEMPLATES.keys(),
)
def test_execute_answers_a_template_nested_too_deeply_with_400(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
    sql: str,
) -> None:
    """A template nested too deeply to process is a 400, not a 500."""
    response, sql_json_executor = _post_execute_with_template(mocker, client, sql)

    assert response.status_code == 400
    error = response.json["errors"][0]
    assert error["error_type"] == SupersetErrorType.INVALID_TEMPLATE_PARAMS_ERROR
    assert "The template is nested too deeply to be processed" in error["message"]
    sql_json_executor.execute.assert_not_called()


def test_execute_keeps_another_syntax_error_in_generated_code_at_500(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    Only Python's nesting limits are the template's doing. Any other
    ``SyntaxError`` in the code generated from a template is the engine's, and
    it is logged as a server error with its traceback.
    """
    mocker.patch(
        "jinja2.Environment.from_string",
        side_effect=SyntaxError("invalid syntax"),
    )

    with caplog.at_level(logging.WARNING, logger="superset.jinja_context"):
        response, sql_json_executor = _post_execute_with_template(
            mocker, client, "SELECT 1"
        )

    assert response.status_code == 500
    assert response.json["errors"][0]["message"].startswith(
        "Internal Jinja2 template error (SyntaxError)"
    )
    sql_json_executor.execute.assert_not_called()
    records = [
        record for record in caplog.records if record.name == "superset.jinja_context"
    ]
    assert len(records) == 1
    record = records[0]
    assert record.levelno == logging.ERROR
    assert record.getMessage() == "Jinja2 template server error"
    assert record.error_type == "SERVER_TEMPLATE_ERROR"
    assert record.exception_type == "SyntaxError"
    assert record.exc_info is not None
    assert record.exc_info[0] is SyntaxError


def _post_execute_checked_by_the_real_validator(
    mocker: MockerFixture, client: Any, sql: str
) -> tuple[Any, MagicMock]:
    """
    Post ``sql`` as a user without access to the whole database, with the real
    access validator, so the check before the render reads the template.
    """
    from superset import security_manager
    from superset.jinja_context import JinjaTemplateProcessor
    from superset.sqllab.validators import CanAccessQueryValidatorImpl

    mocker.patch.object(security_manager, "can_access_database", return_value=False)
    mocker.patch.object(
        security_manager, "can_access_all_datasources", return_value=False
    )
    validator = CanAccessQueryValidatorImpl()
    validate = mocker.spy(validator, "validate")
    process_template = mocker.spy(JinjaTemplateProcessor, "process_template")

    response, sql_json_executor = _post_execute_with_template(
        mocker, client, sql, access_validator=validator
    )

    validate.assert_called_once()
    assert validate.call_args.kwargs == {"rendered_sql": ""}
    process_template.assert_not_called()
    return response, sql_json_executor


@pytest.mark.parametrize(
    "sql, message",
    [
        (
            DEEPLY_NESTED_TEMPLATES["parentheses"],
            "Jinja2 template error (RecursionError): "
            "The template is nested too deeply to be processed",
        ),
        ("SELECT {{ 1 + }}", "malformed template parameters"),
    ],
    ids=["nested too deeply", "syntax error"],
)
def test_execute_checks_access_for_a_template_the_scan_cannot_parse(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
    sql: str,
    message: str,
) -> None:
    """
    A template the scan for partition macros cannot parse still goes through
    the access check before the render. The check cannot parse it either, so
    the query stops there with a 400: nothing renders and nothing runs.
    """
    response, sql_json_executor = _post_execute_checked_by_the_real_validator(
        mocker, client, sql
    )

    assert response.status_code == 400
    error = response.json["errors"][0]
    assert error["error_type"] == SupersetErrorType.INVALID_TEMPLATE_PARAMS_ERROR
    assert message in error["message"]
    sql_json_executor.execute.assert_not_called()


def test_execute_keeps_a_refusal_for_a_template_the_scan_cannot_parse(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    The access check runs for a template the scan cannot parse, and when it
    refuses the query the refusal is the answer, not the template error.
    """
    from superset.errors import ErrorLevel, SupersetError
    from superset.exceptions import SupersetSecurityException
    from superset.jinja_context import JinjaTemplateProcessor

    access_validator = MagicMock()
    access_validator.validate.side_effect = SupersetSecurityException(
        SupersetError(
            error_type=SupersetErrorType.TABLE_SECURITY_ACCESS_ERROR,
            message="You need access to the following tables: secret_payroll",
            level=ErrorLevel.WARNING,
        )
    )
    process_template = mocker.spy(JinjaTemplateProcessor, "process_template")

    response, sql_json_executor = _post_execute_with_template(
        mocker,
        client,
        DEEPLY_NESTED_TEMPLATES["parentheses"],
        access_validator=access_validator,
    )

    assert response.status_code == 403
    access_validator.validate.assert_called_once()
    assert access_validator.validate.call_args.kwargs == {"rendered_sql": ""}
    process_template.assert_not_called()
    sql_json_executor.execute.assert_not_called()

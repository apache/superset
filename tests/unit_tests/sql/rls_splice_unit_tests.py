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

import pytest
import sqlglot
from sqlglot import Dialect, exp

from superset.sql.parse import RLSMethod, SQLStatement, Table
from superset.sql.rls_splice import (
    _after_previous_token,
    _apply_splices,
    _check_inserted_text,
    _end_of_statement,
    _find_condition_end,
    _find_join_splice,
    _find_where_splice,
    _join_takes_no_condition,
    _on_restricts_table,
    _scan_join_clause,
    _scan_until_scope_boundary,
    _splices_for_reads,
    _starts_join,
    _table_end,
    apply_rls_splice,
    check_tokenizations_agree,
    RLSRules,
    RLSSpliceError,
    verify_rls_splice,
)


def _tokenize(sql: str) -> list[sqlglot.tokens.Token]:
    return list(Dialect.get_or_raise(None).tokenize(sql))


def _token_index(tokens: list[sqlglot.tokens.Token], token_type: object) -> int:
    return next(i for i, token in enumerate(tokens) if token.token_type == token_type)


def _token_by_text(
    tokens: list[sqlglot.tokens.Token], text: str
) -> sqlglot.tokens.Token:
    return next(token for token in tokens if token.text == text)


def test_split_source_returns_none_result_when_tokenize_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _BrokenDialect:
        @staticmethod
        def tokenize(_: str) -> list[sqlglot.tokens.Token]:
            raise sqlglot.errors.SqlglotError("boom")

    monkeypatch.setattr(
        "superset.sql.parse.Dialect.get_or_raise",
        lambda _: _BrokenDialect(),
    )
    assert SQLStatement._split_source("SELECT 1", "postgresql", 2) == [None, None]


def _rules(rules: dict[Table, list[str]]) -> RLSRules:
    return RLSRules(
        catalog=None,
        schema=None,
        predicates={
            table: [sqlglot.parse_one(predicate) for predicate in predicates]
            for table, predicates in rules.items()
        },
    )


def test_apply_rls_splice_ignores_empty_predicates() -> None:
    sql = "SELECT 1"
    assert apply_rls_splice(sql, _rules({Table("foo"): []})) == (sql, False)


def test_apply_rls_splice_ignores_dash_dash_inside_string_literal() -> None:
    """
    Regression: the splice point must not be confused by ``--`` appearing
    inside a string literal. Earlier ``rfind("--", ...)`` logic mistook this
    for an inline comment and inserted the predicate inside the quoted text.
    """
    sql = "SELECT * FROM some_table WHERE note = '--x' GROUP BY id"
    spliced, applied = apply_rls_splice(
        sql,
        _rules({Table("some_table"): ["some_table.tenant_id = 42"]}),
        dialect="postgres",
    )
    assert applied
    assert spliced == (
        "SELECT * FROM some_table WHERE some_table.tenant_id = 42 "
        "AND (note = '--x') GROUP BY id"
    )


def test_table_end_returns_none_without_metadata() -> None:
    source = exp.Table(this=exp.Identifier(this="foo"))
    assert _table_end(source) is None


def test_after_previous_token_returns_zero_at_stream_start() -> None:
    tokens = _tokenize("SELECT 1")
    assert _after_previous_token(tokens, 0) == 0


def test_scan_until_scope_boundary_tracks_parenthesis_depth() -> None:
    sql = "SELECT * FROM t WHERE (a = 1)"
    tokens = _tokenize(sql)
    where_token = _token_by_text(tokens, "WHERE")
    assert _scan_until_scope_boundary(
        tokens, where_token.start, stop_at_join=False
    ) == (
        "eof",
        None,
    )


def test_find_condition_end_handles_subquery_closing_paren() -> None:
    sql = "SELECT * FROM (SELECT * FROM t WHERE a = 1)"
    tokens = _tokenize(sql)
    where_index = _token_index(tokens, sqlglot.tokens.TokenType.WHERE)
    end = _find_condition_end(tokens, where_index, stop_at_join=False)
    assert sql[end] == ")"


def test_find_condition_end_handles_parenthesized_expression() -> None:
    sql = "SELECT * FROM t WHERE (a = 1)"
    tokens = _tokenize(sql)
    where_index = _token_index(tokens, sqlglot.tokens.TokenType.WHERE)
    end = _find_condition_end(tokens, where_index, stop_at_join=False)
    assert end == len(sql)


def test_find_where_splice_handles_trailing_where_keyword() -> None:
    sql = "SELECT * FROM t WHERE"
    tokens = _tokenize(sql)
    splices = _find_where_splice(sql, tokens, anchor=0, pred_sql="t.id = 1")
    assert splices == [(len(sql), " t.id = 1")]


def test_find_join_splice_handles_trailing_on_keyword() -> None:
    sql = "SELECT * FROM a JOIN b ON"
    tokens = _tokenize(sql)
    b_token = _token_by_text(tokens, "b")
    splices = _find_join_splice(sql, tokens, b_token.end, "b.id = 1")
    assert splices == [(len(sql), " b.id = 1")]


def test_find_join_splice_inserts_on_before_where_boundary() -> None:
    sql = "SELECT * FROM a JOIN b WHERE x = 1"
    tokens = _tokenize(sql)
    b_token = _token_by_text(tokens, "b")
    splices = _find_join_splice(sql, tokens, b_token.end, "b.id = 1")
    assert splices == [(sql.index("WHERE") - 1, " ON b.id = 1")]


def test_scan_join_clause_covers_nested_parentheses_and_join_boundary() -> None:
    sql = "SELECT * FROM a JOIN b ON (a.id = b.id) JOIN c ON 1 = 1"
    tokens = _tokenize(sql)
    b_token = _token_by_text(tokens, "b")
    on_index, boundary_index = _scan_join_clause(tokens, b_token.end)
    assert on_index is not None
    assert boundary_index is not None
    assert tokens[boundary_index].token_type == sqlglot.tokens.TokenType.JOIN


def test_scan_join_clause_stops_at_outer_closing_paren() -> None:
    sql = "SELECT * FROM (SELECT * FROM a JOIN b) sub"
    tokens = _tokenize(sql)
    b_token = _token_by_text(tokens, "b")
    _, boundary_index = _scan_join_clause(tokens, b_token.end)
    assert boundary_index is not None
    assert tokens[boundary_index].token_type == sqlglot.tokens.TokenType.R_PAREN


def test_splices_for_reads_rejects_read_without_table_metadata() -> None:
    source = exp.Table(this=exp.Identifier(this="foo"))
    exp.From(this=source)
    sql = "SELECT 1"
    with pytest.raises(RLSSpliceError, match="No position"):
        _splices_for_reads(
            sql, _tokenize(sql), [(source, sqlglot.parse_one("x"))], None
        )


_SELECT = "SELECT * FROM secret"
_JOIN = "SELECT * FROM a JOIN secret"
_IN = "SELECT * FROM a WHERE x IN (SELECT 1 FROM secret)"


@pytest.mark.parametrize(
    "before, after, error",
    [
        (_SELECT, "SELECT * FROM secret WHERE secret.tenant_id = 42", None),
        (
            "SELECT * FROM secret WHERE x",
            "SELECT * FROM secret WHERE secret.tenant_id = 42 AND (x)",
            None,
        ),
        (_SELECT, "SELECT * FROM secret", "not filtered"),
        (_SELECT, "SELECT * FROM secret WHERE secret.tenant_id = 7", "not filtered"),
        (
            _SELECT,
            "SELECT * FROM secret WHERE secret.tenant_id = 42 OR 1 = 1",
            "not filtered",
        ),
        (_SELECT, "SELECT * FROM secret, secret AS s2", "different tables"),
        (_SELECT, "SELECT * FROM other", "different tables"),
        (_SELECT, "SELECT * FROM (secret)", "not filtered"),
        (_JOIN, "SELECT * FROM a JOIN secret", "not filtered"),
        (_JOIN, "SELECT * FROM a JOIN secret ON secret.tenant_id = 42", None),
        (_IN, _IN, "not filtered"),
        (
            "SELECT * FROM a CROSS JOIN secret",
            "SELECT * FROM a CROSS JOIN secret WHERE secret.tenant_id = 42",
            None,
        ),
        (
            "SELECT * FROM a NATURAL LEFT JOIN secret",
            "SELECT * FROM a NATURAL LEFT JOIN secret WHERE secret.tenant_id = 42",
            "not filtered",
        ),
        (
            "SELECT * FROM a LEFT JOIN secret ON a.id = secret.id",
            "SELECT * FROM a LEFT JOIN secret ON secret.tenant_id = 42 "
            "AND (a.id = secret.id)",
            None,
        ),
        (
            "SELECT * FROM a RIGHT JOIN secret ON a.id = secret.id",
            "SELECT * FROM a RIGHT JOIN secret ON secret.tenant_id = 42 "
            "AND (a.id = secret.id)",
            "not filtered",
        ),
        (
            "SELECT * FROM a FULL JOIN secret ON a.id = secret.id",
            "SELECT * FROM a FULL JOIN secret ON secret.tenant_id = 42 "
            "AND (a.id = secret.id)",
            "not filtered",
        ),
        # the condition doesn't end where the original's did
        (
            "SELECT * FROM a JOIN secret ON a.id = secret.id "
            "LEFT JOIN c ON c.id = a.id",
            "SELECT * FROM a JOIN secret ON secret.tenant_id = 42 "
            "AND (a.id = secret.id LEFT) JOIN c ON c.id = a.id",
            "changed the original",
        ),
        (
            "SELECT * FROM a JOIN secret ON a.id = secret.id, c",
            "SELECT * FROM a JOIN secret ON secret.tenant_id = 42 "
            "AND (a.id = secret.id, c)",
            "unexpected shape",
        ),
        # a clause of the original is gone
        (
            "SELECT * FROM secret LIMIT 5",
            "SELECT * FROM secret WHERE secret.tenant_id = 42",
            "changed the original",
        ),
        # the predicate isn't in front of the original condition
        (
            "SELECT * FROM secret WHERE x = 1",
            "SELECT * FROM secret WHERE secret.tenant_id = 42 AND x = 1",
            "unexpected shape",
        ),
        (
            "SELECT * FROM secret WHERE x = 1 OR y = 2",
            "SELECT * FROM secret WHERE secret.tenant_id = 42 AND (x = 1) OR y = 2",
            "not filtered",
        ),
        # an original condition equal to the predicate is kept
        (
            "SELECT * FROM secret WHERE secret.tenant_id = 42",
            "SELECT * FROM secret WHERE secret.tenant_id = 42 "
            "AND (secret.tenant_id = 42)",
            None,
        ),
        (
            "SELECT * FROM secret WHERE secret.tenant_id = 42",
            "SELECT * FROM secret WHERE secret.tenant_id = 42",
            "changed the original",
        ),
    ],
)
def test_verify_rls_splice(before: str, after: str, error: str | None) -> None:
    rules = _rules({Table("secret"): ["tenant_id = 42"]})
    before_tree = sqlglot.parse_one(before)
    after_tree = sqlglot.parse_one(after)
    if error is None:
        verify_rls_splice(before_tree, after_tree, rules, None)
    else:
        with pytest.raises(RLSSpliceError, match=error):
            verify_rls_splice(before_tree, after_tree, rules, None)


def test_join_takes_no_condition_without_table_metadata() -> None:
    source = exp.Table(this=exp.Identifier(this="foo"))
    join = exp.Join(this=source)
    assert not _join_takes_no_condition(join, source, _tokenize("SELECT 1"))


def test_end_of_statement_without_tokens() -> None:
    assert _end_of_statement(" ;", _tokenize(" ;")) == 2


@pytest.mark.parametrize(
    "sql, expected",
    [
        ("SELECT * FROM a JOIN b ON 1 = 1", True),
        ("SELECT * FROM a INNER JOIN b ON 1 = 1", True),
        ("SELECT * FROM a LEFT JOIN b ON 1 = 1", True),
        ("SELECT * FROM a LEFT OUTER JOIN b ON 1 = 1", True),
        ("SELECT * FROM a RIGHT JOIN b ON 1 = 1", False),
        ("SELECT * FROM a FULL OUTER JOIN b ON 1 = 1", False),
        ("SELECT * FROM a OUTER JOIN b ON 1 = 1", False),
    ],
)
def test_on_restricts_table(sql: str, expected: bool) -> None:
    (join,) = sqlglot.parse_one(sql).args["joins"]
    assert _on_restricts_table(join) is expected


@pytest.mark.parametrize(
    "sql, text, expected",
    [
        ("SELECT * FROM a LEFT JOIN b", "LEFT", True),
        ("SELECT * FROM a JOIN b", "JOIN", True),
        ("SELECT LEFT(x, 2) FROM a", "LEFT", False),
        ("SELECT * FROM a WHERE x = 1 AND y", "AND", False),
        ("SELECT * FROM a JOIN b ON x LEFT", "LEFT", False),
    ],
)
def test_starts_join(sql: str, text: str, expected: bool) -> None:
    tokens = _tokenize(sql)
    index = next(i for i, token in enumerate(tokens) if token.text == text)
    assert _starts_join(tokens, index) is expected


@pytest.mark.parametrize(
    "sql, error",
    [
        (r"SELECT '\' FROM t --', * FROM t", "disagree"),
        (r"SELECT * FROM t WHERE x = 'a\'' --'", "disagree"),
        (r"SELECT '\\' FROM t --', * FROM t", "backslash"),
        (r"SELECT * FROM t WHERE x = '\d+'", "backslash"),
        (r'SELECT "a\" FROM t --", * FROM t', "disagree"),
        (r'SELECT "a\"', "can't read"),
        ("SELECT 'a", "can't read"),
        ("SELECT * FROM t # note\n, u", "disagree"),
        ("SELECT * FROM t /* /* */ , t AS u -- */", "disagree"),
        ("SELECT $$ FROM t $$ FROM t", "disagree"),
        ("SELECT a[1] FROM t", "disagree"),
    ],
)
def test_check_tokenizations_agree_refuses(sql: str, error: str) -> None:
    with pytest.raises(RLSSpliceError, match=error):
        check_tokenizations_agree(sql)


@pytest.mark.parametrize(
    "sql, spans",
    [
        ("SELECT * FROM t", []),
        (
            "SELECT 'it''s', \"Y\" FROM t -- note\n/* a */ /* b */",
            [(7, 13), (16, 18), (27, 49)],
        ),
        ("/* lead */ SELECT '--' FROM t", [(0, 9), (18, 21)]),
    ],
)
def test_check_tokenizations_agree_returns_spans(
    sql: str, spans: list[tuple[int, int]]
) -> None:
    assert check_tokenizations_agree(sql) == spans


def test_check_tokenizations_agree_keeps_dialect_identifier_quotes() -> None:
    """
    The variants keep the dialect's own identifier quotes.
    """
    sql = "SELECT `a b` FROM t WHERE x = 'y'"
    assert check_tokenizations_agree(sql, "mysql") == [(7, 11), (30, 32)]


def test_apply_rls_splice_refuses_disagreeing_tokenizations() -> None:
    """
    The check runs before looking for reads, so a statement whose reads only
    another reading finds isn't kept as written either.
    """
    rules = _rules({Table("t"): ["org = 1"]})
    with pytest.raises(RLSSpliceError, match="disagree"):
        apply_rls_splice(r"SELECT '\' FROM t --', * FROM t", rules)
    with pytest.raises(RLSSpliceError, match="disagree"):
        apply_rls_splice(r"SELECT '\' --', * FROM t", rules)


def test_apply_splices_orders_equal_offsets() -> None:
    result, inserted = _apply_splices("a b", [(1, " P AND ("), (3, ")"), (3, " Q")])
    assert result == "a P AND ( b) Q"
    assert inserted == [(1, 9), (11, 12), (12, 14)]


@pytest.mark.parametrize(
    "spans, inserted, ok",
    [
        ([(0, 3)], [(4, 6)], True),
        ([(0, 3), (4, 5)], [(4, 6)], True),
        ([(0, 4)], [(4, 6)], False),
        ([(5, 9)], [(4, 6)], False),
    ],
)
def test_check_inserted_text(
    spans: list[tuple[int, int]], inserted: list[tuple[int, int]], ok: bool
) -> None:
    if ok:
        _check_inserted_text(spans, inserted)
    else:
        with pytest.raises(RLSSpliceError, match="inside quoted text"):
            _check_inserted_text(spans, inserted)


def test_verify_rls_splice_checks_spliced_text() -> None:
    rules = _rules({Table("t"): ["org = 1"]})
    sql = "SELECT * FROM t"
    spliced = "SELECT * FROM t WHERE t.org = 1"
    verify_rls_splice(
        sqlglot.parse_one(sql),
        sqlglot.parse_one(spliced),
        rules,
        None,
        spliced_sql=spliced,
    )
    spliced = r"SELECT '\' FROM t WHERE t.org = 1 --', * FROM t"
    with pytest.raises(RLSSpliceError, match="disagree"):
        verify_rls_splice(
            sqlglot.parse_one(r"SELECT '\' FROM t --', * FROM t"),
            sqlglot.parse_one(spliced),
            rules,
            None,
            spliced_sql=spliced,
        )


def test_apply_rls_splice_refuses_more_than_one_statement() -> None:
    """
    Splicing needs exactly one statement; a comment after its ``;`` is fine.
    """
    rules = _rules({Table("t"): ["org = 1"]})
    with pytest.raises(RLSSpliceError, match="exactly one statement"):
        apply_rls_splice("SELECT 1; SELECT * FROM t", rules)
    assert apply_rls_splice("SELECT * FROM t; -- done", rules) == (
        "SELECT * FROM t WHERE t.org = 1; -- done",
        True,
    )


def test_apply_rls_splice_falls_back_when_no_read_is_spliced(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    When splicing reports nothing to filter but the statement has reads with
    predicates, ``apply_rls`` uses the sub-query method instead.
    """
    monkeypatch.setattr(
        "superset.sql.rls_splice.apply_rls_splice",
        lambda sql, rules, dialect=None: (sql, False),
    )
    statement = SQLStatement("SELECT * FROM t", "postgresql")
    assert statement.apply_rls(
        None, None, {Table("t"): ["org = 1"]}, RLSMethod.AS_PREDICATE_SPLICE
    )
    assert "org = 1" in statement.format()

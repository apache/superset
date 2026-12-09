def test_partition_query_order_by_mixed_directions(
    mocker: MockerFixture,
) -> None:
    """
    ``_partition_query`` must keep the column name for ascending entries.

    ``field + " DESC" if desc else ""`` parses as
    ``(field + " DESC") if desc else ""``, so ascending entries were rendered
    as empty strings, producing invalid SQL such as ``ORDER BY dt DESC, ``.
    """
    from superset.db_engine_specs.presto import PrestoBaseEngineSpec

    database: mock.MagicMock = mocker.MagicMock()
    database.get_extra.return_value = {}
    table: Table = Table("my_table", "my_schema")

    sql: str = PrestoBaseEngineSpec._partition_query(
        table,
        indexes=[],
        database=database,
        order_by=[("dt", True), ("hr", False)],
    )

    assert "ORDER BY dt DESC, hr" in sql


def test_partition_query_order_by_ascending_only(
    mocker: MockerFixture,
) -> None:
    """
    A lone ascending ``order_by`` entry must render as ``ORDER BY <field>``
    rather than a bare ``ORDER BY``.
    """
    from superset.db_engine_specs.presto import PrestoBaseEngineSpec

    database: mock.MagicMock = mocker.MagicMock()
    database.get_extra.return_value = {}
    table: Table = Table("my_table", "my_schema")

    sql: str = PrestoBaseEngineSpec._partition_query(
        table,
        indexes=[],
        database=database,
        order_by=[("hr", False)],
    )

    assert sql.rstrip().endswith("ORDER BY hr")

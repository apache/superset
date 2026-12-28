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
"""The file a full export is written as."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Iterator, Sequence
from unittest.mock import patch

import pytest
from celery.exceptions import SoftTimeLimitExceeded
from flask import current_app
from pytest_mock import MockerFixture

from superset.data_export.formats import (
    content_type,
    FORMAT_CSV,
    FORMAT_XLSX,
    resolve_format,
    XLSX_MIMETYPE,
)
from superset.data_export.sources import FullExportSource, KIND_CHART
from superset.exceptions import SupersetException
from superset.utils import excel_streaming
from superset.utils.excel_streaming import sanitize_sheet_name


class _FakeCommand:
    """A streaming command with both shapes of output."""

    def __init__(
        self, columns: list[str], rows: list[list[Any]], chunks: list[str] | None = None
    ) -> None:
        self.columns = columns
        self.rows = rows
        self.chunks = chunks
        self.byte_counter: Any = None

    def set_byte_counter(self, counter: Any) -> None:
        self.byte_counter = counter

    def run(self) -> Any:
        chunks = self.chunks if self.chunks is not None else []

        def stream() -> Iterator[str]:
            yield from chunks

        return stream

    def run_rows(self) -> Any:
        def stream() -> Iterator[Sequence[Any]]:
            if self.columns:
                yield self.columns
            yield from self.rows

        return stream


def _source(command: Any, label: str = "Sales by region") -> FullExportSource:
    return FullExportSource(kind=KIND_CHART, label=label, command=command)


def _read_workbook(path: str) -> dict[str, list[list[object]]]:
    openpyxl = pytest.importorskip("openpyxl")
    workbook = openpyxl.load_workbook(path, read_only=True)
    sheets = {
        sheet.title: [list(row) for row in sheet.iter_rows(values_only=True)]
        for sheet in workbook.worksheets
    }
    workbook.close()
    return sheets


def test_the_default_format_is_csv(app_context: None) -> None:
    assert resolve_format(None).name == FORMAT_CSV
    assert resolve_format(FORMAT_CSV).name == FORMAT_CSV


def test_excel_is_offered(app_context: None) -> None:
    assert resolve_format(FORMAT_XLSX).name == FORMAT_XLSX


def test_a_format_from_another_release_fails_loudly(app_context: None) -> None:
    """A job left in the broker must not be written as something the
    requester did not ask for."""
    with pytest.raises(SupersetException, match="Unknown full export format"):
        resolve_format("parquet")


def test_csv_is_served_with_its_configured_charset(app_context: None) -> None:
    with patch.dict(current_app.config, {"CSV_EXPORT": {"encoding": "utf-8-sig"}}):
        assert content_type(resolve_format(FORMAT_CSV)) == "text/csv; charset=utf-8-sig"


def test_excel_is_served_as_a_spreadsheet(app_context: None) -> None:
    assert content_type(resolve_format(FORMAT_XLSX)) == XLSX_MIMETYPE


def test_a_csv_export_writes_what_the_query_streamed(
    app_context: None, tmp_path: Path
) -> None:
    command = _FakeCommand(["n"], [], chunks=["n\r\n", "1\r\n", "2\r\n"])
    path = str(tmp_path / "out.csv")

    with patch.dict(current_app.config, {"CSV_EXPORT": {"encoding": "utf-8"}}):
        resolve_format(FORMAT_CSV).write(_source(command), path)

    assert Path(path).read_bytes() == b"n\r\n1\r\n2\r\n"


def test_an_excel_export_writes_the_rows_as_cells(
    app_context: None, tmp_path: Path
) -> None:
    """Not CSV text parsed back apart: the cells keep the types the query
    returned."""
    command = _FakeCommand(["n", "label"], [[1, "a"], [2, "b"]])
    path = str(tmp_path / "out.xlsx")

    resolve_format(FORMAT_XLSX).write(_source(command), path)

    assert _read_workbook(path) == {
        "Sales by region": [["n", "label"], [1, "a"], [2, "b"]]
    }


def test_an_excel_export_spills_past_a_worksheets_limit(
    app_context: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reason xlsx is offered at all for an uncapped export: a result
    larger than one worksheet keeps every row instead of being cut off."""
    monkeypatch.setattr(excel_streaming, "MAX_DATA_ROWS_PER_SHEET", 2)
    command = _FakeCommand(["n"], [[index] for index in range(5)])
    path = str(tmp_path / "out.xlsx")

    resolve_format(FORMAT_XLSX).write(_source(command, label="Data"), path)

    sheets = _read_workbook(path)
    assert list(sheets) == ["Data", "Data~2", "Data~3"]
    assert [row for rows in sheets.values() for row in rows[1:]] == [
        [index] for index in range(5)
    ]


def test_an_excel_export_names_its_sheet_after_the_chart(
    app_context: None, tmp_path: Path
) -> None:
    """Sheet names are capped at 31 characters and forbid some punctuation, so
    a chart name goes through sanitizing rather than straight in."""
    command = _FakeCommand(["n"], [[1]])
    path = str(tmp_path / "out.xlsx")

    resolve_format(FORMAT_XLSX).write(
        _source(command, label="Revenue / cost: 2026 by region and segment"), path
    )

    (sheet_name,) = _read_workbook(path)
    # Compared against the sanitizer rather than a literal: what matters is
    # that the writer runs the name through it, not how it truncates today.
    assert sheet_name == sanitize_sheet_name(
        "Revenue / cost: 2026 by region and segment", set()
    )
    assert len(sheet_name) <= 31


def test_an_excel_export_of_no_result_set_fails(
    app_context: None, tmp_path: Path
) -> None:
    """The row stream always yields a header first; nothing at all means the
    query produced no result set, which is not worth papering over with an
    empty workbook."""
    command = _FakeCommand([], [])
    path = str(tmp_path / "out.xlsx")

    with pytest.raises(SupersetException, match="no result set"):
        resolve_format(FORMAT_XLSX).write(_source(command), path)


def test_an_excel_export_of_an_empty_result_keeps_its_header(
    app_context: None, tmp_path: Path
) -> None:
    """ "No rows" is a legitimate answer, and the columns still say what was
    asked for."""
    command = _FakeCommand(["n", "label"], [])
    path = str(tmp_path / "out.xlsx")

    resolve_format(FORMAT_XLSX).write(_source(command), path)

    assert _read_workbook(path) == {"Sales by region": [["n", "label"]]}


def test_an_excel_export_streams_rather_than_buffering(
    app_context: None, tmp_path: Path
) -> None:
    """A worker's memory must not grow with the size of the result."""
    pulled = 0

    class _Counting(_FakeCommand):
        def run_rows(self) -> Any:
            def stream() -> Iterator[Sequence[Any]]:
                nonlocal pulled
                yield ["n"]
                for index in range(50):
                    pulled += 1
                    yield [index]

            return stream

    command = _Counting(["n"], [])
    path = str(tmp_path / "out.xlsx")
    assert pulled == 0

    resolve_format(FORMAT_XLSX).write(_source(command), path)

    assert pulled == 50


def test_the_xlsx_writer_writes_as_it_reads(
    app_context: None, tmp_path: Path, mocker: MockerFixture
) -> None:
    """Pulling every row first and writing afterwards also satisfies a plain
    "all rows were read" assertion, while holding the whole result in memory --
    the one thing an uncapped export cannot do. Assert each row reaches the
    sheet before the next is pulled."""
    from superset.data_export import formats
    from superset.utils.excel_streaming import StreamingXlsxWriter

    written = 0

    class _Counting(StreamingXlsxWriter):
        def _write_cell(self, worksheet: Any, row: int, col: int, value: Any) -> None:
            nonlocal written
            if col == 0:
                written = row
            super()._write_cell(worksheet, row, col, value)

    mocker.patch.object(formats, "StreamingXlsxWriter", _Counting)

    class _Interleaved(_FakeCommand):
        def run_rows(self) -> Any:
            def stream() -> Iterator[Sequence[Any]]:
                yield ["n"]
                for index in range(20):
                    # Row ``index`` is pulled only once ``index`` rows are on
                    # the sheet; a writer that buffered would still be at 0.
                    assert written == index, (
                        f"row {index} pulled with {written} written"
                    )
                    yield [index]

            return stream

    resolve_format(FORMAT_XLSX).write(
        _source(_Interleaved(["n"], [])), str(tmp_path / "out.xlsx")
    )

    assert written == 20


def test_the_format_table_covers_every_offered_name(app_context: None) -> None:
    """The request schemas validate against this table, so a format listed
    there has to be writable."""
    from superset.data_export.formats import FORMATS

    for name, export_format in FORMATS.items():
        assert export_format.name == name
        assert export_format.extension
        assert export_format.mimetype
        assert callable(export_format.write)


def test_an_excel_export_keeps_numbers_numeric(
    app_context: None, tmp_path: Path
) -> None:
    """The reason the row stream hands over the cursor's own values: a Decimal
    rendered as text for CSV, or a float rewritten with a comma separator,
    lands in the workbook as a string and no longer sums."""
    from decimal import Decimal

    command = _FakeCommand(
        ["amount", "ratio"], [[Decimal("-12.50"), 1.5], [Decimal("3.25"), 2.5]]
    )
    path = str(tmp_path / "out.xlsx")

    with patch.dict(current_app.config, {"CSV_EXPORT": {"sep": ";", "decimal": ","}}):
        resolve_format(FORMAT_XLSX).write(_source(command), path)

    cells = _read_workbook(path)["Sales by region"][1:]
    assert cells == [[-12.5, 1.5], [3.25, 2.5]]
    assert all(isinstance(value, float) for row in cells for value in row)


def test_a_failing_row_stream_leaves_no_workbook_temp_files(
    app_context: None, tmp_path: Path
) -> None:
    """Putting back ``try/finally: writer.close()`` leaves every other test in
    this file and in excel_streaming_tests passing, so pin the behaviour: the
    failure is raised and nothing is left in the workbook's temp directory."""
    tmpdirs: list[str] = []

    class _Exploding(_FakeCommand):
        def run_rows(self) -> Any:
            def stream() -> Iterator[Sequence[Any]]:
                yield ["n"]
                yield [1]
                raise SoftTimeLimitExceeded()

            return stream

    from superset.utils import excel_streaming as module

    real_init = module.StreamingXlsxWriter.__init__

    def _record(self: Any, path: str) -> None:
        real_init(self, path)
        tmpdirs.append(self._tmpdir)  # noqa: SLF001

    with patch.object(module.StreamingXlsxWriter, "__init__", _record):
        with pytest.raises(SoftTimeLimitExceeded):
            resolve_format(FORMAT_XLSX).write(
                _source(_Exploding(["n"], [])), str(tmp_path / "out.xlsx")
            )

    assert tmpdirs, "the writer was never constructed"
    # Nothing left in the workbook's own temp directory...
    assert not any(os.path.exists(d) for d in tmpdirs)
    # ...and crucially no workbook was written: close() produces the file, so
    # its absence is what separates discarding from zipping-then-failing. A
    # try/finally close() here would leave a complete .xlsx of the rows that
    # made it, after spending the time this path exists to avoid.
    assert not os.path.exists(str(tmp_path / "out.xlsx"))


def test_a_failure_inside_close_also_discards(
    app_context: None, tmp_path: Path, mocker: MockerFixture
) -> None:
    """close() is the expensive step and the one a soft time limit or a full
    disk is most likely to land in, so it has to sit inside the try: moved
    after it, the workbook's temp directory survives the failure."""
    from superset.utils import excel_streaming as module

    tmpdirs: list[str] = []
    real_init = module.StreamingXlsxWriter.__init__

    def _record(self: Any, path: str) -> None:
        real_init(self, path)
        tmpdirs.append(self._tmpdir)  # noqa: SLF001

    mocker.patch.object(module.StreamingXlsxWriter, "__init__", _record)
    mocker.patch.object(
        module.StreamingXlsxWriter, "close", side_effect=OSError("no space left")
    )

    with pytest.raises(OSError, match="no space left"):
        resolve_format(FORMAT_XLSX).write(
            _source(_FakeCommand(["n"], [[1], [2]])), str(tmp_path / "out.xlsx")
        )

    assert tmpdirs, "the writer was never constructed"
    assert not any(os.path.exists(d) for d in tmpdirs)


def test_an_excel_export_measures_what_it_has_written(
    app_context: None, tmp_path: Path
) -> None:
    """The rows carry no size of their own and the workbook stays empty until
    it is closed, so without the writer's own measure an Excel export reports
    zero bytes throughout -- and the size ceiling never fires."""
    measured: list[int] = []
    command = _FakeCommand(["n", "text"], [])

    def rows() -> Iterator[Sequence[Any]]:
        yield ["n", "text"]
        for n in range(3000):
            yield [n, "x" * 500]
            if n and n % 1000 == 0:
                # Where the real command's progress loop consults it.
                measured.append(command.byte_counter())

    command.run_rows = lambda: rows  # type: ignore[method-assign]

    resolve_format(FORMAT_XLSX).write(_source(command), str(tmp_path / "out.xlsx"))

    assert measured, "the row stream never reached a measurement"
    assert measured[-1] > 0, "the export reported nothing written"

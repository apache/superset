/**
 * Licensed to the Apache Software Foundation (ASF) under one
 * or more contributor license agreements.  See the NOTICE file
 * distributed with this work for additional information
 * regarding copyright ownership.  The ASF licenses this file
 * to you under the Apache License, Version 2.0 (the
 * "License"); you may not use this file except in compliance
 * with the License.  You may obtain a copy of the License at
 *
 *   http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing,
 * software distributed under the License is distributed on an
 * "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
 * KIND, either express or implied.  See the License for the
 * specific language governing permissions and limitations
 * under the License.
 */
import { PDF_MAX_COLUMNS, PDF_MAX_ROWS, type PdfTable } from './tableToPdf';

export interface ExtractedTable {
  table: PdfTable;
  totalRows: number;
  totalColumns: number;
}

const textOf = (cell: Element) => (cell.textContent ?? '').trim();

/** The rows' cells by column, a cell that spans several rows repeated in each. */
function toGrid(rows: HTMLTableRowElement[]): HTMLTableCellElement[][] {
  const grid: HTMLTableCellElement[][] = rows.map(() => []);
  rows.forEach((row, r) => {
    let column = 0;
    Array.from(row.cells).forEach(cell => {
      while (grid[r][column]) column += 1;
      // rowspan="0" spans to the end.
      const end = Math.min(rows.length, r + (cell.rowSpan || rows.length));
      for (let i = r; i < end; i += 1) grid[i][column] = cell;
      column += 1;
    });
  });
  return grid;
}

/**
 * Reads the single table of a table chart from the page: its header and body
 * text, up to the most the PDF reads (the PDF itself then fits what it can on
 * its pages). A body cell merged down several rows is repeated on each of them.
 * Returns null when `root` is not a plain table chart (a dashboard, a chart with
 * a canvas, several tables, cells merged across columns or in the header), so the
 * caller can use the picture-based export instead.
 */
export default function extractPdfTable(
  root: HTMLElement,
  title: string,
  maxRows = PDF_MAX_ROWS,
  maxColumns = PDF_MAX_COLUMNS,
): ExtractedTable | null {
  if (root.classList.contains('dashboard') || root.querySelector('canvas')) {
    return null;
  }
  const tables = Array.from(root.querySelectorAll('table'));
  const bodyTables = tables.filter(table =>
    Array.from(table.tBodies).some(body => body.rows.length > 0),
  );
  if (bodyTables.length !== 1) return null;
  const [bodyTable] = bodyTables;
  if (
    tables.some(table =>
      Array.from(table.querySelectorAll('td, th')).some(
        cell =>
          (cell as HTMLTableCellElement).colSpan > 1 ||
          ((cell as HTMLTableCellElement).rowSpan !== 1 &&
            !cell.closest('tbody')),
      ),
    )
  ) {
    return null;
  }

  const headerRow = tables
    .map(table => table.tHead?.rows[0])
    .find((row): row is HTMLTableRowElement => !!row);
  // A merged cell cannot reach past its own <tbody>.
  const bodyRows = Array.from(bodyTable.tBodies).flatMap(body =>
    toGrid(Array.from(body.rows)),
  );
  const totalColumns = bodyRows[0].length;
  const headers = headerRow ? Array.from(headerRow.cells).map(textOf) : [];
  if (headers.length !== totalColumns) return null;

  // A totals row sits in <tfoot>, in the body table or, when the table scrolls inside its
  // tile, in a footer table of its own (as the header can be). It is part of what the chart
  // shows, so it is kept apart from the body rows (the PDF draws it last and the row bounds
  // never cut it); a footer that does not line up with the header is left out.
  const footRows = tables
    .flatMap(table => Array.from(table.tFoot?.rows ?? []))
    .filter(row => row.cells.length === totalColumns);
  // A row that is short of cells leaves holes, which read as blanks.
  const readRow = (cells: ArrayLike<Element>) =>
    Array.from(cells)
      .slice(0, maxColumns)
      .map(cell => (cell ? textOf(cell) : ''));

  return {
    table: {
      title,
      headers: headers.slice(0, maxColumns),
      rows: bodyRows.slice(0, maxRows).map(readRow),
      footerRows: footRows.map(row => readRow(row.cells)),
    },
    totalRows: bodyRows.length,
    totalColumns,
  };
}

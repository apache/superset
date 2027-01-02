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
import { GenericDataType } from '@apache-superset/core/common';
import tablePdfFromData from './tablePdfFromData';
import buildTablePdf, {
  PDF_MAX_PAGES,
  buildTablePdfWithin,
  canDrawInPdf,
} from './tableToPdf';

test('formats, hides and strips links', () => {
  const table = tablePdfFromData(
    'T',
    {
      colnames: ['id', 'paid', 'amount', 'hidden', 'name'],
      coltypes: [
        GenericDataType.String,
        GenericDataType.Temporal,
        GenericDataType.Numeric,
        GenericDataType.String,
        GenericDataType.String,
      ],
      data: [
        {
          id: '<a title="7" href="https://x/7">7</a>',
          paid: Date.UTC(2026, 11, 18),
          amount: 5,
          hidden: 'no',
          name: 'Zoë 王',
        },
        { id: 'a<b', paid: null, amount: null, hidden: 'no', name: 'x' },
      ],
    },
    {
      column_config: {
        hidden: { visible: false },
        paid: { d3TimeFormat: '%m/%d/%Y' },
        amount: { d3NumberFormat: ',.2f' },
      },
    },
    { verbose_map: { id: 'Charge Id' } },
  );
  expect(table.headers).toEqual(['Charge Id', 'paid', 'amount', 'name']);
  // the export falls back to the picture for this one
  expect(canDrawInPdf(table)).toBe(false);
  expect(table.rows).toEqual([
    ['7', '12/18/2026', '5.00', 'Zoë 王'],
    ['a<b', 'N/A', 'N/A', 'x'],
  ]);
});

test('leaves the summary row empty under a date column', () => {
  const table = tablePdfFromData(
    'T',
    {
      colnames: ['state', 'day', 'sum'],
      coltypes: [
        GenericDataType.String,
        GenericDataType.Temporal,
        GenericDataType.Numeric,
      ],
      data: [{ state: 'two\nlines', day: Date.UTC(2026, 11, 18), sum: 1 }],
    },
    {},
    undefined,
    { sum: 1 },
  );
  expect(table.rows[0][0]).toBe('two lines');
  expect(table.footerRows?.[0][1]).toBe('');
});

test('applies column settings saved under an older key, as the table does', () => {
  const table = tablePdfFromData(
    'T',
    {
      colnames: ['__timestamp'],
      coltypes: [GenericDataType.Temporal],
      data: [{ __timestamp: Date.UTC(2026, 11, 18) }],
    },
    {
      column_config: {
        Time: { customColumnName: 'Paid on', d3TimeFormat: '%m/%d/%Y' },
      },
    },
  );
  expect(table.headers).toEqual(['Paid on']);
  expect(table.rows).toEqual([['12/18/2026']]);
});

test('draws every row when the page limit is lifted', () => {
  const rows = Array.from({ length: 1000 }, (_, i) => [`${i}`]);
  const table = { title: 'T', headers: ['n'], rows };
  expect(buildTablePdf(table).doc.getNumberOfPages()).toBe(PDF_MAX_PAGES);
  expect(buildTablePdf(table, Infinity).shownRows).toBe(1000);
});

test('says on the page when the limit cut the rows', () => {
  const rows = Array.from({ length: 100 }, (_, i) => [`${i}`]);
  const table = { title: 'T', headers: ['n'], rows };
  const { doc, shownRows } = buildTablePdf(table, 1, 100);
  expect(shownRows).toBeLessThan(100);
  expect(doc.output()).toContain(
    `Limit reached: first ${shownRows} of 100 rows`,
  );
});

test('cuts at whichever of the page and size limits is reached first', () => {
  const rows = Array.from({ length: 2000 }, (_, i) => [`${i}`]);
  const table = { title: 'T', headers: ['n'], rows };
  const build = (maxPages: number, maxBytes: number) =>
    buildTablePdfWithin(table, { maxPages, maxBytes }, 2000);
  const unlimited = 50 * 1024 * 1024;

  expect(build(Infinity, unlimited).shownRows).toBe(2000);
  expect(build(3, unlimited).doc.getNumberOfPages()).toBe(3);

  const maxBytes = build(5, unlimited).doc.output('arraybuffer').byteLength;
  const sized = build(Infinity, maxBytes).doc;
  expect(sized.output('arraybuffer').byteLength).toBeLessThanOrEqual(maxBytes);
  expect(sized.getNumberOfPages()).toBeGreaterThan(1);
  // one page is always kept
  expect(build(Infinity, 1).doc.getNumberOfPages()).toBe(1);
});

test('writes dates and unformatted metrics as the table does', () => {
  const day = Date.UTC(2026, 0, 2);
  const result = {
    colnames: ['order_date', 'total'],
    coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
    data: [{ order_date: day, total: 48388 }],
  };
  const raw = tablePdfFromData('T', result, { query_mode: 'raw' });
  expect(raw.rows[0]).toEqual(['2026-01-02 00:00:00', '48388']);
  const aggregated = tablePdfFromData('T', result, { metrics: ['total'] });
  expect(aggregated.rows[0][1]).toBe('48.4k');
});

test('follows the table for percent metrics and lines totals up with rows', () => {
  const table = tablePdfFromData(
    'T',
    {
      colnames: ['state', 'cost', 'revenue', 'share', '%cost'],
      coltypes: [
        GenericDataType.String,
        GenericDataType.Numeric,
        GenericDataType.Numeric,
        GenericDataType.Numeric,
        GenericDataType.Numeric,
      ],
      data: [{ state: 'CA', cost: 1, revenue: 2, share: 3, '%cost': 0.5 }],
    },
    { metrics: ['cost', 'revenue'], percent_metrics: ['cost', 'share'] },
    { verbose_map: { cost: 'Cost' } },
    { cost: 10, revenue: 20, '%cost': 1 },
  );
  // `share` is only a percent metric, so it is not a column of its own
  expect(table.headers).toEqual(['state', 'Cost', 'revenue', '%Cost']);
  expect(table.rows).toEqual([['CA', '1', '2', '50.000%']]);
  expect(table.footerRows).toEqual([['Summary', '10', '20', '100.000%']]);
});

test('keeps every digit of an integer too large for a number', () => {
  const table = tablePdfFromData(
    'T',
    {
      colnames: ['id'],
      coltypes: [GenericDataType.Numeric],
      data: [{ id: BigInt('9007199254740993') }],
    },
    {},
  );
  expect(table.rows).toEqual([['9007199254740993']]);
});

test('splits a compared metric into the columns the table shows', () => {
  const table = tablePdfFromData(
    'T',
    {
      colnames: ['state', 'sales', 'sales__1 year ago'],
      coltypes: [
        GenericDataType.String,
        GenericDataType.Numeric,
        GenericDataType.Numeric,
      ],
      data: [{ state: 'CA', sales: 30, 'sales__1 year ago': 20 }],
    },
    {
      metrics: ['sales'],
      time_compare: ['1 year ago'],
      comparison_type: 'values',
    },
    {},
    { sales: 30, 'sales__1 year ago': 20 },
  );
  expect(table.headers).toEqual([
    'state',
    'Main sales',
    '# sales',
    '+/- sales',
    '% sales',
  ]);
  expect(table.rows).toEqual([['CA', '30', '20', '10', '50.000%']]);
  expect(table.footerRows).toEqual([['Summary', '30', '20', '10', '50.000%']]);
});

test('formats dates by the dashboard time grain over the saved one', () => {
  const table = tablePdfFromData(
    'T',
    {
      colnames: ['day'],
      coltypes: [GenericDataType.Temporal],
      data: [{ day: Date.UTC(2026, 0, 1) }],
    },
    {
      time_grain_sqla: 'P1D',
      extra_form_data: { time_grain_sqla: 'P1Y' },
      table_timestamp_format: 'smart_date',
    } as never,
  );
  expect(table.rows).toEqual([['2026']]);
});

test('uses the currency saved on a dashboard dataset metric', () => {
  const table = tablePdfFromData(
    'T',
    {
      colnames: ['state', 'sum'],
      coltypes: [GenericDataType.String, GenericDataType.Numeric],
      data: [{ state: 'CA', sum: 3 }],
    },
    { metrics: ['sum'] },
    {
      currencyFormats: { sum: { symbol: 'USD', symbolPosition: 'prefix' } },
    } as never,
  );
  expect(table.rows).toEqual([['CA', '$ 3']]);
});

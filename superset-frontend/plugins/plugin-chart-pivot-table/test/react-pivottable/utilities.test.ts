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

import { aggregators, PivotData } from '../../src/react-pivottable/utilities';
import type { PivotRecord } from '../../src/react-pivottable/utilities';
import { ShowValuesAsEnum } from '../../src/types';

// Records may legitimately carry null values for an attribute; PivotRecord only
// models the non-null cell types, so loosen the type at the test boundary.
type TestRecord = Record<string, string | number | boolean | null>;

type ExtremesAggregator = 'First' | 'Last' | 'Minimum' | 'Maximum';

// Build an `extremes`-based aggregator (First/Last/Minimum/Maximum) for `attr`
// and feed it the records in order, returning the resulting value.
const aggregate = (name: ExtremesAggregator, records: TestRecord[]) => {
  const aggregator = aggregators[name](['x'])();
  records.forEach(record => aggregator.push(record as PivotRecord));
  return aggregator.value();
};

test('First returns the first value in data order, not the minimum', () => {
  // Descending input: the buggy implementation returned the minimum (1).
  expect(aggregate('First', [{ x: 5 }, { x: 3 }, { x: 1 }])).toBe(5);
  expect(aggregate('First', [{ x: 1 }, { x: 3 }, { x: 5 }])).toBe(1);
});

test('Last returns the last value in data order, not the maximum', () => {
  // Ascending input: the buggy implementation returned the maximum (5).
  expect(aggregate('Last', [{ x: 1 }, { x: 3 }, { x: 5 }])).toBe(5);
  expect(aggregate('Last', [{ x: 5 }, { x: 3 }, { x: 1 }])).toBe(1);
});

test('First keeps the first non-null value, skipping a leading null', () => {
  expect(aggregate('First', [{ x: null }, { x: 7 }, { x: 9 }])).toBe(7);
});

test('First preserves a falsy first value such as zero', () => {
  expect(aggregate('First', [{ x: 0 }, { x: 5 }])).toBe(0);
});

test('Minimum and Maximum still compute extremes regardless of order', () => {
  const records = [{ x: 3 }, { x: 1 }, { x: 5 }, { x: 2 }];
  expect(aggregate('Minimum', records)).toBe(1);
  expect(aggregate('Maximum', records)).toBe(5);
});

/*
 * #44724 -- per-metric formatters must reach the aggregation (total) cells too.
 *
 * A metric can be configured with its own value format (currency, d3 format,
 * decimal precision). `PivotData` receives those as `customFormatters`, keyed by
 * the metric pseudo-dimension and then by metric name, and resolves them through
 * `getFormattedAggregator`. Every slot must go through that resolution, otherwise
 * a total silently renders with the chart-level `defaultFormatter` instead -- so
 * a $300 total shows up as a bare "300.00".
 *
 * Two metrics with deliberately different formatters make a wrong pick obvious:
 * the assertions below read correctly only when each cell uses its own metric's
 * formatter rather than the other metric's or the default.
 */
const currencyFmt = (x: number) => `$${x.toFixed(2)}`;
const rateFmt = (x: number) => `${x.toFixed(3)} r`;
const defaultFmt = (x: number) => x.toFixed(2);

// Keyed exactly as PivotTableChart builds `metricFormatters`: METRIC_KEY first,
// then metric name.
const perMetricFormatters = {
  Metric: { sales: currencyFmt, rate: rateFmt },
};

const buildPivot = (data: Record<string, unknown>[]) =>
  new PivotData(
    {
      data,
      rows: ['color'],
      cols: ['Metric'],
      vals: ['value'],
      defaultFormatter: defaultFmt,
      customFormatters: perMetricFormatters,
    } as unknown as Record<string, unknown>,
    { colEnabled: true, rowEnabled: true },
  );

const rendered = (pivotData: PivotData, rowKey: string[], colKey: string[]) => {
  const agg = pivotData.getAggregator(rowKey, colKey);
  return agg.format(agg.value(), agg);
};

/**
 * Single metric, so every total unambiguously belongs to `sales` and must be
 * currency-formatted. Multi-metric grand totals are a separate question (which
 * metric a cross-metric total belongs to is #44725, not this issue).
 */
const SINGLE_METRIC_DATA = [
  {
    color: 'blue',
    Metric: 'sales',
    value: 100,
    __rows: ['color'],
    __columns: ['Metric'],
    __metricKey: 'Metric',
  },
  {
    color: 'red',
    Metric: 'sales',
    value: 200,
    __rows: ['color'],
    __columns: ['Metric'],
    __metricKey: 'Metric',
  },
  {
    Metric: 'sales',
    value: 300,
    __rows: [],
    __columns: ['Metric'],
    __metricKey: 'Metric',
  },
  { Metric: 'sales', value: 300, __rows: [], __columns: [] },
];

type TaggedRecord = Record<string, unknown>;

/**
 * Drop the explicit grand-total record -- the one tagged with an empty row *and*
 * column rollup. Selecting on those tags rather than a position keeps the
 * metric-collapse test correct if records are appended to or reordered in the
 * shared fixture.
 */
const withoutGrandTotalRecord = (records: TaggedRecord[]): TaggedRecord[] =>
  records.filter(
    record =>
      (record.__rows as string[]).length > 0 ||
      (record.__columns as string[]).length > 0,
  );

const isGrandTotalRecord = (record: TaggedRecord) =>
  (record.__rows as string[]).length === 0 &&
  (record.__columns as string[]).length === 0;

test('grand total uses the metric formatter, not the default formatter', () => {
  const pivotData = buildPivot(SINGLE_METRIC_DATA);

  // The body cell and the column total already resolve per-metric...
  expect(rendered(pivotData, ['blue'], ['sales'])).toBe('$100.00');
  expect(rendered(pivotData, [], ['sales'])).toBe('$300.00');
  // ...and the grand total is the same `sales` value, so it must match.
  // Before the fix this was "300.00" -- defaultFormatter, the reported bug.
  expect(rendered(pivotData, [], [])).toBe('$300.00');
});

test('metric-collapse total uses the metric formatter', () => {
  // No rollup level produces an empty key on the metric axis, so the collapsed
  // total is mirrored into rowTotals/allTotal from the metric-only records.
  // Removing the grand-total record from the shared fixture is exactly that case.
  const fixture = withoutGrandTotalRecord(SINGLE_METRIC_DATA);
  // The whole point of this test is that the grand total arrives via the mirror
  // and not from a record, so assert the fixture really is in that shape --
  // otherwise dropping the wrong record would leave the test silently green.
  expect(fixture.some(isGrandTotalRecord)).toBe(false);
  const pivotData = buildPivot(fixture);

  // There is no explicit rows=[]/columns=[] record here, so the grand total is
  // fed purely by the metric-collapse mirror -- and it still has to pick up the
  // metric's formatter.
  expect(rendered(pivotData, [], [])).toBe('$300.00');
  // The per-row total is deliberately left alone: it spans the whole metric
  // axis, so `getFormattedAggregator` falls back to the default formatter there.
  // With several metrics on that axis no single formatter is correct, and
  // picking one anyway is the mixed-metric-total question tracked by #44725.
  expect(rendered(pivotData, ['blue'], [])).toBe('100.00');
});

test('each aggregation cell uses the formatter of its own metric', () => {
  const pivotData = buildPivot([
    {
      color: 'blue',
      Metric: 'sales',
      value: 100,
      __rows: ['color'],
      __columns: ['Metric'],
      __metricKey: 'Metric',
    },
    {
      color: 'blue',
      Metric: 'rate',
      value: 5,
      __rows: ['color'],
      __columns: ['Metric'],
      __metricKey: 'Metric',
    },
    {
      Metric: 'sales',
      value: 100,
      __rows: [],
      __columns: ['Metric'],
      __metricKey: 'Metric',
    },
    {
      Metric: 'rate',
      value: 5,
      __rows: [],
      __columns: ['Metric'],
      __metricKey: 'Metric',
    },
  ]);

  // Column totals, one per metric: neither may borrow the other's formatter.
  expect(rendered(pivotData, [], ['sales'])).toBe('$100.00');
  expect(rendered(pivotData, [], ['rate'])).toBe('5.000 r');
  // Body cells, same rule.
  expect(rendered(pivotData, ['blue'], ['sales'])).toBe('$100.00');
  expect(rendered(pivotData, ['blue'], ['rate'])).toBe('5.000 r');
});

/**
 * A grand total spanning several metrics has no single meaningful value, so
 * the slot renders blank instead of showing whichever metric was pushed last
 * in the first metric's format. Asserted for both record orders.
 */
test.each([
  ['sales first', ['sales', 'rate']],
  ['rate first', ['rate', 'sales']],
])(
  'multi-metric grand total renders blank rather than picking a metric (%s)',
  (_label, order) => {
    const grandTotals: Record<string, number> = { sales: 300, rate: 5 };
    const pivotData = buildPivot(
      order.map(metric => ({
        Metric: metric,
        value: grandTotals[metric],
        __rows: [],
        __columns: [],
        __metricKey: 'Metric',
      })),
    );

    const agg = pivotData.getAggregator([], []);
    expect(agg.value()).toBeNull();
    expect(agg.format(agg.value(), agg)).toBe('');
  },
);

test('a total with no per-metric formatter still falls back to the default', () => {
  const pivotData = new PivotData({
    data: SINGLE_METRIC_DATA,
    rows: ['color'],
    cols: ['Metric'],
    vals: ['value'],
    defaultFormatter: defaultFmt,
  } as unknown as Record<string, unknown>);

  expect(rendered(pivotData, [], [])).toBe('300.00');
});

test('Average excludes a real SQL NULL group instead of counting it as zero', () => {
  const aggregator = aggregators.Average(['x'])();
  [{ x: 10 }, { x: null }, { x: 20 }].forEach(record =>
    aggregator.push(record as unknown as PivotRecord),
  );
  // (10 + 20) / 2 = 15, not (10 + 0 + 20) / 3 = 10.
  expect(aggregator.value()).toBe(15);
});

test('Median excludes a real SQL NULL group instead of counting it as zero', () => {
  const aggregator = aggregators.Median(['x'])();
  [{ x: 10 }, { x: null }, { x: 20 }, { x: 30 }].forEach(record =>
    aggregator.push(record as unknown as PivotRecord),
  );
  // median of [10, 20, 30] = 20, not median of [0, 10, 20, 30] = 15.
  expect(aggregator.value()).toBe(20);
});

test('Sum excludes a real SQL NULL group instead of poisoning the total with NaN', () => {
  const aggregator = aggregators.Sum(['x'])();
  [{ x: 10 }, { x: null }, { x: 20 }].forEach(record =>
    aggregator.push(record as unknown as PivotRecord),
  );
  // 10 + 20 = 30, not NaN from parseFloat(String(null)).
  expect(aggregator.value()).toBe(30);
});

test('Minimum excludes a real SQL NULL group instead of counting it as zero', () => {
  // Number(null) coerces to 0, which would otherwise win as the minimum.
  expect(aggregate('Minimum', [{ x: 10 }, { x: null }, { x: 20 }])).toBe(10);
});

test('Maximum excludes a real SQL NULL group instead of counting it as zero', () => {
  // Number(null) coerces to 0, which would otherwise win as the maximum
  // when every real value is negative.
  expect(aggregate('Maximum', [{ x: -10 }, { x: null }, { x: -20 }])).toBe(-10);
});

// Records shaped like PivotTableChart.tsx's real output: the "Metric" pseudo
// -dimension is the sole column, so each record's own rollup level has no
// "real" columns -- which is exactly the condition that also mirrors its
// value into the row-total/grand-total slots (see `processRecord`'s
// "Metric-collapse totals").
const metricRecord = (metric: string, value: number): PivotRecord =>
  ({
    Metric: metric,
    value,
    __metricKey: 'Metric',
    __rows: [],
    __columns: ['Metric'],
  }) as unknown as PivotRecord;

test('grand total renders blank when it would combine two different metrics', () => {
  const pivotData = new PivotData({
    data: [metricRecord('MAX(sales)', 100), metricRecord('MEDIAN(msrp)', 50)],
    rows: [],
    cols: ['Metric'],
    vals: ['value'],
  });

  // Neither metric's own value -- there's no single number that means
  // "max of sales combined with median of msrp".
  expect(pivotData.getAggregator([], []).value()).toBeNull();
});

test('grand total still passes through the value for a single metric', () => {
  const pivotData = new PivotData({
    data: [metricRecord('MAX(sales)', 100)],
    rows: [],
    cols: ['Metric'],
    vals: ['value'],
  });

  expect(pivotData.getAggregator([], []).value()).toBe(100);
});

// Same "Metric-collapse totals" mirroring as `metricRecord` above, but with a
// real row dimension present so the mix lands in a row Total slot instead of
// the grand-total corner -- `processRecord` routes both the same way.
const metricRowRecord = (
  color: string,
  metric: string,
  value: number,
): PivotRecord =>
  ({
    color,
    Metric: metric,
    value,
    __metricKey: 'Metric',
    __rows: ['color'],
    __columns: ['Metric'],
  }) as unknown as PivotRecord;

test('row total renders blank when it would combine two different metrics', () => {
  const pivotData = new PivotData({
    data: [
      metricRowRecord('blue', 'MAX(sales)', 100),
      metricRowRecord('blue', 'MEDIAN(msrp)', 50),
    ],
    rows: ['color'],
    cols: ['Metric'],
    vals: ['value'],
  });

  expect(pivotData.getAggregator(['blue'], []).value()).toBeNull();
});

// Leaf records shaped like a real query result: one row per full dimension
// combination (region, store), each already carrying the metric's own
// aggregate for that group -- never raw, ungrouped source rows.
const RESULT_AGGREGATION_LEAVES: PivotRecord[] = [
  { region: 'North', store: 'A', value: 10 },
  { region: 'North', store: 'B', value: 20 },
  { region: 'South', store: 'C', value: 100 },
] as unknown as PivotRecord[];

test('result aggregation reduces the grand summary from every original leaf record, not from subtotals', () => {
  const pivotData = new PivotData(
    {
      data: RESULT_AGGREGATION_LEAVES,
      rows: ['region', 'store'],
      cols: [],
      vals: ['value'],
      aggregateFunction: 'Average',
    },
    { rowEnabled: true },
  );

  // North subtotal: average of North's own two leaves (10, 20).
  expect(pivotData.getAggregator(['North'], []).value()).toBe(15);
  // Grand summary: average of all three leaves (10, 20, 100) = 43.33 --
  // not the average of the two region subtotals ((15 + 100) / 2 = 57.5),
  // which is exactly the pre-SIP-216 bug this restores without repeating.
  expect(pivotData.getAggregator([], []).value()).toBeCloseTo(43.33, 2);
});

test('result aggregation reduces intermediate column subtotals when column subtotals are on', () => {
  const leaves = [
    { product: 'P', region: 'North', store: 'A', value: 10 },
    { product: 'P', region: 'North', store: 'B', value: 20 },
    { product: 'P', region: 'South', store: 'C', value: 100 },
  ] as unknown as PivotRecord[];
  const pivotData = new PivotData(
    {
      data: leaves,
      rows: ['product'],
      cols: ['region', 'store'],
      vals: ['value'],
      aggregateFunction: 'Average',
    },
    { colEnabled: true },
  );

  // North column subtotal: average of North's own two leaves (10, 20).
  expect(pivotData.getAggregator(['P'], ['North']).value()).toBe(15);
  // Row total across every column: average of all three leaves, not of the
  // region subtotals ((15 + 100) / 2 = 57.5).
  expect(pivotData.getAggregator(['P'], []).value()).toBeCloseTo(43.33, 2);
});

test('result aggregation never reduces a true leaf cell, only subtotals and the grand total', () => {
  // A leaf holding one already-aggregated SUM(sales)=100 record must keep
  // rendering that database value -- not fold the single-item set through
  // the chosen reducer (e.g. "Count" turning it into 1).
  const pivotData = new PivotData(
    {
      data: RESULT_AGGREGATION_LEAVES,
      rows: ['region', 'store'],
      cols: [],
      vals: ['value'],
      aggregateFunction: 'Count',
    },
    { rowEnabled: true },
  );

  // Leaf cells: each keeps its own original value, unreduced.
  expect(pivotData.getAggregator(['North', 'A'], []).value()).toBe(10);
  expect(pivotData.getAggregator(['North', 'B'], []).value()).toBe(20);
  expect(pivotData.getAggregator(['South', 'C'], []).value()).toBe(100);
  // North subtotal and the grand total are genuine rollups, so they still
  // reduce via the selected result aggregation (Count of the contributing
  // leaves).
  expect(pivotData.getAggregator(['North'], []).value()).toBe(2);
  expect(pivotData.getAggregator([], []).value()).toBe(3);
});

test('a stale "Show values as" percent choice does not blank leaf cells once a result aggregation is selected', () => {
  // `showValuesAs`'s control panel entry hides once `aggregateFunction` is
  // anything but "Metric" (see controlPanel.tsx), but hiding a control
  // doesn't clear its stored value -- a percent choice picked before
  // switching to "Average" stays on `showValuesAs` in the chart's saved
  // state. Leaf cells must still render their actual value, not wrap in the
  // now-irrelevant percent transform.
  const pivotData = new PivotData(
    {
      data: RESULT_AGGREGATION_LEAVES,
      rows: ['region', 'store'],
      cols: [],
      vals: ['value'],
      aggregateFunction: 'Average',
      showValuesAs: ShowValuesAsEnum.PERCENT_OF_ROW,
    },
    { rowEnabled: true },
  );

  expect(pivotData.getAggregator(['North', 'A'], []).value()).toBe(10);
  expect(pivotData.getAggregator(['North', 'B'], []).value()).toBe(20);
  expect(pivotData.getAggregator(['North'], []).value()).toBe(15);
});

test('result aggregation blanks a shared total slot that would mix two different metrics', () => {
  const mixedMetricLeaves: PivotRecord[] = [
    {
      Metric: 'MAX(sales)',
      value: 100,
      __metricKey: 'Metric',
    },
    {
      Metric: 'MEDIAN(msrp)',
      value: 50,
      __metricKey: 'Metric',
    },
  ] as unknown as PivotRecord[];
  const pivotData = new PivotData({
    data: mixedMetricLeaves,
    rows: [],
    cols: ['Metric'],
    vals: ['value'],
    aggregateFunction: 'Average',
  });

  // Not the average of a MAX(sales) value and a MEDIAN(msrp) value blended
  // together -- there's no single number that means anything for that.
  expect(pivotData.getAggregator([], []).value()).toBeNull();
});

test("a non-fraction result aggregation keeps the metric's own custom formatter", () => {
  // Median re-aggregates SUM(sales)'s own per-store values; disabling every
  // custom formatter whenever any result aggregation was active (instead of
  // only the " as Fraction of " ones, which render their own percentage)
  // used to fall back on a differently-reduced `cellValue` passthrough here,
  // silently dropping both the currency formatting and the median itself.
  const leaves: PivotRecord[] = [
    { Metric: 'SUM(sales)', store: 'A', value: 10, __metricKey: 'Metric' },
    { Metric: 'SUM(sales)', store: 'B', value: 30, __metricKey: 'Metric' },
  ] as unknown as PivotRecord[];
  const currencyFormatter = jest.fn((x: unknown) => `$${x}`);
  const pivotData = new PivotData({
    data: leaves,
    rows: [],
    cols: ['Metric'],
    vals: ['value'],
    aggregateFunction: 'Median',
    customFormatters: { Metric: { 'SUM(sales)': currencyFormatter } },
  });

  const agg = pivotData.getAggregator([], ['SUM(sales)']);
  expect(agg.value()).toBe(20);
  expect(agg.format(agg.value())).toBe('$20');
  expect(currencyFormatter).toHaveBeenCalledWith(20);
});

test('a leaf cell uses its metric formatter when an earlier field has no formatter', () => {
  const pivotData = new PivotData({
    data: [
      { store: 'A', Metric: 'SUM(sales)', value: 10, __metricKey: 'Metric' },
    ],
    rows: ['store'],
    cols: ['Metric'],
    vals: ['value'],
    aggregateFunction: 'Median',
    customFormatters: { Metric: { 'SUM(sales)': currencyFmt } },
  });

  const agg = pivotData.getAggregator(['A'], ['SUM(sales)']);
  expect(agg.format(agg.value(), agg)).toBe('$10.00');
});

test('"... as Fraction of ..." keeps its own percentage even when a custom formatter is configured', () => {
  // The fraction result aggregations render their own ratio, the same as
  // the legacy `showValuesAs` percent modes -- a per-metric custom
  // formatter must not leak in and reformat that ratio as e.g. currency.
  const leaves: PivotRecord[] = [
    { Metric: 'SUM(sales)', store: 'A', value: 10, __metricKey: 'Metric' },
    { Metric: 'SUM(sales)', store: 'B', value: 30, __metricKey: 'Metric' },
  ] as unknown as PivotRecord[];
  const currencyFormatter = jest.fn((x: unknown) => `$${x}`);
  const pivotData = new PivotData({
    data: leaves,
    rows: ['store'],
    cols: ['Metric'],
    vals: ['value'],
    aggregateFunction: 'Sum as Fraction of Total',
    customFormatters: { Metric: { 'SUM(sales)': currencyFormatter } },
  });

  const agg = pivotData.getAggregator(['A'], ['SUM(sales)']);
  expect(agg.value()).toBeCloseTo(10 / 40, 5);
  expect(agg.format(agg.value())).not.toMatch(/^\$/);
  expect(currencyFormatter).not.toHaveBeenCalled();
});

test('"... as Fraction of ..." divides by the metric\'s own total even when column subtotals are off', () => {
  // cols: [Metric, category], column subtotals off (the default here) --
  // the per-metric denominator ("Metric" alone, collapsing "category") is
  // not among the visible depths in that case, so it must come from a
  // scope tracked independently of subtotal visibility, not the depth-gated
  // tree (which would leave this blank).
  const leaves: PivotRecord[] = [
    { Metric: 'MAX(sales)', category: 'A', value: 10, __metricKey: 'Metric' },
    { Metric: 'MAX(sales)', category: 'B', value: 20, __metricKey: 'Metric' },
    { Metric: 'SUM(cost)', category: 'A', value: 5, __metricKey: 'Metric' },
    { Metric: 'SUM(cost)', category: 'B', value: 15, __metricKey: 'Metric' },
  ] as unknown as PivotRecord[];
  const pivotData = new PivotData({
    data: leaves,
    rows: [],
    cols: ['Metric', 'category'],
    vals: ['value'],
    aggregateFunction: 'Sum as Fraction of Total',
  });

  // MAX(sales) total across its own categories is 10 + 20 = 30.
  expect(pivotData.getAggregator([], ['MAX(sales)', 'A']).value()).toBeCloseTo(
    10 / 30,
    5,
  );
  expect(pivotData.getAggregator([], ['MAX(sales)', 'B']).value()).toBeCloseTo(
    20 / 30,
    5,
  );
  // SUM(cost) total across its own categories is 5 + 15 = 20, not blended
  // with MAX(sales)'s total.
  expect(pivotData.getAggregator([], ['SUM(cost)', 'A']).value()).toBeCloseTo(
    5 / 20,
    5,
  );
});

test('"... as Fraction of Rows" divides by the row total, not the metric\'s dataset-wide total, when Metric sits on columns', () => {
  // A single metric on columns: each row has nothing else to share it with,
  // so both rows should read 100%. The buggy implementation treated the
  // 'row' fraction the same as 'total' whenever the (single) metric's own
  // axis selector happened to be empty -- which it always is for 'row' too,
  // since fractionOf('row', ...) collapses the column selector -- and divided
  // by the metric's total across the whole dataset (30) instead of the row's
  // own total, reading 33%/67%.
  const leaves: PivotRecord[] = [
    {
      region: 'North',
      Metric: 'SUM(sales)',
      value: 10,
      __metricKey: 'Metric',
    },
    {
      region: 'South',
      Metric: 'SUM(sales)',
      value: 20,
      __metricKey: 'Metric',
    },
  ] as unknown as PivotRecord[];
  const pivotData = new PivotData({
    data: leaves,
    rows: ['region'],
    cols: ['Metric'],
    vals: ['value'],
    aggregateFunction: 'Sum as Fraction of Rows',
  });

  expect(
    pivotData.getAggregator(['North'], ['SUM(sales)']).value(),
  ).toBeCloseTo(1, 5);
  expect(
    pivotData.getAggregator(['South'], ['SUM(sales)']).value(),
  ).toBeCloseTo(1, 5);
});

test('"... as Fraction of Rows" stays scoped per metric, not just per row, when a row has multiple metrics', () => {
  // Two different metrics sharing one row. Scoping the denominator to the
  // row alone (dropping the metric position entirely once Metric's own axis
  // selector is empty) would sum sales and cost together and read 10%/90%;
  // it has to stay scoped to both the row and this cell's own metric, the
  // same way the metric-mixing guard on the grand-total corner (#44657)
  // never lets unlike metrics share a slot either.
  const leaves: PivotRecord[] = [
    { region: 'US', Metric: 'sales', value: 10, __metricKey: 'Metric' },
    { region: 'US', Metric: 'cost', value: 90, __metricKey: 'Metric' },
  ] as unknown as PivotRecord[];
  const pivotData = new PivotData({
    data: leaves,
    rows: ['region'],
    cols: ['Metric'],
    vals: ['value'],
    aggregateFunction: 'Sum as Fraction of Rows',
  });

  expect(pivotData.getAggregator(['US'], ['sales']).value()).toBeCloseTo(1, 5);
  expect(pivotData.getAggregator(['US'], ['cost']).value()).toBeCloseTo(1, 5);
});

test('"... as Fraction of Rows" finds a row+metric denominator when column subtotals are off', () => {
  // cols: [Metric, category], column subtotals off (the default here) -- a
  // (row, metric) tree node only exists at that depth when column subtotals
  // are on, so the denominator has to come from a scope tracked
  // independently of subtotal visibility, the same way the 'total' case
  // already relies on rowMetricTotals/colMetricTotals for the same reason.
  const leaves: PivotRecord[] = [
    {
      region: 'North',
      Metric: 'SUM(sales)',
      category: 'A',
      value: 10,
      __metricKey: 'Metric',
    },
    {
      region: 'North',
      Metric: 'SUM(sales)',
      category: 'B',
      value: 20,
      __metricKey: 'Metric',
    },
  ] as unknown as PivotRecord[];
  const pivotData = new PivotData({
    data: leaves,
    rows: ['region'],
    cols: ['Metric', 'category'],
    vals: ['value'],
    aggregateFunction: 'Sum as Fraction of Rows',
  });

  expect(
    pivotData.getAggregator(['North'], ['SUM(sales)', 'A']).value(),
  ).toBeCloseTo(10 / 30, 5);
  expect(
    pivotData.getAggregator(['North'], ['SUM(sales)', 'B']).value(),
  ).toBeCloseTo(20 / 30, 5);
});

test('"... as Fraction of Columns" finds a col+metric denominator when row subtotals are off, instead of throwing', () => {
  // Same shape as the row-fraction case above, transposed: Metric now sits
  // on rows: [Metric, category], row subtotals off (the default). Before
  // the row/colGroupMetricTotals fallback existed, substituting the metric
  // into the collapsed row axis produced a rowKey that was never created in
  // the depth-gated tree (row subtotals off), and getAggregator indexed
  // into it unguarded -- this threw instead of just returning blank.
  const leaves: PivotRecord[] = [
    {
      region: 'North',
      Metric: 'SUM(sales)',
      category: 'A',
      value: 10,
      __metricKey: 'Metric',
    },
    {
      region: 'North',
      Metric: 'SUM(sales)',
      category: 'B',
      value: 20,
      __metricKey: 'Metric',
    },
  ] as unknown as PivotRecord[];
  const pivotData = new PivotData({
    data: leaves,
    rows: ['Metric', 'category'],
    cols: ['region'],
    vals: ['value'],
    aggregateFunction: 'Sum as Fraction of Columns',
  });

  expect(() =>
    pivotData.getAggregator(['SUM(sales)', 'A'], ['North']).value(),
  ).not.toThrow();
  expect(
    pivotData.getAggregator(['SUM(sales)', 'A'], ['North']).value(),
  ).toBeCloseTo(10 / 30, 5);
  expect(
    pivotData.getAggregator(['SUM(sales)', 'B'], ['North']).value(),
  ).toBeCloseTo(20 / 30, 5);
});

test('"... as Fraction of Rows" finds a row-subtotal denominator, not just a leaf row\'s', () => {
  // rows: [region, store], row subtotals on, column subtotals off (the
  // default). A region subtotal's own row key (['North']) is a *prefix* of
  // the full leaf rowKey (['North', 'A'] / ['North', 'B']) --
  // rowGroupMetricTotals used to record an entry only for the full leaf key,
  // so a region subtotal's denominator lookup found nothing and rendered
  // blank instead of the region's own row-fraction.
  const leaves: PivotRecord[] = [
    {
      region: 'North',
      store: 'A',
      Metric: 'SUM(sales)',
      category: 'X',
      value: 10,
      __metricKey: 'Metric',
    },
    {
      region: 'North',
      store: 'B',
      Metric: 'SUM(sales)',
      category: 'Y',
      value: 20,
      __metricKey: 'Metric',
    },
  ] as unknown as PivotRecord[];
  const pivotData = new PivotData(
    {
      data: leaves,
      rows: ['region', 'store'],
      cols: ['Metric', 'category'],
      vals: ['value'],
      aggregateFunction: 'Sum as Fraction of Rows',
    },
    { rowEnabled: true },
  );

  expect(
    pivotData.getAggregator(['North'], ['SUM(sales)', 'X']).value(),
  ).toBeCloseTo(10 / 30, 5);
  expect(
    pivotData.getAggregator(['North'], ['SUM(sales)', 'Y']).value(),
  ).toBeCloseTo(20 / 30, 5);
});

test('per-metric totals survive a metric literally named "constructor"', () => {
  // rowMetricTotals/colMetricTotals are indexed by the metric's own display
  // name; a metric named "constructor" or "__proto__" must not collide with
  // Object.prototype instead of getting its own aggregator slot.
  const leaves: PivotRecord[] = [
    {
      Metric: 'constructor',
      category: 'A',
      value: 10,
      __metricKey: 'Metric',
    },
    {
      Metric: 'constructor',
      category: 'B',
      value: 20,
      __metricKey: 'Metric',
    },
  ] as unknown as PivotRecord[];
  const pivotData = new PivotData({
    data: leaves,
    rows: [],
    cols: ['Metric', 'category'],
    vals: ['value'],
    aggregateFunction: 'Sum as Fraction of Total',
  });

  expect(pivotData.getAggregator([], ['constructor', 'A']).value()).toBeCloseTo(
    10 / 30,
    5,
  );
  expect(pivotData.getAggregator([], ['constructor', 'B']).value()).toBeCloseTo(
    20 / 30,
    5,
  );
});

test('"... as Fraction of Total" stays scoped to the metric when a category value equals a metric name', () => {
  // cols: [category, Metric], column subtotals on. The category-only
  // subtotal slot (depth 1) and a metric-substituted lookup both flatten to
  // the same key when a category value equals a metric's own name -- here
  // category "sales" and metric "sales" both flatten to "sales". The
  // metric-substituted denominator must come from `colMetricTotals` (keyed
  // purely by metric value) rather than the generic keyed tree, or it
  // silently returns the category "sales" subtotal (10 + 90 = 100, an
  // unrelated cost value) instead of the "sales" metric's own total
  // (10 + 20 = 30).
  const leaves: PivotRecord[] = [
    { category: 'sales', Metric: 'sales', value: 10, __metricKey: 'Metric' },
    { category: 'other', Metric: 'sales', value: 20, __metricKey: 'Metric' },
    { category: 'sales', Metric: 'cost', value: 90, __metricKey: 'Metric' },
  ] as unknown as PivotRecord[];
  const pivotData = new PivotData(
    {
      data: leaves,
      rows: [],
      cols: ['category', 'Metric'],
      vals: ['value'],
      aggregateFunction: 'Sum as Fraction of Total',
    },
    { colEnabled: true },
  );

  expect(pivotData.getAggregator([], ['sales', 'sales']).value()).toBeCloseTo(
    10 / 30,
    5,
  );
  expect(pivotData.getAggregator([], ['other', 'sales']).value()).toBeCloseTo(
    20 / 30,
    5,
  );
});

test('an empty-string category does not share a denominator key with the collapsed scope', () => {
  const leaves = [
    { region: '', item: 'A', value: 10 },
    { region: '', item: 'B', value: 20 },
    { region: 'X', item: 'A', value: 30 },
  ] as unknown as PivotRecord[];
  const pivotData = new PivotData(
    {
      data: leaves,
      rows: ['item'],
      cols: ['region'],
      vals: ['value'],
      aggregateFunction: 'Sum as Fraction of Columns',
    },
    {},
  );

  expect(pivotData.getAggregator(['A'], ['']).value()).toBeCloseTo(10 / 30, 5);
  expect(pivotData.getAggregator(['B'], ['']).value()).toBeCloseTo(20 / 30, 5);
});

test('value sorting keeps a sort key for rows whose mixed-metric total renders blank', () => {
  const leaves = [
    { color: 'blue', Metric: 'm1', value: 100, __metricKey: 'Metric' },
    { color: 'blue', Metric: 'm2', value: 250, __metricKey: 'Metric' },
    { color: 'red', Metric: 'm1', value: 10, __metricKey: 'Metric' },
    { color: 'red', Metric: 'm2', value: 50, __metricKey: 'Metric' },
  ] as unknown as PivotRecord[];
  const pivotData = new PivotData(
    {
      data: leaves,
      rows: ['color'],
      cols: ['Metric'],
      vals: ['value'],
      rowOrder: 'value_a_to_z',
    },
    {},
  );

  expect(pivotData.getAggregator(['blue'], []).value()).toBeNull();
  expect(pivotData.getRowKeys()).toEqual([['red'], ['blue']]);
});

test('value sorting under a result aggregation keeps a sort key for rows whose mixed-metric total renders blank', () => {
  const leaves = [
    { color: 'blue', Metric: 'm1', value: 100, __metricKey: 'Metric' },
    { color: 'blue', Metric: 'm2', value: 250, __metricKey: 'Metric' },
    { color: 'red', Metric: 'm1', value: 10, __metricKey: 'Metric' },
    { color: 'red', Metric: 'm2', value: 50, __metricKey: 'Metric' },
  ] as unknown as PivotRecord[];
  const pivotData = new PivotData(
    {
      data: leaves,
      rows: ['color'],
      cols: ['Metric'],
      vals: ['value'],
      aggregateFunction: 'Sum',
      rowOrder: 'value_a_to_z',
    },
    {},
  );

  expect(pivotData.getAggregator(['blue'], []).value()).toBeNull();
  expect(pivotData.getRowKeys()).toEqual([['red'], ['blue']]);
});

test('value sorting in a percent mode keeps a sort key for rows whose mixed-metric total renders blank', () => {
  const leaves = [
    { color: 'blue', Metric: 'm1', value: 100, __metricKey: 'Metric' },
    { color: 'blue', Metric: 'm2', value: 250, __metricKey: 'Metric' },
    { color: 'red', Metric: 'm1', value: 10, __metricKey: 'Metric' },
    { color: 'red', Metric: 'm2', value: 50, __metricKey: 'Metric' },
  ] as unknown as PivotRecord[];
  const pivotData = new PivotData(
    {
      data: leaves,
      rows: ['color'],
      cols: ['Metric'],
      vals: ['value'],
      aggregateFunction: 'Sum as Fraction of Total',
      rowOrder: 'value_a_to_z',
    },
    {},
  );

  expect(pivotData.getAggregator(['blue'], []).value()).toBeNull();
  expect(pivotData.getRowKeys()).toEqual([['red'], ['blue']]);
});

test('value sorting with the default "Metric" aggregation and a percent-of-total showValuesAs keeps a sort key for a row whose mixed-metric total renders blank', () => {
  // Unlike the two tests above, this exercises the actual `fractionOf`
  // wrapper around the DB-passthrough `cellValue()` aggregator (the
  // `aggregateFunction: 'Metric'`/`undefined` path), not a result
  // aggregation's own reducer -- deleting `fractionOf`'s `sortValue()`
  // wouldn't be caught by either of those.
  const leaves = [
    { color: 'blue', Metric: 'm1', value: 100, __metricKey: 'Metric' },
    { color: 'blue', Metric: 'm2', value: 250, __metricKey: 'Metric' },
    { color: 'red', Metric: 'm1', value: 10, __metricKey: 'Metric' },
    { color: 'red', Metric: 'm2', value: 50, __metricKey: 'Metric' },
    // Per-metric database totals (110 = 100 + 10, 300 = 250 + 50), the same
    // "Metric-collapse totals" shape `processRecord` builds for a real
    // GROUPING SETS response -- `fractionOf`'s percent-of-total denominator
    // for a cell with multiple metrics on an axis is looked up per metric,
    // never across them (see `fraction()`'s metric substitution).
    {
      Metric: 'm1',
      value: 110,
      __metricKey: 'Metric',
      __rows: [],
      __columns: ['Metric'],
    },
    {
      Metric: 'm2',
      value: 300,
      __metricKey: 'Metric',
      __rows: [],
      __columns: ['Metric'],
    },
  ] as unknown as PivotRecord[];
  const pivotData = new PivotData(
    {
      data: leaves,
      rows: ['color'],
      cols: ['Metric'],
      vals: ['value'],
      aggregateFunction: 'Metric',
      showValuesAs: ShowValuesAsEnum.PERCENT_OF_TOTAL,
      rowOrder: 'value_a_to_z',
    },
    {},
  );

  // The row total mixes m1 and m2 -- no single percentage means anything.
  expect(pivotData.getAggregator(['blue'], []).value()).toBeNull();
  // But each row still sorts by the value it would carry if displayed
  // (blue's own last-pushed metric, 250/300, outranks red's 50/300), so a
  // blank total doesn't collapse rows to an arbitrary order.
  expect(pivotData.getRowKeys()).toEqual([['red'], ['blue']]);
});

test('single-metric "% of Columns" and "% of Rows" still fill the Total column and Total row', () => {
  const leaves = [
    { color: 'blue', Metric: 'm1', value: 10, __metricKey: 'Metric' },
    { color: 'red', Metric: 'm1', value: 30, __metricKey: 'Metric' },
  ] as unknown as PivotRecord[];
  const byColumn = new PivotData({
    data: leaves,
    rows: ['color'],
    cols: ['Metric'],
    vals: ['value'],
    aggregateFunction: 'Sum as Fraction of Columns',
  });
  expect(byColumn.getAggregator(['blue'], []).value()).toBeCloseTo(0.25, 5);
  expect(byColumn.getAggregator(['red'], []).value()).toBeCloseTo(0.75, 5);

  const byRow = new PivotData({
    data: leaves.map(r => ({ ...r })),
    rows: ['Metric'],
    cols: ['color'],
    vals: ['value'],
    aggregateFunction: 'Sum as Fraction of Rows',
  });
  expect(byRow.getAggregator([], ['blue']).value()).toBeCloseTo(0.25, 5);
  expect(byRow.getAggregator([], ['red']).value()).toBeCloseTo(0.75, 5);
});

test('"Metric" aggregation with "% of Columns" fills the Total cells from the database totals', () => {
  // Leaf values 10/30 with a database-computed total of 40. The Total cells
  // exercise the empty-selector metric substitution (`selRow`/`selCol` length
  // 0), so they must stay 25%/75% rather than going blank.
  const fixture = [
    {
      color: 'blue',
      Metric: 'm1',
      value: 10,
      __rows: ['color'],
      __columns: ['Metric'],
      __metricKey: 'Metric',
    },
    {
      color: 'red',
      Metric: 'm1',
      value: 30,
      __rows: ['color'],
      __columns: ['Metric'],
      __metricKey: 'Metric',
    },
    {
      Metric: 'm1',
      value: 40,
      __rows: [],
      __columns: ['Metric'],
      __metricKey: 'Metric',
    },
    { Metric: 'm1', value: 40, __rows: [], __columns: [] },
  ] as unknown as PivotRecord[];

  const byColumn = new PivotData({
    data: fixture,
    rows: ['color'],
    cols: ['Metric'],
    vals: ['value'],
    aggregateFunction: 'Metric',
    showValuesAs: ShowValuesAsEnum.PERCENT_OF_COLUMN,
  });
  expect(byColumn.getAggregator(['blue'], []).value()).toBeCloseTo(0.25, 5);
  expect(byColumn.getAggregator(['red'], []).value()).toBeCloseTo(0.75, 5);
});

test('"Metric" aggregation with "% of Rows" fills the Total cells from the database totals', () => {
  // Mirror of the "% of Columns" case with the metric on the row axis, so the
  // `selCol.length === 0` branch must keep the Total cells at 25%/75%.
  const fixture = [
    {
      color: 'blue',
      Metric: 'm1',
      value: 10,
      __rows: ['Metric'],
      __columns: ['color'],
      __metricKey: 'Metric',
    },
    {
      color: 'red',
      Metric: 'm1',
      value: 30,
      __rows: ['Metric'],
      __columns: ['color'],
      __metricKey: 'Metric',
    },
    {
      Metric: 'm1',
      value: 40,
      __rows: ['Metric'],
      __columns: [],
      __metricKey: 'Metric',
    },
    { Metric: 'm1', value: 40, __rows: [], __columns: [] },
  ] as unknown as PivotRecord[];

  const byRow = new PivotData({
    data: fixture,
    rows: ['Metric'],
    cols: ['color'],
    vals: ['value'],
    aggregateFunction: 'Metric',
    showValuesAs: ShowValuesAsEnum.PERCENT_OF_ROW,
  });
  expect(byRow.getAggregator([], ['blue']).value()).toBeCloseTo(0.25, 5);
  expect(byRow.getAggregator([], ['red']).value()).toBeCloseTo(0.75, 5);
});

test('"Sum as Fraction of Total" keeps an all-null scope blank while other scopes ignore null inputs', () => {
  const leaves = [
    { color: 'blue', Metric: 'm1', value: null, __metricKey: 'Metric' },
    { color: 'red', Metric: 'm1', value: 30, __metricKey: 'Metric' },
  ] as unknown as PivotRecord[];
  const pivotData = new PivotData({
    data: leaves,
    rows: ['color'],
    cols: ['Metric'],
    vals: ['value'],
    aggregateFunction: 'Sum as Fraction of Total',
  });

  expect(pivotData.getAggregator(['blue'], ['m1']).value()).toBeNull();
  expect(pivotData.getAggregator(['red'], ['m1']).value()).toBeCloseTo(1, 5);
});

test('Sum and Average stay blank (null) when every input in the scope is NULL', () => {
  const run = (name: 'Sum' | 'Average', values: (number | null)[]) => {
    const aggregator = aggregators[name](['x'])();
    values.forEach(x => aggregator.push({ x } as unknown as PivotRecord));
    return aggregator.value();
  };
  expect(run('Sum', [null, null])).toBeNull();
  expect(run('Average', [null, null])).toBeNull();
  const variance = aggregators['Sample Variance'](['x'])();
  [null, null].forEach(x => variance.push({ x } as unknown as PivotRecord));
  expect(variance.value()).toBeNull();
  expect(run('Sum', [null, 4])).toBe(4);
  expect(run('Average', [null, 4])).toBe(4);
});

test.each([undefined, 'Sum', 'Average'])(
  'hide empty metric columns without changing %s aggregates',
  aggregateFunction => {
    const data = ['2024', '2025'].flatMap(year =>
      ['A', 'B'].flatMap(product => [
        {
          year,
          product,
          Metric: 'limited',
          value: product === 'A' ? 10 : null,
          __metricKey: 'Metric',
        },
        { year, product, Metric: 'all', value: 20, __metricKey: 'Metric' },
      ]),
    );
    const input = {
      data,
      rows: ['year'],
      cols: ['Metric', 'product'],
      vals: ['value'],
      aggregateFunction,
    };
    const shown = new PivotData(input);
    const hidden = new PivotData({ ...input, hideEmptyColumns: true });
    expect(shown.getColKeys()).toHaveLength(4);
    expect(hidden.getColKeys()).toEqual([
      ['all', 'A'],
      ['all', 'B'],
      ['limited', 'A'],
    ]);
    // Visibility must not remove records or mutate aggregators used by totals.
    for (const row of [[], ...shown.getRowKeys()]) {
      for (const column of [[], ...shown.getColKeys()]) {
        expect(hidden.getAggregator(row, column).value()).toEqual(
          shown.getAggregator(row, column).value(),
        );
      }
    }
    expect(hidden.getAggregator(['2024'], ['limited', 'A']).value()).toBe(10);
  },
);

test.each([0, -3, 5])('keep a column with the non-null value %s', value => {
  const pivot = new PivotData({
    hideEmptyColumns: true,
    rows: ['year'],
    cols: ['product'],
    vals: ['value'],
    data: [
      { year: '2024', product: 'A', value: null },
      { year: '2025', product: 'A', value },
    ],
  });
  expect(pivot.getColKeys()).toEqual([['A']]);
});

test('keep non-null database summaries and parents of populated columns', () => {
  const pivot = new PivotData(
    {
      hideEmptyColumns: true,
      rows: ['year'],
      cols: ['Metric', 'product'],
      vals: ['value'],
      data: [
        { year: '2024', Metric: 'ratio', product: 'A', value: 0.5 },
        {
          year: '2024',
          Metric: 'ratio',
          value: null,
          __rows: ['year'],
          __columns: ['Metric'],
        },
        { year: '2024', Metric: 'ratio', product: 'B', value: null },
        {
          Metric: 'ratio',
          product: 'B',
          value: 0,
          __rows: [],
          __columns: ['Metric', 'product'],
        },
      ],
    },
    { colEnabled: true },
  );
  expect(pivot.getColKeys()).toEqual(
    expect.arrayContaining([['ratio'], ['ratio', 'A'], ['ratio', 'B']]),
  );
  expect(pivot.getAggregator([], ['ratio', 'B']).value()).toBe(0);
});

test('hide empty columns when there are no row dimensions', () => {
  const pivot = new PivotData({
    hideEmptyColumns: true,
    rows: [],
    cols: ['product'],
    vals: ['value'],
    data: [
      { product: 'empty', value: null },
      { product: 'zero', value: 0 },
    ],
  });
  expect(pivot.getColKeys()).toEqual([['zero']]);
});

test.each(['Metric', 'Sum as Fraction of Total'])(
  'keep zero columns with undefined percentages (%s)',
  aggregateFunction => {
    const pivot = new PivotData({
      hideEmptyColumns: true,
      rows: ['year'],
      cols: ['Metric', 'product'],
      vals: ['value'],
      aggregateFunction,
      showValuesAs: ShowValuesAsEnum.PERCENT_OF_TOTAL,
      data: [
        {
          year: '2024',
          Metric: 'sales',
          product: 'zero',
          value: 0,
          __metricKey: 'Metric',
        },
        {
          year: '2024',
          Metric: 'sales',
          product: 'empty',
          value: null,
          __metricKey: 'Metric',
        },
        {
          Metric: 'sales',
          value: 0,
          __rows: [],
          __columns: ['Metric'],
          __metricKey: 'Metric',
        },
      ],
    });
    expect(pivot.getColKeys()).toContainEqual(['sales', 'zero']);
    expect(pivot.getColKeys()).not.toContainEqual(['sales', 'empty']);
    expect(pivot.getAggregator(['2024'], ['sales', 'zero']).value()).toBeNull();
  },
);

test.each(['Metric', 'Sum as Fraction of Total'])(
  'hiding NULL columns preserves exact percentages (%s)',
  aggregateFunction => {
    const data = [
      {
        year: '2024',
        Metric: 'sales',
        product: 'A',
        value: 51,
        __metricKey: 'Metric',
      },
      {
        year: '2024',
        Metric: 'sales',
        product: 'empty',
        value: null,
        __metricKey: 'Metric',
      },
      {
        year: '2025',
        Metric: 'sales',
        product: 'A',
        value: 949,
        __metricKey: 'Metric',
      },
      {
        Metric: 'sales',
        value: 1000,
        __rows: [],
        __columns: ['Metric'],
        __metricKey: 'Metric',
      },
    ];
    const pivot = new PivotData({
      hideEmptyColumns: true,
      data: aggregateFunction === 'Metric' ? data : data.slice(0, 3),
      rows: ['year'],
      cols: ['Metric', 'product'],
      vals: ['value'],
      aggregateFunction,
      showValuesAs: ShowValuesAsEnum.PERCENT_OF_TOTAL,
    });
    pivot.getColKeys();
    expect(pivot.getAggregator(['2024'], ['sales', 'A']).value()).toBeCloseTo(
      0.051,
    );
  },
);

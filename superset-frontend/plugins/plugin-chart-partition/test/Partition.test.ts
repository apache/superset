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
import { hierarchy } from 'd3-hierarchy';
import { GenericDataType } from '@apache-superset/core/common';
import { supersetTheme } from '@apache-superset/core/theme';
import { ChartProps } from '@superset-ui/core';
import Partition, {
  compareSortKeys,
  formatNodeName,
  init,
  NULL_STRING,
  PartitionDataNode,
  PartitionNode,
} from '../src/Partition';
import transformData from '../src/transformData';
import transformProps from '../src/transformProps';

// Mirrors the uneven-branching repro from #43727: category "B" has no
// sub_subcategory (terminates one level shallower than "A"), which used to
// be enough to throw off the shared "previous node" traversal heuristic.
function buildUnevenTree(): PartitionDataNode {
  return {
    name: 'Metric',
    val: 4,
    children: [
      {
        name: 'B',
        val: 2,
        children: [{ name: 'B1', val: 2 }],
      },
      {
        name: 'A',
        val: 2,
        children: [
          {
            name: 'A1',
            val: 2,
            children: [
              { name: 'A1a', val: 1 },
              { name: 'A1b', val: 1 },
            ],
          },
        ],
      },
    ],
  };
}

function buildInitializedNodes(data: PartitionDataNode): PartitionNode[] {
  const root = hierarchy<PartitionDataNode>(data) as unknown as PartitionNode;
  // Populate the name/weight/sum fields init() relies on, the same way
  // Icicle's drawVis does before calling init(). Without this, every
  // node's `name` stays undefined and byName lookups below collapse to a
  // single key.
  root.eachAfter(n => {
    n.name = Array.isArray(n.data.name)
      ? n.data.name[n.data.name.length - 1]
      : n.data.name;
    n.weight = n.data.val ?? 0;
  });
  root.eachAfter(n => {
    n.sum = n.children ? n.children.reduce((a, v) => a + v.weight, 0) || 1 : 1;
  });

  return init(root);
}

test('keeps every node within its own parent band, even when a sibling branch terminates early', () => {
  const nodes = buildInitializedNodes(buildUnevenTree());

  nodes.forEach(n => {
    if (!n.parent) return;
    expect(n.x).toBeGreaterThanOrEqual(n.parent.x - 1e-9);
    expect(n.x + n.dx).toBeLessThanOrEqual(n.parent.x + n.parent.dx + 1e-9);
  });
});

test('positions descendants of the deeper branch relative to their true ancestors', () => {
  const nodes = buildInitializedNodes(buildUnevenTree());
  const byName = Object.fromEntries(nodes.map(n => [n.name, n]));

  // Before the fix, A1a/A1b were reset to x=0 (B's band) instead of being
  // positioned within A1's band, because the first node reached at depth 3
  // belonged to A -- the branch that kept going -- not to B, the first
  // branch visited in breadth-first order.
  expect(byName.A1a.x).toBeCloseTo(byName.A1.x);
  expect(byName.A1b.x).toBeCloseTo(byName.A1.x + byName.A1a.dx);
});

const CHART_WIDTH = 400;
const CHART_HEIGHT = 300;
const DEFAULT_TOOLTIP_WIDTH = 120;
const TOOLTIP_OFFSET = 15;

const props = {
  width: CHART_WIDTH,
  height: CHART_HEIGHT,
  data: [
    {
      name: 'sum__num',
      val: 100,
      children: [
        { name: 'boy', val: 60 },
        { name: 'girl', val: 40 },
      ],
    },
  ],
  colorScheme: 'supersetColors',
  dateTimeFormat: '%Y-%m-%d',
  equalDateSize: true,
  levels: ['gender'],
  numberFormat: ',d',
  partitionLimit: 0,
  partitionThreshold: 0,
  timeSeriesOption: 'not_time',
  useLogScale: false,
  useRichTooltip: false,
  sliceId: 1,
};

let container: HTMLDivElement;
let tooltipWidth = DEFAULT_TOOLTIP_WIDTH;
let rectSpy: jest.SpyInstance;
let offsetWidthSpy: jest.SpyInstance;

beforeEach(() => {
  tooltipWidth = DEFAULT_TOOLTIP_WIDTH;
  container = document.createElement('div');
  document.body.appendChild(container);
  // jsdom performs no layout: give the container a fixed box so the
  // pointer coordinates d3.mouse() derives from clientX are deterministic.
  rectSpy = jest
    .spyOn(HTMLElement.prototype, 'getBoundingClientRect')
    .mockImplementation(function getRect(this: HTMLElement) {
      const isTooltip = this.classList.contains('partition-tooltip');
      const width = isTooltip ? tooltipWidth : CHART_WIDTH;

      return {
        x: 0,
        y: 0,
        top: 0,
        left: 0,
        right: width,
        bottom: CHART_HEIGHT,
        width,
        height: CHART_HEIGHT,
        toJSON: () => ({}),
      } as DOMRect;
    });
  offsetWidthSpy = jest
    .spyOn(HTMLElement.prototype, 'offsetWidth', 'get')
    .mockImplementation(function getOffsetWidth(this: HTMLElement) {
      return this.classList.contains('partition-tooltip')
        ? tooltipWidth
        : CHART_WIDTH;
    });
});

afterEach(() => {
  rectSpy.mockRestore();
  offsetWidthSpy.mockRestore();
  container.remove();
});

function hoverAt(clientX: number, clientY: number): HTMLElement {
  Partition(container, props);
  const node = container.querySelector('svg g rect') as SVGRectElement;
  node.dispatchEvent(
    new MouseEvent('mousemove', { bubbles: true, clientX, clientY }),
  );

  return container.querySelector('.partition-tooltip') as HTMLElement;
}

test('places the tooltip right of the cursor when there is room', () => {
  const tooltip = hoverAt(50, 100);

  expect(tooltip.style.left).toBe(`${50 + TOOLTIP_OFFSET}px`);
  expect(tooltip.style.top).toBe('100px');
});

test('keeps the tooltip inside the chart when hovering near the right edge', () => {
  const cursorX = CHART_WIDTH - 10;
  const tooltip = hoverAt(cursorX, 100);

  const left = parseFloat(tooltip.style.left);
  expect(left + tooltipWidth).toBeLessThanOrEqual(CHART_WIDTH);
  // shifted to the left of the cursor rather than overlapping it
  expect(left + tooltipWidth).toBeLessThanOrEqual(cursorX);
});

test('clamps the tooltip to the chart origin when it is wider than the chart', () => {
  tooltipWidth = CHART_WIDTH + 100;
  const tooltip = hoverAt(CHART_WIDTH / 2, 100);

  expect(parseFloat(tooltip.style.left)).toBe(0);
});

test.each([
  { value: null, expected: NULL_STRING },
  { value: undefined, expected: NULL_STRING },
  { value: 'alpha', expected: 'alpha' },
  { value: 0, expected: '0' },
  { value: false, expected: 'false' },
  { value: '', expected: '' },
])('formatNodeName($value) returns $expected', ({ value, expected }) => {
  expect(formatNodeName(value)).toBe(expected);
});

// SQL NULL dimension values (#43547) must get a visible <NULL> label on the
// chart and in the tooltip, at every grouping level.
const nullDimensionData = transformData(
  [
    { category: 'alpha', sub: 'x', value: 30 },
    { category: null, sub: 'y', value: 50 },
    { category: 'beta', sub: null, value: 20 },
  ],
  { groupbyLabels: ['category', 'sub'], metricLabels: ['value'] },
);

function renderNullDimensionChart(useRichTooltip: boolean): SVGGElement[] {
  Partition(container, {
    ...props,
    data: nullDimensionData,
    levels: ['category', 'sub'],
    useRichTooltip,
  });
  return Array.from(container.querySelectorAll<SVGGElement>('svg g'));
}

function hoverGroup(group: SVGGElement): HTMLElement {
  group.dispatchEvent(
    new MouseEvent('mousemove', { bubbles: true, clientX: 50, clientY: 100 }),
  );
  return container.querySelector('.partition-tooltip') as HTMLElement;
}

test('labels a NULL dimension value as <NULL> on the chart', () => {
  const labels = renderNullDimensionChart(false).map(
    group => group.querySelector('text')?.textContent,
  );

  expect(labels).toContain(`${NULL_STRING}: 50`);
  expect(labels).toContain(`${NULL_STRING}: 20`);
  expect(labels.some(label => label?.startsWith('null'))).toBe(false);
});

test('shows a NULL dimension value as <NULL> in the tooltip', () => {
  const nullGroup = renderNullDimensionChart(false).find(
    group => group.querySelector('text')?.textContent === `${NULL_STRING}: 50`,
  );
  if (!nullGroup) throw new Error('expected a <NULL> node');

  const tooltip = hoverGroup(nullGroup);

  expect(tooltip.querySelector('tbody')?.textContent).toContain(NULL_STRING);
});

test('shows NULL ancestors as <NULL> in the rich tooltip', () => {
  const leaf = renderNullDimensionChart(true).find(
    group => group.querySelector('text')?.textContent === 'y: 50',
  );
  if (!leaf) throw new Error('expected the y leaf node');

  const cells = Array.from(hoverGroup(leaf).querySelectorAll('td')).map(
    cell => cell.textContent,
  );

  expect(cells).toEqual(expect.arrayContaining([NULL_STRING, 'y']));
});

test('renders dimension names as text in the tooltip', () => {
  Partition(container, {
    ...props,
    data: [
      {
        name: 'sum__num',
        val: 100,
        children: [{ name: '<b>boy</b> & co', val: 100 }],
      },
    ],
  });
  const groups = Array.from(container.querySelectorAll<SVGGElement>('svg g'));
  const tooltip = hoverGroup(groups[1]);

  expect(tooltip.querySelector('b')).toBeNull();
  expect(tooltip.querySelector('tbody')?.textContent).toContain(
    '<b>boy</b> & co',
  );
});

test('breaks equal-weight ties between numeric groups in numeric order', () => {
  Partition(container, {
    ...props,
    data: [
      {
        name: 'sum__num',
        val: 100,
        // Numeric dimension values arrive as numbers in the chart data.
        children: [
          { name: 2, val: 50 },
          { name: 10, val: 50 },
        ],
      },
    ],
  });
  const labels = Array.from(container.querySelectorAll('svg g text')).map(
    text => text.textContent,
  );

  // Ties sort by the raw value, descending: 10 before 2, not "2" before "10".
  expect(labels.slice(1)).toEqual(['10: 50', '2: 50']);
});

test.each([
  { a: 2, b: 10, sign: -1 },
  { a: 'b', b: 'a', sign: 1 },
  { a: 'x', b: 'x', sign: 0 },
  { a: null, b: 0, sign: -1 },
  { a: 'a', b: undefined, sign: 1 },
  { a: null, b: undefined, sign: 0 },
  // BIGINT columns arrive as native bigint, alone or next to numbers.
  { a: 9007199254740993n, b: 10000000000000000n, sign: -1 },
  { a: 10n, b: 2, sign: 1 },
  { a: 2, b: 10n, sign: -1 },
  { a: 1, b: 1n, sign: 0 },
  // Beyond Number.MAX_SAFE_INTEGER: no rounding through Number().
  { a: 9007199254740993n, b: 9007199254740992, sign: 1 },
  { a: null, b: 1n, sign: -1 },
])('compareSortKeys($a, $b) has sign $sign', ({ a, b, sign }) => {
  expect(Math.sign(compareSortKeys(a, b))).toBe(sign);
});

test('keeps the numerically larger BIGINT group when the partition limit prunes a tie', () => {
  Partition(container, {
    ...props,
    partitionLimit: 1,
    data: [
      {
        name: 'sum__num',
        val: 100,
        // As strings these sort the other way round ("9..." > "1...").
        children: [
          { name: 9007199254740993n, val: 50 },
          { name: 10000000000000000n, val: 50 },
        ],
      },
    ],
  });
  const labels = Array.from(container.querySelectorAll('svg g text')).map(
    text => text.textContent,
  );

  expect(labels.slice(1)).toEqual(['10000000000000000: 50']);
});

// A NULL timestamp on a time series must still get the <NULL> label
// rather than timeFormat(null)'s "null". The tree is built by hand, in the
// metric -> date -> group shape transformData gives a time series, so the
// test doesn't depend on whether transformData keeps NULL-timestamp rows.
const NULL_DATE_TS = Date.UTC(2020, 0, 1);
const nullDateData: PartitionDataNode[] = [
  {
    name: 'value',
    val: 30,
    children: [
      {
        name: null,
        val: 10,
        children: [{ name: [null, 'boy'], val: 10 }],
      },
      {
        name: NULL_DATE_TS,
        val: 20,
        children: [{ name: [NULL_DATE_TS, 'girl'], val: 20 }],
      },
    ],
  },
];

function renderNullDateChart(): SVGGElement[] {
  Partition(container, {
    ...props,
    data: nullDateData,
    levels: ['gender'],
    timeSeriesOption: 'time_series',
  });
  return Array.from(container.querySelectorAll<SVGGElement>('svg g'));
}

test('labels a NULL date as <NULL> on a time series chart', () => {
  const labels = renderNullDateChart().map(
    group => group.querySelector('text')?.textContent,
  );

  expect(labels).toContain(`${NULL_STRING}: 10`);
  expect(labels).toContain('2020-01-01: 20');
  expect(labels.some(label => label?.startsWith('null'))).toBe(false);
});

test('shows a NULL date as <NULL> in the time series tooltip', () => {
  const nullDate = renderNullDateChart().find(
    group => group.querySelector('text')?.textContent === `${NULL_STRING}: 10`,
  );
  if (!nullDate) throw new Error('expected a <NULL> date node');

  const body = hoverGroup(nullDate).querySelector('tbody')?.textContent;

  expect(body).toContain(NULL_STRING);
  expect(body).not.toContain('null');
});

const amountsByDay = [60, 135, 45, 112, 30, 90, 127, 82];
const dayRecords = amountsByDay.flatMap((amount, index) => {
  const day = Date.UTC(2024, 2, index + 1);
  return [
    { __timestamp: day, opened: day, team: 'Support', amount: amount - 10 },
    { __timestamp: day, opened: day, team: 'Billing', amount: 10 },
  ];
});
const adhocMetric = {
  expressionType: 'SIMPLE',
  aggregate: 'SUM',
  column: { column_name: 'amount' },
  label: 'amount',
};

function renderFromFormData(
  formData: Record<string, unknown>,
  data: Record<string, unknown>[] = dayRecords,
): SVGGElement[] {
  Partition(
    container,
    transformProps(
      new ChartProps({
        width: CHART_WIDTH,
        height: CHART_HEIGHT,
        theme: supersetTheme,
        formData: {
          colorScheme: 'supersetColors',
          dateTimeFormat: '%Y-%m-%d',
          equalDateSize: true,
          groupby: ['team'],
          metrics: [adhocMetric],
          numberFormat: ',d',
          partitionLimit: '5',
          partitionThreshold: '0',
          sliceId: 1,
          ...formData,
        },
        datasource: { verboseMap: {} },
        queriesData: [
          {
            data,
            colnames: ['__timestamp', 'opened', 'team', 'amount'],
            coltypes: [
              GenericDataType.Temporal,
              GenericDataType.Temporal,
              GenericDataType.String,
              GenericDataType.Numeric,
            ],
          },
        ],
      }) as ChartProps,
    ),
  );
  return Array.from(container.querySelectorAll<SVGGElement>('svg g'));
}

const getLabels = (groups: SVGGElement[]) =>
  groups.map(group => group.querySelector('text')?.textContent);
const getHeight = (group: SVGGElement) =>
  Number(group.querySelector('rect')?.getAttribute('height'));

test.each(['time_series', 'adv_anal'])(
  'shows every date of an ad-hoc metric, formatted and in date order, with %s',
  timeSeriesOption => {
    const labels = getLabels(renderFromFormData({ timeSeriesOption }));

    // All eight dates, although the partition limit is five.
    expect(labels.slice(1, 9)).toEqual([
      '2024-03-08: 82',
      '2024-03-07: 127',
      '2024-03-06: 90',
      '2024-03-05: 30',
      '2024-03-04: 112',
      '2024-03-03: 45',
      '2024-03-02: 135',
      '2024-03-01: 60',
    ]);
  },
);

test('gives the dates of an ad-hoc metric equal heights only when asked to', () => {
  const getDateHeights = (equalDateSize: boolean) =>
    renderFromFormData({ timeSeriesOption: 'time_series', equalDateSize })
      .slice(1, 9)
      .map(getHeight);

  getDateHeights(true).forEach(height =>
    expect(height).toBeCloseTo(CHART_HEIGHT / 8),
  );
  expect(new Set(getDateHeights(false)).size).toBe(8);
});

test('formats the dates of a date dimension, on any level', () => {
  const first = getLabels(
    renderFromFormData({
      timeSeriesOption: 'not_time',
      groupby: ['opened', 'team'],
    }),
  );
  // A dimension is still sorted by value and pruned by the partition limit.
  expect(first.slice(1, 6)).toEqual([
    '2024-03-02: 135',
    '2024-03-07: 127',
    '2024-03-04: 112',
    '2024-03-06: 90',
    '2024-03-08: 82',
  ]);

  const second = getLabels(
    renderFromFormData({
      timeSeriesOption: 'time_series',
      groupby: ['team', 'opened'],
    }),
  );
  expect(second).toContain('2024-03-02: 125');
  expect(second.filter(label => /^\d{13}/.test(label ?? ''))).toEqual([]);
});

test('labels a NULL in a date dimension as <NULL> and leaves numbers alone', () => {
  const labels = getLabels(
    renderFromFormData(
      { timeSeriesOption: 'not_time', groupby: ['opened', 'amount'] },
      [
        { opened: null, amount: 7 },
        { opened: Date.UTC(2024, 2, 1), amount: 9 },
      ],
    ),
  );

  expect(labels).toEqual(
    expect.arrayContaining([
      `${NULL_STRING}: 7`,
      '2024-03-01: 9',
      '7: 7',
      '9: 9',
    ]),
  );
});

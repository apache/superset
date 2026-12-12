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
import {
  AnnotationSourceType,
  AnnotationStyle,
  AnnotationType,
  ChartProps,
} from '@superset-ui/core';
import { supersetTheme } from '@apache-superset/core/theme';
import transformProps from '../../src/Timeseries/transformProps';
import { EchartsTimeseriesChartProps } from '../../src/types';

type Row = Record<string, string | number | null>;
type TooltipParam = { seriesName: string; value: [number, number] };
type SeriesWithLabel = {
  name?: string;
  data: unknown[];
  label?: {
    formatter?: (params: {
      value: unknown;
      dataIndex: number;
      seriesIndex: number;
    }) => string;
  };
};

const X = 1_600_000_000_000;

function transform({
  formData,
  data,
  labelMap = {},
  verboseMap = {},
  annotationData,
}: {
  formData: Record<string, unknown>;
  data: Row[];
  labelMap?: Record<string, string[]>;
  verboseMap?: Record<string, string>;
  annotationData?: Record<string, unknown>;
}) {
  return transformProps(
    new ChartProps({
      formData: {
        datasource: '3__table',
        viz_type: 'echarts_timeseries',
        x_axis: 'ds',
        rich_tooltip: true,
        ...formData,
      },
      width: 800,
      height: 600,
      queriesData: [
        {
          data,
          label_map: labelMap,
          colnames: [],
          coltypes: [],
          ...(annotationData && { annotation_data: annotationData }),
        },
      ],
      annotationData,
      theme: supersetTheme,
      datasource: { verboseMap, columnFormats: {}, currencyFormats: {} },
    }) as unknown as EchartsTimeseriesChartProps,
  );
}

const seriesOf = (transformed: ReturnType<typeof transformProps>) =>
  transformed.echartOptions.series as SeriesWithLabel[];

const seriesNames = (transformed: ReturnType<typeof transformProps>) =>
  seriesOf(transformed)
    .map(series => series.name)
    .sort();

const legendNames = (transformed: ReturnType<typeof transformProps>) =>
  [...((transformed.echartOptions.legend as { data: string[] }).data ?? [])]
    .map(String)
    .sort();

/** Renders the tooltip and returns its `<tr>` elements. */
function tooltipRowElements(
  transformed: ReturnType<typeof transformProps>,
  params: TooltipParam[],
): HTMLTableRowElement[] {
  const { formatter } = transformed.echartOptions.tooltip as {
    formatter: (tooltipParams: unknown) => string;
  };
  const container = document.createElement('div');
  container.innerHTML = formatter(
    params.map(param => ({ ...param, seriesId: param.seriesName })),
  );
  return [...container.querySelectorAll('tr')];
}

const cellTexts = (row: HTMLTableRowElement) =>
  [...row.querySelectorAll('td')].map(cell => (cell.textContent ?? '').trim());

/** Renders the tooltip and returns its rows as arrays of cell text. */
function tooltipRows(
  transformed: ReturnType<typeof transformProps>,
  params: TooltipParam[],
): string[][] {
  return tooltipRowElements(transformed, params).map(cellTexts);
}

/** Renders the tooltip and returns the cell text of its bold, focused rows. */
function focusedTooltipRows(
  transformed: ReturnType<typeof transformProps>,
  params: TooltipParam[],
): string[][] {
  return tooltipRowElements(transformed, params)
    .filter(row => row.style.fontWeight === '700')
    .map(cellTexts);
}

test('does not plot a tooltip-only metric or list it in the legend', () => {
  const transformed = transform({
    formData: { metrics: ['rev'], tooltip_metrics: ['profit'] },
    data: [
      { ds: X, rev: 10, profit: 3 },
      { ds: X + 1, rev: 20, profit: 4 },
    ],
  });

  expect(seriesNames(transformed)).toEqual(['rev']);
  expect(legendNames(transformed)).not.toContain('profit');
});

test('leaves a tooltip-only metric out of the stacked total', () => {
  const transformed = transform({
    formData: {
      metrics: ['a', 'b'],
      tooltip_metrics: ['profit'],
      stack: 'Stack',
      show_value: true,
      only_total: true,
    },
    data: [{ ds: X, a: 1, b: 2, profit: 1000 }],
  });

  const totalLabels = seriesOf(transformed)
    .flatMap((series, seriesIndex) =>
      series.data.map((value, dataIndex) =>
        series.label?.formatter?.({ value, dataIndex, seriesIndex }),
      ),
    )
    .filter(label => label);

  expect(totalLabels).toEqual(['3']);
});

test('hides pivoted tooltip-only columns but keeps a series whose dimension value reads like the metric label', () => {
  const transformed = transform({
    formData: {
      metrics: ['rev'],
      tooltip_metrics: ['profit'],
      groupby: ['state'],
    },
    data: [{ ds: X, CA: 10, profit: 5, 'profit, CA': 3, 'profit, profit': 4 }],
    labelMap: {
      CA: ['CA'],
      // a plotted series for the dimension value "profit"
      profit: ['profit'],
      'profit, CA': ['profit', 'CA'],
      'profit, profit': ['profit', 'profit'],
    },
  });

  expect(seriesNames(transformed)).toEqual(['CA', 'profit']);
});

test('hides time-shifted and forecast columns of a tooltip-only metric', () => {
  const transformed = transform({
    formData: {
      metrics: ['rev'],
      tooltip_metrics: ['profit'],
      time_compare: ['1 year ago'],
      comparison_type: 'values',
    },
    data: [
      {
        ds: X,
        rev: 10,
        'rev__1 year ago': 8,
        profit: 3,
        'profit__1 year ago': 2,
        profit__yhat: 3,
        profit__yhat_lower: 2,
        profit__yhat_upper: 4,
      },
    ],
  });

  expect(seriesNames(transformed)).toEqual(['rev', 'rev__1 year ago']);
});

test('shows each dimension its own tooltip-only value beneath its plotted row', () => {
  const transformed = transform({
    formData: {
      metrics: ['rev'],
      tooltip_metrics: ['profit'],
      groupby: ['state'],
    },
    data: [{ ds: X, CA: 10, NY: 5, 'profit, CA': 333, 'profit, NY': 777 }],
    labelMap: {
      CA: ['CA'],
      NY: ['NY'],
      'profit, CA': ['profit', 'CA'],
      'profit, NY': ['profit', 'NY'],
    },
  });

  const rows = tooltipRows(transformed, [
    { seriesName: 'CA', value: [X, 10] },
    { seriesName: 'NY', value: [X, 5] },
  ]);

  expect(rows).toEqual([
    ['CA', '10'],
    ['profit', '333'],
    ['NY', '5'],
    ['profit', '777'],
  ]);
});

test('matches the raw-named pivoted columns of verbose-named metrics', () => {
  const transformed = transform({
    formData: {
      metrics: ['rev', 'cost'],
      tooltip_metrics: ['profit'],
      groupby: ['state'],
    },
    data: [{ ds: X, 'rev, CA': 10, 'cost, CA': 4, 'profit, CA': 6 }],
    labelMap: {
      'rev, CA': ['rev', 'CA'],
      'cost, CA': ['cost', 'CA'],
      'profit, CA': ['profit', 'CA'],
    },
    verboseMap: { rev: 'Revenue', cost: 'Cost', profit: 'Profit' },
  });

  const rows = tooltipRows(transformed, [
    { seriesName: 'rev, CA', value: [X, 10] },
    { seriesName: 'cost, CA', value: [X, 4] },
  ]);

  expect(rows).toEqual([
    ['rev, CA', '10'],
    ['Profit', '6'],
    ['cost, CA', '4'],
    ['Profit', '6'],
  ]);
});

test('truncates a tooltip-only metric label with the chart tooltip truncation', () => {
  const transformed = transform({
    formData: {
      metrics: ['rev'],
      tooltip_metrics: ['profit'],
      tooltipTruncation: 'middle',
    },
    data: [{ ds: X, rev: 10, profit: 3 }],
    verboseMap: {
      profit: 'Profit from orders shipped by the regional centers',
    },
  });

  const rows = tooltipRows(transformed, [
    { seriesName: 'rev', value: [X, 10] },
  ]);

  expect(rows).toEqual([
    ['rev', '10'],
    ['Profit from orders s…he regional centers', '3'],
  ]);
});

test('keeps tooltip-only rows beneath their plotted row in a stacked tooltip', () => {
  const transformed = transform({
    formData: {
      metrics: ['rev'],
      tooltip_metrics: ['profit', 'units'],
      groupby: ['state'],
      stack: 'Stack',
    },
    data: [
      {
        ds: X,
        CA: 10,
        NY: 5,
        'profit, CA': 333,
        'profit, NY': 777,
        'units, CA': 1,
        'units, NY': 2,
      },
    ],
    labelMap: {
      CA: ['CA'],
      NY: ['NY'],
      'profit, CA': ['profit', 'CA'],
      'profit, NY': ['profit', 'NY'],
      'units, CA': ['units', 'CA'],
      'units, NY': ['units', 'NY'],
    },
  });

  const rows = tooltipRows(transformed, [
    { seriesName: 'CA', value: [X, 10] },
    { seriesName: 'NY', value: [X, 5] },
  ]);

  // stacked tooltips list the topmost series first
  expect(rows).toEqual([
    ['NY', '5'],
    ['profit', '777'],
    ['units', '2'],
    ['CA', '10'],
    ['profit', '333'],
    ['units', '1'],
  ]);
});

test('keeps a zero-valued series in a stacked tooltip when it has a non-zero tooltip value', () => {
  const transformed = transform({
    formData: {
      metrics: ['rev'],
      tooltip_metrics: ['profit'],
      groupby: ['state'],
      stack: 'Stack',
    },
    data: [
      {
        ds: X,
        CA: 0,
        NY: 5,
        TX: 0,
        'profit, CA': 333,
        'profit, NY': 777,
        'profit, TX': 0,
      },
    ],
    labelMap: {
      CA: ['CA'],
      NY: ['NY'],
      TX: ['TX'],
      'profit, CA': ['profit', 'CA'],
      'profit, NY': ['profit', 'NY'],
      'profit, TX': ['profit', 'TX'],
    },
  });

  const rows = tooltipRows(transformed, [
    { seriesName: 'CA', value: [X, 0] },
    { seriesName: 'NY', value: [X, 5] },
    { seriesName: 'TX', value: [X, 0] },
  ]);

  // CA is kept for its non-zero tooltip value; TX, zero throughout, is still
  // left out as before
  expect(rows).toEqual([
    ['NY', '5'],
    ['profit', '777'],
    ['CA', '0'],
    ['profit', '333'],
  ]);
});

test('matches a single plotted metric renamed to its time offset', () => {
  const transformed = transform({
    formData: {
      metrics: ['rev'],
      tooltip_metrics: ['profit'],
      groupby: ['state'],
      time_compare: ['1 year ago'],
      comparison_type: 'values',
    },
    data: [
      {
        ds: X,
        CA: 10,
        '1 year ago, CA': 8,
        'profit, CA': 333,
        'profit__1 year ago, CA': 222,
      },
    ],
    labelMap: {
      CA: ['CA'],
      '1 year ago, CA': ['1 year ago', 'CA'],
      'profit, CA': ['profit', 'CA'],
      'profit__1 year ago, CA': ['profit__1 year ago', 'CA'],
    },
  });

  const rows = tooltipRows(transformed, [
    { seriesName: 'CA', value: [X, 10] },
    { seriesName: '1 year ago, CA', value: [X, 8] },
  ]);

  expect(rows).toEqual([
    ['CA', '10'],
    ['profit', '333'],
    ['1 year ago, CA', '8'],
    ['profit', '222'],
  ]);
});

test('keeps matching time-shifted tooltip values when the same response is transformed again', () => {
  // A chart re-renders (resize, legend change) by transforming the same
  // query response again, so `label_map` must come through unchanged.
  const labelMap = {
    CA: ['CA'],
    '1 year ago, CA': ['1 year ago', 'CA'],
    'profit, CA': ['profit', 'CA'],
    'profit__1 year ago, CA': ['profit__1 year ago', 'CA'],
  };
  const props = {
    formData: {
      metrics: ['rev'],
      tooltip_metrics: ['profit'],
      groupby: ['state'],
      time_compare: ['1 year ago'],
      comparison_type: 'values',
    },
    data: [
      {
        ds: X,
        CA: 10,
        '1 year ago, CA': 8,
        'profit, CA': 333,
        'profit__1 year ago, CA': 222,
      },
    ],
    labelMap,
  };

  transform(props);
  const rows = tooltipRows(transform(props), [
    { seriesName: 'CA', value: [X, 10] },
    { seriesName: '1 year ago, CA', value: [X, 8] },
  ]);

  expect(labelMap['1 year ago, CA']).toEqual(['1 year ago', 'CA']);
  expect(rows).toEqual([
    ['CA', '10'],
    ['profit', '333'],
    ['1 year ago, CA', '8'],
    ['profit', '222'],
  ]);
});

test('matches several plotted metrics renamed to `<metric>, <offset>`', () => {
  const transformed = transform({
    formData: {
      metrics: ['rev', 'cost'],
      tooltip_metrics: ['profit'],
      groupby: ['state'],
      time_compare: ['1 year ago'],
      comparison_type: 'values',
    },
    data: [
      {
        ds: X,
        'rev, CA': 10,
        'rev, 1 year ago, CA': 8,
        'cost, CA': 4,
        'cost, 1 year ago, CA': 3,
        'profit, CA': 333,
        'profit__1 year ago, CA': 222,
      },
    ],
    labelMap: {
      'rev, CA': ['rev', 'CA'],
      'rev, 1 year ago, CA': ['rev, 1 year ago', 'CA'],
      'cost, CA': ['cost', 'CA'],
      'cost, 1 year ago, CA': ['cost, 1 year ago', 'CA'],
      'profit, CA': ['profit', 'CA'],
      'profit__1 year ago, CA': ['profit__1 year ago', 'CA'],
    },
  });

  const rows = tooltipRows(transformed, [
    { seriesName: 'rev, CA', value: [X, 10] },
    { seriesName: 'rev, 1 year ago, CA', value: [X, 8] },
  ]);

  expect(rows).toEqual([
    ['rev, CA', '10'],
    ['profit', '333'],
    ['rev, 1 year ago, CA', '8'],
    ['profit', '222'],
  ]);
});

test('matches comparison series renamed by a metric verbose name across re-renders', () => {
  const labelMap = {
    'rev, CA': ['rev', 'CA'],
    'rev, 1 year ago, CA': ['rev, 1 year ago', 'CA'],
    'cost, CA': ['cost', 'CA'],
    'cost, 1 year ago, CA': ['cost, 1 year ago', 'CA'],
    'profit, CA': ['profit', 'CA'],
    'profit__1 year ago, CA': ['profit__1 year ago', 'CA'],
  };
  const props = {
    formData: {
      metrics: ['rev', 'cost'],
      tooltip_metrics: ['profit'],
      groupby: ['state'],
      time_compare: ['1 year ago'],
      comparison_type: 'values',
    },
    data: [
      {
        ds: X,
        'rev, CA': 10,
        'rev, 1 year ago, CA': 8,
        'cost, CA': 4,
        'cost, 1 year ago, CA': 3,
        'profit, CA': 333,
        'profit__1 year ago, CA': 222,
      },
    ],
    labelMap,
    verboseMap: { rev: 'Revenue' },
  };

  // a re-render transforms the same query response again
  transform(props);
  const transformed = transform(props);

  expect(labelMap['rev, 1 year ago, CA']).toEqual(['rev, 1 year ago', 'CA']);
  expect(seriesNames(transformed)).toEqual(
    [
      'Revenue, CA',
      'Revenue, 1 year ago, CA',
      'cost, CA',
      'cost, 1 year ago, CA',
    ].sort(),
  );
  expect(transformed.labelMap['Revenue, 1 year ago, CA']).toEqual([
    'rev, 1 year ago',
    'CA',
  ]);
  expect(
    tooltipRows(transformed, [
      { seriesName: 'Revenue, CA', value: [X, 10] },
      { seriesName: 'Revenue, 1 year ago, CA', value: [X, 8] },
    ]),
  ).toEqual([
    ['Revenue, CA', '10'],
    ['profit', '333'],
    ['Revenue, 1 year ago, CA', '8'],
    ['profit', '222'],
  ]);
});

test('hides a tooltip-only metric labelled like the time offset', () => {
  const transformed = transform({
    formData: {
      metrics: ['rev'],
      tooltip_metrics: [
        {
          expressionType: 'SQL',
          sqlExpression: 'SUM(profit)',
          label: '1 year ago',
        },
      ],
      groupby: ['state'],
      time_compare: ['1 year ago'],
      comparison_type: 'values',
    },
    // renameOperator keeps `rev__1 year ago` rather than rename it to the
    // tooltip metric's label, so `1 year ago, CA` is the tooltip metric's own
    // column
    data: [
      {
        ds: X,
        'rev, CA': 10,
        'rev__1 year ago, CA': 8,
        '1 year ago, CA': 333,
        '1 year ago__1 year ago, CA': 222,
      },
    ],
    labelMap: {
      'rev, CA': ['rev', 'CA'],
      'rev__1 year ago, CA': ['rev__1 year ago', 'CA'],
      '1 year ago, CA': ['1 year ago', 'CA'],
      '1 year ago__1 year ago, CA': ['1 year ago__1 year ago', 'CA'],
    },
  });

  const rows = tooltipRows(transformed, [
    { seriesName: 'rev, CA', value: [X, 10] },
    { seriesName: 'rev__1 year ago, CA', value: [X, 8] },
  ]);

  expect(seriesNames(transformed)).toEqual(['rev, CA', 'rev__1 year ago, CA']);
  expect(rows).toEqual([
    ['rev, CA', '10'],
    ['1 year ago', '333'],
    ['rev__1 year ago, CA', '8'],
    ['1 year ago', '222'],
  ]);
});

test('skips missing tooltip values and keeps zeros', () => {
  const transformed = transform({
    formData: {
      metrics: ['rev'],
      tooltip_metrics: ['profit', 'units'],
    },
    data: [{ ds: X, rev: 10, profit: 0, units: null }],
  });

  const rows = tooltipRows(transformed, [
    { seriesName: 'rev', value: [X, 10] },
  ]);

  expect(rows).toEqual([
    ['rev', '10'],
    ['profit', '0'],
  ]);
});

test('reads tooltip values at the hovered x-axis value', () => {
  const transformed = transform({
    formData: { metrics: ['rev'], tooltip_metrics: ['profit'] },
    data: [
      { ds: X, rev: 10, profit: 1 },
      { ds: X + 1, rev: 20, profit: 2 },
    ],
  });

  const rows = tooltipRows(transformed, [
    { seriesName: 'rev', value: [X + 1, 20] },
  ]);

  expect(rows).toEqual([
    ['rev', '20'],
    ['profit', '2'],
  ]);
});

test('shows the original tooltip value when contribution mode is on', () => {
  const transformed = transform({
    formData: {
      metrics: ['a', 'b'],
      tooltip_metrics: ['profit'],
      contributionMode: 'row',
    },
    data: [{ ds: X, a: 0.25, b: 0.75, profit: 1234 }],
  });

  const rows = tooltipRows(transformed, [
    { seriesName: 'a', value: [X, 0.25] },
  ]);

  expect(rows[0]).toEqual(['a', '25%']);
  expect(rows[1]).toEqual(['profit', '1.23k']);
});

test('does not repeat a tooltip metric that is also plotted', () => {
  const transformed = transform({
    formData: { metrics: ['rev'], tooltip_metrics: ['rev'] },
    data: [{ ds: X, rev: 10 }],
  });

  const rows = tooltipRows(transformed, [
    { seriesName: 'rev', value: [X, 10] },
  ]);

  expect(seriesNames(transformed)).toEqual(['rev']);
  expect(rows).toEqual([['rev', '10']]);
});

test('bolds the focused series and its percentage in a stacked tooltip with a total', () => {
  const transformed = transform({
    formData: {
      metrics: ['rev'],
      tooltip_metrics: ['profit'],
      groupby: ['state'],
      stack: 'Stack',
      show_tooltip_total: true,
      show_tooltip_percentage: true,
    },
    data: [
      {
        ds: X,
        CA: 10,
        NY: 30,
        'profit, CA': 333,
        'profit, NY': 777,
      },
    ],
    labelMap: {
      CA: ['CA'],
      NY: ['NY'],
      'profit, CA': ['profit', 'CA'],
      'profit, NY': ['profit', 'NY'],
    },
  });
  const params = [
    { seriesName: 'CA', value: [X, 10] as [number, number] },
    { seriesName: 'NY', value: [X, 30] as [number, number] },
  ];

  transformed.onFocusedSeries('CA');

  // groups are reversed whole, so each tooltip-only row stays beneath its
  // plotted row, and the focus moves with the CA group
  expect(tooltipRows(transformed, params)).toEqual([
    ['NY', '30', '75.00%'],
    ['profit', '777'],
    ['CA', '10', '25.00%'],
    ['profit', '333'],
    ['Total', '40', '100.00%'],
  ]);
  expect(focusedTooltipRows(transformed, params)).toEqual([
    ['CA', '10', '25.00%'],
  ]);
});

test('bolds the focused series in an unstacked tooltip', () => {
  const transformed = transform({
    formData: {
      metrics: ['rev'],
      tooltip_metrics: ['profit'],
      groupby: ['state'],
    },
    data: [
      {
        ds: X,
        CA: 10,
        NY: 30,
        'profit, CA': 333,
        'profit, NY': 777,
      },
    ],
    labelMap: {
      CA: ['CA'],
      NY: ['NY'],
      'profit, CA': ['profit', 'CA'],
      'profit, NY': ['profit', 'NY'],
    },
  });
  const params = [
    { seriesName: 'CA', value: [X, 10] as [number, number] },
    { seriesName: 'NY', value: [X, 30] as [number, number] },
  ];

  transformed.onFocusedSeries('NY');

  expect(focusedTooltipRows(transformed, params)).toEqual([['NY', '30']]);
});

test('adds no tooltip-only rows beneath an annotation row', () => {
  const transformed = transform({
    formData: {
      metrics: ['rev'],
      tooltip_metrics: ['profit'],
      annotation_layers: [
        {
          annotationType: AnnotationType.Timeseries,
          name: 'My Timeseries',
          show: true,
          showLabel: true,
          sourceType: AnnotationSourceType.Line,
          style: AnnotationStyle.Solid,
          titleColumn: '',
          value: 3,
        },
      ],
    },
    data: [{ ds: X, rev: 10, profit: 333 }],
    annotationData: {
      'My Timeseries': { records: [{ x: X, y: 50 }] },
    },
  });

  const rows = tooltipRows(transformed, [
    { seriesName: 'rev', value: [X, 10] },
    { seriesName: 'My Timeseries', value: [X, 50] },
  ]);

  expect(rows).toEqual([
    ['rev', '10'],
    ['profit', '333'],
    ['My Timeseries', '50'],
  ]);
});

test('matches each renamed comparison series when several time offsets are compared', () => {
  const transformed = transform({
    formData: {
      metrics: ['rev'],
      tooltip_metrics: ['profit'],
      groupby: ['state'],
      time_compare: ['1 week ago', '1 year ago'],
      comparison_type: 'values',
    },
    data: [
      {
        ds: X,
        CA: 10,
        '1 week ago, CA': 9,
        '1 year ago, CA': 8,
        'profit, CA': 333,
        'profit__1 week ago, CA': 111,
        'profit__1 year ago, CA': 222,
      },
    ],
    labelMap: {
      CA: ['CA'],
      '1 week ago, CA': ['1 week ago', 'CA'],
      '1 year ago, CA': ['1 year ago', 'CA'],
      'profit, CA': ['profit', 'CA'],
      'profit__1 week ago, CA': ['profit__1 week ago', 'CA'],
      'profit__1 year ago, CA': ['profit__1 year ago', 'CA'],
    },
  });

  const rows = tooltipRows(transformed, [
    { seriesName: 'CA', value: [X, 10] },
    { seriesName: '1 week ago, CA', value: [X, 9] },
    { seriesName: '1 year ago, CA', value: [X, 8] },
  ]);

  expect(rows).toEqual([
    ['CA', '10'],
    ['profit', '333'],
    ['1 week ago, CA', '9'],
    ['profit', '111'],
    ['1 year ago, CA', '8'],
    ['profit', '222'],
  ]);
});

test.each(['difference', 'percentage', 'ratio'])(
  'shows the current-period tooltip value under a %s comparison series',
  comparisonType => {
    // the compare step drops the base columns, so the derived series is the
    // only plotted one and stands for the current period
    const transformed = transform({
      formData: {
        metrics: ['rev'],
        tooltip_metrics: ['profit'],
        groupby: ['state'],
        time_compare: ['1 year ago'],
        comparison_type: comparisonType,
      },
      data: [
        {
          ds: X,
          '1 year ago, CA': 2,
          'profit, CA': 333,
          'profit__1 year ago, CA': 222,
        },
      ],
      labelMap: {
        '1 year ago, CA': ['1 year ago', 'CA'],
        'profit, CA': ['profit', 'CA'],
        'profit__1 year ago, CA': ['profit__1 year ago', 'CA'],
      },
    });

    const rows = tooltipRows(transformed, [
      { seriesName: '1 year ago, CA', value: [X, 2] },
    ]);

    expect(seriesNames(transformed)).toEqual(['1 year ago, CA']);
    expect(rows).toHaveLength(2);
    expect(rows[0][0]).toBe('1 year ago, CA');
    expect(rows[1]).toEqual(['profit', '333']);
  },
);

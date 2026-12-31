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
import transformProps from '../src/transformProps';
import { buildQueryUncached } from '../src/buildQuery';
import { TableChartFormData, TableChartProps } from '../src/types';
import getRowBasicColorFormatter from '../src/utils/getRowBasicColorFormatter';
import { GenericDataType } from '@apache-superset/core/common';
import { ComparisonType, QueryMode } from '@superset-ui/core';
import { BoundUnit, ColorSchemeEnum } from '@superset-ui/chart-controls';

function createMockChartProps(
  overrides: Partial<TableChartProps> = {},
): TableChartProps {
  const defaultProps = {
    height: 400,
    width: 800,
    rawFormData: {
      viz_type: 'table',
      datasource: '1__table',
      query_mode: QueryMode.Aggregate,
      metrics: [],
      percent_metrics: [],
      column_config: {},
      table_timestamp_format: '',
      granularity_sqla: 'day',
      time_range: 'No filter',
    },
    queriesData: [
      {
        data: [],
        colnames: [],
        coltypes: [],
        rowcount: 0,
        applied_filters: [],
        rejected_filters: [],
      },
    ],
    datasource: {
      columns: [],
      metrics: [],
      columnFormats: {},
      currencyFormats: {},
      verboseMap: {},
    },
    rawDatasource: {
      columns: [],
      metrics: [],
    },
    filterState: {},
    hooks: { setDataMask: jest.fn(), onChartStateChange: jest.fn() },
    ownState: {},
    emitCrossFilters: false,
    theme: {},
    ...overrides,
  };
  return defaultProps as unknown as TableChartProps;
}

test('extracts description from datasource.columns for a regular column', () => {
  const props = createMockChartProps({
    queriesData: [
      {
        data: [{ col1: 'value' }],
        colnames: ['col1'],
        coltypes: [GenericDataType.String],
        rowcount: 1,
        applied_filters: [],
        rejected_filters: [],
      } as unknown as TableChartProps['queriesData'][number],
    ],
    rawDatasource: {
      columns: [
        { column_name: 'col1', description: 'This is a column description' },
      ],
      metrics: [],
    },
  });

  const result = transformProps(props);
  const { columns } = result;
  const columnMeta = columns.find(c => c.key === 'col1');
  expect(columnMeta).toBeDefined();
  expect(columnMeta!.description).toBe('This is a column description');
});

test('extracts description from datasource.metrics for a metric column', () => {
  const props = createMockChartProps({
    rawFormData: {
      viz_type: 'table',
      datasource: '1__table',
      query_mode: QueryMode.Aggregate,
      metrics: ['sum_sales'],
      percent_metrics: [],
      column_config: {},
      table_timestamp_format: '',
      granularity_sqla: 'day',
      time_range: 'No filter',
    },
    queriesData: [
      {
        data: [{ sum_sales: 100 }],
        colnames: ['sum_sales'],
        coltypes: [GenericDataType.Numeric],
        rowcount: 1,
        applied_filters: [],
        rejected_filters: [],
      },
    ] as unknown as TableChartProps['queriesData'],
    rawDatasource: {
      columns: [],
      metrics: [
        { metric_name: 'sum_sales', description: 'Total sales amount' },
      ],
    },
  });

  const result = transformProps(props);
  const { columns } = result;
  const columnMeta = columns.find(c => c.key === 'sum_sales');
  expect(columnMeta).toBeDefined();
  expect(columnMeta!.description).toBe('Total sales amount');
});

test('prefers column description over metric description when both exist with same key', () => {
  const props = createMockChartProps({
    rawFormData: {
      viz_type: 'table',
      datasource: '1__table',
      query_mode: QueryMode.Aggregate,
      metrics: ['revenue'],
      percent_metrics: [],
      column_config: {},
      table_timestamp_format: '',
      granularity_sqla: 'day',
      time_range: 'No filter',
    },
    queriesData: [
      {
        data: [{ revenue: 500 }],
        colnames: ['revenue'],
        coltypes: [GenericDataType.Numeric],
        rowcount: 1,
        applied_filters: [],
        rejected_filters: [],
      },
    ] as unknown as TableChartProps['queriesData'],
    rawDatasource: {
      columns: [{ column_name: 'revenue', description: 'Column desc' }],
      metrics: [{ metric_name: 'revenue', description: 'Metric desc' }],
    },
  });

  const result = transformProps(props);
  const { columns } = result;
  const columnMeta = columns.find(c => c.key === 'revenue');
  expect(columnMeta!.description).toBe('Column desc');
});

test('handles percent metrics correctly – uses base metric name for lookup', () => {
  const props = createMockChartProps({
    rawFormData: {
      viz_type: 'table',
      datasource: '1__table',
      query_mode: QueryMode.Aggregate,
      metrics: ['profit'],
      percent_metrics: ['profit'],
      column_config: {},
      table_timestamp_format: '',
      granularity_sqla: 'day',
      time_range: 'No filter',
    },
    queriesData: [
      {
        data: [{ '%profit': 0.15 }],
        colnames: ['%profit'],
        coltypes: [GenericDataType.Numeric],
        rowcount: 1,
        applied_filters: [],
        rejected_filters: [],
      },
    ] as unknown as TableChartProps['queriesData'],
    rawDatasource: {
      columns: [],
      metrics: [
        { metric_name: 'profit', description: 'Profit margin percent' },
      ],
    },
  });

  const result = transformProps(props);
  const { columns } = result;
  const columnMeta = columns.find(c => c.key === '%profit');
  expect(columnMeta).toBeDefined();
  expect(columnMeta!.description).toBe('Profit margin percent');
});

test('sets description to undefined when no matching column or metric is found', () => {
  const props = createMockChartProps({
    queriesData: [
      {
        data: [{ unknown_col: 'x' }],
        colnames: ['unknown_col'],
        coltypes: [GenericDataType.String],
        rowcount: 1,
        applied_filters: [],
        rejected_filters: [],
      },
    ] as unknown as TableChartProps['queriesData'],
    rawDatasource: {
      columns: [],
      metrics: [],
    },
  });

  const result = transformProps(props);
  const { columns } = result;
  const columnMeta = columns.find(c => c.key === 'unknown_col');
  expect(columnMeta!.description).toBeUndefined();
});

test('uses description from column even when verboseMap renames the column', () => {
  const props = createMockChartProps({
    queriesData: [
      {
        data: [{ col_x: 10 }],
        colnames: ['col_x'],
        coltypes: [GenericDataType.Numeric],
        rowcount: 1,
        applied_filters: [],
        rejected_filters: [],
      },
    ] as unknown as TableChartProps['queriesData'],
    datasource: {
      columns: [],
      metrics: [],
      columnFormats: {},
      currencyFormats: {},
      verboseMap: { col_x: 'Custom Label' },
    } as unknown as TableChartProps['datasource'],
    rawDatasource: {
      columns: [
        { column_name: 'col_x', description: 'Original column description' },
      ],
      metrics: [],
    },
  });

  const result = transformProps(props);
  const { columns } = result;
  const columnMeta = columns.find(c => c.key === 'col_x');
  expect(columnMeta!.label).toBe('Custom Label');
  expect(columnMeta!.description).toBe('Original column description');
});

test('does not crash when datasource omits metrics/columns (drill-to-detail datasource)', () => {
  const props = createMockChartProps({
    queriesData: [
      {
        data: [{ col_x: 10 }],
        colnames: ['col_x'],
        coltypes: [GenericDataType.Numeric],
        rowcount: 1,
        applied_filters: [],
        rejected_filters: [],
      },
    ] as unknown as TableChartProps['queriesData'],
    datasource: {} as unknown as TableChartProps['datasource'],
  });

  expect(() => transformProps(props)).not.toThrow();
});

test('does not mistake the all_records percent-metric query for the totals query', () => {
  // buildQuery.ts appends both an "all records" percent-metric denominator
  // query and a totals query as independent extraQueries when percent
  // metrics with percent_metric_calculation "all_records" and show_totals
  // are both enabled — queriesData has 3 entries, not 2.
  const props = createMockChartProps({
    rawFormData: {
      viz_type: 'table',
      datasource: '1__table',
      query_mode: QueryMode.Aggregate,
      metrics: ['sum__num'],
      percent_metrics: ['sum__num'],
      percent_metric_calculation: 'all_records',
      show_totals: true,
      column_config: {},
      table_timestamp_format: '',
    },
    queriesData: [
      {
        data: [{ name: 'a', sum__num: 1 }],
        colnames: ['name', 'sum__num'],
        coltypes: [GenericDataType.String, GenericDataType.Numeric],
        rowcount: 1,
        applied_filters: [],
        rejected_filters: [],
      },
      // all_records extra query: raw percent-metric denominator, not totals.
      {
        data: [{ sum__num: 100 }],
        colnames: ['sum__num'],
        coltypes: [GenericDataType.Numeric],
      },
      // totals extra query: the real one.
      {
        data: [{ sum__num: 42 }],
        colnames: ['sum__num'],
        coltypes: [GenericDataType.Numeric],
      },
    ] as unknown as TableChartProps['queriesData'],
  });

  const result = transformProps(props);
  expect(result.totals).toEqual({ sum__num: 42 });
});

test('resolves AUTO currency on comparison columns from detected_currency', () => {
  const autoCurrency = { symbol: 'AUTO', symbolPosition: 'prefix' };
  const comparisonKeys = ['Main metric_1', '# metric_1', '△ metric_1'];
  const props = createMockChartProps({
    rawFormData: {
      viz_type: 'table',
      datasource: '1__table',
      slice_id: 1,
      query_mode: QueryMode.Aggregate,
      metrics: ['metric_1'],
      percent_metrics: [],
      column_config: Object.fromEntries(
        comparisonKeys.map(key => [key, { currencyFormat: autoCurrency }]),
      ),
      table_timestamp_format: '',
      time_compare: ['1 year ago'],
      comparison_type: 'values',
    },
    datasource: {
      columns: [],
      metrics: [],
      columnFormats: {},
      currencyFormats: {},
      verboseMap: {},
      currencyCodeColumn: 'currency_code',
    },
    queriesData: [
      {
        data: [{ metric_1: 100, 'metric_1__1 year ago': 80 }],
        colnames: ['metric_1', 'metric_1__1 year ago'],
        coltypes: [GenericDataType.Numeric, GenericDataType.Numeric],
        rowcount: 1,
        detected_currency: 'GBP',
      },
      { data: [{ rowcount: 1 }] },
    ] as unknown as TableChartProps['queriesData'],
  } as unknown as Partial<TableChartProps>);

  const { columns } = transformProps(props);
  comparisonKeys.forEach(key => {
    const formatted = columns.find(col => col.key === key)?.formatter?.(100);
    expect(formatted).toContain('£');
  });
});

test('excludes Green/Red color-scheme rules from columnColorFormatters', () => {
  // Green/Red rules are rendered via the increase/decrease path, so they must
  // not reach getColorFormatters, which would treat the scheme name as a hex
  // color and emit an invalid `'GreenFF'` background.
  const props = createMockChartProps({
    rawFormData: {
      viz_type: 'table',
      datasource: '1__table',
      query_mode: QueryMode.Aggregate,
      metrics: ['metric_a', 'metric_b'],
      percent_metrics: [],
      column_config: {},
      table_timestamp_format: '',
      granularity_sqla: 'day',
      time_range: 'No filter',
      conditional_formatting: [
        {
          column: 'metric_a',
          operator: '>',
          targetValue: 0,
          colorScheme: 'Green',
        },
        {
          column: 'metric_b',
          operator: '>',
          targetValue: 0,
          colorScheme: '#FF0000',
        },
      ],
    } as unknown as TableChartProps['rawFormData'],
    queriesData: [
      {
        data: [{ metric_a: 10, metric_b: 20 }],
        colnames: ['metric_a', 'metric_b'],
        coltypes: [GenericDataType.Numeric, GenericDataType.Numeric],
        rowcount: 1,
        applied_filters: [],
        rejected_filters: [],
      },
    ] as unknown as TableChartProps['queriesData'],
  });

  const result = transformProps(props);
  const formattedColumns = result.columnColorFormatters.map(f => f.column);
  // The standard (#FF0000) rule is kept...
  expect(formattedColumns).toContain('metric_b');
  // ...but the Green rule is excluded.
  expect(formattedColumns).not.toContain('metric_a');
});

test('colors memoized comparison rows again after they were frozen', () => {
  // The grid publishes its rows in ownState, where the store freezes them
  const queriesData = [
    {
      data: [{ metric_1: 100, 'metric_1__1 year ago': 80 }],
      colnames: ['metric_1', 'metric_1__1 year ago'],
      coltypes: [GenericDataType.Numeric, GenericDataType.Numeric],
      rowcount: 1,
    },
  ];
  const getProps = (comparison_color_scheme: ColorSchemeEnum) =>
    createMockChartProps({
      rawFormData: {
        viz_type: 'table',
        datasource: '1__table',
        slice_id: 1,
        query_mode: QueryMode.Aggregate,
        metrics: ['metric_1'],
        percent_metrics: [],
        column_config: {},
        table_timestamp_format: '',
        time_compare: ['1 year ago'],
        comparison_type: 'values',
        comparison_color_enabled: true,
        comparison_color_scheme,
      },
      queriesData,
    } as unknown as Partial<TableChartProps>);
  const getColors = (row: object) =>
    getRowBasicColorFormatter({ data: row }, null, undefined)?.metric_1;

  const [row] = transformProps(getProps(ColorSchemeEnum.Green)).data;
  expect(getColors(row)).toMatchObject({ mainArrow: '↑', arrowColor: 'Green' });

  Object.freeze(row);
  const [sameRow] = transformProps(getProps(ColorSchemeEnum.Red)).data;
  expect(sameRow).toBe(row);
  expect(getColors(row)).toMatchObject({ mainArrow: '↑', arrowColor: 'Red' });
});

test('allowRearrangeColumns defaults to true when allow_rearrange_columns is unset', () => {
  // Pre-existing v2 charts saved before this control existed have no
  // allow_rearrange_columns key at all -- they must keep the always-on
  // behavior v2 originally shipped with, not v1's false default.
  const props = createMockChartProps();
  const result = transformProps(props);
  expect(result.allowRearrangeColumns).toBe(true);
});

test('allowRearrangeColumns is false when allow_rearrange_columns is explicitly false', () => {
  const props = createMockChartProps({
    rawFormData: {
      viz_type: 'table',
      datasource: '1__table',
      query_mode: QueryMode.Aggregate,
      metrics: [],
      percent_metrics: [],
      column_config: {},
      table_timestamp_format: '',
      granularity_sqla: 'day',
      time_range: 'No filter',
      allow_rearrange_columns: false,
    } as unknown as TableChartProps['rawFormData'],
  });
  const result = transformProps(props);
  expect(result.allowRearrangeColumns).toBe(false);
});

test('allowRenderHtml defaults to true when allow_render_html is unset', () => {
  const props = createMockChartProps();
  const result = transformProps(props);
  expect(result.allowRenderHtml).toBe(true);
});

test('allowRenderHtml is false when allow_render_html is explicitly false', () => {
  const props = createMockChartProps({
    rawFormData: {
      viz_type: 'table',
      datasource: '1__table',
      query_mode: QueryMode.Aggregate,
      metrics: [],
      percent_metrics: [],
      column_config: {},
      table_timestamp_format: '',
      granularity_sqla: 'day',
      time_range: 'No filter',
      allow_render_html: false,
    } as unknown as TableChartProps['rawFormData'],
  });
  const result = transformProps(props);
  expect(result.allowRenderHtml).toBe(false);
});

test('jsonInCell defaults to false', () => {
  const props = createMockChartProps();
  const result = transformProps(props);
  expect(result.jsonInCell).toBe(false);
});

test('jsonInCell is true when json_in_cell is set', () => {
  const props = createMockChartProps({
    rawFormData: {
      viz_type: 'table',
      datasource: '1__table',
      query_mode: QueryMode.Aggregate,
      metrics: [],
      percent_metrics: [],
      column_config: {},
      table_timestamp_format: '',
      granularity_sqla: 'day',
      time_range: 'No filter',
      json_in_cell: true,
    } as unknown as TableChartProps['rawFormData'],
  });
  const result = transformProps(props);
  expect(result.jsonInCell).toBe(true);
});

test('zebraStriping defaults to false when zebra_striping is unset', () => {
  const props = createMockChartProps();
  const result = transformProps(props);
  expect(result.zebraStriping).toBe(false);
});

test('zebraStriping is true when zebra_striping is explicitly true', () => {
  const props = createMockChartProps({
    rawFormData: {
      viz_type: 'table',
      datasource: '1__table',
      query_mode: QueryMode.Aggregate,
      metrics: [],
      percent_metrics: [],
      column_config: {},
      table_timestamp_format: '',
      granularity_sqla: 'day',
      time_range: 'No filter',
      zebra_striping: true,
    } as unknown as TableChartProps['rawFormData'],
  });
  const result = transformProps(props);
  expect(result.zebraStriping).toBe(true);
});

test('retains saved percentage rules with automatic bounds when server pagination is enabled', () => {
  const props = createMockChartProps({
    rawFormData: {
      viz_type: 'table',
      datasource: '1__table',
      query_mode: QueryMode.Aggregate,
      metrics: ['metric_a', 'metric_b'],
      percent_metrics: [],
      column_config: {},
      table_timestamp_format: '',
      granularity_sqla: 'day',
      time_range: 'No filter',
      server_pagination: true,
      conditional_formatting: [
        {
          column: 'metric_a',
          operator: 'None',
          colorScheme: '#FF0000',
          boundUnit: BoundUnit.Percent,
          minBound: 0,
          maxBound: 100,
        },
        {
          column: 'metric_b',
          operator: 'None',
          colorScheme: '#00FF00',
          boundUnit: BoundUnit.Value,
        },
      ],
    } as unknown as TableChartProps['rawFormData'],
    queriesData: [
      {
        data: [{ metric_a: 10, metric_b: 20 }],
        colnames: ['metric_a', 'metric_b'],
        coltypes: [GenericDataType.Numeric, GenericDataType.Numeric],
        rowcount: 1,
        applied_filters: [],
        rejected_filters: [],
      },
      {
        data: [{ rowcount: 1 }],
        colnames: ['rowcount'],
        coltypes: [GenericDataType.Numeric],
        rowcount: 1,
        applied_filters: [],
        rejected_filters: [],
      },
    ] as unknown as TableChartProps['queriesData'],
  });

  const result = transformProps(props);
  expect(
    result.columnColorFormatters.map(formatter => formatter.column),
  ).toEqual(['metric_a', 'metric_b']);
});

test('reads comparison column config from a Main key', () => {
  const result = transformProps(
    createMockChartProps({
      rawFormData: {
        viz_type: 'table',
        datasource: '1__table',
        query_mode: QueryMode.Aggregate,
        metrics: ['revenue'],
        percent_metrics: [],
        column_config: {
          'Main revenue': { horizontalAlign: 'right' },
        },
        table_timestamp_format: '',
        time_compare: ['1 year ago'],
        comparison_type: ComparisonType.Values,
      },
      queriesData: [
        {
          data: [{ revenue: 100 }],
          colnames: ['revenue'],
          coltypes: [GenericDataType.Numeric],
          rowcount: 1,
          applied_filters: [],
          rejected_filters: [],
        },
      ] as unknown as TableChartProps['queriesData'],
    }),
  );

  const mainColumn = result.columns.find(column => column.label === 'Main');
  expect(mainColumn?.config).toEqual(
    expect.objectContaining({ horizontalAlign: 'right' }),
  );
});

test('derives header groups from time comparison when header_groups is empty', () => {
  const result = transformProps(
    createMockChartProps({
      rawFormData: {
        viz_type: 'table',
        datasource: '1__table',
        query_mode: QueryMode.Aggregate,
        metrics: ['revenue'],
        percent_metrics: [],
        column_config: {},
        table_timestamp_format: '',
        time_compare: ['1 year ago'],
        comparison_type: ComparisonType.Values,
      },
      datasource: {
        columns: [],
        metrics: [],
        columnFormats: {},
        currencyFormats: {},
        verboseMap: { revenue: 'Revenue' },
      } as unknown as TableChartProps['datasource'],
      queriesData: [
        {
          data: [{ revenue: 100 }],
          colnames: ['revenue'],
          coltypes: [GenericDataType.Numeric],
          rowcount: 1,
          applied_filters: [],
          rejected_filters: [],
        },
      ] as unknown as TableChartProps['queriesData'],
    }),
  );

  expect(result.headerGroups).toEqual([
    expect.objectContaining({
      id: 'time-compare-revenue',
      label: 'Revenue',
      source: 'time_compare',
    }),
  ]);
});

test('refreshes time comparison header group labels from verboseMap', () => {
  const result = transformProps(
    createMockChartProps({
      rawFormData: {
        viz_type: 'table',
        datasource: '1__table',
        query_mode: QueryMode.Aggregate,
        metrics: ['revenue'],
        percent_metrics: [],
        column_config: {},
        table_timestamp_format: '',
        time_compare: ['1 year ago'],
        comparison_type: ComparisonType.Values,
        header_groups: [
          {
            id: 'time-compare-revenue',
            label: 'Renamed',
            columns: ['Main revenue', '# revenue', '△ revenue', '% revenue'],
            source: 'time_compare',
          },
        ],
      },
      datasource: {
        columns: [],
        metrics: [],
        columnFormats: {},
        currencyFormats: {},
        verboseMap: { revenue: 'Net revenue' },
      } as unknown as TableChartProps['datasource'],
      queriesData: [
        {
          data: [{ revenue: 100 }],
          colnames: ['revenue'],
          coltypes: [GenericDataType.Numeric],
          rowcount: 1,
          applied_filters: [],
          rejected_filters: [],
        },
      ] as unknown as TableChartProps['queriesData'],
    }),
  );

  expect(result.headerGroups?.[0].label).toBe('Net revenue');
});

test.each([
  ['a loss against zero', -500, 0, -1, '↓'],
  ['a loss against no value', -500, null, -1, '↓'],
  ['zero against a loss', 0, -400, 1, '↑'],
  ['a gain against zero', 500, 0, 1, '↑'],
  ['zero against a gain', 0, 400, -1, '↓'],
])(
  'time comparison of %s takes the direction of the change',
  (_, current, previous, percent, arrow) => {
    const result = transformProps(
      createMockChartProps({
        rawFormData: {
          viz_type: 'table',
          datasource: '1__table',
          query_mode: QueryMode.Aggregate,
          metrics: ['revenue'],
          percent_metrics: [],
          column_config: {},
          table_timestamp_format: '',
          time_compare: ['1 year ago'],
          comparison_type: ComparisonType.Values,
          comparison_color_enabled: true,
        },
        queriesData: [
          {
            data: [{ revenue: current, 'revenue__1 year ago': previous }],
            colnames: ['revenue', 'revenue__1 year ago'],
            coltypes: [GenericDataType.Numeric, GenericDataType.Numeric],
            rowcount: 1,
            applied_filters: [],
            rejected_filters: [],
          },
        ] as unknown as TableChartProps['queriesData'],
      }),
    );

    expect(result.data[0]['△ revenue']).toBe(current - (previous ?? 0));
    expect(result.data[0]['% revenue']).toBe(percent);
    expect(result.basicColorFormatters?.[0]?.revenue?.mainArrow).toBe(arrow);
  },
);

test('does not create time comparison header groups for non-numeric metrics', () => {
  const result = transformProps(
    createMockChartProps({
      rawFormData: {
        viz_type: 'table',
        datasource: '1__table',
        query_mode: QueryMode.Aggregate,
        metrics: ['revenue', 'name_metric'],
        percent_metrics: [],
        column_config: {},
        table_timestamp_format: '',
        time_compare: ['1 year ago'],
        comparison_type: ComparisonType.Values,
        header_groups: [
          {
            id: 'time-compare-name_metric',
            label: 'name_metric',
            columns: [
              'Main name_metric',
              '# name_metric',
              '△ name_metric',
              '% name_metric',
            ],
            source: 'time_compare',
          },
        ],
      },
      queriesData: [
        {
          data: [{ revenue: 100, name_metric: 'alpha' }],
          colnames: ['revenue', 'name_metric'],
          coltypes: [GenericDataType.Numeric, GenericDataType.String],
          rowcount: 1,
          applied_filters: [],
          rejected_filters: [],
        },
      ] as unknown as TableChartProps['queriesData'],
    }),
  );

  expect(result.headerGroups?.map(group => group.id)).toEqual([
    'time-compare-revenue',
  ]);
});

test('drops time comparison header groups when time_compare is empty', () => {
  const result = transformProps(
    createMockChartProps({
      rawFormData: {
        viz_type: 'table',
        datasource: '1__table',
        query_mode: QueryMode.Aggregate,
        metrics: ['revenue'],
        percent_metrics: [],
        column_config: {},
        table_timestamp_format: '',
        time_compare: [],
        comparison_type: ComparisonType.Values,
        header_groups: [
          {
            id: 'time-compare-revenue',
            label: 'Revenue',
            columns: ['Main revenue'],
            source: 'time_compare',
          },
        ],
      },
    }),
  );

  expect(result.headerGroups).toEqual([]);
});

test('does not remap a real Previous revenue column onto Main revenue', () => {
  const result = transformProps(
    createMockChartProps({
      rawFormData: {
        viz_type: 'table',
        datasource: '1__table',
        query_mode: QueryMode.Raw,
        metrics: [],
        percent_metrics: [],
        column_config: {
          'Previous revenue': { customColumnName: 'Prior' },
        },
        table_timestamp_format: '',
      },
      queriesData: [
        {
          data: [
            {
              'Main revenue': 10,
              'Previous revenue': 8,
              '# revenue': 2,
            },
          ],
          colnames: ['Main revenue', 'Previous revenue', '# revenue'],
          coltypes: [
            GenericDataType.Numeric,
            GenericDataType.Numeric,
            GenericDataType.Numeric,
          ],
          rowcount: 1,
          applied_filters: [],
          rejected_filters: [],
        },
      ] as unknown as TableChartProps['queriesData'],
    }),
  );

  expect(
    result.columns.find(col => col.key === 'Previous revenue')?.config,
  ).toEqual(expect.objectContaining({ customColumnName: 'Prior' }));
  expect(
    result.columns.find(col => col.key === 'Main revenue')?.config,
  ).toEqual({});
});

test('does not apply a dropped Previous revenue dataset column config to Main revenue', () => {
  const result = transformProps(
    createMockChartProps({
      rawFormData: {
        viz_type: 'table',
        datasource: '1__table',
        query_mode: QueryMode.Aggregate,
        metrics: [],
        percent_metrics: [],
        column_config: {
          'Previous revenue': { visible: false },
        },
        table_timestamp_format: '',
      },
      datasource: {
        columns: [{ column_name: 'Previous revenue' }],
        metrics: [],
        columnFormats: {},
        currencyFormats: {},
        verboseMap: {},
      } as unknown as TableChartProps['datasource'],
      queriesData: [
        {
          data: [{ 'Main revenue': 10, '# revenue': 2 }],
          colnames: ['Main revenue', '# revenue'],
          coltypes: [GenericDataType.Numeric, GenericDataType.Numeric],
          rowcount: 1,
          applied_filters: [],
          rejected_filters: [],
        },
      ] as unknown as TableChartProps['queriesData'],
    }),
  );

  expect(
    result.columns.find(col => col.key === 'Main revenue')?.config,
  ).toEqual({});
});

test('applies legacy Time column_config to the __timestamp column', () => {
  const result = transformProps(
    createMockChartProps({
      rawFormData: {
        viz_type: 'table',
        datasource: '1__table',
        query_mode: QueryMode.Aggregate,
        metrics: [],
        percent_metrics: [],
        column_config: {
          Time: { customColumnName: 'Date', d3TimeFormat: '%Y' },
        },
        table_timestamp_format: '',
      },
      queriesData: [
        {
          data: [{ __timestamp: '2020-01-01T12:34:56' }],
          colnames: ['__timestamp'],
          coltypes: [GenericDataType.Temporal],
          rowcount: 1,
          applied_filters: [],
          rejected_filters: [],
        },
      ] as unknown as TableChartProps['queriesData'],
    }),
  );

  const timestampColumn = result.columns.find(col => col.key === '__timestamp');
  expect(timestampColumn?.config).toEqual(
    expect.objectContaining({
      customColumnName: 'Date',
      d3TimeFormat: '%Y',
    }),
  );
});

test('does not apply a dropped Time dataset column config to __timestamp', () => {
  const result = transformProps(
    createMockChartProps({
      rawFormData: {
        viz_type: 'table',
        datasource: '1__table',
        query_mode: QueryMode.Aggregate,
        metrics: [],
        percent_metrics: [],
        column_config: {
          Time: { customColumnName: 'Date', d3TimeFormat: '%Y' },
        },
        table_timestamp_format: '',
      },
      datasource: {
        columns: [{ column_name: 'Time' }],
        metrics: [],
        columnFormats: {},
        currencyFormats: {},
        verboseMap: {},
      } as unknown as TableChartProps['datasource'],
      queriesData: [
        {
          data: [{ __timestamp: '2020-01-01T12:34:56' }],
          colnames: ['__timestamp'],
          coltypes: [GenericDataType.Temporal],
          rowcount: 1,
          applied_filters: [],
          rejected_filters: [],
        },
      ] as unknown as TableChartProps['queriesData'],
    }),
  );

  expect(result.columns.find(col => col.key === '__timestamp')?.config).toEqual(
    {},
  );
});

test.each([100, 0])(
  'finds the totals query after the paged window-totals query (row limit %s)',
  rowLimit => {
    // Paged "Row limit" percentages add a window-totals query in the slot the
    // all-records query would use: [page, row count, window totals, totals].
    const props = createMockChartProps({
      rawFormData: {
        viz_type: 'table',
        datasource: '1__table',
        query_mode: QueryMode.Aggregate,
        metrics: ['sum__num'],
        percent_metrics: ['sum__num'],
        show_totals: true,
        server_pagination: true,
        row_limit: rowLimit,
        column_config: {},
        table_timestamp_format: '',
      },
      queriesData: [
        {
          data: [{ name: 'a', sum__num: 1 }],
          colnames: ['name', 'sum__num'],
          coltypes: [GenericDataType.String, GenericDataType.Numeric],
          rowcount: 1,
          applied_filters: [],
          rejected_filters: [],
        },
        { data: [{ rowcount: 1 }], colnames: ['rowcount'], coltypes: [] },
        // window totals: the percent denominators, not the summary row.
        {
          data: [{ sum__num: 100 }],
          colnames: ['sum__num'],
          coltypes: [GenericDataType.Numeric],
        },
        {
          data: [{ sum__num: 42 }],
          colnames: ['sum__num'],
          coltypes: [GenericDataType.Numeric],
        },
      ] as unknown as TableChartProps['queriesData'],
    });

    const result = transformProps(props);
    expect(result.totals).toEqual({ sum__num: 42 });
  },
);

test('shows comparison columns for a chart with only percent metrics', () => {
  const rawFormData: TableChartFormData = {
    viz_type: 'ag-grid-table',
    datasource: '1__table',
    query_mode: QueryMode.Aggregate,
    groupby: ['category'],
    metrics: [],
    percent_metrics: ['count'],
    column_config: {},
    table_timestamp_format: '',
    time_compare: ['1 year ago'],
    comparison_type: ComparisonType.Values,
    time_range: '2020-01-01 : 2021-01-01',
  };
  // The query the chart sends, and the columns its post-processing returns.
  const [query] = buildQueryUncached(rawFormData).queries;
  expect(query.time_offsets).toEqual(['1 year ago']);

  const { columns, data } = transformProps(
    createMockChartProps({
      rawFormData,
      queriesData: [
        {
          data: [
            {
              category: 'a',
              count: 30,
              'count__1 year ago': 10,
              '%count': 0.75,
              '%count__1 year ago': 0.5,
            },
          ],
          colnames: [
            'category',
            'count',
            'count__1 year ago',
            '%count',
            '%count__1 year ago',
          ],
          coltypes: [
            GenericDataType.String,
            GenericDataType.Numeric,
            GenericDataType.Numeric,
            GenericDataType.Numeric,
            GenericDataType.Numeric,
          ],
          rowcount: 1,
        },
      ],
    } as unknown as Partial<TableChartProps>),
  );

  expect(columns.map(col => col.key)).toEqual([
    'category',
    'Main %count',
    '# %count',
    '△ %count',
    '% %count',
  ]);
  expect(data[0]).toMatchObject({
    'Main %count': 0.75,
    '# %count': 0.5,
    '△ %count': 0.25,
    '% %count': 0.5,
  });
});

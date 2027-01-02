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
  ChartProps,
  QueryMode,
  SMART_DATE_ID,
  TimeGranularity,
} from '@superset-ui/core';
import { GenericDataType } from '@apache-superset/core/common';
import { supersetTheme } from '@apache-superset/core/theme';
import {
  ColorSchemeEnum,
  getBasicColorStyle,
} from '@superset-ui/chart-controls';
import { render, screen } from '@superset-ui/core/spec';
import { withChartDisplayLabels } from 'src/dashboard/util/withChartDisplayLabels';
import TableChart from '../src/TableChart';
import { buildQuery } from '../src/buildQuery';
import transformProps from '../src/transformProps';
import testData from './testData';

test('renders authorized chart display labels in table headers without changing data keys', () => {
  const datasource = withChartDisplayLabels(
    {
      chart_display_labels: {
        '12': { name: 'Person', sum__num: 'Population' },
        '13': { 'abc.com': 'Other chart column' },
      },
    },
    12,
  );
  const chartProps = new ChartProps({ datasource, theme: supersetTheme });
  const transformed = transformProps({
    ...testData.basic,
    datasource: chartProps.datasource,
  });

  render(<TableChart {...transformed} sticky={false} />);

  expect(
    screen.getByRole('columnheader', { name: /^Person/ }),
  ).toBeInTheDocument();
  expect(
    screen.getByRole('columnheader', { name: /^Population/ }),
  ).toBeInTheDocument();
  expect(screen.queryByText('Other chart column')).not.toBeInTheDocument();
  expect(transformed.columns.map(column => column.key)).toEqual(
    testData.basic.queriesData[0].colnames,
  );
  expect(transformed.data[0]).toEqual(
    expect.objectContaining({ name: 'Michael', sum__num: 2467063 }),
  );
});

test.each([
  [QueryMode.Aggregate, SMART_DATE_ID, '2020-05-10 08:35:05 — 08:35:09'],
  [QueryMode.Aggregate, '%H:%M:%S', '08:35:05'],
  [QueryMode.Raw, SMART_DATE_ID, '2020-05-10T08:35:05'],
] as const)(
  'formats PT5S with query mode %s and format %s',
  (queryMode, format, expected) => {
    const transformed = transformProps({
      ...testData.basic,
      formData: {
        ...testData.basic.formData,
        queryMode,
        timeGrainSqla: TimeGranularity.FIVE_SECONDS,
        tableTimestampFormat: format,
      },
      rawFormData: {
        ...testData.basic.rawFormData,
        query_mode: queryMode,
        time_grain_sqla: TimeGranularity.FIVE_SECONDS,
        table_timestamp_format: format,
      },
      queriesData: [
        {
          ...testData.basic.queriesData[0],
          data: [
            {
              ...testData.basic.queriesData[0].data[0],
              __timestamp: '2020-05-10T08:35:05',
            },
          ],
        },
      ],
    });
    expect(String(transformed.data[0].__timestamp)).toBe(expected);
  },
);

test('time-comparison cell backgrounds come from the theme', () => {
  const props = transformProps(testData.comparison);
  const green = transformProps({
    ...testData.comparison,
    theme: { ...supersetTheme, colorSuccess: '#00ff00' },
  });
  // metric_1 went from 10 to 100, an increase, with the Green scheme
  expect(props.basicColorFormatters?.[0]?.metric_1).toEqual({
    backgroundColor: getBasicColorStyle(1, ColorSchemeEnum.Green, supersetTheme)
      .backgroundColor,
    arrowColor: 'Green',
    mainArrow: '↑',
  });
  expect(green.basicColorFormatters?.[0]?.metric_1?.backgroundColor).toBe(
    'rgba(0, 255, 0, 0.3)',
  );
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
    const [result, totals] = testData.comparisonWithConfig.queriesData;
    const props = transformProps({
      ...testData.comparisonWithConfig,
      queriesData: [
        {
          ...result,
          data: [{ metric_1: current, 'metric_1__1 year ago': previous }],
        },
        totals,
      ],
    });

    expect(props.data[0]['△ metric_1']).toBe(current - (previous ?? 0));
    expect(props.data[0]['% metric_1']).toBe(percent);
    expect(props.basicColorFormatters?.[0]?.metric_1?.mainArrow).toBe(arrow);
  },
);

test('shows comparison columns for a chart with only percent metrics', () => {
  const rawFormData = {
    ...testData.comparison.rawFormData,
    groupby: ['category'],
    metrics: [],
    percent_metrics: ['count'],
    time_compare: ['1 year ago'],
    show_totals: false,
  };
  // The query the chart sends, and the columns its post-processing returns.
  const [query] = buildQuery(rawFormData).queries;
  expect(query.time_offsets).toEqual(['1 year ago']);

  const { columns, data } = transformProps({
    ...testData.comparison,
    rawFormData,
    queriesData: [
      {
        ...testData.comparison.queriesData[0],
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
      },
    ],
  });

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

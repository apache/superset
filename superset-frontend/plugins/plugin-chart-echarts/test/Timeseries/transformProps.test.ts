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
  AnnotationData,
  AnnotationSourceType,
  AnnotationStyle,
  AnnotationType,
  AxisType,
  ChartProps,
  ComparisonType,
  ContributionType,
  createSmartDateFormatter,
  DataRecord,
  EventAnnotationLayer,
  FormulaAnnotationLayer,
  IntervalAnnotationLayer,
  SqlaFormData,
  getNumberFormatterRegistry,
  getTimeFormatterRegistry,
  NumberFormatter,
  SMART_DATE_ID,
  TimeseriesAnnotationLayer,
  ChartDataResponseResult,
  CategoricalColorNamespace,
  TimeGranularity,
  TooltipTruncationMode,
} from '@superset-ui/core';
import { GenericDataType } from '@apache-superset/core/common';
import { supersetTheme } from '@apache-superset/core/theme';
import { withChartDisplayLabels } from 'src/dashboard/util/withChartDisplayLabels';
import { init, type SeriesOption } from 'echarts';
import type { GridComponentOption } from 'echarts/components';
import type { EChartsCoreOption } from 'echarts/core';
import transformProps, {
  getLegendSeriesIcon,
} from '../../src/Timeseries/transformProps';
import {
  EchartsTimeseriesSeriesType,
  OrientationType,
  EchartsTimeseriesFormData,
  type TimeseriesLegendIcon,
} from '../../src/Timeseries/types';
import { StackControlsValue, TIMESERIES_CONSTANTS } from '../../src/constants';
import {
  ForecastSeriesEnum,
  LegendOrientation,
  LegendType,
  EchartsTimeseriesChartProps,
  LabelPositionEnum,
} from '../../src/types';
import { DEFAULT_FORM_DATA } from '../../src/Timeseries/constants';
import { getTimeseriesLegendMaxWidth } from '../../src/Timeseries/transformers';
import * as formatters from '../../src/utils/formatters';
import { createEchartsTimeseriesTestChartProps } from '../helpers';
import { BASE_TIMESTAMP, createTestData } from './helpers';

/**
 * Creates a partial ChartDataResponseResult for testing.
 * Only includes the fields needed for tests, with sensible defaults for required fields.
 */
function createTestQueryData(
  data: unknown[],
  overrides?: Partial<ChartDataResponseResult> & {
    label_map?: Record<string, string[]>;
  },
): ChartDataResponseResult {
  return {
    annotation_data: null,
    cache_key: null,
    cache_timeout: null,
    cached_dttm: null,
    queried_dttm: null,
    data: data as DataRecord[],
    colnames: [],
    coltypes: [],
    error: null,
    is_cached: false,
    query: '',
    rowcount: data.length,
    sql_rowcount: data.length,
    stacktrace: null,
    status: 'success',
    from_dttm: null,
    to_dttm: null,
    label_map: {},
    ...overrides,
  } as ChartDataResponseResult & { label_map?: Record<string, string[]> };
}

type YAxisFormatter = (value: number, index: number) => string;

type TooltipFormatterOptions = {
  tooltip: {
    formatter: (params: unknown) => string;
  };
};

function getYAxisFormatter(
  transformed: ReturnType<typeof transformProps>,
): YAxisFormatter {
  const yAxis = transformed.echartOptions.yAxis as {
    axisLabel?: { formatter?: YAxisFormatter };
  };
  expect(yAxis).toBeDefined();
  expect(yAxis.axisLabel).toBeDefined();
  expect(yAxis.axisLabel?.formatter).toBeDefined();
  return yAxis.axisLabel!.formatter!;
}

const queriesData: ChartDataResponseResult[] = [
  createTestQueryData(
    createTestData(
      [
        { 'San Francisco': 1, 'New York': 2 },
        { 'San Francisco': 3, 'New York': 4 },
      ],
      { intervalMs: 300000000 },
    ),
  ),
];

/**
 * Creates a properly typed EchartsTimeseriesChartProps for testing.
 * Uses shared createEchartsTimeseriesTestChartProps with Timeseries defaults.
 */
function createTestChartProps(config: {
  formData?: Partial<EchartsTimeseriesFormData>;
  queriesData?: ChartDataResponseResult[];
  annotationData?: Record<string, unknown>;
  datasource?: {
    verboseMap?: Record<string, string>;
    columnFormats?: Record<string, string>;
    currencyFormats?: Record<
      string,
      { symbol: string; symbolPosition: string }
    >;
    currencyCodeColumn?: string;
  };
  width?: number;
  height?: number;
}): EchartsTimeseriesChartProps {
  return createEchartsTimeseriesTestChartProps<
    EchartsTimeseriesFormData,
    EchartsTimeseriesChartProps
  >({
    defaultFormData: DEFAULT_FORM_DATA,
    defaultVizType: 'my_viz',
    defaultQueriesData: queriesData,
    ...config,
  });
}

const formData: SqlaFormData = {
  colorScheme: 'bnbColors',
  datasource: '3__table',
  granularity_sqla: 'ds',
  metric: 'sum__num',
  groupby: ['foo', 'bar'],
  viz_type: 'my_viz',
};

type CustomLegendResult = {
  customLegend?: {
    grid: {
      bottom: number | string;
      top: number | string;
    };
    items: {
      color: string;
      icon: TimeseriesLegendIcon;
      interactive: boolean;
      name: string;
      selected: boolean;
    }[];
    orientation:
      | LegendOrientation.Top
      | LegendOrientation.Bottom
      | LegendOrientation.Left
      | LegendOrientation.Right;
    showSelectors: boolean;
  };
};

function getCustomLegend(transformed: ReturnType<typeof transformProps>) {
  return (transformed as unknown as CustomLegendResult).customLegend;
}

test('EchartsTimeseries transformProps should transform chart props for viz', () => {
  const chartProps = createTestChartProps({});
  expect(transformProps(chartProps)).toEqual(
    expect.objectContaining({
      width: 800,
      height: 600,
      echartOptions: expect.objectContaining({
        legend: expect.objectContaining({
          data: ['San Francisco', 'New York'],
        }),
        series: expect.arrayContaining([
          expect.objectContaining({
            data: [
              [BASE_TIMESTAMP, 1],
              [BASE_TIMESTAMP + 300000000, 3],
            ],
            name: 'San Francisco',
          }),
          expect.objectContaining({
            data: [
              [BASE_TIMESTAMP, 2],
              [BASE_TIMESTAMP + 300000000, 4],
            ],
            name: 'New York',
          }),
        ]),
      }),
    }),
  );
});

test('EchartsTimeseries transformProps should transform chart props for horizontal viz', () => {
  const chartProps = createTestChartProps({
    formData: {
      ...formData,
      orientation: OrientationType.Horizontal,
    },
  });
  expect(transformProps(chartProps)).toEqual(
    expect.objectContaining({
      width: 800,
      height: 600,
      echartOptions: expect.objectContaining({
        legend: expect.objectContaining({
          data: ['San Francisco', 'New York'],
        }),
        series: expect.arrayContaining([
          expect.objectContaining({
            data: [
              [1, BASE_TIMESTAMP],
              [3, BASE_TIMESTAMP + 300000000],
            ],
            name: 'San Francisco',
          }),
          expect.objectContaining({
            data: [
              [2, BASE_TIMESTAMP],
              [4, BASE_TIMESTAMP + 300000000],
            ],
            name: 'New York',
          }),
        ]),
      }),
    }),
  );
});

test('EchartsTimeseries transformProps should add a formula annotation to viz', () => {
  const formula: FormulaAnnotationLayer = {
    name: 'My Formula',
    annotationType: AnnotationType.Formula,
    value: 'x+1',
    style: AnnotationStyle.Solid,
    show: true,
    showLabel: true,
  };
  const chartProps = createTestChartProps({
    formData: {
      ...formData,
      annotationLayers: [formula],
    },
  });
  expect(transformProps(chartProps)).toEqual(
    expect.objectContaining({
      width: 800,
      height: 600,
      echartOptions: expect.objectContaining({
        legend: expect.objectContaining({
          data: ['San Francisco', 'New York', 'My Formula'],
        }),
        series: expect.arrayContaining([
          expect.objectContaining({
            data: [
              [BASE_TIMESTAMP, 1],
              [BASE_TIMESTAMP + 300000000, 3],
            ],
            name: 'San Francisco',
          }),
          expect.objectContaining({
            data: [
              [BASE_TIMESTAMP, 2],
              [BASE_TIMESTAMP + 300000000, 4],
            ],
            name: 'New York',
          }),
          expect.objectContaining({
            data: [
              [BASE_TIMESTAMP, BASE_TIMESTAMP + 1],
              [BASE_TIMESTAMP + 300000000, BASE_TIMESTAMP + 300000000 + 1],
            ],
            name: 'My Formula',
          }),
        ]),
      }),
    }),
  );
});

test('EchartsTimeseries transformProps should add a formula annotation when X-axis column has dataset-level label', () => {
  const formula: FormulaAnnotationLayer = {
    name: 'My Formula',
    annotationType: AnnotationType.Formula,
    value: 'x*2',
    style: AnnotationStyle.Solid,
    show: true,
    showLabel: true,
  };
  const timeColumnName = 'ds';
  const timeColumnLabel = 'Time Label';
  const testData = [
    {
      [timeColumnLabel]: new Date(BASE_TIMESTAMP).toISOString(),
      'San Francisco': 1,
      'New York': 2,
    },
    {
      [timeColumnLabel]: new Date(BASE_TIMESTAMP + 300000000).toISOString(),
      'San Francisco': 3,
      'New York': 4,
    },
  ];
  const chartProps = createTestChartProps({
    formData: {
      ...formData,
      x_axis: timeColumnName,
      granularity_sqla: timeColumnName,
      annotationLayers: [formula],
    },
    queriesData: [createTestQueryData(testData)],
    datasource: {
      verboseMap: {
        [timeColumnName]: timeColumnLabel,
      },
      columnFormats: {},
      currencyFormats: {},
    },
  });
  const result = transformProps(chartProps);
  const formulaSeries = (
    result.echartOptions.series as SeriesOption[] | undefined
  )?.find((s: SeriesOption) => s.name === 'My Formula');
  expect(formulaSeries).toBeDefined();
  expect(formulaSeries?.data).toBeDefined();
  expect(Array.isArray(formulaSeries?.data)).toBe(true);
  const series = formulaSeries as SeriesOption;
  const data = series.data as [number, number][];
  expect(Array.isArray(data)).toBe(true);
  expect(data.length).toBeGreaterThan(0);
  const [firstDataPoint] = data;
  expect(firstDataPoint).toBeDefined();
  expect(firstDataPoint[1]).toBe(firstDataPoint[0] * 2);
});

test('EchartsTimeseries transformProps should add a formula annotation when X-axis column has dataset-level label and verboseMap is empty (backward compatibility)', () => {
  const formula: FormulaAnnotationLayer = {
    name: 'My Formula',
    annotationType: AnnotationType.Formula,
    value: 'x+1',
    style: AnnotationStyle.Solid,
    show: true,
    showLabel: true,
  };
  const chartProps = createTestChartProps({
    formData: {
      ...formData,
      annotationLayers: [formula],
    },
    datasource: {
      verboseMap: {},
      columnFormats: {},
      currencyFormats: {},
    },
  });
  const result = transformProps(chartProps);
  const formulaSeries = (
    result.echartOptions.series as SeriesOption[] | undefined
  )?.find((s: SeriesOption) => s.name === 'My Formula');
  expect(formulaSeries).toBeDefined();
  expect(formulaSeries?.data).toBeDefined();
  expect(Array.isArray(formulaSeries?.data)).toBe(true);
});

test('EchartsTimeseries transformProps should add a formula annotation when X-axis column has dataset-level label in horizontal orientation', () => {
  const formula: FormulaAnnotationLayer = {
    name: 'My Formula',
    annotationType: AnnotationType.Formula,
    value: 'x*2',
    style: AnnotationStyle.Solid,
    show: true,
    showLabel: true,
  };
  const timeColumnName = 'ds';
  const timeColumnLabel = 'Time Label';
  const testData = [
    {
      [timeColumnLabel]: new Date(BASE_TIMESTAMP).toISOString(),
      'San Francisco': 1,
      'New York': 2,
    },
    {
      [timeColumnLabel]: new Date(BASE_TIMESTAMP + 300000000).toISOString(),
      'San Francisco': 3,
      'New York': 4,
    },
  ];
  const chartProps = createTestChartProps({
    formData: {
      ...formData,
      x_axis: timeColumnName,
      granularity_sqla: timeColumnName,
      orientation: OrientationType.Horizontal,
      annotationLayers: [formula],
    },
    queriesData: [createTestQueryData(testData)],
    datasource: {
      verboseMap: {
        [timeColumnName]: timeColumnLabel,
      },
      columnFormats: {},
      currencyFormats: {},
    },
  });
  const result = transformProps(chartProps);
  const formulaSeries = (
    result.echartOptions.series as SeriesOption[] | undefined
  )?.find((s: SeriesOption) => s.name === 'My Formula');
  expect(formulaSeries).toBeDefined();
  const series = formulaSeries as SeriesOption;
  const data = series.data as [number, number][];
  const [firstDataPoint] = data;
  expect(firstDataPoint).toBeDefined();
  expect(firstDataPoint[0]).toBe(firstDataPoint[1] * 2);
});

test('EchartsTimeseries transformProps should add an interval, event and timeseries annotation to viz', () => {
  const event: EventAnnotationLayer = {
    annotationType: AnnotationType.Event,
    name: 'My Event',
    show: true,
    showLabel: true,
    sourceType: AnnotationSourceType.Native,
    style: AnnotationStyle.Solid,
    value: 1,
  };

  const interval: IntervalAnnotationLayer = {
    annotationType: AnnotationType.Interval,
    name: 'My Interval',
    show: true,
    showLabel: true,
    sourceType: AnnotationSourceType.Table,
    titleColumn: '',
    timeColumn: 'start',
    intervalEndColumn: '',
    descriptionColumns: [],
    style: AnnotationStyle.Dashed,
    value: 2,
  };

  const timeseries: TimeseriesAnnotationLayer = {
    annotationType: AnnotationType.Timeseries,
    name: 'My Timeseries',
    show: true,
    showLabel: true,
    sourceType: AnnotationSourceType.Line,
    style: AnnotationStyle.Solid,
    titleColumn: '',
    value: 3,
  };
  const annotationData = {
    'My Event': {
      columns: [
        'start_dttm',
        'end_dttm',
        'short_descr',
        'long_descr',
        'json_metadata',
      ],
      records: [
        {
          start_dttm: 0,
          end_dttm: 1000,
          short_descr: '',
          long_descr: '',
          json_metadata: null,
        },
      ],
    },
    'My Interval': {
      columns: ['start', 'end', 'title'],
      records: [
        {
          start: 2000,
          end: 3000,
          title: 'My Title',
        },
      ],
    },
    'My Timeseries': {
      records: [
        { x: 10000, y: 11000 },
        { x: 20000, y: 21000 },
      ],
    },
  };
  const chartProps = createTestChartProps({
    formData: {
      ...formData,
      annotationLayers: [event, interval, timeseries],
    },
    annotationData,
    queriesData: [
      {
        ...(queriesData[0] as ChartDataResponseResult),
        annotation_data: annotationData,
      },
    ],
  });
  expect(transformProps(chartProps)).toEqual(
    expect.objectContaining({
      echartOptions: expect.objectContaining({
        legend: expect.objectContaining({
          data: ['San Francisco', 'New York', 'My Timeseries'],
        }),
        series: expect.arrayContaining([
          expect.objectContaining({
            type: 'line',
            id: 'My Timeseries',
          }),
          expect.objectContaining({
            type: 'line',
            id: 'Event - My Event',
          }),
          expect.objectContaining({
            type: 'line',
            id: 'Interval - My Interval',
          }),
        ]),
      }),
    }),
  );
});

test('EchartsTimeseries transformProps Should add a baseline series for stream graph', () => {
  const streamQueriesDataTyped: ChartDataResponseResult[] = [
    createTestQueryData(
      createTestData(
        [
          {
            'San Francisco': 120,
            'New York': 220,
            Boston: 150,
            Miami: 270,
            Denver: 800,
          },
          {
            'San Francisco': 150,
            'New York': 190,
            Boston: 240,
            Miami: 350,
            Denver: 700,
          },
          {
            'San Francisco': 130,
            'New York': 300,
            Boston: 250,
            Miami: 410,
            Denver: 650,
          },
          {
            'San Francisco': 90,
            'New York': 340,
            Boston: 300,
            Miami: 480,
            Denver: 590,
          },
          {
            'San Francisco': 260,
            'New York': 200,
            Boston: 420,
            Miami: 490,
            Denver: 760,
          },
          {
            'San Francisco': 250,
            'New York': 250,
            Boston: 380,
            Miami: 360,
            Denver: 400,
          },
          {
            'San Francisco': 160,
            'New York': 210,
            Boston: 330,
            Miami: 440,
            Denver: 580,
          },
        ],
        { intervalMs: 1 },
      ),
    ),
  ];
  const streamFormData: Partial<EchartsTimeseriesFormData> = {
    ...formData,
    stack: StackControlsValue.Stream,
  };
  const chartProps = createTestChartProps({
    formData: streamFormData,
    queriesData: streamQueriesDataTyped,
  });
  expect((transformProps(chartProps).echartOptions.series as any[])[0]).toEqual(
    {
      areaStyle: {
        opacity: 0,
      },
      lineStyle: {
        opacity: 0,
      },
      name: 'baseline',
      showSymbol: false,
      silent: true,
      smooth: false,
      stack: 'obs',
      stackStrategy: 'all',
      step: undefined,
      tooltip: {
        show: false,
      },
      type: 'line',
      data: [
        [BASE_TIMESTAMP, -415.7692307692308],
        [BASE_TIMESTAMP + 1, -403.6219915054271],
        [BASE_TIMESTAMP + 2, -476.32314093071443],
        [BASE_TIMESTAMP + 3, -514.2120298196033],
        [BASE_TIMESTAMP + 4, -485.7378514158475],
        [BASE_TIMESTAMP + 5, -419.6402904402378],
        [BASE_TIMESTAMP + 6, -442.9833136960517],
      ],
    },
  );
});

// Regression for #36401: query results containing integers beyond
// Number.MAX_SAFE_INTEGER are parsed as native BigInt (see
// packages/superset-ui-core/src/connection/callApi/parseResponse.ts).
// In Stream mode, per-datum values are not routed through the Expand
// normalization, so a raw BigInt reaching getBaselineSeriesForStream's
// `0.5 * delta` weighting throws before the baseline series can render.
test('EchartsTimeseries transformProps does not throw computing a stream baseline series with a BigInt metric value', () => {
  const streamQueriesDataTyped: ChartDataResponseResult[] = [
    createTestQueryData([
      {
        __timestamp: BASE_TIMESTAMP,
        'San Francisco': BigInt('9007199254740993'),
        'New York': 220,
      },
      {
        __timestamp: BASE_TIMESTAMP + 1,
        'San Francisco': 150,
        'New York': 190,
      },
    ]),
  ];
  const streamFormData: Partial<EchartsTimeseriesFormData> = {
    ...formData,
    stack: StackControlsValue.Stream,
  };
  const chartProps = createTestChartProps({
    formData: streamFormData,
    queriesData: streamQueriesDataTyped,
  });
  expect(() => transformProps(chartProps)).not.toThrow();
});

type seriesDataType = [Date, number];
type labelFormatterType = (params: {
  value: seriesDataType;
  dataIndex: number;
  seriesIndex: number;
}) => string;
type seriesType = {
  label: { show: boolean; formatter: labelFormatterType };
  data: seriesDataType[];
  name: string;
  stack?: string;
};

const seriesFormData: SqlaFormData = {
  viz_type: 'my_viz',
  colorScheme: 'bnbColors',
  datasource: '3__table',
  granularity_sqla: 'ds',
  metric: 'sum__num',
  groupby: ['foo', 'bar'],
  showValue: true,
  stack: true,
  onlyTotal: false,
  percentageThreshold: 50,
};
const seriesQueriesData: ChartDataResponseResult[] = [
  createTestQueryData(
    createTestData(
      [
        {
          'San Francisco': 1,
          'New York': 2,
          Boston: 1,
        },
        {
          'San Francisco': 3,
          'New York': 4,
          Boston: 1,
        },
        {
          'San Francisco': 5,
          'New York': 8,
          Boston: 6,
        },
        {
          'San Francisco': 2,
          'New York': 7,
          Boston: 2,
        },
      ],
      { intervalMs: 300000000 },
    ),
  ),
];

const totalStackedValues = seriesQueriesData[0].data.reduce(
  (totals, currentStack) => {
    const total = Object.keys(currentStack).reduce((stackSum, key) => {
      if (key === '__timestamp') return stackSum;
      const val = currentStack[key as keyof typeof currentStack];
      return stackSum + (typeof val === 'number' ? val : 0);
    }, 0);
    totals.push(total);
    return totals;
  },
  [] as number[],
);

test('Does transformProps transform series correctly should show labels when showValue is true', () => {
  const chartProps = createTestChartProps({
    formData: seriesFormData,
    queriesData: seriesQueriesData,
  });

  const transformedSeries = transformProps(chartProps).echartOptions
    .series as seriesType[];

  transformedSeries.forEach(series => {
    expect(series.label.show).toBe(true);
  });
});

test('Does transformProps transform series correctly should not show labels when showValue is false', () => {
  const chartProps = createTestChartProps({
    formData: { ...seriesFormData, showValue: false },
    queriesData: seriesQueriesData,
  });

  const transformedSeries = transformProps(chartProps).echartOptions
    .series as seriesType[];

  transformedSeries.forEach(series => {
    expect(series.label.show).toBe(false);
  });
});

test('Does transformProps transform series correctly should respect labelPosition configuration', () => {
  const chartProps = createTestChartProps({
    formData: {
      ...seriesFormData,
      labelPosition: LabelPositionEnum.InsideBottom,
    },
    queriesData: seriesQueriesData,
  });

  const transformedSeries = transformProps(chartProps).echartOptions
    .series as any[];

  transformedSeries.forEach(series => {
    expect(series.label.position).toBe('insideBottom');
    expect(series.label.overflow).toBeUndefined();
  });
});

test('Does transformProps transform series correctly should default to top when labelPosition is auto and orientation is vertical', () => {
  const chartProps = createTestChartProps({
    formData: {
      ...seriesFormData,
      labelPosition: 'auto',
      orientation: OrientationType.Vertical,
    },
    queriesData: seriesQueriesData,
  });

  const transformedSeries = transformProps(chartProps).echartOptions
    .series as any[];

  transformedSeries.forEach(series => {
    expect(series.label.position).toBe('top');
    expect(series.label.overflow).toBeUndefined();
  });
});

test('Does transformProps transform series correctly should default to right when labelPosition is auto and orientation is horizontal', () => {
  const chartProps = createTestChartProps({
    formData: {
      ...seriesFormData,
      labelPosition: 'auto',
      orientation: OrientationType.Horizontal,
    },
    queriesData: seriesQueriesData,
  });

  const transformedSeries = transformProps(chartProps).echartOptions
    .series as any[];

  transformedSeries.forEach(series => {
    expect(series.label.position).toBe('right');
    expect(series.label.overflow).toBeUndefined();
  });
});

test('Does transformProps transform series correctly should default to right when labelPosition is unset and orientation is horizontal', () => {
  const chartProps = createTestChartProps({
    formData: {
      ...seriesFormData,
      labelPosition: undefined,
      orientation: OrientationType.Horizontal,
    },
    queriesData: seriesQueriesData,
  });

  const transformedSeries = transformProps(chartProps).echartOptions
    .series as any[];

  transformedSeries.forEach(series => {
    expect(series.label.position).toBe('right');
    expect(series.label.overflow).toBeUndefined();
  });
});

test('Does transformProps transform series correctly should set overflow: truncate only for bar series', () => {
  const barChartProps = createTestChartProps({
    formData: {
      ...seriesFormData,
      seriesType: EchartsTimeseriesSeriesType.Bar,
    },
    queriesData: seriesQueriesData,
  });
  const lineChartProps = createTestChartProps({
    formData: {
      ...seriesFormData,
      seriesType: EchartsTimeseriesSeriesType.Line,
    },
    queriesData: seriesQueriesData,
  });

  const barSeries = transformProps(barChartProps).echartOptions.series as any[];
  const lineSeries = transformProps(lineChartProps).echartOptions
    .series as any[];

  barSeries.forEach(series => {
    expect(series.label.overflow).toBe('truncate');
  });
  lineSeries.forEach(series => {
    expect(series.label.overflow).toBeUndefined();
  });
});

test('Does transformProps transform series correctly should respect labelPosition for negative values in unstacked bar charts', () => {
  const negativeQueriesData = [
    createTestQueryData(
      createTestData(
        [
          {
            'San Francisco': -1,
            'New York': 2,
          },
        ],
        { intervalMs: 300000000 },
      ),
    ),
  ];

  const chartProps = createTestChartProps({
    formData: {
      ...seriesFormData,
      seriesType: EchartsTimeseriesSeriesType.Bar,
      stack: false,
      labelPosition: LabelPositionEnum.Inside,
    },
    queriesData: negativeQueriesData,
  });

  const transformedSeries = transformProps(chartProps).echartOptions
    .series as any[];

  expect(transformedSeries[0].data[0]).toEqual({
    value: [expect.any(Number), -1],
    label: {
      position: 'inside',
    },
  });
});

test('Does transformProps transform series correctly should show only totals when onlyTotal is true', () => {
  const chartProps = createTestChartProps({
    formData: { ...seriesFormData, onlyTotal: true },
    queriesData: seriesQueriesData,
  });

  const transformedSeries = transformProps(chartProps).echartOptions
    .series as seriesType[];

  const showValueIndexes: number[] = [];

  transformedSeries.forEach((entry, seriesIndex) => {
    const { data = [] } = entry;
    (data as [Date, number][]).forEach((datum, dataIndex) => {
      if (datum[1] !== null) {
        showValueIndexes[dataIndex] = seriesIndex;
      }
    });
  });

  transformedSeries.forEach((series, seriesIndex) => {
    expect(series.label.show).toBe(true);
    series.data.forEach((value, dataIndex) => {
      const params = {
        value,
        dataIndex,
        seriesIndex,
      };

      let expectedLabel: string;

      if (seriesIndex === showValueIndexes[dataIndex]) {
        expectedLabel = String(totalStackedValues[dataIndex]);
      } else {
        expectedLabel = '';
      }

      expect(series.label.formatter(params)).toBe(expectedLabel);
    });
  });
});

test('Does transformProps transform series correctly should exclude a verbose-named sort-only metric from the stacked total (#42881)', () => {
  // rebaseForecastDatum renames a data column to its verboseMap entry when
  // one is configured, so extraMetricLabels (derived from raw metric
  // labels) must be resolved through the same verboseMap to still match —
  // otherwise the sort-only metric's value leaks back into the total.
  const sortMetricVerboseMap = { sort_metric: 'Sort By Metric' };
  const sortFormData: SqlaFormData = {
    ...seriesFormData,
    onlyTotal: true,
    groupby: [],
    metrics: ['San Francisco', 'New York', 'Boston'],
    timeseries_limit_metric: 'sort_metric',
    x_axis_sort: 'sort_metric',
  };
  const sortQueriesData: ChartDataResponseResult[] = [
    createTestQueryData(
      createTestData(
        [
          {
            'San Francisco': 32,
            'New York': 0,
            Boston: 0,
            'Sort By Metric': 2,
          },
        ],
        { intervalMs: 300000000 },
      ),
    ),
  ];
  const chartProps = createTestChartProps({
    formData: sortFormData,
    queriesData: sortQueriesData,
    datasource: { verboseMap: sortMetricVerboseMap },
  });

  const transformedSeries = transformProps(chartProps).echartOptions
    .series as seriesType[];

  const totalLabels = transformedSeries
    .flatMap((series, seriesIndex) =>
      series.data.map((value, dataIndex) =>
        series.label.formatter({ value, dataIndex, seriesIndex }),
      ),
    )
    .filter(label => label !== '');

  expect(totalLabels).toEqual(['32']);
});

test('Does transformProps transform series correctly should show labels on values >= percentageThreshold if onlyTotal is false', () => {
  const chartProps = createTestChartProps({
    formData: seriesFormData,
    queriesData: seriesQueriesData,
  });

  const transformedSeries = transformProps(chartProps).echartOptions
    .series as seriesType[];

  const expectedThresholds = totalStackedValues.map(
    total => ((seriesFormData.percentageThreshold || 0) / 100) * total,
  );

  transformedSeries.forEach((series, seriesIndex) => {
    expect(series.label.show).toBe(true);
    series.data.forEach((value, dataIndex) => {
      const params = {
        value,
        dataIndex,
        seriesIndex,
      };
      const expectedLabel =
        value[1] >= expectedThresholds[dataIndex] ? String(value[1]) : '';
      expect(series.label.formatter(params)).toBe(expectedLabel);
    });
  });
});

test('Does transformProps transform series correctly should not apply percentage threshold when showValue is true and stack is false', () => {
  const chartProps = createTestChartProps({
    formData: { ...seriesFormData, stack: false },
    queriesData: seriesQueriesData,
  });

  const transformedSeries = transformProps(chartProps).echartOptions
    .series as seriesType[];

  transformedSeries.forEach((series, seriesIndex) => {
    expect(series.label.show).toBe(true);
    series.data.forEach((value, dataIndex) => {
      const params = {
        value,
        dataIndex,
        seriesIndex,
      };
      const expectedLabel = String(value[1]);
      expect(series.label.formatter(params)).toBe(expectedLabel);
    });
  });
});

test('Does transformProps transform series correctly should remove time shift labels from label_map', () => {
  const chartProps = createTestChartProps({
    formData: {
      ...seriesFormData,
      timeCompare: ['1 year ago'],
    },
    queriesData: [
      createTestQueryData(seriesQueriesData[0].data as DataRecord[], {
        label_map: {
          '1 year ago, foo1, bar1': ['1 year ago', 'foo1', 'bar1'],
          '1 year ago, foo2, bar2': ['1 year ago', 'foo2', 'bar2'],
          'foo1, bar1': ['foo1', 'bar1'],
          'foo2, bar2': ['foo2', 'bar2'],
        },
      }),
    ],
  });
  const transformedProps = transformProps(chartProps);
  expect(transformedProps.labelMap).toEqual({
    '1 year ago, foo1, bar1': ['foo1', 'bar1'],
    '1 year ago, foo2, bar2': ['foo2', 'bar2'],
    'foo1, bar1': ['foo1', 'bar1'],
    'foo2, bar2': ['foo2', 'bar2'],
  });
});

test('Does transformProps transform series correctly should correctly assign stack and compute onlyTotal labels for multi-metric and multi-groupby charts with stackDimension', () => {
  const multiMetricFormData: Partial<EchartsTimeseriesFormData> = {
    viz_type: 'my_viz',
    colorScheme: 'bnbColors',
    datasource: '3__table',
    granularity_sqla: 'ds',
    metrics: ['sales', 'profit'],
    groupby: ['dept', 'region'],
    stackDimension: 'region',
    stack: StackControlsValue.Stack,
    onlyTotal: true,
    showValue: true,
  };

  const multiMetricQueriesData: ChartDataResponseResult[] = [
    createTestQueryData(
      [
        {
          __timestamp: BASE_TIMESTAMP,
          'sales, HR, East': 10,
          'profit, Sales, East': 20,
          'sales, HR, West': 100,
          'profit, Sales, West': 200,
        },
      ],
      {
        colnames: [
          '__timestamp',
          'sales, HR, East',
          'profit, Sales, East',
          'sales, HR, West',
          'profit, Sales, West',
        ],
        coltypes: [
          GenericDataType.Temporal,
          GenericDataType.Numeric,
          GenericDataType.Numeric,
          GenericDataType.Numeric,
          GenericDataType.Numeric,
        ],
        label_map: {
          'sales, HR, East': ['sales', 'HR', 'East'],
          'profit, Sales, East': ['profit', 'Sales', 'East'],
          'sales, HR, West': ['sales', 'HR', 'West'],
          'profit, Sales, West': ['profit', 'Sales', 'West'],
        },
      },
    ),
  ];

  const chartProps = createTestChartProps({
    formData: multiMetricFormData,
    queriesData: multiMetricQueriesData,
  });

  const transformedSeries = transformProps(chartProps).echartOptions
    .series as seriesType[];

  // Assert that each series has its stack property assigned to the stackDimension ('region')
  // and NOT to the first groupby dimension ('dept')
  const eastSeries = transformedSeries.filter(s => s.name?.includes('East'));
  const westSeries = transformedSeries.filter(s => s.name?.includes('West'));

  expect(eastSeries).toHaveLength(2);
  expect(westSeries).toHaveLength(2);

  eastSeries.forEach(s => {
    expect(s.stack).toBe('East');
  });
  westSeries.forEach(s => {
    expect(s.stack).toBe('West');
  });

  // Assert that each stack group's topmost series displays that group's total:
  // East group total: 10 + 20 = 30
  // West group total: 100 + 200 = 300
  // If the multi-metric offset were missing, groups would be split by 'dept',
  // producing totals 110 ('HR') and 220 ('Sales') instead of 30 and 300.
  const eastLabels = eastSeries.map(s => {
    const sIndex = transformedSeries.indexOf(s);
    return s.label.formatter({
      value: s.data[0],
      dataIndex: 0,
      seriesIndex: sIndex,
    });
  });
  expect(eastLabels).toContain('30');
  expect(eastLabels).toContain('');

  const westLabels = westSeries.map(s => {
    const sIndex = transformedSeries.indexOf(s);
    return s.label.formatter({
      value: s.data[0],
      dataIndex: 0,
      seriesIndex: sIndex,
    });
  });
  expect(westLabels).toContain('300');
  expect(westLabels).toContain('');
});

test('Does transformProps transform series correctly should fallback gracefully when stackDimension is stale (not in groupby)', () => {
  const staleFormData: Partial<EchartsTimeseriesFormData> = {
    viz_type: 'my_viz',
    colorScheme: 'bnbColors',
    datasource: '3__table',
    granularity_sqla: 'ds',
    metrics: ['sales', 'profit'],
    groupby: ['dept'],
    stackDimension: 'removed_dimension', // stale: not in groupby
    stack: StackControlsValue.Stack,
    onlyTotal: true,
    showValue: true,
  };

  const staleQueriesData: ChartDataResponseResult[] = [
    createTestQueryData(
      [
        {
          __timestamp: BASE_TIMESTAMP,
          'sales, HR': 10,
          'profit, Sales': 20,
        },
      ],
      {
        colnames: ['__timestamp', 'sales, HR', 'profit, Sales'],
        coltypes: [
          GenericDataType.Temporal,
          GenericDataType.Numeric,
          GenericDataType.Numeric,
        ],
        label_map: {
          'sales, HR': ['sales', 'HR'],
          'profit, Sales': ['profit', 'Sales'],
        },
      },
    ),
  ];

  const chartProps = createTestChartProps({
    formData: staleFormData,
    queriesData: staleQueriesData,
  });

  // Should not throw or mis-index into metrics label as stack
  expect(() => transformProps(chartProps)).not.toThrow();
});

test('Does transformProps transform series correctly should safely handle dimension values matching prototype properties (__proto__, constructor)', () => {
  const protoFormData: Partial<EchartsTimeseriesFormData> = {
    viz_type: 'my_viz',
    colorScheme: 'bnbColors',
    datasource: '3__table',
    granularity_sqla: 'ds',
    metrics: ['sales', 'profit'],
    groupby: ['category', 'region'],
    stackDimension: 'category',
    stack: StackControlsValue.Stack,
    onlyTotal: true,
    showValue: true,
  };

  const protoQueriesData: ChartDataResponseResult[] = [
    createTestQueryData(
      [
        {
          __timestamp: BASE_TIMESTAMP,
          'sales, __proto__, East': 50,
          'profit, constructor, East': 60,
        },
      ],
      {
        colnames: [
          '__timestamp',
          'sales, __proto__, East',
          'profit, constructor, East',
        ],
        coltypes: [
          GenericDataType.Temporal,
          GenericDataType.Numeric,
          GenericDataType.Numeric,
        ],
        label_map: {
          'sales, __proto__, East': ['sales', '__proto__', 'East'],
          'profit, constructor, East': ['profit', 'constructor', 'East'],
        },
      },
    ),
  ];

  const chartProps = createTestChartProps({
    formData: protoFormData,
    queriesData: protoQueriesData,
  });

  const transformedSeries = transformProps(chartProps).echartOptions
    .series as seriesType[];

  expect(transformedSeries).toHaveLength(2);
  const protoSeries = transformedSeries.find(s =>
    s.name?.includes('__proto__'),
  );
  const ctorSeries = transformedSeries.find(s =>
    s.name?.includes('constructor'),
  );

  expect(protoSeries).toBeDefined();
  expect(ctorSeries).toBeDefined();

  expect(protoSeries!.stack).toBe('__proto__');
  expect(ctorSeries!.stack).toBe('constructor');

  const protoLabel = protoSeries!.label.formatter({
    value: protoSeries!.data[0],
    dataIndex: 0,
    seriesIndex: transformedSeries.indexOf(protoSeries!),
  });
  expect(protoLabel).toBe('50');

  const ctorLabel = ctorSeries!.label.formatter({
    value: ctorSeries!.data[0],
    dataIndex: 0,
    seriesIndex: transformedSeries.indexOf(ctorSeries!),
  });
  expect(ctorLabel).toBe('60');
});

const legendSortData: ChartDataResponseResult[] = [
  createTestQueryData(
    createTestData(
      [
        {
          Milton: 40,
          'San Francisco': 1,
          'New York': 2,
          Boston: 1,
        },
        {
          Milton: 20,
          'San Francisco': 3,
          'New York': 4,
          Boston: 1,
        },
        {
          Milton: 60,
          'San Francisco': 5,
          'New York': 8,
          Boston: 6,
        },
        {
          Milton: 10,
          'San Francisco': 2,
          'New York': 7,
          Boston: 2,
        },
      ],
      { intervalMs: 300000000 },
    ),
  ),
];

const getChartProps = (formDataOverrides: Partial<SqlaFormData>) =>
  createTestChartProps({
    formData: { ...formData, ...formDataOverrides },
    queriesData: legendSortData,
  });

test('legend sorting sort legend by data', () => {
  const chartProps = getChartProps({
    legendSort: null,
    sortSeriesType: 'min',
    sortSeriesAscending: true,
  });
  const transformed = transformProps(chartProps);

  expect((transformed.echartOptions.legend as any).data).toEqual([
    'Boston',
    'San Francisco',
    'New York',
    'Milton',
  ]);
});

test('legend sorting sort legend by label ascending', () => {
  const chartProps = getChartProps({
    legendSort: 'asc',
    sortSeriesType: 'min',
    sortSeriesAscending: true,
  });
  const transformed = transformProps(chartProps);

  expect((transformed.echartOptions.legend as any).data).toEqual([
    'Boston',
    'Milton',
    'New York',
    'San Francisco',
  ]);
});

test('legend sorting sort legend by label descending', () => {
  const chartProps = getChartProps({
    legendSort: 'desc',
    sortSeriesType: 'min',
    sortSeriesAscending: true,
  });
  const transformed = transformProps(chartProps);

  expect((transformed.echartOptions.legend as any).data).toEqual([
    'San Francisco',
    'New York',
    'Milton',
    'Boston',
  ]);
});

test('honors an explicit List selection for zoomable top legends even when toolbox space reduces available width', () => {
  const narrowLegendData = [
    createTestQueryData(
      createTestData(
        [
          {
            Alpha: 1,
            Beta: 2,
            Gamma: 3,
          },
        ],
        { intervalMs: 300000000 },
      ),
    ),
  ];
  const chartProps = createTestChartProps({
    width: 190 + TIMESERIES_CONSTANTS.legendTopRightOffset,
    formData: {
      ...formData,
      legendType: LegendType.Plain,
      legendOrientation: LegendOrientation.Top,
      showLegend: true,
      zoomable: true,
    },
    queriesData: narrowLegendData,
  });

  const transformed = transformProps(chartProps);

  expect((transformed.echartOptions.legend as any).type).toBe(LegendType.Plain);
});

test('moves a visible horizontal Plain legend into a custom HTML legend and restores normal plot padding', () => {
  const chartProps = createTestChartProps({
    width: 800,
    height: 400,
    formData: {
      ...formData,
      legendOrientation: LegendOrientation.Top,
      legendType: LegendType.Plain,
      showLegend: true,
      yAxisTitleMargin: 0,
      yAxisTitlePosition: 'Left',
    },
  });

  const transformed = transformProps(chartProps);
  const legend = transformed.echartOptions.legend as {
    show?: boolean;
    type?: LegendType;
  };
  const grid = transformed.echartOptions.grid as GridComponentOption;
  const customLegend = getCustomLegend(transformed);

  expect(legend).toMatchObject({ show: false, type: LegendType.Plain });
  expect(grid).toMatchObject({ top: 20, bottom: 20 });
  expect(customLegend).toMatchObject({
    orientation: LegendOrientation.Top,
    showSelectors: true,
  });
  expect(customLegend?.items.map(item => item.name)).toEqual([
    'San Francisco',
    'New York',
  ]);
  expect(customLegend?.items.every(item => item.interactive)).toBe(true);
  expect(customLegend?.items.every(item => item.selected)).toBe(true);
  expect(customLegend?.items.every(item => Boolean(item.color))).toBe(true);
  expect('contentHeight' in transformed).toBe(false);
});

test('hides legend selector buttons when showSelectorLegend is false', () => {
  const plain = transformProps(
    createTestChartProps({
      formData: {
        ...formData,
        legendOrientation: LegendOrientation.Top,
        legendType: LegendType.Plain,
        showLegend: true,
        showSelectorLegend: false,
      },
    }),
  );
  expect(getCustomLegend(plain)?.showSelectors).toBe(false);

  const scroll = transformProps(
    createTestChartProps({
      formData: {
        ...formData,
        legendOrientation: LegendOrientation.Top,
        legendType: LegendType.Scroll,
        showLegend: true,
        showSelectorLegend: false,
      },
    }),
  );
  expect(
    (scroll.echartOptions.legend as { selector?: false | unknown[] }).selector,
  ).toBe(false);
});

test.each([
  LegendOrientation.Top,
  LegendOrientation.Bottom,
  LegendOrientation.Left,
  LegendOrientation.Right,
])(
  'uses the custom HTML legend for a %s-oriented Plain legend',
  legendOrientation => {
    const transformed = transformProps(
      createTestChartProps({
        formData: {
          ...formData,
          legendOrientation,
          legendType: LegendType.Plain,
          showLegend: true,
        },
      }),
    );

    expect(getCustomLegend(transformed)?.orientation).toBe(legendOrientation);
    expect((transformed.echartOptions.legend as { show?: boolean }).show).toBe(
      false,
    );
  },
);

test.each([[LegendType.Scroll, LegendOrientation.Top]] as const)(
  'keeps %s/%s legends on the native ECharts path',
  (legendType, legendOrientation) => {
    const transformed = transformProps(
      createTestChartProps({
        formData: {
          ...formData,
          legendOrientation,
          legendType,
          showLegend: true,
        },
      }),
    );

    expect(getCustomLegend(transformed)).toBeUndefined();
    expect((transformed.echartOptions.legend as { show?: boolean }).show).toBe(
      true,
    );
  },
);

test('builds interactive items for a Right-oriented custom legend', () => {
  const transformed = transformProps(
    createTestChartProps({
      width: 800,
      height: 400,
      formData: {
        ...formData,
        legendOrientation: LegendOrientation.Right,
        legendType: LegendType.Plain,
        showLegend: true,
      },
    }),
  );

  expect(getCustomLegend(transformed)).toEqual({
    grid: expect.any(Object),
    items: [
      {
        color: expect.any(String),
        icon: expect.any(Object),
        interactive: true,
        name: 'San Francisco',
        selected: true,
      },
      {
        color: expect.any(String),
        icon: expect.any(Object),
        interactive: true,
        name: 'New York',
        selected: true,
      },
    ],
    orientation: LegendOrientation.Right,
    showSelectors: true,
  });
});

test.each([
  [0, 0],
  [100, 40],
  [500, 200],
  [800, 320],
] as const)(
  'getTimeseriesLegendMaxWidth caps legend at 40%% of %ipx chart width',
  (chartWidth, expectedMaxWidth) => {
    expect(getTimeseriesLegendMaxWidth(chartWidth)).toBe(expectedMaxWidth);
  },
);

test('keeps the custom legend absent when a compact chart hides the Plain legend', () => {
  const transformed = transformProps(
    createTestChartProps({
      height: 80,
      formData: {
        ...formData,
        legendOrientation: LegendOrientation.Top,
        legendType: LegendType.Plain,
        showLegend: true,
      },
    }),
  );
  const grid = transformed.echartOptions.grid as GridComponentOption;

  expect(getCustomLegend(transformed)).toBeUndefined();
  expect((transformed.echartOptions.legend as { show?: boolean }).show).toBe(
    false,
  );
  expect(grid).toMatchObject({ top: 12, bottom: 5 });
  expect(80 - Number(grid.top) - Number(grid.bottom)).toBeGreaterThan(0);
});

test.each([
  [10, 9, 0.25, 9, 0],
  [13, 12, 0.25, 12, 0],
  [20, 12, 0.25, 12, 7],
  [30, 12, 1, 12, 17],
  [99, 12, 7, 12, 80],
  [100, 12, 8, 12, 80],
])(
  'keeps the hidden-legend zoomable ECharts grid within a %ipx canvas',
  (height, expectedGridY, expectedGridHeight, expectedTop, expectedBottom) => {
    const getContext = jest
      .spyOn(HTMLCanvasElement.prototype, 'getContext')
      .mockReturnValue({
        measureText: (text: string) => ({ width: text.length * 7 }),
      } as never);
    const transformed = transformProps(
      createTestChartProps({
        height,
        formData: {
          ...formData,
          legendOrientation: LegendOrientation.Top,
          legendType: LegendType.Plain,
          showLegend: true,
          zoomable: true,
        },
      }),
    );
    const chart = init(null, null, {
      height,
      renderer: 'svg',
      ssr: true,
      width: transformed.width,
    });

    try {
      chart.setOption(transformed.echartOptions);
      const gridModel = (
        chart as unknown as {
          getModel: () => {
            getComponent: (component: string) => {
              coordinateSystem: {
                getRect: () => { height: number; y: number };
              };
            };
          };
        }
      )
        .getModel()
        .getComponent('grid');

      expect(getCustomLegend(transformed)).toBeUndefined();
      expect(transformed.echartOptions.grid).toMatchObject({
        bottom: expectedBottom,
        top: expectedTop,
      });
      const gridRect = gridModel.coordinateSystem.getRect();
      expect(gridRect).toMatchObject({
        height: expectedGridHeight,
        y: expectedGridY,
      });
      expect(gridRect.y).toBeGreaterThanOrEqual(0);
      expect(gridRect.y + gridRect.height).toBeLessThanOrEqual(height);
    } finally {
      chart.dispose();
      getContext.mockRestore();
    }
  },
);

test('passes final axis-title grid reservations to the custom legend', () => {
  const transformed = transformProps(
    createTestChartProps({
      height: 300,
      formData: {
        ...formData,
        legendOrientation: LegendOrientation.Top,
        legendType: LegendType.Plain,
        showLegend: true,
        xAxisTitle: 'Time',
        xAxisTitleMargin: 60,
        yAxisTitle: 'Value',
        yAxisTitleMargin: 40,
        yAxisTitlePosition: 'Top',
        zoomable: true,
      },
    }),
  );
  const grid = transformed.echartOptions.grid as GridComponentOption;

  expect(getCustomLegend(transformed)?.grid).toEqual({
    bottom: grid.bottom,
    top: grid.top,
  });
});

test('derives custom legend items from a single-object custom series override', () => {
  const transformed = transformProps(
    createTestChartProps({
      formData: {
        ...formData,
        echartOptions: `{
          series: {
            name: 'San Francisco',
            type: 'line',
            data: [[0, 9]],
            itemStyle: { color: '#123456' }
          }
        }`,
        legendOrientation: LegendOrientation.Top,
        legendType: LegendType.Plain,
        showLegend: true,
      },
    }),
  );

  expect(getCustomLegend(transformed)?.items).toEqual([
    expect.objectContaining({
      color: '#123456',
      name: 'San Francisco',
    }),
    expect.objectContaining({
      color: '#123456',
      name: 'New York',
    }),
  ]);
});

test('recolors only the matching custom legend item for a series array override', () => {
  const getItems = (echartOptions?: string) =>
    getCustomLegend(
      transformProps(
        createTestChartProps({
          formData: {
            ...formData,
            echartOptions,
            legendOrientation: LegendOrientation.Top,
            legendType: LegendType.Plain,
            showLegend: true,
          },
        }),
      ),
    )?.items;
  const [sanFrancisco, newYork] = getItems() ?? [];

  expect(
    getItems(
      "{ series: [{ name: 'San Francisco', itemStyle: { color: '#123456' } }] }",
    ),
  ).toEqual([{ ...sanFrancisco, color: '#123456' }, newYork]);
  expect(newYork.name).toBe('New York');
});

test('keeps a hidden native legend model active for custom legend dispatch actions', () => {
  const transformed = transformProps(
    createTestChartProps({
      formData: {
        ...formData,
        legendOrientation: LegendOrientation.Top,
        legendType: LegendType.Plain,
        showLegend: true,
      },
    }),
  );
  const chart = init(null, null, {
    height: transformed.height,
    renderer: 'svg',
    ssr: true,
    width: transformed.width,
  });

  try {
    chart.setOption(transformed.echartOptions);
    const toggled = jest.fn();
    const inverted = jest.fn();
    const selectedAll = jest.fn();
    chart.on('legendselectchanged', toggled);
    chart.on('legendinverseselect', inverted);
    chart.on('legendselectall', selectedAll);
    chart.dispatchAction({
      name: 'San Francisco',
      type: 'legendToggleSelect',
    });

    expect((transformed.echartOptions.legend as { show?: boolean }).show).toBe(
      false,
    );
    expect(toggled).toHaveBeenCalledWith(
      expect.objectContaining({
        selected: expect.objectContaining({
          'New York': true,
          'San Francisco': false,
        }),
      }),
    );

    chart.dispatchAction({ type: 'legendInverseSelect' });
    expect(inverted).toHaveBeenCalledWith(
      expect.objectContaining({
        selected: expect.objectContaining({
          'New York': false,
          'San Francisco': true,
        }),
      }),
    );

    chart.dispatchAction({ type: 'legendAllSelect' });
    expect(selectedAll).toHaveBeenCalledWith(
      expect.objectContaining({
        selected: expect.objectContaining({
          'New York': true,
          'San Francisco': true,
        }),
      }),
    );
  } finally {
    chart.dispose();
  }
});

test('derives custom legend visuals from the final reordered Forecast series', () => {
  const legendNames = ['Forecast Alpha', 'Forecast Beta'];
  const forecastValues = Object.fromEntries(
    legendNames.flatMap((name, index) => [
      [name, index + 1],
      [`${name}${ForecastSeriesEnum.ForecastLower}`, index],
      [`${name}${ForecastSeriesEnum.ForecastUpper}`, index + 2],
      [`${name}${ForecastSeriesEnum.ForecastTrend}`, index + 1.5],
    ]),
  );
  const transformed = transformProps(
    createTestChartProps({
      formData: {
        ...formData,
        forecastEnabled: true,
        legendOrientation: LegendOrientation.Top,
        legendType: LegendType.Plain,
        showLegend: true,
      },
      queriesData: [
        createTestQueryData(
          createTestData([forecastValues], { intervalMs: 300000000 }),
        ),
      ],
    }),
  );
  const renderedSeries = transformed.echartOptions.series as SeriesOption[];
  const customLegend = getCustomLegend(transformed);

  legendNames.forEach(name => {
    const representative = renderedSeries.find(series => series.name === name);
    const item = customLegend?.items.find(candidate => candidate.name === name);

    expect(representative?.id).toBe(
      `${name}${ForecastSeriesEnum.ForecastLower}`,
    );
    expect(item?.color).toBe(
      (representative as { itemStyle?: { color?: string } } | undefined)
        ?.itemStyle?.color,
    );
  });
});

test('honors user-selected plain legend type for top orientation when space allows (#39540)', () => {
  // Regression test for issue #39540: switching the legend type control from
  // scroll to plain must reach the rendered ECharts config. Horizontal legends
  // were once unconditionally forced to scroll; scroll should be a fallback
  // reserved for legends that do not fit the available space.
  const chartProps = createTestChartProps({
    formData: {
      ...formData,
      legendType: LegendType.Plain,
      legendOrientation: LegendOrientation.Top,
      showLegend: true,
    },
  });

  const { legend } = transformProps(chartProps).echartOptions as {
    legend: { show?: boolean; type?: LegendType };
  };

  expect(legend.show).toBe(false);
  expect(legend.type).toBe(LegendType.Plain);
  expect(getCustomLegend(transformProps(chartProps))).toBeDefined();
});

test('honors user-selected plain legend type for bottom orientation when space allows (#39540)', () => {
  const chartProps = createTestChartProps({
    formData: {
      ...formData,
      legendType: LegendType.Plain,
      legendOrientation: LegendOrientation.Bottom,
      showLegend: true,
    },
  });

  const { legend } = transformProps(chartProps).echartOptions as {
    legend: { show?: boolean; type?: LegendType };
  };

  expect(legend.show).toBe(false);
  expect(legend.type).toBe(LegendType.Plain);
  expect(getCustomLegend(transformProps(chartProps))).toBeDefined();
});

const timeCompareFormData: SqlaFormData = {
  colorScheme: 'bnbColors',
  datasource: '3__table',
  granularity_sqla: 'ds',
  metric: 'sum__num',
  viz_type: 'my_viz',
};

function getPlainTopLegendItems(
  overrides: Parameters<typeof createTestChartProps>[0] = {},
) {
  const transformed = transformProps(
    createTestChartProps({
      ...overrides,
      formData: {
        ...formData,
        legendOrientation: LegendOrientation.Top,
        legendType: LegendType.Plain,
        showLegend: true,
        ...overrides.formData,
      },
    }),
  );
  return getCustomLegend(transformed)?.items ?? [];
}

test('custom legend items describe a line series as a solid line with its symbol', () => {
  const items = getPlainTopLegendItems();

  expect(items.map(item => item.icon)).toEqual([
    {
      shape: 'line',
      lineType: 'solid',
      lineWidth: 2,
      opacity: 1,
      symbol: 'emptyCircle',
      symbolOpacity: 1,
    },
    {
      shape: 'line',
      lineType: 'solid',
      lineWidth: 2,
      opacity: 1,
      symbol: 'emptyCircle',
      symbolOpacity: 1,
    },
  ]);
});

test('custom legend items describe a bar series as a box', () => {
  const items = getPlainTopLegendItems({
    formData: { seriesType: EchartsTimeseriesSeriesType.Bar },
  });

  expect(items.every(item => item.icon.shape === 'box')).toBe(true);
});

test('custom legend items describe a scatter series as its symbol', () => {
  const items = getPlainTopLegendItems({
    formData: { seriesType: EchartsTimeseriesSeriesType.Scatter },
  });

  expect(items.map(item => item.icon)).toEqual([
    { shape: 'symbol', opacity: 1, symbol: 'circle' },
    { shape: 'symbol', opacity: 1, symbol: 'circle' },
  ]);
});

test('custom legend items keep the dash style of a formula annotation line', () => {
  const formula: FormulaAnnotationLayer = {
    name: 'Reporting limit',
    annotationType: AnnotationType.Formula,
    value: '2',
    style: AnnotationStyle.Dashed,
    width: 3,
    show: true,
    showLabel: false,
  };
  const items = getPlainTopLegendItems({
    formData: { annotationLayers: [formula] },
  });
  const annotation = items.find(item => item.name === 'Reporting limit');

  expect(annotation?.icon).toEqual({
    shape: 'line',
    lineType: 'dashed',
    lineWidth: 2,
    opacity: 1,
    symbol: 'emptyCircle',
    symbolOpacity: 1,
  });
});

test('custom legend items carry the dash pattern and symbol of a time-shifted series', () => {
  const transformed = transformProps(
    createTestChartProps({
      formData: {
        ...timeCompareFormData,
        time_compare: ['1 week ago'],
        timeShiftColor: true,
        comparison_type: ComparisonType.Values,
        legendOrientation: LegendOrientation.Top,
        legendType: LegendType.Plain,
        showLegend: true,
      },
      queriesData: [
        createTestQueryData([
          { sum__num: 100, '1 week ago': 80, __timestamp: 599616000000 },
          { sum__num: 150, '1 week ago': 120, __timestamp: 599916000000 },
        ]),
      ],
    }),
  );
  const items = getCustomLegend(transformed)?.items ?? [];
  const shifted = items.find(item => item.name === '1 week ago');

  // Time-shifted series are drawn at 0.7 opacity, and the ECharts legend inherits it.
  expect(shifted?.icon).toEqual({
    shape: 'line',
    lineType: 'dotted',
    lineWidth: 2,
    opacity: 0.7,
    symbol: 'triangle',
    symbolOpacity: 0.7,
  });
});

test.each<[string, SeriesOption | undefined, TimeseriesLegendIcon]>([
  ['no series', undefined, { shape: 'box', opacity: 1 }],
  ['a bar series', { type: 'bar' }, { shape: 'box', opacity: 1 }],
  [
    'a bar series with item opacity',
    { type: 'bar', itemStyle: { opacity: 0.5 } },
    { shape: 'box', opacity: 0.5 },
  ],
  [
    'a line series with line opacity',
    { type: 'line', lineStyle: { opacity: 0.7 } },
    {
      shape: 'line',
      lineType: 'solid',
      lineWidth: 2,
      opacity: 0.7,
      symbol: 'emptyCircle',
      symbolOpacity: 1,
    },
  ],
  [
    'a line series whose line is fully transparent',
    { type: 'line', lineStyle: { opacity: 0 } },
    {
      shape: 'line',
      lineType: 'solid',
      lineWidth: 2,
      opacity: 1,
      symbol: 'emptyCircle',
      symbolOpacity: 1,
    },
  ],
  [
    'a scatter series with item opacity',
    { type: 'scatter', itemStyle: { opacity: 0.3 } },
    { shape: 'symbol', opacity: 0.3, symbol: 'circle' },
  ],
  [
    'a line series with ECharts defaults',
    { type: 'line' },
    {
      shape: 'line',
      lineType: 'solid',
      lineWidth: 2,
      opacity: 1,
      symbol: 'emptyCircle',
      symbolOpacity: 1,
    },
  ],
  [
    'a line series whose symbol is none',
    { type: 'line', symbol: 'none' },
    {
      shape: 'line',
      lineType: 'solid',
      lineWidth: 2,
      opacity: 1,
      symbol: 'circle',
      symbolOpacity: 1,
    },
  ],
  [
    'a line series with a numeric dash and a hidden line',
    { type: 'line', lineStyle: { type: 5, width: 0 } } as SeriesOption,
    {
      shape: 'line',
      lineType: [5],
      lineWidth: 0,
      opacity: 1,
      symbol: 'emptyCircle',
      symbolOpacity: 1,
    },
  ],
  [
    'a line series with a dash array and a thick line',
    { type: 'line', lineStyle: { type: [6, 15], width: 4 } } as SeriesOption,
    {
      shape: 'line',
      lineType: [6, 15],
      lineWidth: 2,
      opacity: 1,
      symbol: 'emptyCircle',
      symbolOpacity: 1,
    },
  ],
  [
    'a line series with an unknown dash style',
    { type: 'line', lineStyle: { type: 'wavy' } } as unknown as SeriesOption,
    {
      shape: 'line',
      lineType: 'solid',
      lineWidth: 2,
      opacity: 1,
      symbol: 'emptyCircle',
      symbolOpacity: 1,
    },
  ],
  [
    'a scatter series with a non-string symbol',
    { type: 'scatter', symbol: 42 } as unknown as SeriesOption,
    { shape: 'symbol', opacity: 1, symbol: 'circle' },
  ],
  [
    'a scatter series with a rect symbol',
    { type: 'scatter', symbol: 'rect' },
    { shape: 'symbol', opacity: 1, symbol: 'rect' },
  ],
])('getLegendSeriesIcon describes %s', (_label, series, expected) => {
  expect(getLegendSeriesIcon(series)).toEqual(expected);
});

test('should apply dashed line style to time comparison series with single metric', () => {
  const queriesDataWithTimeCompare = [
    createTestQueryData([
      { sum__num: 100, '1 week ago': 80, __timestamp: 599616000000 },
      { sum__num: 150, '1 week ago': 120, __timestamp: 599916000000 },
    ]),
  ];

  const chartProps = createTestChartProps({
    formData: {
      ...timeCompareFormData,
      time_compare: ['1 week ago'],
      timeShiftColor: true,
      comparison_type: ComparisonType.Values,
    },
    queriesData: queriesDataWithTimeCompare,
  });

  const transformed = transformProps(chartProps);
  const series = (transformed.echartOptions.series as SeriesOption[]) || [];

  const mainSeries = series.find(s => s.name === 'sum__num') as
    | (SeriesOption & { lineStyle?: { type?: number[] | string } })
    | undefined;
  const comparisonSeries = series.find(s => s.name === '1 week ago') as
    | (SeriesOption & { lineStyle?: { type?: number[] | string } })
    | undefined;

  expect(mainSeries).toBeDefined();
  expect(comparisonSeries).toBeDefined();
  // Main series should not have a dash pattern array
  expect(Array.isArray(mainSeries?.lineStyle?.type)).toBe(false);
  expect(mainSeries?.lineStyle?.type).not.toBe('dotted');
  // Comparison series should have a visible dash pattern
  expect(comparisonSeries?.lineStyle?.type).toBe('dotted');
});

test('should apply dashed line style to time comparison series with metric__offset pattern', () => {
  const queriesDataWithTimeCompare = [
    createTestQueryData([
      {
        sum__num: 100,
        'sum__num__1 week ago': 80,
        __timestamp: 599616000000,
      },
      {
        sum__num: 150,
        'sum__num__1 week ago': 120,
        __timestamp: 599916000000,
      },
    ]),
  ];

  const chartProps = createTestChartProps({
    formData: {
      ...timeCompareFormData,
      time_compare: ['1 week ago'],
      timeShiftColor: true,
      comparison_type: ComparisonType.Values,
    },
    queriesData: queriesDataWithTimeCompare,
  });

  const transformed = transformProps(chartProps);
  const series = (transformed.echartOptions.series as SeriesOption[]) || [];

  const mainSeries = series.find(s => s.name === 'sum__num') as
    | (SeriesOption & { lineStyle?: { type?: number[] | string } })
    | undefined;
  const comparisonSeries = series.find(
    s => s.name === 'sum__num__1 week ago',
  ) as
    | (SeriesOption & { lineStyle?: { type?: number[] | string } })
    | undefined;

  expect(mainSeries).toBeDefined();
  expect(comparisonSeries).toBeDefined();
  // Main series should not have a dash pattern array
  expect(Array.isArray(mainSeries?.lineStyle?.type)).toBe(false);
  // Comparison series should have a visible dash pattern
  expect(comparisonSeries?.lineStyle?.type).toBe('dotted');
});

test.each([
  { formData: {}, expected: false },
  { formData: { connectNulls: false }, expected: false },
  { formData: { connectNulls: true }, expected: true },
  // Stacking fills the points next to a gap with 0, so there's nothing to bridge.
  {
    formData: { connectNulls: true, stack: StackControlsValue.Stack },
    expected: false,
  },
  // With forecasting on, stacking doesn't fill gaps.
  {
    formData: {
      connectNulls: true,
      stack: StackControlsValue.Stack,
      forecastEnabled: true,
    },
    expected: true,
  },
])(
  'sets series connectNulls to $expected for $formData',
  ({ formData: options, expected }) => {
    const { echartOptions } = transformProps(
      createTestChartProps({ formData: options }),
    );

    expect(echartOptions.series).toMatchObject([
      { connectNulls: expected },
      { connectNulls: expected },
    ]);
  },
);

test('should apply connectNulls to time comparison series', () => {
  const queriesDataWithNulls = [
    createTestQueryData([
      { sum__num: 100, '1 week ago': null, __timestamp: 599616000000 },
      { sum__num: 150, '1 week ago': 120, __timestamp: 599916000000 },
      { sum__num: 200, '1 week ago': null, __timestamp: 600216000000 },
    ]),
  ];

  const chartProps = createTestChartProps({
    formData: {
      ...timeCompareFormData,
      time_compare: ['1 week ago'],
      comparison_type: ComparisonType.Values,
    },
    queriesData: queriesDataWithNulls,
  });

  const transformed = transformProps(chartProps);
  const series = (transformed.echartOptions.series as SeriesOption[]) || [];

  const comparisonSeries = series.find(s => s.name === '1 week ago') as
    | (SeriesOption & { connectNulls?: boolean })
    | undefined;

  expect(comparisonSeries).toBeDefined();
  expect(comparisonSeries?.connectNulls).toBe(true);
});

test('should not apply dashed line style for non-Values comparison types', () => {
  const queriesDataWithTimeCompare = [
    createTestQueryData([
      { sum__num: 100, '1 week ago': 80, __timestamp: 599616000000 },
      { sum__num: 150, '1 week ago': 120, __timestamp: 599916000000 },
    ]),
  ];

  const chartProps = createTestChartProps({
    formData: {
      ...timeCompareFormData,
      time_compare: ['1 week ago'],
      comparison_type: ComparisonType.Difference,
    },
    queriesData: queriesDataWithTimeCompare,
  });

  const transformed = transformProps(chartProps);
  const series = (transformed.echartOptions.series as SeriesOption[]) || [];

  const comparisonSeries = series.find(s => s.name === '1 week ago') as
    | (SeriesOption & {
        lineStyle?: { type?: number[] | string };
        connectNulls?: boolean;
      })
    | undefined;

  expect(comparisonSeries).toBeDefined();
  // Non-Values comparison types don't get dashed styling (isDerivedSeries returns false)
  expect(Array.isArray(comparisonSeries?.lineStyle?.type)).toBe(false);
  expect(comparisonSeries?.connectNulls).toBeFalsy();
});

test('EchartsTimeseries AUTO mode should detect single currency and format with $ for USD', () => {
  const chartProps = createTestChartProps({
    formData: {
      ...formData,
      metrics: ['sum__num'],
      currencyFormat: { symbol: 'AUTO', symbolPosition: 'prefix' },
    },
    datasource: {
      currencyCodeColumn: 'currency_code',
      columnFormats: {},
      currencyFormats: {},
      verboseMap: {},
    },
    queriesData: [
      createTestQueryData(
        [
          {
            'San Francisco': 1000,
            __timestamp: 599616000000,
            currency_code: 'USD',
          },
          {
            'San Francisco': 2000,
            __timestamp: 599916000000,
            currency_code: 'USD',
          },
        ],
        { detected_currency: 'USD' },
      ),
    ],
  });

  const transformed = transformProps(chartProps);

  const formatter = getYAxisFormatter(transformed);
  expect(formatter(1000, 0)).toContain('$');
});

test('EchartsTimeseries AUTO mode should use neutral formatting for mixed currencies', () => {
  const chartProps = createTestChartProps({
    formData: {
      ...formData,
      metrics: ['sum__num'],
      currencyFormat: { symbol: 'AUTO', symbolPosition: 'prefix' },
    },
    datasource: {
      currencyCodeColumn: 'currency_code',
      columnFormats: {},
      currencyFormats: {},
      verboseMap: {},
    },
    queriesData: [
      createTestQueryData([
        {
          'San Francisco': 1000,
          __timestamp: 599616000000,
          currency_code: 'USD',
        },
        {
          'San Francisco': 2000,
          __timestamp: 599916000000,
          currency_code: 'EUR',
        },
      ]),
    ],
  });

  const transformed = transformProps(chartProps);

  // With mixed currencies, Y-axis should use neutral formatting
  const formatter = getYAxisFormatter(transformed);
  const formatted = formatter(1000, 0);
  expect(formatted).not.toContain('$');
  expect(formatted).not.toContain('€');
});

test('EchartsTimeseries should preserve static currency format with £ for GBP', () => {
  const chartProps = createTestChartProps({
    formData: {
      ...formData,
      metrics: ['sum__num'],
      currencyFormat: { symbol: 'GBP', symbolPosition: 'prefix' },
    },
    datasource: {
      currencyCodeColumn: 'currency_code',
      columnFormats: {},
      currencyFormats: {},
      verboseMap: {},
    },
    queriesData: [
      createTestQueryData([
        {
          'San Francisco': 1000,
          __timestamp: 599616000000,
          currency_code: 'USD',
        },
        {
          'San Francisco': 2000,
          __timestamp: 599916000000,
          currency_code: 'EUR',
        },
      ]),
    ],
  });

  const transformed = transformProps(chartProps);

  // Static mode should always show £
  const formatter = getYAxisFormatter(transformed);
  expect(formatter(1000, 0)).toContain('£');
});

const baseFormDataHorizontalBar: SqlaFormData = {
  colorScheme: 'bnbColors',
  datasource: '3__table',
  granularity_sqla: '__timestamp',
  metric: 'sum__num',
  groupby: [],
  viz_type: 'echarts_timeseries',
  seriesType: EchartsTimeseriesSeriesType.Bar,
  orientation: OrientationType.Horizontal,
  truncateYAxis: true,
  yAxisBounds: [null, null],
};

test('should set yAxis max to actual data max for horizontal bar charts', () => {
  const queriesData: ChartDataResponseResult[] = [
    createTestQueryData(
      createTestData(
        [{ 'Series A': 15000 }, { 'Series A': 20000 }, { 'Series A': 18000 }],
        { intervalMs: 300000000 },
      ),
    ),
  ];

  const chartProps = createTestChartProps({
    formData: baseFormDataHorizontalBar,
    queriesData,
  });

  const transformedProps = transformProps(chartProps);

  // In horizontal orientation, axes are swapped, so yAxis becomes xAxis
  const xAxisRaw = transformedProps.echartOptions.xAxis as any;
  expect(xAxisRaw.max).toBe(20000); // Should be the actual max value, not rounded
});

test('should set yAxis min and max for diverging horizontal bar charts', () => {
  const queriesData: ChartDataResponseResult[] = [
    createTestQueryData(
      createTestData(
        [{ 'Series A': -21000 }, { 'Series A': 20000 }, { 'Series A': 18000 }],
        { intervalMs: 300000000 },
      ),
    ),
  ];

  const chartProps = createTestChartProps({
    formData: baseFormDataHorizontalBar,
    queriesData,
  });

  const transformedProps = transformProps(chartProps);

  // In horizontal orientation, axes are swapped, so yAxis becomes xAxis
  const xAxisRaw = transformedProps.echartOptions.xAxis as any;
  expect(xAxisRaw.max).toBe(20000); // Should be the actual max value
  expect(xAxisRaw.min).toBe(-21000); // Should be the actual min value for diverging bars
});

test('should not override explicit yAxisBounds for horizontal bar charts', () => {
  const queriesData: ChartDataResponseResult[] = [
    createTestQueryData(
      createTestData(
        [{ 'Series A': 15000 }, { 'Series A': 20000 }, { 'Series A': 18000 }],
        { intervalMs: 300000000 },
      ),
    ),
  ];

  const chartProps = createTestChartProps({
    formData: {
      ...baseFormDataHorizontalBar,
      yAxisBounds: [0, 25000], // Explicit bounds
    },
    queriesData,
  });

  const transformedProps = transformProps(chartProps);

  // In horizontal orientation, axes are swapped, so yAxis becomes xAxis
  const xAxisRaw = transformedProps.echartOptions.xAxis as any;
  expect(xAxisRaw.max).toBe(25000); // Should respect explicit bound
  expect(xAxisRaw.min).toBe(0); // Should respect explicit bound
});

test('should not apply axis bounds calculation when truncateYAxis is false for horizontal bar charts', () => {
  const queriesData: ChartDataResponseResult[] = [
    createTestQueryData(
      createTestData(
        [{ 'Series A': 15000 }, { 'Series A': 20000 }, { 'Series A': 18000 }],
        { intervalMs: 300000000 },
      ),
    ),
  ];

  const chartProps = createTestChartProps({
    formData: {
      ...baseFormDataHorizontalBar,
      truncateYAxis: false,
    },
    queriesData,
  });

  const transformedProps = transformProps(chartProps);

  // In horizontal orientation, axes are swapped, so yAxis becomes xAxis
  const xAxis = transformedProps.echartOptions.xAxis as any;
  // Should not have explicit max set when truncateYAxis is false
  expect(xAxis.max).toBeUndefined();
});

test('should not apply axis bounds calculation when seriesType is not Bar for horizontal charts', () => {
  const queriesData: ChartDataResponseResult[] = [
    createTestQueryData(
      createTestData(
        [{ 'Series A': 15000 }, { 'Series A': 20000 }, { 'Series A': 18000 }],
        { intervalMs: 300000000 },
      ),
    ),
  ];

  const chartProps = createTestChartProps({
    formData: {
      ...baseFormDataHorizontalBar,
      seriesType: EchartsTimeseriesSeriesType.Line,
    },
    queriesData,
  });

  const transformedProps = transformProps(chartProps);

  // In horizontal orientation, axes are swapped, so yAxis becomes xAxis
  const xAxisRaw = transformedProps.echartOptions.xAxis as any;
  // Should not have explicit max set when seriesType is not Bar
  expect(xAxisRaw.max).toBeUndefined();
});

test('should not clip small segments when row-contribution percentages float above 1 in horizontal stacked bar charts', () => {
  // These three shares are individually normalized (each column sums to 1),
  // but due to floating point rounding their sum can land fractionally
  // over 1. See https://github.com/apache/superset/issues/30914
  //
  // The margin above 1 is chosen large enough (~1e-7) that the sum stays
  // above 1 no matter which order the underlying series get summed in
  // (series are sorted by name for stacking, not in the order declared
  // here), unlike a single-ULP overflow which can round differently
  // depending on summation order and make this assertion order-dependent.
  const shareA = 0.42;
  const shareB = 0.38;
  const shareC = 0.2000001;
  expect(shareA + shareB + shareC).toBeGreaterThan(1);

  const queriesData: ChartDataResponseResult[] = [
    createTestQueryData(
      createTestData(
        [{ 'Series A': shareA, 'Series B': shareB, 'Series C': shareC }],
        { intervalMs: 300000000 },
      ),
    ),
  ];

  const chartProps = createTestChartProps({
    formData: {
      ...baseFormDataHorizontalBar,
      contributionMode: ContributionType.Row,
      stack: StackControlsValue.Stack,
    },
    queriesData,
  });

  const transformedProps = transformProps(chartProps);

  // In horizontal orientation, axes are swapped, so yAxis becomes xAxis.
  // The axis max must not be hard-capped at exactly 1, otherwise echarts
  // clips the topmost stacked segment entirely instead of just rendering
  // a negligible sub-pixel overflow.
  const xAxisRaw = transformedProps.echartOptions.xAxis as any;
  expect(xAxisRaw.max).toBeGreaterThanOrEqual(shareA + shareB + shareC);
});

test('keeps the 0-1 axis range for Expand (100% stacked) charts instead of padding to the raw row total', () => {
  // Unlike row-contribution mode, an Expand stack is not pre-normalized in
  // the query result -- these are raw values (summing to 100, not 1) that
  // get divided down to a 0-1 range internally. The un-normalized row total
  // must not be used to pad the axis max, or the chart would only occupy a
  // sliver of the plot.
  const queriesData: ChartDataResponseResult[] = [
    createTestQueryData(
      createTestData([{ 'Series A': 42, 'Series B': 38, 'Series C': 20 }], {
        intervalMs: 300000000,
      }),
    ),
  ];

  const chartProps = createTestChartProps({
    formData: {
      ...baseFormDataHorizontalBar,
      stack: StackControlsValue.Expand,
    },
    queriesData,
  });

  const transformedProps = transformProps(chartProps);

  const xAxisRaw = transformedProps.echartOptions.xAxis as any;
  expect(xAxisRaw.max).toBe(1);
});

test('computes row-contribution axis padding per stack when time_compare splits a row into multiple normalized stacks', () => {
  // With time_compare, each comparison period is normalized and stacked
  // independently (see getTimeCompareStackId), so the current-period
  // columns sum to ~1 in their own stack and the comparison-period columns
  // (suffixed with the offset) sum to ~1 in a separate stack. The combined
  // row total across both stacks is therefore ~2, but the axis max must be
  // computed per stack, not from that combined total, or a 100% bar would
  // only occupy about half the plot.
  const queriesData: ChartDataResponseResult[] = [
    createTestQueryData(
      createTestData(
        [
          {
            'Series A': 0.6,
            'Series B': 0.4,
            'Series A__1 year ago': 0.55,
            'Series B__1 year ago': 0.45,
          },
        ],
        { intervalMs: 300000000 },
      ),
    ),
  ];

  const chartProps = createTestChartProps({
    formData: {
      ...baseFormDataHorizontalBar,
      contributionMode: ContributionType.Row,
      stack: StackControlsValue.Stack,
      time_compare: ['1 year ago'],
    },
    queriesData,
  });

  const transformedProps = transformProps(chartProps);

  const xAxisRaw = transformedProps.echartOptions.xAxis as any;
  expect(xAxisRaw.max).toBeGreaterThanOrEqual(1);
  expect(xAxisRaw.max).toBeLessThan(1.5);
});

test('clamps series values to the yAxis max instead of dropping out-of-range points (#27449)', () => {
  const queriesData: ChartDataResponseResult[] = [
    createTestQueryData(
      createTestData(
        [
          { 'Series A': 1 },
          { 'Series A': 2 },
          { 'Series A': 3 },
          { 'Series A': 4 },
          { 'Series A': 1000 },
          { 'Series A': 4 },
          { 'Series A': 2 },
        ],
        { intervalMs: 300000000 },
      ),
    ),
  ];

  const chartProps = createTestChartProps({
    formData: {
      ...formData,
      groupby: [],
      seriesType: EchartsTimeseriesSeriesType.Line,
      truncateYAxis: true,
      yAxisBounds: [0, 10],
    },
    queriesData,
  });

  const transformedProps = transformProps(chartProps);
  const series = transformedProps.echartOptions.series as SeriesOption[];
  const seriesA = series.find(s => s.name === 'Series A');
  expect(seriesA).toBeDefined();
  const data = seriesA!.data as [number, number][];

  // The point that was 1000 should be present (not dropped) and clamped to
  // the configured yAxis max of 10, rather than disappearing entirely.
  // The source number is kept beside the plotted coordinate so labels and
  // tooltips do not present the bound as the data.
  expect(data).toHaveLength(7);
  expect(Array.isArray(data[0])).toBe(true);
  const clampedPoint = data[4] as unknown as {
    value: [number, number];
    originalValue: number;
  };
  expect(clampedPoint.value[1]).toBe(10);
  expect(clampedPoint.originalValue).toBe(1000);
});

test('clamps series values to the yAxis min when a value falls below it', () => {
  const queriesData: ChartDataResponseResult[] = [
    createTestQueryData(
      createTestData(
        [{ 'Series A': -1000 }, { 'Series A': 2 }, { 'Series A': 3 }],
        { intervalMs: 300000000 },
      ),
    ),
  ];

  const chartProps = createTestChartProps({
    formData: {
      ...formData,
      groupby: [],
      seriesType: EchartsTimeseriesSeriesType.Line,
      truncateYAxis: true,
      yAxisBounds: [0, 10],
    },
    queriesData,
  });

  const transformedProps = transformProps(chartProps);
  const series = transformedProps.echartOptions.series as SeriesOption[];
  const seriesA = series.find(s => s.name === 'Series A');
  expect(seriesA).toBeDefined();
  const data = seriesA!.data as [number, number][];

  expect(data).toHaveLength(3);
  const clampedPoint = data[0] as unknown as {
    value: [number, number];
    originalValue: number;
  };
  expect(clampedPoint.value[1]).toBe(0);
  expect(clampedPoint.originalValue).toBe(-1000);
});

test('clamps series values to the yAxis bounds when colorByPrimaryAxis wraps points in objects (#27449)', () => {
  const queriesData: ChartDataResponseResult[] = [
    createTestQueryData(
      createTestData(
        [{ 'Series A': 1 }, { 'Series A': 1000 }, { 'Series A': 2 }],
        { intervalMs: 300000000 },
      ),
    ),
  ];

  const chartProps = createTestChartProps({
    formData: {
      ...formData,
      groupby: [],
      seriesType: EchartsTimeseriesSeriesType.Line,
      truncateYAxis: true,
      yAxisBounds: [0, 10],
      colorByPrimaryAxis: true,
    },
    queriesData,
  });

  const transformedProps = transformProps(chartProps);
  const series = transformedProps.echartOptions.series as SeriesOption[];
  const seriesA = series.find(s => s.name === 'Series A');
  expect(seriesA).toBeDefined();
  const data = seriesA!.data as { value: [number, number] }[];

  // colorByPrimaryAxis wraps each point as `{ value: [x, y], itemStyle }`
  // rather than a bare tuple; the wrapped value must still be clamped
  // instead of being skipped and left for ECharts to drop.
  expect(data).toHaveLength(3);
  expect(data[1].value[1]).toBe(10);
  expect(
    (data[1] as { value: [number, number]; originalValue?: number })
      .originalValue,
  ).toBe(1000);
});

test('does not clamp a timeseries annotation series to the Y axis bounds (#27449)', () => {
  const timeseries: TimeseriesAnnotationLayer = {
    annotationType: AnnotationType.Timeseries,
    name: 'My Timeseries',
    show: true,
    showLabel: true,
    sourceType: AnnotationSourceType.Line,
    style: AnnotationStyle.Solid,
    titleColumn: '',
    value: 3,
  };
  const annotationData = {
    'My Timeseries': {
      records: [
        { x: 0, y: 11000 },
        { x: 300000000, y: 21000 },
      ],
    },
  };
  const queriesData: ChartDataResponseResult[] = [
    createTestQueryData(
      createTestData([{ 'Series A': 1 }, { 'Series A': 2 }], {
        intervalMs: 300000000,
      }),
      { annotation_data: annotationData },
    ),
  ];

  const chartProps = createTestChartProps({
    formData: {
      ...formData,
      groupby: [],
      seriesType: EchartsTimeseriesSeriesType.Line,
      truncateYAxis: true,
      yAxisBounds: [0, 10],
      annotationLayers: [timeseries],
    },
    annotationData,
    queriesData,
  });

  const transformedProps = transformProps(chartProps);
  const series = transformedProps.echartOptions.series as SeriesOption[];
  const annotationSeries = series.find(s => s.id === 'My Timeseries');
  expect(annotationSeries).toBeDefined();
  const data = annotationSeries!.data as [number, number][];

  // The annotation carries its own configured values (11000, 21000), which
  // are unrelated to the chart's own out-of-range-data problem this PR
  // fixes. They must be left untouched by the Y axis clamp rather than
  // rewritten to the yAxisBounds max of 10.
  expect(data[0][1]).toBe(11000);
  expect(data[1][1]).toBe(21000);
});

test('clamps series values at the correct tuple index for horizontal bar charts (#27449)', () => {
  const queriesData: ChartDataResponseResult[] = [
    createTestQueryData(
      createTestData(
        [{ 'Series A': 15000 }, { 'Series A': 20000 }, { 'Series A': 18000 }],
        { intervalMs: 300000000 },
      ),
    ),
  ];

  const chartProps = createTestChartProps({
    formData: {
      ...baseFormDataHorizontalBar,
      yAxisBounds: [0, 16000],
    },
    queriesData,
  });

  const transformedProps = transformProps(chartProps);
  const series = transformedProps.echartOptions.series as SeriesOption[];
  const seriesA = series.find(s => s.name === 'Series A');
  expect(seriesA).toBeDefined();
  const data = seriesA!.data as [number, number][];

  // In horizontal orientation the value sits at tuple index 0 (the axes are
  // swapped), so the clamp must target that index rather than index 1.
  expect(data).toHaveLength(3);
  const clampedPoint = data[1] as unknown as {
    value: [number, number];
    originalValue: number;
  };
  expect(clampedPoint.value[0]).toBe(16000);
  expect(clampedPoint.originalValue).toBe(20000);
});

const getClampedSeries = (
  formDataOverrides: Partial<SqlaFormData>,
  values: number[],
) => {
  const chartProps = createTestChartProps({
    formData: { ...formData, groupby: [], ...formDataOverrides },
    queriesData: [
      createTestQueryData(
        createTestData(
          values.map(value => ({ 'Series A': value })),
          { intervalMs: 300000000 },
        ),
      ),
    ],
  });
  const { series } = transformProps(chartProps).echartOptions as {
    series: SeriesOption[];
  };
  return series.find(s => s.name === 'Series A') as {
    data: { label?: { distance?: number } }[];
    markPoint?: {
      data: { coord: [number, number]; symbolRotate: number }[];
    };
  };
};

const getClampedMarks = (
  formDataOverrides: Partial<SqlaFormData>,
  values: number[],
) => getClampedSeries(formDataOverrides, values).markPoint?.data;

test.each([
  [EchartsTimeseriesSeriesType.Bar, 'bar'],
  [EchartsTimeseriesSeriesType.Line, 'line'],
  [EchartsTimeseriesSeriesType.Scatter, 'scatter'],
])(
  'marks only the clamped points with an arrow past the bound for %s series',
  seriesType => {
    const marks = getClampedMarks(
      { seriesType, truncateYAxis: true, yAxisBounds: [0, 10] },
      [-1000, 5, 1000],
    );

    expect(marks).toHaveLength(2);
    // Below the min the arrow points down, above the max it points up.
    expect(marks![0].coord[1]).toBe(0);
    expect(marks![0].symbolRotate).toBe(180);
    expect(marks![1].coord[1]).toBe(10);
    expect(marks![1].symbolRotate).toBe(0);
  },
);

test.each([
  [EchartsTimeseriesSeriesType.Line],
  [EchartsTimeseriesSeriesType.Scatter],
])(
  'lifts the value label above the arrow only on min-clamped points for %s series',
  seriesType => {
    const { data } = getClampedSeries(
      {
        seriesType,
        truncateYAxis: true,
        yAxisBounds: [0, 10],
        showValue: true,
      },
      [-1000, 5, 1000],
    );

    expect(data[0].label?.distance).toBeGreaterThan(5);
    expect(data[1].label).toBeUndefined();
    expect(data[2].label).toBeUndefined();
  },
);

test.each([
  ['bar series', { seriesType: EchartsTimeseriesSeriesType.Bar }],
  [
    'hidden value labels',
    { seriesType: EchartsTimeseriesSeriesType.Line, showValue: false },
  ],
])('leaves the value label distance alone for %s', (_, overrides) => {
  const { data } = getClampedSeries(
    {
      truncateYAxis: true,
      yAxisBounds: [0, 10],
      showValue: true,
      ...overrides,
    },
    [-1000, 5, 1000],
  );

  expect(data.map(point => point.label?.distance)).not.toContainEqual(
    expect.any(Number),
  );
});

test('adds no arrow marker when no point is clamped', () => {
  const marks = getClampedMarks(
    {
      seriesType: EchartsTimeseriesSeriesType.Bar,
      truncateYAxis: true,
      yAxisBounds: [0, 10],
    },
    [1, 5, 10],
  );

  expect(marks).toEqual([]);
});

test('points the arrow along the value axis for horizontal bar charts', () => {
  const marks = getClampedMarks(
    { ...baseFormDataHorizontalBar, yAxisBounds: [0, 10] },
    [-1000, 5, 1000],
  );

  expect(marks).toHaveLength(2);
  // The value sits at tuple index 0 in horizontal orientation; below the
  // min the arrow points left, above the max it points right.
  expect(marks![0].coord[0]).toBe(0);
  expect(marks![0].symbolRotate).toBe(90);
  expect(marks![1].coord[0]).toBe(10);
  expect(marks![1].symbolRotate).toBe(-90);
});

const getCategoricalClampedMarks = (
  categories: (number | string)[],
  formDataOverrides: Partial<SqlaFormData> = {},
) => {
  const chartProps = createTestChartProps({
    formData: {
      metrics: ['metric'],
      groupby: [],
      x_axis: 'category',
      xAxisForceCategorical: true,
      seriesType: EchartsTimeseriesSeriesType.Bar,
      truncateYAxis: true,
      yAxisBounds: [0, 10],
      ...formDataOverrides,
    },
    queriesData: [
      createTestQueryData(
        categories.map((category, index) => ({
          category,
          metric: index === categories.length - 1 ? 1000 : 5,
        })),
        {
          colnames: ['category', 'metric'],
          coltypes: [
            typeof categories[0] === 'number'
              ? GenericDataType.Numeric
              : GenericDataType.String,
            GenericDataType.Numeric,
          ],
        },
      ),
    ],
  });
  const { echartOptions } = transformProps(chartProps);
  const [series] = echartOptions.series as {
    markPoint: { data: { coord: (number | string)[] }[] };
  }[];
  return { echartOptions, marks: series.markPoint.data };
};

const countRenderedPaths = (options: EChartsCoreOption) => {
  const chart = init(null, null, {
    height: 400,
    renderer: 'svg',
    ssr: true,
    width: 600,
  });
  try {
    chart.setOption(options);
    return (chart.renderToSVGString().match(/<path/g) ?? []).length;
  } finally {
    chart.dispose();
  }
};

test.each([
  ['vertical', {}, 0],
  ['horizontal', { orientation: OrientationType.Horizontal }, 1],
])(
  'places the arrow on a numeric category by its axis position for %s bars',
  (_, overrides, categoryPos) => {
    const getContext = jest
      .spyOn(HTMLCanvasElement.prototype, 'getContext')
      .mockReturnValue({
        measureText: (text: string) => ({ width: text.length * 7 }),
      } as never);
    try {
      const { echartOptions, marks } = getCategoricalClampedMarks(
        [2024, 2025],
        overrides,
      );

      // ECharts reads a numeric coord on a category axis as the index, so
      // the 2025 bar is category 1 rather than 2025.
      expect(marks).toHaveLength(1);
      expect(marks[0].coord[categoryPos]).toBe(1);

      const [series] = echartOptions.series as { markPoint: object }[];
      const withoutArrows = countRenderedPaths({
        ...echartOptions,
        series: [{ ...series, markPoint: undefined }],
      });
      expect(countRenderedPaths(echartOptions)).toBeGreaterThan(withoutArrows);
    } finally {
      getContext.mockRestore();
    }
  },
);

test.each([
  ['vertical', {}, 0],
  ['horizontal', { orientation: OrientationType.Horizontal }, 1],
])(
  'places the arrow on a string category by its axis position for %s bars',
  (_, overrides, categoryPos) => {
    const { marks } = getCategoricalClampedMarks(['a', 'b', 'c'], overrides);

    expect(marks).toHaveLength(1);
    expect(marks[0].coord[categoryPos]).toBe(2);
  },
);

test('legend is visible on tall charts when enabled by the user', () => {
  const chartProps = createTestChartProps({
    height: 400,
    formData: { showLegend: true },
  });
  const { legend } = transformProps(chartProps).echartOptions as any;

  expect(legend.show).toBe(true);
});

test('legend is hidden on small charts even when enabled by the user', () => {
  const chartProps = createTestChartProps({
    height: 80,
    formData: { showLegend: true },
  });
  const { legend } = transformProps(chartProps).echartOptions as any;

  expect(legend.show).toBe(false);
});

test('y-axis labels remain visible on small charts for scale reference', () => {
  const chartProps = createTestChartProps({ height: 80 });
  const { yAxis } = transformProps(chartProps).echartOptions as any;

  expect(yAxis.axisLabel.show).toBe(true);
});

test('y-axis labels are hidden on micro charts for a sparkline view', () => {
  const chartProps = createTestChartProps({ height: 40 });
  const { yAxis } = transformProps(chartProps).echartOptions as any;

  expect(yAxis.axisLabel.show).toBe(false);
});

test('y-axis tick count scales with chart height', () => {
  const short = transformProps(createTestChartProps({ height: 200 }));
  const tall = transformProps(createTestChartProps({ height: 500 }));
  const shortYAxis = short.echartOptions.yAxis as any;
  const tallYAxis = tall.echartOptions.yAxis as any;

  expect(tallYAxis.splitNumber).toBeGreaterThan(shortYAxis.splitNumber);
});

test('small chart y-axis uses splitNumber=1 to show only boundary labels', () => {
  const chartProps = createTestChartProps({ height: 80 });
  const { yAxis } = transformProps(chartProps).echartOptions as any;

  expect(yAxis.splitNumber).toBe(1);
});

test('zoomable small chart preserves bottom padding for the dataZoom slider', () => {
  const chartProps = createTestChartProps({
    height: 80,
    formData: { zoomable: true },
  });
  const result = transformProps(chartProps);
  const grid = result.echartOptions.grid as any;

  expect(grid.bottom).toBeGreaterThan(5);
});

test('boundary: height at exactly 100px uses full axis behavior', () => {
  const chartProps = createTestChartProps({ height: 100 });
  const { yAxis } = transformProps(chartProps).echartOptions as any;

  expect(yAxis.axisLabel.show).toBe(true);
  expect(yAxis.splitNumber).toBeGreaterThanOrEqual(3);
});

test('boundary: height at 99px triggers small chart behavior', () => {
  const chartProps = createTestChartProps({
    height: 99,
    formData: { showLegend: true },
  });
  const { yAxis, legend } = transformProps(chartProps).echartOptions as any;

  expect(yAxis.splitNumber).toBe(1);
  expect(legend.show).toBe(false);
});

test('boundary: height at exactly 60px shows labels but uses compact axis', () => {
  const chartProps = createTestChartProps({ height: 60 });
  const { yAxis } = transformProps(chartProps).echartOptions as any;

  expect(yAxis.axisLabel.show).toBe(true);
  expect(yAxis.splitNumber).toBe(1);
});

test('boundary: height at 59px triggers micro chart behavior', () => {
  const chartProps = createTestChartProps({ height: 59 });
  const { yAxis } = transformProps(chartProps).echartOptions as any;

  expect(yAxis.axisLabel.show).toBe(false);
});

test('x-axis formatter deduplicates consecutive identical labels for coarse time grains', () => {
  const yearData = [
    { __timestamp: Date.UTC(2003, 0, 1), sales: 100 },
    { __timestamp: Date.UTC(2004, 0, 1), sales: 200 },
    { __timestamp: Date.UTC(2005, 0, 1), sales: 300 },
  ];

  const chartProps = createTestChartProps({
    formData: {
      granularity_sqla: 'ds',
      timeGrainSqla: TimeGranularity.YEAR,
      xAxisTimeFormat: '%Y',
    },
    queriesData: [
      createTestQueryData(yearData, {
        colnames: ['__timestamp', 'sales'],
        coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
      }),
    ],
  });

  const transformedProps = transformProps(chartProps);
  const xAxisResult = transformedProps.echartOptions.xAxis as any;
  const { formatter } = xAxisResult.axisLabel;

  expect(typeof formatter).toBe('function');
  expect(xAxisResult.axisLabel.showMaxLabel).toBe(true);

  const label1 = formatter(Date.UTC(2003, 0, 1));
  const label2 = formatter(Date.UTC(2004, 0, 1));
  const label3 = formatter(Date.UTC(2005, 0, 1));
  const label4 = formatter(Date.UTC(2005, 6, 1));

  expect(label1).toBe('2003');
  expect(label2).toBe('2004');
  expect(label3).toBe('2005');
  expect(label4).toBe('');
});

test('x-axis dedup keeps the forced min label when the endpoints format identically', () => {
  // A May→May range renders "May" at both boundaries. ECharts formats labels in
  // repeated ascending passes; the dedup must reset per pass so the forced min
  // label isn't blanked by the previous pass's (identical) max label.
  const data = [
    { __timestamp: Date.UTC(2003, 4, 1), sales: 100 },
    { __timestamp: Date.UTC(2004, 0, 1), sales: 200 },
    { __timestamp: Date.UTC(2005, 4, 1), sales: 300 },
  ];

  const chartProps = createTestChartProps({
    formData: {
      granularity_sqla: 'ds',
      timeGrainSqla: TimeGranularity.MONTH,
      xAxisTimeFormat: '%b',
    },
    queriesData: [
      createTestQueryData(data, {
        colnames: ['__timestamp', 'sales'],
        coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
      }),
    ],
  });

  const { formatter } = (transformProps(chartProps).echartOptions.xAxis as any)
    .axisLabel;
  const min = Date.UTC(2003, 4, 1);
  const mid = Date.UTC(2004, 0, 1);
  const max = Date.UTC(2005, 4, 1);

  // First pass fills the dedup state, ending on the max label ("May").
  formatter(min);
  formatter(mid);
  formatter(max);

  // Second pass restarts at the min; it must not be blanked by the prior "May".
  expect(formatter(min)).toBe('May');
});

test('x-axis does not force showMaxLabel when no time grain is set', () => {
  const data = [
    { __timestamp: Date.UTC(2003, 0, 6), sales: 100 },
    { __timestamp: Date.UTC(2004, 5, 15), sales: 200 },
    { __timestamp: Date.UTC(2005, 4, 31), sales: 300 },
  ];

  const chartProps = createTestChartProps({
    formData: {
      granularity_sqla: 'ds',
      timeGrainSqla: undefined,
    },
    queriesData: [
      createTestQueryData(data, {
        colnames: ['__timestamp', 'sales'],
        coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
      }),
    ],
  });

  const xAxisResult = transformProps(chartProps).echartOptions.xAxis as any;
  expect(xAxisResult.axisLabel.showMaxLabel).not.toBe(true);
  expect(xAxisResult.axisLabel.showMinLabel).not.toBe(true);
});

test.each([
  [true, AxisType.Category, 0],
  [false, AxisType.Time, 1],
])(
  'with xAxisForceCategorical=%s, uses a %s axis and scans the extent %d times',
  (xAxisForceCategorical, axisType, scans) => {
    const chartProps = createTestChartProps({
      formData: { x_axis: '__timestamp', xAxisForceCategorical },
      queriesData: [
        createTestQueryData([{ __timestamp: BASE_TIMESTAMP, sales: 100 }], {
          colnames: ['__timestamp', 'sales'],
          coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
        }),
      ],
    });
    const getXAxisDomainSpy = jest.spyOn(formatters, 'getXAxisDomain');
    try {
      const { echartOptions } = transformProps(chartProps);
      expect(echartOptions.xAxis).toMatchObject({ type: axisType });
      // Only the time axis uses the result of scanning every row.
      expect(getXAxisDomainSpy).toHaveBeenCalledTimes(scans);
    } finally {
      getXAxisDomainSpy.mockRestore();
    }
  },
);

test('floors a forced boundary beyond the chart data extent', () => {
  const min = Date.UTC(2004, 0, 1);
  const max = Date.UTC(2008, 0, 1);
  const chartProps = createTestChartProps({
    formData: {
      granularity_sqla: 'ds',
      timeGrainSqla: TimeGranularity.DAY,
      xAxisTimeFormat: '%Y.%L',
    },
    queriesData: [
      createTestQueryData(
        [min, max].map(__timestamp => ({ __timestamp, sales: 100 })),
        {
          colnames: ['__timestamp', 'sales'],
          coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
        },
      ),
    ],
  });
  const xAxis = transformProps(chartProps).echartOptions.xAxis as {
    axisLabel: {
      formatter: ReturnType<typeof formatters.createSpacedXAxisFormatter>;
    };
  };
  const { formatter } = xAxis.axisLabel;
  // The renderer supplies the padded extent, and %L exposes any milliseconds
  // that reach the separate boundary formatter.
  const paddedMax = Date.UTC(2009, 0, 1) + 943;
  formatter.getAxisLayout = () => ({
    domainMin: min,
    domainMax: paddedMax,
    plotWidthPx: 800,
    minLabelValue: min,
    maxLabelValue: paddedMax,
  });

  expect(formatter(min)).toBe('2004.000');
  expect(formatter(paddedMax)).toBe('2009.000');
});

test('x-axis forces showMinLabel for time grains so the beginning date stays visible', () => {
  // When the first data point is not on a coarse boundary (e.g. a mid-year
  // month), ECharts places its first label on the next "nice" tick and leaves
  // the axis-min date unlabeled. showMinLabel forces the beginning date to
  // render, symmetric to showMaxLabel on the trailing edge.
  const monthData = [
    { __timestamp: Date.UTC(2003, 4, 1), sales: 100 },
    { __timestamp: Date.UTC(2003, 5, 1), sales: 200 },
    { __timestamp: Date.UTC(2003, 6, 1), sales: 300 },
  ];

  const chartProps = createTestChartProps({
    formData: {
      granularity_sqla: 'ds',
      timeGrainSqla: TimeGranularity.MONTH,
      xAxisTimeFormat: 'smart_date',
    },
    queriesData: [
      createTestQueryData(monthData, {
        colnames: ['__timestamp', 'sales'],
        coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
      }),
    ],
  });

  const xAxisResult = transformProps(chartProps).echartOptions.xAxis as any;
  expect(xAxisResult.axisLabel.showMinLabel).toBe(true);
});

test('formats numeric x values with a shared number formatter', () => {
  // Epoch-looking values still use numeric formatting when typed Numeric.
  const ts1 = 1745784000000;
  const ts2 = 1745870400000;
  const formatId = 'timeseries-test-number-format';
  const chartProps = createTestChartProps({
    formData: {
      metrics: ['metric'],
      granularity_sqla: 'ds',
      x_axis: '__timestamp',
      xAxisNumberFormat: formatId,
    },
    queriesData: [
      createTestQueryData(
        [
          { __timestamp: ts1, metric: 10 },
          { __timestamp: ts2, metric: 20 },
        ],
        {
          colnames: ['__timestamp', 'metric'],
          coltypes: [GenericDataType.Numeric, GenericDataType.Numeric],
        },
      ),
    ],
  });

  // Freeze the shared instance to catch any attempt to assign its ID.
  const formatter = Object.freeze(
    new NumberFormatter({
      id: formatId,
      formatFunc: value => `value ${value}`,
    }),
  );
  const registry = getNumberFormatterRegistry();
  registry.registerValue(formatId, formatter);
  try {
    const { echartOptions } = transformProps(chartProps);
    const xAxis = echartOptions.xAxis as {
      type: AxisType;
      axisLabel: { formatter: (value: number) => string };
    };
    expect(xAxis.type).toBe(AxisType.Value);
    expect(xAxis.axisLabel.formatter(ts1)).toBe(`value ${ts1}`);
  } finally {
    registry.remove(formatId);
  }
});

test('xAxisForceCategorical forces Category axis regardless of Numeric coltype', () => {
  const ts1 = 1745784000000;
  const ts2 = 1745870400000;
  const chartProps = createTestChartProps({
    formData: {
      metrics: ['metric'],
      granularity_sqla: 'ds',
      x_axis: '__timestamp',
      xAxisForceCategorical: true,
    },
    queriesData: [
      createTestQueryData(
        [
          { __timestamp: ts1, metric: 10 },
          { __timestamp: ts2, metric: 20 },
        ],
        {
          colnames: ['__timestamp', 'metric'],
          coltypes: [GenericDataType.Numeric, GenericDataType.Numeric],
        },
      ),
    ],
  });

  const { echartOptions } = transformProps(chartProps);
  const xAxis = echartOptions.xAxis as {
    triggerEvent?: boolean;
    type: string;
  };

  expect(xAxis.type).toBe(AxisType.Category);
  expect(xAxis.triggerEvent).toBe(true);
});

test('temporal x-axis enables trigger events when no dimensions are set', () => {
  const ts1 = 1745784000000;
  const ts2 = 1745870400000;
  const chartProps = createTestChartProps({
    formData: {
      metrics: ['metric'],
      granularity_sqla: 'ds',
      x_axis: '__timestamp',
    },
    queriesData: [
      createTestQueryData(
        [
          { __timestamp: ts1, metric: 10 },
          { __timestamp: ts2, metric: 20 },
        ],
        {
          colnames: ['__timestamp', 'metric'],
          coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
        },
      ),
    ],
  });

  const { echartOptions } = transformProps(chartProps);
  const xAxis = echartOptions.xAxis as {
    triggerEvent?: boolean;
    type: string;
  };

  expect(xAxis.type).toBe(AxisType.Time);
  expect(xAxis.triggerEvent).toBe(true);
});

test('categorical x-axis enables trigger events when dimensions are set', () => {
  const chartProps = createTestChartProps({
    formData: {
      metrics: ['metric'],
      groupby: ['status'],
      x_axis: 'category_column',
    },
    queriesData: [
      createTestQueryData(
        [
          { category_column: 'Product A', 'metric, RESOLVED': 10 },
          { category_column: 'Product B', 'metric, RESOLVED': 20 },
        ],
        {
          colnames: ['category_column', 'metric, RESOLVED'],
          coltypes: [GenericDataType.String, GenericDataType.Numeric],
        },
      ),
    ],
  });

  const { echartOptions } = transformProps(chartProps);
  const xAxis = echartOptions.xAxis as {
    triggerEvent?: boolean;
    type: string;
  };

  expect(xAxis.type).toBe(AxisType.Category);
  expect(xAxis.triggerEvent).toBe(true);
});

test('temporal x coltype forced categorical yields a Category axis with date labels', () => {
  // Issue #28204: with a temporal x-axis (e.g. weekly grain) the default Time
  // scale places ticks at "nice" intervals that don't line up with the buckets.
  // Forcing categorical maps each bucket to a discrete, tick-aligned category
  // while still formatting the labels as dates rather than raw timestamps.
  const ts1 = 1745784000000;
  const ts2 = 1745870400000;
  const chartProps = createTestChartProps({
    formData: {
      metrics: ['metric'],
      granularity_sqla: 'ds',
      x_axis: '__timestamp',
      xAxisForceCategorical: true,
    },
    queriesData: [
      createTestQueryData(
        [
          { __timestamp: ts1, metric: 10 },
          { __timestamp: ts2, metric: 20 },
        ],
        {
          colnames: ['__timestamp', 'metric'],
          coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
        },
      ),
    ],
  });

  const { echartOptions } = transformProps(chartProps);
  const xAxis = echartOptions.xAxis as {
    type: string;
    axisLabel: { formatter: (v: Date) => string };
  };

  expect(xAxis.type).toBe(AxisType.Category);
  const label = xAxis.axisLabel.formatter(new Date(ts1));
  expect(typeof label).toBe('string');
  expect(label).not.toMatch(/NaN/);
  expect(label).not.toBe(String(ts1));
});

test('temporal x coltype wires the time formatter and Time axis', () => {
  // Regression guard: the happy path for time-series charts. Ensures that
  // Temporal coltype keeps routing through the TimeFormatter so a refactor
  // does not accidentally drop Date handling (the feared regression that
  // sparked this investigation).
  const ts1 = 1745784000000;
  const ts2 = 1745870400000;
  const chartProps = createTestChartProps({
    formData: {
      metrics: ['metric'],
      granularity_sqla: 'ds',
      x_axis: '__timestamp',
    },
    queriesData: [
      createTestQueryData(
        [
          { __timestamp: ts1, metric: 10 },
          { __timestamp: ts2, metric: 20 },
        ],
        {
          colnames: ['__timestamp', 'metric'],
          coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
        },
      ),
    ],
  });

  const { echartOptions } = transformProps(chartProps);
  const xAxis = echartOptions.xAxis as {
    type: string;
    axisLabel: { formatter: (v: Date) => string };
  };

  expect(xAxis.type).toBe(AxisType.Time);
  const label = xAxis.axisLabel.formatter(new Date(ts1));
  expect(typeof label).toBe('string');
  expect(label).not.toMatch(/NaN/);
  expect(label).not.toBe(String(ts1));
});

test('should assign distinct dash patterns for multiple time offsets consistently', () => {
  const queriesDataWithMultipleOffsets = [
    createTestQueryData([
      {
        sum__num: 100,
        '1 year ago': 80,
        '2 years ago': 60,
        __timestamp: 599616000000,
      },
      {
        sum__num: 150,
        '1 year ago': 120,
        '2 years ago': 90,
        __timestamp: 599916000000,
      },
    ]),
  ];

  const chartProps = createTestChartProps({
    formData: {
      ...timeCompareFormData,
      time_compare: ['1 year ago', '2 years ago'],
      comparison_type: ComparisonType.Values,
      timeShiftColor: true,
    },
    queriesData: queriesDataWithMultipleOffsets,
  });

  const transformed = transformProps(chartProps);
  const series = (transformed.echartOptions.series as SeriesOption[]) || [];

  const series1 = series.find(s => s.name === '1 year ago') as any;
  const series2 = series.find(s => s.name === '2 years ago') as any;

  expect(series1).toBeDefined();
  expect(series2).toBeDefined();

  const pattern1 = series1.lineStyle?.type;
  const symbol1 = series1.symbol;
  const pattern2 = series2.lineStyle?.type;
  const symbol2 = series2.symbol;

  // must be different patterns
  expect(pattern1).not.toEqual(pattern2);

  // must be different patterns
  expect(symbol1).not.toEqual(symbol2);
});

test('Tooltip with long labels should use axisValue for tooltip when available (richTooltip)', () => {
  const longLabelData: ChartDataResponseResult[] = [
    createTestQueryData([
      {
        'This is a very long category name that would normally be truncated': 100,
        __timestamp: 599616000000,
      },
      {
        'Another extremely long category name for testing purposes': 200,
        __timestamp: 599916000000,
      },
    ]),
  ];

  const chartProps = createTestChartProps({
    formData: {
      richTooltip: true,
    },
    queriesData: longLabelData,
  });

  const transformedProps = transformProps(chartProps);

  // Get the tooltip formatter function
  const tooltipFormatter = (transformedProps.echartOptions as any).tooltip
    .formatter;

  // Simulate params from ECharts with axisValue containing full label
  // Use distinct values for axisValue and seriesName to verify axisValue is used
  const mockParams = [
    {
      axisValue:
        'This is a very long category name that would normally be truncated',
      value: [599616000000, 100],
      seriesName: 'Some Series Name',
    },
  ];

  // Call the formatter and check it uses the full label from axisValue
  const result = tooltipFormatter(mockParams);
  expect(result).toContain(
    'This is a very long category name that would normally be truncated',
  );
});

test('Tooltip with long labels should fallback to value when axisValue is not available', () => {
  const chartProps = createTestChartProps({
    formData: {
      richTooltip: true,
    },
  });

  const transformedProps = transformProps(chartProps);

  const tooltipFormatter = (transformedProps.echartOptions as any).tooltip
    .formatter;

  // Simulate params without axisValue
  const mockParams = [
    {
      value: [599616000000, 1],
      seriesName: 'San Francisco',
    },
  ];

  // Should fall back to the x-value (value[xIndex]) and render it in the title
  const result = tooltipFormatter(mockParams);
  expect(typeof result).toBe('string');
  expect(result).toContain('599616000000');
});

test('Tooltip with long labels should handle item tooltips correctly', () => {
  const chartProps = createTestChartProps({
    formData: {
      richTooltip: false,
    },
  });

  const transformedProps = transformProps(chartProps);

  const tooltipFormatter = (transformedProps.echartOptions as any).tooltip
    .formatter;

  // For item tooltips, params is a single object
  const mockParams = {
    value: [599616000000, 1],
    seriesName: 'San Francisco',
  };

  // The item-tooltip x-value (value[xIndex]) should appear in the title
  const result = tooltipFormatter(mockParams);
  expect(typeof result).toBe('string');
  expect(result).toContain('599616000000');
});

test('tooltip time grain wiring: dashboard-level extraFormData time grain overrides the chart-level grain in the tooltip', () => {
  const ts = Date.UTC(2021, 0, 7);
  const chartProps = createTestChartProps({
    formData: {
      granularity_sqla: 'ds',
      richTooltip: false,
      // The chart itself is configured with a Day grain...
      timeGrainSqla: TimeGranularity.DAY,
      // ...but a dashboard-level filter/override resolves to Month.
      extraFormData: { time_grain_sqla: TimeGranularity.MONTH },
    },
    queriesData: [
      createTestQueryData([{ __timestamp: ts, sales: 100 }], {
        colnames: ['__timestamp', 'sales'],
        coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
      }),
    ],
  });

  const transformedProps = transformProps(chartProps);
  expect(transformedProps.resolvedTimeGrain).toBe(TimeGranularity.MONTH);
  const tooltipFormatter = (
    transformedProps.echartOptions as unknown as TooltipFormatterOptions
  ).tooltip.formatter;

  const result = tooltipFormatter({
    value: [ts, 100],
    seriesName: 'sales',
  });

  // Month grain (the dashboard override) should win, so the tooltip title
  // reads "Jan 2021" rather than the Day-grain "2021-01-07".
  expect(result).toContain('Jan');
  expect(result).toContain('2021');
  expect(result).not.toContain('2021-01-07');
});

test('tooltip time grain wiring: chart-level time grain drives the tooltip when there is no dashboard override', () => {
  const ts = Date.UTC(2021, 0, 7);
  const chartProps = createTestChartProps({
    formData: {
      granularity_sqla: 'ds',
      richTooltip: false,
      timeGrainSqla: TimeGranularity.YEAR,
    },
    queriesData: [
      createTestQueryData([{ __timestamp: ts, sales: 100 }], {
        colnames: ['__timestamp', 'sales'],
        coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
      }),
    ],
  });

  const transformedProps = transformProps(chartProps);
  expect(transformedProps.resolvedTimeGrain).toBe(TimeGranularity.YEAR);
  const tooltipFormatter = (
    transformedProps.echartOptions as unknown as TooltipFormatterOptions
  ).tooltip.formatter;

  const result = tooltipFormatter({
    value: [ts, 100],
    seriesName: 'sales',
  });

  expect(result).toContain('2021');
  expect(result).not.toContain('2021-01-07');
});

test('rebases each series to its percent change when the flag is enabled', () => {
  const chartProps = createTestChartProps({
    formData: {
      ...formData,
      rebasePercentChange: true,
    } as unknown as Partial<EchartsTimeseriesFormData>,
  });
  const transformed = transformProps(chartProps);

  // SF: 1 -> 3 rebases to 0 -> 2; NY: 2 -> 4 rebases to 0 -> 1
  expect(transformed.echartOptions).toEqual(
    expect.objectContaining({
      series: expect.arrayContaining([
        expect.objectContaining({
          name: 'San Francisco',
          data: [
            [BASE_TIMESTAMP, 0],
            [BASE_TIMESTAMP + 300000000, 2],
          ],
        }),
        expect.objectContaining({
          name: 'New York',
          data: [
            [BASE_TIMESTAMP, 0],
            [BASE_TIMESTAMP + 300000000, 1],
          ],
        }),
      ]),
    }),
  );

  // percent-change view forces a percent axis format
  expect(getYAxisFormatter(transformed)(1, 0)).toContain('%');
});

test('honors the snake_case flag the compare-chart migration stores in params', () => {
  // MigrateCompareChart writes `rebase_percent_change` into slice params;
  // ChartProps camelizes stored form data before transformProps reads it, so
  // this exercises the full migrated-chart path rather than the camelized
  // key the test helper injects directly.
  const chartProps = new ChartProps({
    formData: {
      datasource: '3__table',
      viz_type: 'echarts_timeseries_line',
      granularity_sqla: 'ds',
      rebase_percent_change: true,
    },
    width: 800,
    height: 600,
    queriesData,
    theme: supersetTheme,
    datasource: {},
  }) as unknown as EchartsTimeseriesChartProps;
  const { echartOptions } = transformProps(chartProps);

  const { series } = echartOptions as unknown as { series: SeriesOption[] };
  const sanFrancisco = series.find(s => s.name === 'San Francisco');
  expect(sanFrancisco?.data).toEqual([
    [BASE_TIMESTAMP, 0],
    [BASE_TIMESTAMP + 300000000, 2],
  ]);
});
const longSeriesName = 'prod-us-east-1-service-checkout-latency-p99';
const color = '#1f77b4';

const buildTruncationTooltip = (
  tooltipTruncation?: TooltipTruncationMode,
  xValue: string | number = 599616000000,
) => {
  const chartProps = new ChartProps({
    formData: {
      colorScheme: 'bnbColors',
      datasource: '3__table',
      granularity_sqla: 'ds',
      metric: 'sum__num',
      groupby: ['foo'],
      viz_type: 'my_viz',
      ...(tooltipTruncation ? { tooltipTruncation } : {}),
    } as SqlaFormData,
    width: 800,
    height: 600,
    queriesData: [
      {
        data: [
          { [longSeriesName]: 1, __timestamp: 599616000000 },
          { [longSeriesName]: 3, __timestamp: 599916000000 },
        ],
      },
    ],
    theme: supersetTheme,
  });
  const { echartOptions } = transformProps(
    chartProps as EchartsTimeseriesChartProps,
  );
  const { formatter } = echartOptions.tooltip as {
    formatter: (params: unknown) => string;
  };
  return formatter([
    {
      seriesId: longSeriesName,
      seriesName: longSeriesName,
      value: [xValue, 1],
      color,
    },
  ]);
};

test('EchartsTimeseries tooltip truncation applies the CSS cap and keeps full text by default', () => {
  const html = buildTruncationTooltip();
  expect(html).toContain(longSeriesName);
  // sanitizeHtml normalizes spacing inside style attributes, so compare with
  // whitespace stripped rather than hard-coding one version's formatting.
  expect(html.replace(/\s/g, '')).toContain('max-width:300px');
});

test('EchartsTimeseries tooltip truncation removes the cap and keeps full text when off', () => {
  const html = buildTruncationTooltip('off');
  expect(html).not.toContain('max-width');
  expect(html).toContain(longSeriesName);
});

test('EchartsTimeseries tooltip truncation drops the shared prefix when truncating from the start', () => {
  const html = buildTruncationTooltip('start');
  expect(html).not.toContain('prod-us-east');
  expect(html).toContain('latency-p99');
  expect(html.replace(/\s/g, '')).toContain('white-space:nowrap');
});

test('EchartsTimeseries tooltip truncation keeps both ends when truncating the middle', () => {
  const html = buildTruncationTooltip('middle');
  expect(html).toContain('prod-us-east-1-servi…heckout-latency-p99');
  expect(html).not.toContain(longSeriesName);
});

test('EchartsTimeseries tooltip truncation keeps the series color marker in every mode', () => {
  (['off', 'end', 'start', 'middle'] as const).forEach(mode => {
    expect(buildTruncationTooltip(mode).replace(/\s/g, '')).toContain(
      'style="color:#1f77b4;',
    );
  });
});

test('EchartsTimeseries tooltip truncation truncates a long non-temporal x-axis title', () => {
  const longCategory = 'prod-us-east-1-service-checkout-cohort-2026';
  const html = buildTruncationTooltip('start', longCategory);
  expect(html).not.toContain(longCategory);
  expect(html).toContain('cohort-2026');
});

test('EchartsTimeseries tooltip truncation leaves a long title alone in the default mode', () => {
  const longCategory = 'prod-us-east-1-service-checkout-cohort-2026';
  expect(buildTruncationTooltip(undefined, longCategory)).toContain(
    longCategory,
  );
});

// 13 Monday-aligned weekly buckets, the shape produced by a dataset that is
// pre-aggregated to weeks.
const WEEK_MS = 7 * 24 * 3600 * 1000;
const MONDAYS = Array.from(
  { length: 13 },
  (_, i) => Date.UTC(2026, 3, 6) + i * WEEK_MS,
);

const weeklyChartProps = (
  formDataOverrides: Partial<EchartsTimeseriesFormData> = {},
  annotationData?: AnnotationData,
) =>
  createTestChartProps({
    annotationData,
    formData: {
      granularity_sqla: 'ds',
      timeGrainSqla: TimeGranularity.WEEK_STARTING_MONDAY,
      xAxisTimeFormat: '%m-%d',
      ...formDataOverrides,
    },
    queriesData: [
      createTestQueryData(
        MONDAYS.map((__timestamp, i) => ({ __timestamp, sales: 100 + i })),
        {
          colnames: ['__timestamp', 'sales'],
          coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
          // transformProps reads annotations off the query, not chartProps.
          ...(annotationData && { annotation_data: annotationData }),
        },
      ),
    ],
  });

test('weekly x-axis tick alignment pins ticks, labels and gridlines to the weekly buckets', () => {
  const { xAxis } = transformProps(weeklyChartProps()).echartOptions as any;

  expect(xAxis.type).toBe(AxisType.Time);
  expect(xAxis.axisLabel.customValues).toEqual(MONDAYS);
  // Gridlines follow axisTick.customValues, so splitLine needs no own copy.
  expect(xAxis.axisTick.customValues).toEqual(MONDAYS);
  expect(xAxis.splitLine).toBeUndefined();
});

const manyMondaysChartProps = (overrides: Record<string, unknown> = {}) => {
  const manyMondays = Array.from(
    { length: 261 },
    (_, i) => Date.UTC(2021, 0, 4) + i * WEEK_MS,
  );
  return {
    manyMondays,
    chartProps: createTestChartProps({
      formData: {
        granularity_sqla: 'ds',
        timeGrainSqla: TimeGranularity.WEEK_STARTING_MONDAY,
        xAxisTimeFormat: '%m-%d',
        ...overrides,
      },
      queriesData: [
        createTestQueryData(
          manyMondays.map((__timestamp, i) => ({
            __timestamp,
            sales: 100 + i,
          })),
          {
            colnames: ['__timestamp', 'sales'],
            coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
          },
        ),
      ],
    }),
  };
};

test('weekly x-axis tick alignment caps both axisTick and axisLabel customValues on a non-zoomable axis', () => {
  // customValues never recomputes, so on a non-zoomable axis (no dataZoom
  // to reach hidden buckets) axisLabel is capped to the same subset as
  // axisTick: a label surviving hideOverlap thinning then always lands on
  // a real tick and gridline rather than a capped-away bucket.
  const { manyMondays, chartProps } = manyMondaysChartProps();
  const { xAxis, toolbox } = transformProps(chartProps).echartOptions as any;

  expect(xAxis.axisTick.customValues.length).toBeLessThan(manyMondays.length);
  expect(xAxis.axisLabel.customValues).toEqual(xAxis.axisTick.customValues);
  // a hidden toolbox would still filter series data through its dataZoom
  expect(toolbox).toBeUndefined();
});

test('weekly x-axis tick alignment keeps the full bucket set for axisLabel on a zoomable axis', () => {
  // A capped, uncapped label set would freeze the visible labels to the
  // pre-zoom subset since customValues never recomputes on dataZoom, so a
  // zoomable axis keeps the full set for axisLabel and lets hideOverlap
  // thin it dynamically; only axisTick (no such thinning) stays capped.
  const { manyMondays, chartProps } = manyMondaysChartProps({
    zoomable: true,
  });
  const { xAxis } = transformProps(chartProps).echartOptions as any;

  expect(xAxis.axisTick.customValues.length).toBeLessThan(manyMondays.length);
  expect(xAxis.axisLabel.customValues).toEqual(manyMondays);
});

test('weekly x-axis tick alignment keeps the showMaxLabel override at 0° rotation on pinned axes', () => {
  // hideOverlap stays on for pinned ticks (they label every bucket), but
  // showMaxLabel still shields the boundary label's immediate neighbour
  // so the last bucket isn't silently dropped (#39899).
  const { xAxis } = transformProps(weeklyChartProps()).echartOptions as any;

  expect(xAxis.axisLabel.showMaxLabel).toBe(true);
  expect(xAxis.axisLabel.hideOverlap).toBe(true);
});

test('weekly x-axis tick alignment pins ticks when the bucket column holds ISO date strings', () => {
  // A dataset can arrive with __timestamp serialized as an ISO string
  // rather than a Date/epoch-ms value.
  const chartProps = createTestChartProps({
    formData: {
      granularity_sqla: 'ds',
      timeGrainSqla: TimeGranularity.WEEK_STARTING_MONDAY,
    },
    queriesData: [
      createTestQueryData(
        MONDAYS.map((__timestamp, i) => ({
          __timestamp: new Date(__timestamp).toISOString(),
          sales: 100 + i,
        })),
        {
          colnames: ['__timestamp', 'sales'],
          coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
        },
      ),
    ],
  });
  const { xAxis } = transformProps(chartProps).echartOptions as any;

  expect(xAxis.axisLabel.customValues).toEqual(MONDAYS);
});

test('weekly x-axis tick alignment keeps label thinning on when the labels are rotated', () => {
  // Rotation normally turns hideOverlap off, but pinned ticks put a label on
  // every bucket, so without thinning a multi-year range draws hundreds.
  const { xAxis } = transformProps(weeklyChartProps({ xAxisLabelRotation: 45 }))
    .echartOptions as any;

  expect(xAxis.axisLabel.customValues).toEqual(MONDAYS);
  expect(xAxis.axisLabel.hideOverlap).toBe(true);
});

test('weekly x-axis tick alignment leaves rotation thinning alone when the ticks are not pinned', () => {
  const { xAxis } = transformProps(
    weeklyChartProps({
      timeGrainSqla: TimeGranularity.MONTH,
      xAxisLabelRotation: 45,
    }),
  ).echartOptions as any;

  expect(xAxis.axisLabel.customValues).toBeUndefined();
  expect(xAxis.axisLabel.hideOverlap).toBe(false);
});

const timeseriesLayer = (show: boolean) =>
  ({
    name: 'my annotation',
    annotationType: AnnotationType.Timeseries,
    sourceType: AnnotationSourceType.Line,
    style: AnnotationStyle.Solid,
    show,
    value: 1,
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
  }) as any;

// The annotation's own timestamps run a year past the last bucket.
const annotationRecords = {
  'my annotation': {
    records: [
      { ds: MONDAYS[0], y: 1 },
      { ds: MONDAYS[12] + 52 * WEEK_MS, y: 2 },
    ],
  },
};

test('weekly x-axis tick alignment does not pin ticks when a timeseries annotation widens the axis', () => {
  // A Time axis takes no min/max, so it stretches to cover the annotation
  // while ECharts clips pinned ticks to the extent — that span would be bare.
  const { xAxis } = transformProps(
    weeklyChartProps(
      { annotationLayers: [timeseriesLayer(true)] },
      annotationRecords,
    ),
  ).echartOptions as any;

  expect(xAxis.axisLabel.customValues).toBeUndefined();
  expect(xAxis.axisTick?.customValues).toBeUndefined();
});

test('weekly x-axis tick alignment still pins ticks for a hidden timeseries annotation', () => {
  const { xAxis } = transformProps(
    weeklyChartProps(
      { annotationLayers: [timeseriesLayer(false)] },
      annotationRecords,
    ),
  ).echartOptions as any;

  expect(xAxis.axisLabel.customValues).toEqual(MONDAYS);
});

test.each([
  TimeGranularity.WEEK,
  TimeGranularity.WEEK_STARTING_SUNDAY,
  TimeGranularity.WEEK_STARTING_MONDAY,
  TimeGranularity.WEEK_ENDING_SATURDAY,
  TimeGranularity.WEEK_ENDING_SUNDAY,
])('weekly x-axis tick alignment applies to the %s grain', grain => {
  const { xAxis } = transformProps(weeklyChartProps({ timeGrainSqla: grain }))
    .echartOptions as any;

  expect(xAxis.axisLabel.customValues).toEqual(MONDAYS);
});

test('weekly x-axis tick alignment a dashboard time-grain override drives the alignment', () => {
  const { xAxis } = transformProps(
    weeklyChartProps({
      timeGrainSqla: TimeGranularity.DAY,
      extraFormData: { time_grain_sqla: TimeGranularity.WEEK },
    }),
  ).echartOptions as any;

  expect(xAxis.axisLabel.customValues).toEqual(MONDAYS);
});

test('weekly x-axis tick alignment deduplicates and sorts the bucket timestamps', () => {
  // A grouped query repeats each bucket once per series, and the rows are
  // not necessarily ordered.
  const chartProps = createTestChartProps({
    formData: {
      granularity_sqla: 'ds',
      timeGrainSqla: TimeGranularity.WEEK,
      groupby: ['region'],
    },
    queriesData: [
      createTestQueryData(
        [
          { __timestamp: MONDAYS[1], region: 'b', sales: 2 },
          { __timestamp: MONDAYS[0], region: 'a', sales: 1 },
          { __timestamp: MONDAYS[1], region: 'a', sales: 3 },
          { __timestamp: MONDAYS[0], region: 'b', sales: 4 },
        ],
        {
          colnames: ['__timestamp', 'region', 'sales'],
          coltypes: [
            GenericDataType.Temporal,
            GenericDataType.String,
            GenericDataType.Numeric,
          ],
        },
      ),
    ],
  });
  const { xAxis } = transformProps(chartProps).echartOptions as any;

  expect(xAxis.axisLabel.customValues).toEqual([MONDAYS[0], MONDAYS[1]]);
});

test('weekly x-axis tick alignment leaves grains ECharts places correctly untouched', () => {
  (
    [
      TimeGranularity.DAY,
      TimeGranularity.MONTH,
      TimeGranularity.QUARTER,
      TimeGranularity.YEAR,
      undefined,
    ] as const
  ).forEach(grain => {
    const { xAxis } = transformProps(weeklyChartProps({ timeGrainSqla: grain }))
      .echartOptions as any;

    expect(xAxis.axisLabel.customValues).toBeUndefined();
    expect(xAxis.axisTick?.customValues).toBeUndefined();
  });
});

test('weekly x-axis tick alignment leaves a categorical x-axis untouched', () => {
  const { xAxis } = transformProps(
    weeklyChartProps({ xAxisForceCategorical: true }),
  ).echartOptions as any;

  expect(xAxis.type).toBe(AxisType.Category);
  expect(xAxis.axisLabel.customValues).toBeUndefined();
});

const marker = '<span style="background-color:#1f77b4;"></span>';
const seriesIds = ['ci__yhat', 'ci__yhat_lower', 'ci__yhat_upper'];
const values = [1.5, 0.5, 2.0];

// Metrics can be labelled `ci__yhat*` with no forecast enabled and no plain
// observation series. Every series then collapses onto the same
// forecast-stripped tooltip key, so no raw series id matches itself.
const buildForecastTooltip = (tooltipSortByMetric = false) => {
  const chartProps = createTestChartProps({
    formData: {
      x_axis: 'dt',
      metrics: seriesIds,
      groupby: [],
      richTooltip: true,
      tooltipSortByMetric,
    } as Partial<EchartsTimeseriesFormData>,
    queriesData: [
      createTestQueryData([
        {
          dt: 599616000000,
          ci__yhat: 1.5,
          ci__yhat_lower: 0.5,
          ci__yhat_upper: 2.5,
        },
      ]),
    ],
  });
  const tooltipFormatter = (transformProps(chartProps).echartOptions as any)
    .tooltip.formatter;
  return tooltipFormatter(
    seriesIds.map((id, i) => ({
      seriesId: id,
      seriesName: id,
      value: [599616000000, values[i]],
      data: [599616000000, values[i]],
      marker,
    })),
  );
};

test('tooltip for metrics whose labels end in forecast suffixes renders the collapsed series rather than falling back to "No data"', () => {
  const html = buildForecastTooltip();
  expect(html).not.toContain('No data');
  expect(html).toContain('>ci<');
  expect(html).toContain('ŷ = 1.5 (0.5, 2.5)');
});

test('tooltip for metrics whose labels end in forecast suffixes renders a single row rather than one per forecast suffix', () => {
  const html = buildForecastTooltip();
  expect(html.match(/<tr/g)).toHaveLength(1);
  expect(html).toContain('>ci<');
});

test('tooltip for metrics whose labels end in forecast suffixes still renders the row when the tooltip is sorted by metric', () => {
  const html = buildForecastTooltip(true);
  expect(html).not.toContain('No data');
  expect(html).toContain('>ci<');
});

test('tooltip for metrics whose labels end in forecast suffixes sorts a clamped series by its source value in the tooltip', () => {
  const chartProps = createTestChartProps({
    formData: {
      ...formData,
      metrics: ['Series A', 'Series B', 'Series C'],
      groupby: [],
      richTooltip: true,
      tooltipSortByMetric: true,
      truncateYAxis: true,
      yAxisBounds: [0, 10],
    } as Partial<EchartsTimeseriesFormData>,
    queriesData: [
      createTestQueryData(
        createTestData([{ 'Series A': 5, 'Series B': 33.2, 'Series C': 10 }]),
      ),
    ],
  });
  const tooltipFormatter = (transformProps(chartProps).echartOptions as any)
    .tooltip.formatter;
  const html = tooltipFormatter([
    {
      seriesId: 'Series A',
      seriesName: 'Series A',
      value: [BASE_TIMESTAMP, 5],
      data: [BASE_TIMESTAMP, 5],
      marker,
    },
    {
      seriesId: 'Series B',
      seriesName: 'Series B',
      value: [BASE_TIMESTAMP, 10],
      data: { value: [BASE_TIMESTAMP, 10], originalValue: 33.2 },
      marker,
    },
    {
      seriesId: 'Series C',
      seriesName: 'Series C',
      value: [BASE_TIMESTAMP, 10],
      data: [BASE_TIMESTAMP, 10],
      marker,
    },
  ]);

  expect(html.indexOf('Series B')).toBeLessThan(html.indexOf('Series C'));
  expect(html.indexOf('Series C')).toBeLessThan(html.indexOf('Series A'));
  expect(html).toContain('33.2');
});

test('shows gridlines and axis ticks by default', () => {
  const { echartOptions } = transformProps(createTestChartProps({}));
  const xAxis = echartOptions.xAxis as any;
  const yAxis = echartOptions.yAxis as any;

  expect(yAxis.splitLine.show).toBe(true);
  expect(yAxis.axisTick.show).toBe(true);
  // Left to ECharts, which draws no ticks on a banded category axis. Forcing
  // true would add ticks the chart does not have today.
  expect(xAxis.axisTick.show).toBe('auto');
});

test('hides gridlines without touching the minor split lines', () => {
  const { echartOptions } = transformProps(
    createTestChartProps({ formData: { gridlines: false } }),
  );
  const yAxis = echartOptions.yAxis as any;

  expect(yAxis.splitLine.show).toBe(false);
  expect(yAxis.minorSplitLine.show).toBe(DEFAULT_FORM_DATA.minorSplitLine);
  expect(yAxis.axisTick.show).toBe(true);
});

test('leaves the category axis split lines alone until gridlines are turned off', () => {
  const shown = transformProps(createTestChartProps({}));
  // Writing show:true here would draw gridlines on axis types that default to
  // none, so the key is only ever added to hide them.
  expect((shown.echartOptions.xAxis as any).splitLine).toBeUndefined();

  const hidden = transformProps(
    createTestChartProps({ formData: { gridlines: false } }),
  );
  expect((hidden.echartOptions.xAxis as any).splitLine.show).toBe(false);
});

test('hides the ticks on both axes', () => {
  const { echartOptions } = transformProps(
    createTestChartProps({ formData: { axisTicks: false } }),
  );

  expect((echartOptions.yAxis as any).axisTick.show).toBe(false);
  expect((echartOptions.xAxis as any).axisTick.show).toBe(false);
  expect((echartOptions.yAxis as any).splitLine.show).toBe(true);
});

test('keeps gridlines and ticks off on a compact chart even when both are enabled', () => {
  const { echartOptions } = transformProps(
    createTestChartProps({
      height: TIMESERIES_CONSTANTS.compactChartHeight - 1,
      formData: { gridlines: true, axisTicks: true },
    }),
  );
  const yAxis = echartOptions.yAxis as any;

  expect(yAxis.splitLine.show).toBe(false);
  expect(yAxis.axisTick.show).toBe(false);
});

test('applies gridlines to the value axis after a horizontal orientation swaps it', () => {
  const { echartOptions } = transformProps(
    createTestChartProps({
      formData: {
        orientation: OrientationType.Horizontal,
        gridlines: false,
      },
    }),
  );

  // The transform swaps the axes for a horizontal chart, so the value axis —
  // and the gridlines belonging to it — end up on xAxis.
  expect((echartOptions.xAxis as any).splitLine.show).toBe(false);
});

type AxisLabelOptions = {
  axisLabel: {
    show?: boolean;
    showMinLabel?: boolean;
    showMaxLabel?: boolean;
  };
  splitLine?: { show?: boolean };
};

test('shows the value axis labels by default', () => {
  const { echartOptions } = transformProps(createTestChartProps({}));
  const { axisLabel } = echartOptions.yAxis as AxisLabelOptions;

  expect(axisLabel.show).toBe(true);
  expect(axisLabel.showMinLabel).toBe(true);
  expect(axisLabel.showMaxLabel).toBe(true);
});

test('hides the value axis labels including the boundary ones', () => {
  const { echartOptions } = transformProps(
    createTestChartProps({ formData: { valueAxisLabels: false } }),
  );
  const yAxis = echartOptions.yAxis as AxisLabelOptions;
  const xAxis = echartOptions.xAxis as AxisLabelOptions;

  expect(yAxis.axisLabel.show).toBe(false);
  expect(yAxis.axisLabel.showMinLabel).toBe(false);
  expect(yAxis.axisLabel.showMaxLabel).toBe(false);
  expect(yAxis.splitLine?.show).toBe(true);
  expect(xAxis.axisLabel.show).toBeUndefined();
});

test('keeps the value axis labels off on a micro chart even when enabled', () => {
  const { echartOptions } = transformProps(
    createTestChartProps({
      height: TIMESERIES_CONSTANTS.microChartHeight - 1,
      formData: { valueAxisLabels: true },
    }),
  );
  const { axisLabel } = echartOptions.yAxis as AxisLabelOptions;

  expect(axisLabel.show).toBe(false);
  expect(axisLabel.showMinLabel).toBe(false);
  expect(axisLabel.showMaxLabel).toBe(false);
});

test('hides the value axis labels after a horizontal orientation swaps the axis', () => {
  const { echartOptions } = transformProps(
    createTestChartProps({
      formData: {
        orientation: OrientationType.Horizontal,
        valueAxisLabels: false,
      },
    }),
  );
  const xAxis = echartOptions.xAxis as AxisLabelOptions;

  expect(xAxis.axisLabel.show).toBe(false);
});

test('#39899 - horizontal orientation does not over-thin the time axis labels', () => {
  // The spacing formatter estimates label collisions using horizontal plot
  // geometry (width, 7px/char). A horizontal chart swaps the time axis onto
  // the side of the chart, where that geometry no longer applies, so the
  // spacing formatter must not be used there.
  const monthData = Array.from({ length: 24 }, (_, i) => ({
    __timestamp: Date.UTC(2020, i, 1),
    sales: i,
  }));
  const { echartOptions } = transformProps(
    createTestChartProps({
      formData: {
        granularity_sqla: 'ds',
        timeGrainSqla: TimeGranularity.MONTH,
        xAxisTimeFormat: '%Y-%m',
        seriesType: EchartsTimeseriesSeriesType.Bar,
        orientation: OrientationType.Horizontal,
      },
      width: 800,
      queriesData: [
        createTestQueryData(monthData, {
          colnames: ['__timestamp', 'sales'],
          coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
        }),
      ],
    }),
  );
  // Horizontal swaps the axes, so the time axis ends up as yAxis.
  const { axisLabel } = echartOptions.yAxis as Record<string, any>;
  const labels = monthData.map(({ __timestamp }) =>
    axisLabel.formatter(__timestamp),
  );

  // Every month is a distinct label, so none should be blanked by the
  // spacing/dedup formatter on a horizontal chart.
  expect(labels.filter(label => label === '')).toHaveLength(0);
});

test('boundary label alignment is dropped when the orientation moves the time axis to the side', () => {
  // The alignments position labels against the left and right edges of a
  // bottom axis. A horizontal chart swaps the axes, so applying them there
  // shifts the first label out of line with the rest (#43428 follow-up).
  // A line series keeps the alignments on a vertical chart, so it isolates
  // the orientation check from the bar check below.
  const monthData = [
    { __timestamp: Date.UTC(2003, 4, 1), sales: 100 },
    { __timestamp: Date.UTC(2003, 5, 1), sales: 200 },
  ];
  const build = (orientation: OrientationType) =>
    transformProps(
      createTestChartProps({
        formData: {
          granularity_sqla: 'ds',
          timeGrainSqla: TimeGranularity.MONTH,
          xAxisTimeFormat: 'smart_date',
          seriesType: EchartsTimeseriesSeriesType.Line,
          orientation,
        },
        queriesData: [
          createTestQueryData(monthData, {
            colnames: ['__timestamp', 'sales'],
            coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
          }),
        ],
      }),
    ).echartOptions;

  const vertical = build(OrientationType.Vertical).xAxis as any;
  expect(vertical.axisLabel.alignMinLabel).toBe('left');
  expect(vertical.axisLabel.alignMaxLabel).toBe('right');

  // Horizontal swaps the axes, so the time axis is now yAxis.
  const horizontal = build(OrientationType.Horizontal).yAxis as any;
  expect(horizontal.axisLabel.alignMinLabel).toBeUndefined();
  expect(horizontal.axisLabel.alignMaxLabel).toBeUndefined();

  // The boundary labels themselves stay forced in both orientations.
  expect(vertical.axisLabel.showMinLabel).toBe(true);
  expect(vertical.axisLabel.showMaxLabel).toBe(true);
  expect(horizontal.axisLabel.showMinLabel).toBe(true);
  expect(horizontal.axisLabel.showMaxLabel).toBe(true);
});

test('boundary label alignment is skipped for bar series so the first and last labels stay centered under their bars (#46744)', () => {
  // ECharts pads a time axis so the outer bars fit inside the plot, so a
  // centered label under the first or last bar has room. The edge
  // alignments only matter for lines, whose end points sit on the edges.
  const yearData = Array.from({ length: 6 }, (_, i) => ({
    __timestamp: Date.UTC(2019 + i, 0, 1),
    sales: 100 + i,
  }));
  const build = (seriesType: EchartsTimeseriesSeriesType) =>
    transformProps(
      createTestChartProps({
        formData: {
          granularity_sqla: 'ds',
          timeGrainSqla: TimeGranularity.YEAR,
          xAxisTimeFormat: 'smart_date',
          seriesType,
          orientation: OrientationType.Vertical,
        },
        queriesData: [
          createTestQueryData(yearData, {
            colnames: ['__timestamp', 'sales'],
            coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
          }),
        ],
      }),
    ).echartOptions.xAxis as any;

  const bar = build(EchartsTimeseriesSeriesType.Bar);
  expect(bar.axisLabel.alignMinLabel).toBeUndefined();
  expect(bar.axisLabel.alignMaxLabel).toBeUndefined();
  // The first and last dates are still forced to render.
  expect(bar.axisLabel.showMinLabel).toBe(true);
  expect(bar.axisLabel.showMaxLabel).toBe(true);

  const line = build(EchartsTimeseriesSeriesType.Line);
  expect(line.axisLabel.alignMinLabel).toBe('left');
  expect(line.axisLabel.alignMaxLabel).toBe('right');
  expect(line.axisLabel.showMinLabel).toBe(true);
  expect(line.axisLabel.showMaxLabel).toBe(true);
});

test('boundary label alignment is kept for dense bar series whose buckets are narrower than the boundary labels (#46744)', () => {
  // A few months of daily bars leave a few px per bucket, while the forced
  // last label ("Tue 31 Dec 2024") is ~100px wide. Centered, it would run past
  // the last bar's half-bucket padding and clip again (#39899).
  const dayData = Array.from({ length: 92 }, (_, i) => ({
    __timestamp: Date.UTC(2024, 9, 1 + i),
    sales: 100 + i,
  }));
  const xAxis = transformProps(
    createTestChartProps({
      formData: {
        granularity_sqla: 'ds',
        timeGrainSqla: TimeGranularity.DAY,
        xAxisTimeFormat: 'smart_date',
        seriesType: EchartsTimeseriesSeriesType.Bar,
        orientation: OrientationType.Vertical,
      },
      queriesData: [
        createTestQueryData(dayData, {
          colnames: ['__timestamp', 'sales'],
          coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
        }),
      ],
    }),
  ).echartOptions.xAxis as any;

  expect(xAxis.axisLabel.alignMinLabel).toBe('left');
  expect(xAxis.axisLabel.alignMaxLabel).toBe('right');
  expect(xAxis.axisLabel.showMinLabel).toBe(true);
  expect(xAxis.axisLabel.showMaxLabel).toBe(true);
});

const monthData = [
  { __timestamp: Date.UTC(2003, 4, 1), sales: 100 },
  { __timestamp: Date.UTC(2003, 5, 1), sales: 200 },
];

test('xAxisLabelInterval string "0" is converted to number 0 converts string "0" to number 0 so ECharts shows all labels', () => {
  const result = transformProps(
    createTestChartProps({
      formData: {
        granularity_sqla: 'ds',
        timeGrainSqla: TimeGranularity.MONTH,
        xAxisTimeFormat: 'smart_date',
        seriesType: EchartsTimeseriesSeriesType.Line,
        xAxisLabelInterval: '0',
      },
      queriesData: [
        createTestQueryData(monthData, {
          colnames: ['__timestamp', 'sales'],
          coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
        }),
      ],
    }),
  ).echartOptions;

  const xAxisRaw = (result.xAxis as any).axisLabel;
  expect(xAxisRaw.interval).toBe(0);
  // "All" must also disable hideOverlap, otherwise ECharts still drops
  // crowded labels even after interval is numeric 0.
  expect(xAxisRaw.hideOverlap).toBe(false);
});

test('xAxisLabelInterval string "0" is converted to number 0 passes "auto" through unchanged', () => {
  const result = transformProps(
    createTestChartProps({
      formData: {
        granularity_sqla: 'ds',
        timeGrainSqla: TimeGranularity.MONTH,
        xAxisTimeFormat: 'smart_date',
        seriesType: EchartsTimeseriesSeriesType.Line,
        xAxisLabelInterval: 'auto',
      },
      queriesData: [
        createTestQueryData(monthData, {
          colnames: ['__timestamp', 'sales'],
          coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
        }),
      ],
    }),
  ).echartOptions;

  const xAxisRaw = (result.xAxis as any).axisLabel;
  expect(xAxisRaw.interval).toBe('auto');
});

test('xAxisLabelInterval string "0" is converted to number 0 passes numeric interval unchanged', () => {
  const result = transformProps(
    createTestChartProps({
      formData: {
        granularity_sqla: 'ds',
        timeGrainSqla: TimeGranularity.MONTH,
        xAxisTimeFormat: 'smart_date',
        seriesType: EchartsTimeseriesSeriesType.Line,
        xAxisLabelInterval: 3,
      },
      queriesData: [
        createTestQueryData(monthData, {
          colnames: ['__timestamp', 'sales'],
          coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
        }),
      ],
    }),
  ).echartOptions;

  const xAxisRaw = (result.xAxis as any).axisLabel;
  expect(xAxisRaw.interval).toBe(3);
});

test('xAxisLabelInterval string "0" is converted to number 0 shows every label for closely spaced points when interval is "0", bypassing the spacing formatter too', () => {
  // hideOverlap alone isn't enough: on a pinned weekly/monthly axis
  // (resolvedTimeGrain + 0° rotation), labels also go through a spacing
  // formatter that blanks ones close enough to visually collide (#39899).
  // "All" has to bypass that too, or it silently keeps thinning despite
  // interval/hideOverlap both saying "show everything". A 2-point fixture
  // can't exercise this: there's nothing close enough to collide.
  const dailyData = Array.from({ length: 30 }, (_, i) => ({
    __timestamp: Date.UTC(2003, 0, i + 1),
    sales: i,
  }));
  const build = (xAxisLabelInterval: string | number | undefined) =>
    transformProps(
      createTestChartProps({
        formData: {
          granularity_sqla: 'ds',
          timeGrainSqla: TimeGranularity.DAY,
          xAxisTimeFormat: '%Y-%m-%d',
          seriesType: EchartsTimeseriesSeriesType.Bar,
          xAxisLabelInterval,
        },
        width: 300,
        queriesData: [
          createTestQueryData(dailyData, {
            colnames: ['__timestamp', 'sales'],
            coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
          }),
        ],
      }),
    ).echartOptions;

  const formatAll = (echartOptions: ReturnType<typeof build>) => {
    const { formatter } = (echartOptions.xAxis as any).axisLabel;
    return dailyData.map(({ __timestamp }) => formatter(__timestamp));
  };

  // Sanity check: at this width, 30 daily labels do collide under the
  // default interval, so the spacing formatter blanks some of them.
  const defaultLabels = formatAll(build(undefined));
  expect(defaultLabels.filter(label => label === '')).not.toHaveLength(0);

  const allLabels = formatAll(build('0'));
  expect(allLabels.filter(label => label === '')).toHaveLength(0);
});

test('xAxisLabelInterval string "0" is converted to number 0 uncaps axisTick to match axisLabel on a pinned weekly axis when interval is "0"', () => {
  // Gridlines/ticks follow axisTick.customValues, which normally stays
  // capped (at most 60 marks) even when axisLabel goes uncapped, so a
  // label surviving thinning still lands on a real tick. "All" wants every
  // label to show, so a capped tick set would leave labels beyond the cap
  // without a matching gridline, defeating the point.
  const WEEK_MS = 7 * 24 * 3600 * 1000;
  const manyMondays = Array.from(
    { length: 261 },
    (_, i) => Date.UTC(2021, 0, 4) + i * WEEK_MS,
  );
  const result = transformProps(
    createTestChartProps({
      formData: {
        granularity_sqla: 'ds',
        timeGrainSqla: TimeGranularity.WEEK_STARTING_MONDAY,
        xAxisTimeFormat: '%m-%d',
        xAxisLabelInterval: '0',
      },
      queriesData: [
        createTestQueryData(
          manyMondays.map((__timestamp, i) => ({
            __timestamp,
            sales: 100 + i,
          })),
          {
            colnames: ['__timestamp', 'sales'],
            coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
          },
        ),
      ],
    }),
  ).echartOptions;

  const { xAxis } = result as any;
  expect(xAxis.axisLabel.customValues).toEqual(manyMondays);
  expect(xAxis.axisTick.customValues).toEqual(manyMondays);
});

test('tooltip formats each series with its own metric format instead of the default formatter', () => {
  // Two saved metrics with different formats: `pct_change` carries a percentage
  // D3 format, `count` carries a currency format. The series labels already
  // honor each metric's format; the tooltip must do the same.
  const chartProps = createTestChartProps({
    formData: {
      metrics: ['count', 'pct_change'],
      richTooltip: true,
    },
    queriesData: [
      createTestQueryData(
        [{ count: 1000, pct_change: 0.1234, __timestamp: BASE_TIMESTAMP }],
        { label_map: { count: ['count'], pct_change: ['pct_change'] } },
      ),
    ],
    datasource: {
      verboseMap: {},
      columnFormats: { pct_change: '.2%' },
      currencyFormats: { count: { symbol: 'USD', symbolPosition: 'prefix' } },
    },
  });

  const { echartOptions } = transformProps(chartProps);
  const { tooltip } = echartOptions as unknown as TooltipFormatterOptions;

  const result = tooltip.formatter([
    { seriesId: 'count', seriesName: 'count', value: [BASE_TIMESTAMP, 1000] },
    {
      seriesId: 'pct_change',
      seriesName: 'pct_change',
      value: [BASE_TIMESTAMP, 0.1234],
    },
  ]);

  expect(result).toContain('12.34%');
  expect(result).toContain('$');
});

test('tooltip resolves per-metric formats for series renamed by verbose_name', () => {
  // With a verbose_name configured, the rendered series name (and so the
  // tooltip key) is the verbose label, while `label_map` stays keyed by the
  // raw metric label. The formatter lookup has to bridge that gap.
  const chartProps = createTestChartProps({
    formData: {
      metrics: ['count', 'pct_change'],
      richTooltip: true,
    },
    queriesData: [
      createTestQueryData(
        [{ count: 1000, pct_change: 0.1234, __timestamp: BASE_TIMESTAMP }],
        { label_map: { count: ['count'], pct_change: ['pct_change'] } },
      ),
    ],
    datasource: {
      verboseMap: { count: 'Total Count', pct_change: 'Percent Change' },
      columnFormats: { pct_change: '.2%' },
      currencyFormats: { count: { symbol: 'USD', symbolPosition: 'prefix' } },
    },
  });

  const { echartOptions } = transformProps(chartProps);
  const { tooltip } = echartOptions as unknown as TooltipFormatterOptions;

  const result = tooltip.formatter([
    {
      seriesId: 'Total Count',
      seriesName: 'Total Count',
      value: [BASE_TIMESTAMP, 1000],
    },
    {
      seriesId: 'Percent Change',
      seriesName: 'Percent Change',
      value: [BASE_TIMESTAMP, 0.1234],
    },
  ]);

  expect(result).toContain('12.34%');
  expect(result).toContain('$');
});

test('tooltip keeps per-metric formats on time-comparison (time-shifted) series', () => {
  // A time-shifted series renders under a name carrying the offset, and its
  // `label_map` entry leads with that offset rather than the metric. The
  // formatter lookup has to land on the underlying metric so the shifted row is
  // formatted like the series it is compared against.
  const chartProps = createTestChartProps({
    formData: {
      metrics: ['count', 'pct_change'],
      richTooltip: true,
      timeCompare: ['1 year ago'],
    },
    queriesData: [
      createTestQueryData(
        [
          {
            count: 1000,
            pct_change: 0.1234,
            'count, 1 year ago': 900,
            __timestamp: BASE_TIMESTAMP,
          },
        ],
        {
          label_map: {
            count: ['count'],
            pct_change: ['pct_change'],
            'count, 1 year ago': ['1 year ago', 'count'],
          },
        },
      ),
    ],
    datasource: {
      verboseMap: {},
      columnFormats: { pct_change: '.2%' },
      currencyFormats: { count: { symbol: 'USD', symbolPosition: 'prefix' } },
    },
  });

  const { echartOptions } = transformProps(chartProps);
  const { tooltip } = echartOptions as unknown as TooltipFormatterOptions;

  const result = tooltip.formatter([
    { seriesId: 'count', seriesName: 'count', value: [BASE_TIMESTAMP, 1000] },
    {
      seriesId: 'count, 1 year ago',
      seriesName: 'count, 1 year ago',
      value: [BASE_TIMESTAMP, 900],
    },
  ]);

  // The base series and its time-shifted counterpart keep the currency format.
  expect(result).toContain('$ 1k');
  expect(result).toContain('$ 900');
});

test('tooltip does not apply a metric currency format to a Percentage time comparison', () => {
  // Reported on #33757: a Time Comparison set to Percentage change on a
  // currency metric kept rendering the derived row in dollars. That row holds a
  // ratio rather than a value in the metric's units, so it must not inherit the
  // metric's saved CurrencyFormatter.
  const chartProps = createTestChartProps({
    formData: {
      metric: 'sum__num',
      metrics: ['sum__num'],
      richTooltip: true,
      time_compare: ['1 week ago'],
      comparison_type: ComparisonType.Percentage,
    },
    queriesData: [
      createTestQueryData(
        [{ sum__num: 100, '1 week ago': 0.25, __timestamp: BASE_TIMESTAMP }],
        { label_map: { sum__num: ['sum__num'], '1 week ago': ['1 week ago'] } },
      ),
    ],
    datasource: {
      verboseMap: {},
      columnFormats: {},
      currencyFormats: {
        sum__num: { symbol: 'USD', symbolPosition: 'prefix' },
      },
    },
  });

  const { echartOptions } = transformProps(chartProps);
  const { tooltip } = echartOptions as unknown as TooltipFormatterOptions;

  const result = tooltip.formatter([
    {
      seriesId: 'sum__num',
      seriesName: 'sum__num',
      value: [BASE_TIMESTAMP, 100],
    },
    {
      seriesId: '1 week ago',
      seriesName: '1 week ago',
      value: [BASE_TIMESTAMP, 0.25],
    },
  ]);

  // The source metric keeps its currency; the percentage-change row does not.
  expect(result).toContain('$ 100');
  expect(result).toContain('25.00%');
  expect(result).not.toContain('$ 0.25');
});

test('tooltip does not apply a metric currency format to a grouped Percentage time comparison', () => {
  // A groupby appends the dimension values to the derived series name
  // ("1 week ago, East"), so matching the dimensionless names alone left the
  // grouped rows resolving back to the source metric's CurrencyFormatter.
  const chartProps = createTestChartProps({
    formData: {
      metric: 'sum__num',
      metrics: ['sum__num'],
      groupby: ['region'],
      richTooltip: true,
      time_compare: ['1 week ago'],
      comparison_type: ComparisonType.Percentage,
    },
    queriesData: [
      createTestQueryData(
        [
          {
            'sum__num, East': 100,
            '1 week ago, East': 0.25,
            __timestamp: BASE_TIMESTAMP,
          },
        ],
        {
          label_map: {
            'sum__num, East': ['sum__num', 'East'],
            '1 week ago, East': ['1 week ago', 'East'],
          },
        },
      ),
    ],
    datasource: {
      verboseMap: {},
      columnFormats: {},
      currencyFormats: {
        sum__num: { symbol: 'USD', symbolPosition: 'prefix' },
      },
    },
  });

  const { echartOptions } = transformProps(chartProps);
  const { tooltip } = echartOptions as unknown as TooltipFormatterOptions;

  const result = tooltip.formatter([
    {
      seriesId: 'sum__num, East',
      seriesName: 'sum__num, East',
      value: [BASE_TIMESTAMP, 100],
    },
    {
      seriesId: '1 week ago, East',
      seriesName: '1 week ago, East',
      value: [BASE_TIMESTAMP, 0.25],
    },
  ]);

  expect(result).toContain('$ 100');
  expect(result).toContain('25.00%');
  expect(result).not.toContain('$ 0.25');
});

test('tooltip does not apply a metric currency format to a Percentage comparison labeled `<metric>, <offset>`', () => {
  // A hidden sort-only metric makes renameOperator keep the metric prefix on the
  // comparison column, so the label_map entry leads with `<metric>, <offset>`.
  const chartProps = createTestChartProps({
    formData: {
      metric: 'revenue',
      metrics: ['revenue'],
      groupby: ['region'],
      richTooltip: true,
      time_compare: ['1 year ago'],
      timeCompare: ['1 year ago'],
      comparison_type: ComparisonType.Percentage,
    },
    queriesData: [
      createTestQueryData(
        [
          {
            'revenue, East': 100,
            'revenue, 1 year ago, East': 0.25,
            __timestamp: BASE_TIMESTAMP,
          },
        ],
        {
          label_map: {
            'revenue, East': ['revenue', 'East'],
            'revenue, 1 year ago, East': ['revenue, 1 year ago', 'East'],
          },
        },
      ),
    ],
    datasource: {
      verboseMap: {},
      columnFormats: {},
      currencyFormats: {
        revenue: { symbol: 'USD', symbolPosition: 'prefix' },
      },
    },
  });

  const { echartOptions } = transformProps(chartProps);
  const { tooltip } = echartOptions as unknown as TooltipFormatterOptions;

  const result = tooltip.formatter([
    {
      seriesId: 'revenue, 1 year ago, East',
      seriesName: 'revenue, 1 year ago, East',
      value: [BASE_TIMESTAMP, 0.25],
    },
  ]);

  expect(result).toContain('25.00%');
  expect(result).not.toContain('$ 0.25');
});

test('tooltip does not apply a metric currency format to an ungrouped Percentage comparison with a sort-only metric', () => {
  // Without dimensions the flat `revenue, 1 year ago` label is split into a
  // two-part label_map tuple, so only the whole label marks it as derived.
  const chartProps = createTestChartProps({
    formData: {
      metric: 'revenue',
      metrics: ['revenue'],
      groupby: [],
      richTooltip: true,
      timeseries_limit_metric: 'sales',
      x_axis_sort: 'sales',
      time_compare: ['1 year ago'],
      timeCompare: ['1 year ago'],
      comparison_type: ComparisonType.Percentage,
    },
    queriesData: [
      createTestQueryData(
        [
          {
            revenue: 100,
            'revenue, 1 year ago': 0.25,
            sales: 3,
            __timestamp: BASE_TIMESTAMP,
          },
        ],
        {
          label_map: {
            revenue: ['revenue'],
            'revenue, 1 year ago': ['revenue', '1 year ago'],
            sales: ['sales'],
          },
        },
      ),
    ],
    datasource: {
      verboseMap: {},
      columnFormats: {},
      currencyFormats: {
        revenue: { symbol: 'USD', symbolPosition: 'prefix' },
      },
    },
  });

  const { echartOptions } = transformProps(chartProps);
  const { tooltip } = echartOptions as unknown as TooltipFormatterOptions;

  const result = tooltip.formatter([
    {
      seriesId: 'revenue, 1 year ago',
      seriesName: 'revenue, 1 year ago',
      value: [BASE_TIMESTAMP, 0.25],
    },
  ]);

  expect(result).toContain('25.00%');
  expect(result).not.toContain('$ 0.25');
});

test('tooltip does not apply a metric currency format to a Ratio time comparison', () => {
  // A Ratio comparison is `source / compare`, a plain multiplier, so the derived row is
  // no more in the metric's currency than a Percentage one is — but it is not a
  // percentage either, so it takes a unitless number format rather than the percent one.
  const chartProps = createTestChartProps({
    formData: {
      metric: 'sum__num',
      metrics: ['sum__num'],
      richTooltip: true,
      time_compare: ['1 week ago'],
      comparison_type: ComparisonType.Ratio,
    },
    queriesData: [
      createTestQueryData(
        [{ sum__num: 100, '1 week ago': 1.25, __timestamp: BASE_TIMESTAMP }],
        { label_map: { sum__num: ['sum__num'], '1 week ago': ['1 week ago'] } },
      ),
    ],
    datasource: {
      verboseMap: {},
      columnFormats: {},
      currencyFormats: {
        sum__num: { symbol: 'USD', symbolPosition: 'prefix' },
      },
    },
  });

  const { echartOptions } = transformProps(chartProps);
  const { tooltip } = echartOptions as unknown as TooltipFormatterOptions;

  const result = tooltip.formatter([
    {
      seriesId: 'sum__num',
      seriesName: 'sum__num',
      value: [BASE_TIMESTAMP, 100],
    },
    {
      seriesId: '1 week ago',
      seriesName: '1 week ago',
      value: [BASE_TIMESTAMP, 1.25],
    },
  ]);

  // The source metric keeps its currency; the ratio row renders as a plain number.
  expect(result).toContain('$ 100');
  expect(result).toContain('1.25');
  expect(result).not.toContain('$ 1.25');
});

test('tooltip does not apply a metric currency format to a grouped Ratio time comparison', () => {
  const chartProps = createTestChartProps({
    formData: {
      metric: 'sum__num',
      metrics: ['sum__num'],
      groupby: ['region'],
      richTooltip: true,
      time_compare: ['1 week ago'],
      comparison_type: ComparisonType.Ratio,
    },
    queriesData: [
      createTestQueryData(
        [
          {
            'sum__num, East': 100,
            '1 week ago, East': 1.25,
            __timestamp: BASE_TIMESTAMP,
          },
        ],
        {
          label_map: {
            'sum__num, East': ['sum__num', 'East'],
            '1 week ago, East': ['1 week ago', 'East'],
          },
        },
      ),
    ],
    datasource: {
      verboseMap: {},
      columnFormats: {},
      currencyFormats: {
        sum__num: { symbol: 'USD', symbolPosition: 'prefix' },
      },
    },
  });

  const { echartOptions } = transformProps(chartProps);
  const { tooltip } = echartOptions as unknown as TooltipFormatterOptions;

  const result = tooltip.formatter([
    {
      seriesId: 'sum__num, East',
      seriesName: 'sum__num, East',
      value: [BASE_TIMESTAMP, 100],
    },
    {
      seriesId: '1 week ago, East',
      seriesName: '1 week ago, East',
      value: [BASE_TIMESTAMP, 1.25],
    },
  ]);

  expect(result).toContain('$ 100');
  expect(result).toContain('1.25');
  expect(result).not.toContain('$ 1.25');
});

test('tooltip formats derived rows when timeCompare normalization strips the offset', () => {
  // With `timeCompare` populated, `labelMap` has its leading offset shifted off before
  // the formatters run, so the derived identity has to be captured during that pass —
  // reading `labelMap[key][0]` afterwards sees the dimension value instead.
  const chartProps = createTestChartProps({
    formData: {
      metric: 'sum__num',
      metrics: ['sum__num'],
      groupby: ['region'],
      richTooltip: true,
      timeCompare: ['1 week ago'],
      time_compare: ['1 week ago'],
      comparison_type: ComparisonType.Percentage,
    },
    queriesData: [
      createTestQueryData(
        [
          {
            'sum__num, East': 100,
            '1 week ago, East': 0.25,
            __timestamp: BASE_TIMESTAMP,
          },
        ],
        {
          label_map: {
            'sum__num, East': ['sum__num', 'East'],
            '1 week ago, East': ['1 week ago', 'East'],
          },
        },
      ),
    ],
    datasource: {
      verboseMap: {},
      columnFormats: {},
      currencyFormats: {
        sum__num: { symbol: 'USD', symbolPosition: 'prefix' },
      },
    },
  });

  const { echartOptions } = transformProps(chartProps);
  const { tooltip } = echartOptions as unknown as TooltipFormatterOptions;

  const result = tooltip.formatter([
    {
      seriesId: 'sum__num, East',
      seriesName: 'sum__num, East',
      value: [BASE_TIMESTAMP, 100],
    },
    {
      seriesId: '1 week ago, East',
      seriesName: '1 week ago, East',
      value: [BASE_TIMESTAMP, 0.25],
    },
  ]);

  expect(result).toContain('$ 100');
  expect(result).toContain('25.00%');
  expect(result).not.toContain('$ 0.25');
});

test('tooltip gives a Ratio row a unitless format when timeCompare is set', () => {
  const chartProps = createTestChartProps({
    formData: {
      metric: 'sum__num',
      metrics: ['sum__num'],
      groupby: ['region'],
      richTooltip: true,
      timeCompare: ['1 week ago'],
      time_compare: ['1 week ago'],
      comparison_type: ComparisonType.Ratio,
    },
    queriesData: [
      createTestQueryData(
        [
          {
            'sum__num, East': 100,
            '1 week ago, East': 1.25,
            __timestamp: BASE_TIMESTAMP,
          },
        ],
        {
          label_map: {
            'sum__num, East': ['sum__num', 'East'],
            '1 week ago, East': ['1 week ago', 'East'],
          },
        },
      ),
    ],
    datasource: {
      verboseMap: {},
      columnFormats: {},
      currencyFormats: {
        sum__num: { symbol: 'USD', symbolPosition: 'prefix' },
      },
    },
  });

  const { echartOptions } = transformProps(chartProps);
  const { tooltip } = echartOptions as unknown as TooltipFormatterOptions;

  const result = tooltip.formatter([
    {
      seriesId: 'sum__num, East',
      seriesName: 'sum__num, East',
      value: [BASE_TIMESTAMP, 100],
    },
    {
      seriesId: '1 week ago, East',
      seriesName: '1 week ago, East',
      value: [BASE_TIMESTAMP, 1.25],
    },
  ]);

  expect(result).toContain('$ 100');
  expect(result).toContain('1.25');
  expect(result).not.toContain('$ 1.25');
});

test('tooltip keeps the metric format when a dimension value equals the offset', () => {
  // A groupby value can legitimately read like the configured offset, giving a *base*
  // series called `sum__num, 1 week ago`. Matching the rendered name would classify it
  // as derived and strip its currency; `label_map` leads with the metric, not the
  // offset, so it stays a base row.
  const chartProps = createTestChartProps({
    formData: {
      metric: 'sum__num',
      metrics: ['sum__num'],
      groupby: ['region'],
      richTooltip: true,
      time_compare: ['1 week ago'],
      comparison_type: ComparisonType.Percentage,
    },
    queriesData: [
      createTestQueryData(
        [
          {
            'sum__num, 1 week ago': 100,
            '1 week ago, 1 week ago': 0.25,
            __timestamp: BASE_TIMESTAMP,
          },
        ],
        {
          label_map: {
            // The region is named "1 week ago"; the metric still leads the base entry.
            'sum__num, 1 week ago': ['sum__num', '1 week ago'],
            // Its derived counterpart leads with the offset.
            '1 week ago, 1 week ago': ['1 week ago', '1 week ago'],
          },
        },
      ),
    ],
    datasource: {
      verboseMap: {},
      columnFormats: {},
      currencyFormats: {
        sum__num: { symbol: 'USD', symbolPosition: 'prefix' },
      },
    },
  });

  const { echartOptions } = transformProps(chartProps);
  const { tooltip } = echartOptions as unknown as TooltipFormatterOptions;

  const result = tooltip.formatter([
    {
      seriesId: 'sum__num, 1 week ago',
      seriesName: 'sum__num, 1 week ago',
      value: [BASE_TIMESTAMP, 100],
    },
    {
      seriesId: '1 week ago, 1 week ago',
      seriesName: '1 week ago, 1 week ago',
      value: [BASE_TIMESTAMP, 0.25],
    },
  ]);

  // The base row keeps its currency even though its name ends in the offset, and the
  // genuinely derived row is still formatted as a percentage.
  expect(result).toContain('$ 100');
  expect(result).toContain('25.00%');
});

test('tooltip keeps the metric format on a Difference time comparison', () => {
  // Difference is `source - compare`, which stays in the metric's units, so unlike
  // Percentage and Ratio it must keep the currency format.
  const chartProps = createTestChartProps({
    formData: {
      metric: 'sum__num',
      metrics: ['sum__num'],
      richTooltip: true,
      time_compare: ['1 week ago'],
      comparison_type: ComparisonType.Difference,
    },
    queriesData: [
      createTestQueryData(
        [{ sum__num: 100, '1 week ago': 25, __timestamp: BASE_TIMESTAMP }],
        { label_map: { sum__num: ['sum__num'], '1 week ago': ['1 week ago'] } },
      ),
    ],
    datasource: {
      verboseMap: {},
      columnFormats: {},
      currencyFormats: {
        sum__num: { symbol: 'USD', symbolPosition: 'prefix' },
      },
    },
  });

  const { echartOptions } = transformProps(chartProps);
  const { tooltip } = echartOptions as unknown as TooltipFormatterOptions;

  const result = tooltip.formatter([
    {
      seriesId: 'sum__num',
      seriesName: 'sum__num',
      value: [BASE_TIMESTAMP, 100],
    },
    {
      seriesId: '1 week ago',
      seriesName: '1 week ago',
      value: [BASE_TIMESTAMP, 25],
    },
  ]);

  expect(result).toContain('$ 100');
  expect(result).toContain('$ 25');
});

// See docs/decisions/echarts-category-axis-ordering.md.
function categoryChartProps(
  records: { dim: string; metric: number }[],
  formDataOverrides: Partial<EchartsTimeseriesFormData> = {},
) {
  return createTestChartProps({
    formData: {
      metrics: ['metric'],
      groupby: [],
      x_axis: 'dim',
      ...formDataOverrides,
    },
    queriesData: [
      createTestQueryData(records, {
        colnames: ['dim', 'metric'],
        coltypes: [GenericDataType.String, GenericDataType.Numeric],
      }),
    ],
  });
}

test('natural sort of a category x-axis (#35853) reorders numeric-like string dimension values numerically, not lexicographically', () => {
  const chartProps = categoryChartProps([
    { dim: '10', metric: 4 },
    { dim: '2', metric: 2 },
    { dim: '1', metric: 1 },
  ]);

  const { echartOptions } = transformProps(chartProps);
  const series = echartOptions.series as SeriesOption[];
  const data = series[0].data as [string, number][];

  expect(data.map(row => row[0])).toEqual(['1', '2', '10']);
  expect(data.map(row => row[1])).toEqual([1, 2, 4]);
});

test('natural sort of a category x-axis (#35853) still sorts when colorByPrimaryAxis wraps points as {value, itemStyle} objects', () => {
  const chartProps = categoryChartProps(
    [
      { dim: '202410', metric: 4 },
      { dim: '202401', metric: 1 },
      { dim: '202402', metric: 2 },
    ],
    { colorByPrimaryAxis: true },
  );

  const { echartOptions } = transformProps(chartProps);
  const series = echartOptions.series as SeriesOption[];
  const data = series[0].data as { value: [string, number] }[];

  expect(data.map(row => row.value[0])).toEqual(['202401', '202402', '202410']);
});

test('natural sort of a category x-axis (#35853) keeps distinct dimension values distinct beyond Number.MAX_SAFE_INTEGER', () => {
  // These two strings convert to the same Number.
  const chartProps = categoryChartProps([
    { dim: '9007199254740993', metric: 2 },
    { dim: '9007199254740992', metric: 1 },
  ]);

  const { echartOptions } = transformProps(chartProps);
  const series = echartOptions.series as SeriesOption[];
  const data = series[0].data as [string, number][];

  expect(data.map(row => row[0])).toEqual([
    '9007199254740992',
    '9007199254740993',
  ]);
});

function sortedDims(dims: string[]): string[] {
  const chartProps = categoryChartProps(
    dims.map((dim, i) => ({ dim, metric: i })),
  );
  const { echartOptions } = transformProps(chartProps);
  const series = echartOptions.series as SeriesOption[];
  return (series[0].data as [string, number][]).map(row => row[0]);
}

test('natural sort of a category x-axis (#35853) sorts decimal dimension values numerically (numeric mode)', () => {
  expect(sortedDims(['10.25', '2', '1.5'])).toEqual(['1.5', '2', '10.25']);
});

test('natural sort of a category x-axis (#35853) sorts an empty category before numeric categories', () => {
  // Number('') is zero, which would place the empty label after -1.5.
  expect(sortedDims(['0', '', '-1.5'])).toEqual(['', '-1.5', '0']);
});

test('natural sort of a category x-axis (#35853) sorts negative integer dimension values numerically', () => {
  expect(sortedDims(['-1', '-2', '-10'])).toEqual(['-10', '-2', '-1']);
});

test('natural sort of a category x-axis (#35853) sorts negative decimal dimension values numerically (numeric mode)', () => {
  expect(sortedDims(['2', '-1.5', '-3'])).toEqual(['-3', '-1.5', '2']);
});

test('natural sort of a category x-axis (#35853) sorts a column mixing signs, integers and decimals numerically', () => {
  expect(sortedDims(['10', '-2.5', '0.75', '-10', '3'])).toEqual([
    '-10',
    '-2.5',
    '0.75',
    '3',
    '10',
  ]);
});

test('natural sort of a category x-axis (#35853) falls back to lexicographic order when a decimal column has a non-numeric value', () => {
  expect(sortedDims(['2', 'n/a', '10.5'])).toEqual(['10.5', '2', 'n/a']);
});

test('natural sort of a category x-axis (#35853) does not reorder a temporal x-axis', () => {
  const ts1 = 1745784000000;
  const ts2 = 1745870400000;
  const chartProps = createTestChartProps({
    formData: {
      metrics: ['metric'],
      granularity_sqla: 'ds',
      x_axis: '__timestamp',
    },
    queriesData: [
      createTestQueryData(
        [
          { __timestamp: ts2, metric: 20 },
          { __timestamp: ts1, metric: 10 },
        ],
        {
          colnames: ['__timestamp', 'metric'],
          coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
        },
      ),
    ],
  });

  const { echartOptions } = transformProps(chartProps);
  const series = echartOptions.series as SeriesOption[];
  const data = series[0].data as [number, number][];

  expect(data.map(row => row[0])).toEqual([ts2, ts1]);
});

test('natural sort of a category x-axis (#35853) does not reorder a Bar series category axis', () => {
  const chartProps = categoryChartProps(
    [
      { dim: '202410', metric: 4 },
      { dim: '202401', metric: 1 },
      { dim: '202402', metric: 2 },
    ],
    { seriesType: EchartsTimeseriesSeriesType.Bar },
  );

  const { echartOptions } = transformProps(chartProps);
  const series = echartOptions.series as SeriesOption[];
  const data = series[0].data as [string, number][];

  expect(data.map(row => row[0])).toEqual(['202410', '202401', '202402']);
});

test('natural sort of a category x-axis (#35853) keeps a consistent (lexicographic) order across a column mixing numeric-like and non-numeric strings', () => {
  // Mixing numeric and text comparisons by pair can create a cycle.
  // 2 precedes 10 numerically, while 10 precedes 15x and 15x precedes 2 as text.
  const expected = ['10', '15x', '2'];
  expect(sortedDims(['2', '15x', '10'])).toEqual(expected);
  expect(sortedDims(['15x', '10', '2'])).toEqual(expected);
});

test('natural sort of a category x-axis (#35853) computes the percent-change baseline from the sorted, on-screen order', () => {
  // The first query row arrives last on screen and must not set the baseline.
  const chartProps = categoryChartProps(
    [
      { dim: '202410', metric: 4 },
      { dim: '202401', metric: 1 },
      { dim: '202402', metric: 2 },
    ],
    {
      rebasePercentChange: true,
    } as unknown as Partial<EchartsTimeseriesFormData>,
  );

  const { echartOptions } = transformProps(chartProps);
  const series = echartOptions.series as SeriesOption[];
  const data = series[0].data as [string, number][];

  expect(data.map(row => row[0])).toEqual(['202401', '202402', '202410']);
  expect(data.map(row => row[1])).toEqual([0, 1, 3]);
});

test('natural sort of a category x-axis (#35853) skips the natural sort when a cumulative/rolling operator is active', () => {
  const chartProps = categoryChartProps(
    [
      { dim: '1', metric: 1 },
      { dim: '10', metric: 2 },
      { dim: '2', metric: 3 },
    ],
    {
      rolling_type: 'cumsum',
    } as unknown as Partial<EchartsTimeseriesFormData>,
  );

  const { echartOptions } = transformProps(chartProps);
  const series = echartOptions.series as SeriesOption[];
  const data = series[0].data as [string, number][];

  expect(data.map(row => row[0])).toEqual(['1', '10', '2']);
});

test('natural sort of a category x-axis (#35853) skips the natural sort when x_axis_sort already orders categories by a metric', () => {
  // Simulate the backend returning rows ordered by metric.
  const chartProps = categoryChartProps(
    [
      { dim: '202402', metric: 1 },
      { dim: '202401', metric: 5 },
      { dim: '202410', metric: 10 },
    ],
    {
      xAxisSort: 'metric',
      xAxisSortAsc: true,
    } as unknown as Partial<EchartsTimeseriesFormData>,
  );

  const { echartOptions } = transformProps(chartProps);
  const series = echartOptions.series as SeriesOption[];
  const data = series[0].data as [string, number][];

  expect(data.map(row => row[0])).toEqual(['202402', '202401', '202410']);
});

test('natural sort of a category x-axis (#35853) skips the natural sort when x_axis_sort explicitly orders the x-axis column itself, descending', () => {
  // Simulate the backend returning rows ordered by category descending.
  const chartProps = categoryChartProps(
    [
      { dim: '202410', metric: 3 },
      { dim: '202402', metric: 2 },
      { dim: '202401', metric: 1 },
    ],
    {
      xAxisSort: 'dim',
      xAxisSortAsc: false,
    } as unknown as Partial<EchartsTimeseriesFormData>,
  );

  const { echartOptions } = transformProps(chartProps);
  const series = echartOptions.series as SeriesOption[];
  const data = series[0].data as [string, number][];

  expect(data.map(row => row[0])).toEqual(['202410', '202402', '202401']);
});

test('uses authorized chart display labels in timeseries legends and tooltips', () => {
  const datasource = withChartDisplayLabels(
    { chart_display_labels: { '12': { sum__num: 'Population' } } },
    12,
  );
  const normalizedProps = new ChartProps({ datasource, theme: supersetTheme });
  const chartProps = createTestChartProps({
    formData: { metrics: ['sum__num'], richTooltip: true },
    queriesData: [
      createTestQueryData([{ sum__num: 1000, __timestamp: BASE_TIMESTAMP }], {
        label_map: { sum__num: ['sum__num'] },
      }),
    ],
    datasource: normalizedProps.datasource,
  });

  const { echartOptions } = transformProps(chartProps);
  expect(echartOptions.series).toEqual(
    expect.arrayContaining([expect.objectContaining({ name: 'Population' })]),
  );
  const { tooltip } = echartOptions as unknown as TooltipFormatterOptions;
  expect(
    tooltip.formatter([
      {
        seriesId: 'Population',
        seriesName: 'Population',
        value: [BASE_TIMESTAMP, 1000],
      },
    ]),
  ).toContain('Population');
  expect(chartProps.queriesData[0].data[0]).toEqual({
    sum__num: 1000,
    __timestamp: BASE_TIMESTAMP,
  });
});

test('applies user-defined minimum interval to both axes', () => {
  const queriesData: ChartDataResponseResult[] = [
    createTestQueryData(
      createTestData([{ 'Series A': 1 }, { 'Series A': 2 }], {
        intervalMs: 300000000,
      }),
    ),
  ];

  const chartProps = createTestChartProps({
    formData: {
      ...baseFormDataHorizontalBar,
      orientation: OrientationType.Vertical,
      xAxisMinInterval: 86400000,
      yAxisMinInterval: 1,
    },
    queriesData,
  });

  const { echartOptions } = transformProps(chartProps);
  expect((echartOptions.xAxis as any).minInterval).toBe(86400000);
  expect((echartOptions.yAxis as any).minInterval).toBe(1);
});

test('swaps the minimum interval of both axes for horizontal bar charts', () => {
  const queriesData: ChartDataResponseResult[] = [
    createTestQueryData(
      createTestData([{ 'Series A': 1 }, { 'Series A': 2 }], {
        intervalMs: 300000000,
      }),
    ),
  ];

  const chartProps = createTestChartProps({
    formData: {
      ...baseFormDataHorizontalBar,
      xAxisMinInterval: 86400000,
      yAxisMinInterval: 1,
    },
    queriesData,
  });

  const { echartOptions } = transformProps(chartProps);
  expect((echartOptions.xAxis as any).minInterval).toBe(1);
  expect((echartOptions.yAxis as any).minInterval).toBe(86400000);
});

test('ignores empty or invalid minimum interval values', () => {
  const queriesData: ChartDataResponseResult[] = [
    createTestQueryData(
      createTestData([{ 'Series A': 1 }, { 'Series A': 2 }], {
        intervalMs: 300000000,
      }),
    ),
  ];

  const chartProps = createTestChartProps({
    formData: {
      ...baseFormDataHorizontalBar,
      orientation: OrientationType.Vertical,
      xAxisMinInterval: '',
      yAxisMinInterval: 'not a number',
    },
    queriesData,
  });

  const { echartOptions } = transformProps(chartProps);
  expect((echartOptions.yAxis as any).minInterval).toBeUndefined();
  expect((echartOptions.xAxis as any).minInterval).toBe(0);
});

test.each([
  ['null', null],
  ['undefined', undefined],
  ['zero', 0],
  ['a negative number', -1],
  ['a non-finite number', Number.NaN],
])('ignores %s as a minimum interval', (_label, value) => {
  const queriesData: ChartDataResponseResult[] = [
    createTestQueryData(
      createTestData([{ 'Series A': 1 }, { 'Series A': 2 }], {
        intervalMs: 300000000,
      }),
    ),
  ];

  const chartProps = createTestChartProps({
    formData: {
      ...baseFormDataHorizontalBar,
      orientation: OrientationType.Vertical,
      xAxisMinInterval: value,
      yAxisMinInterval: value,
    },
    queriesData,
  });

  const { echartOptions } = transformProps(chartProps);
  // The y-axis drops the property entirely, while the x-axis falls back to the
  // time grain derived interval, which is 0 without a time grain.
  expect((echartOptions.yAxis as any).minInterval).toBeUndefined();
  expect((echartOptions.xAxis as any).minInterval).toBe(0);
});

test.each([
  [TimeGranularity.MINUTE, false, 60000],
  [TimeGranularity.MINUTE, true, 60000],
  [TimeGranularity.QUARTER, false, 3600 * 1000 * 24 * 31 * 3],
  [TimeGranularity.QUARTER, true, 3600 * 1000 * 24 * 31 * 3],
  [TimeGranularity.QUARTER_YEAR, false, 3600 * 1000 * 24 * 31 * 3],
  [TimeGranularity.QUARTER_YEAR, true, 3600 * 1000 * 24 * 31 * 3],
])(
  'derives the x-axis interval from time grain %s (forceMaxInterval: %s)',
  (timeGrainSqla, forceMaxInterval, interval) => {
    const queriesData: ChartDataResponseResult[] = [
      createTestQueryData(
        createTestData([{ 'Series A': 1 }, { 'Series A': 2 }], {
          intervalMs: interval,
        }),
        {
          colnames: ['Series A', '__timestamp'],
          coltypes: [GenericDataType.Numeric, GenericDataType.Temporal],
        },
      ),
    ];

    const chartProps = createTestChartProps({
      formData: {
        ...baseFormDataHorizontalBar,
        orientation: OrientationType.Vertical,
        timeGrainSqla,
        forceMaxInterval,
        xAxisLabelRotation: 45,
      },
      queriesData,
    });

    const { echartOptions } = transformProps(chartProps);
    const xAxis = echartOptions.xAxis as {
      type?: string;
      minInterval?: number;
      maxInterval?: number;
    };
    expect(xAxis.type).toBe('time');
    expect(xAxis.minInterval).toBe(forceMaxInterval ? 0 : interval);
    expect(xAxis.maxInterval).toBe(forceMaxInterval ? interval : undefined);
  },
);

test.each([
  ['a numeric string', '86400000', 86400000],
  ['a decimal value', 0.5, 0.5],
])('accepts %s as a minimum interval', (_label, value, expected) => {
  const queriesData: ChartDataResponseResult[] = [
    createTestQueryData(
      createTestData([{ 'Series A': 1 }, { 'Series A': 2 }], {
        intervalMs: 300000000,
      }),
    ),
  ];

  const chartProps = createTestChartProps({
    formData: {
      ...baseFormDataHorizontalBar,
      orientation: OrientationType.Vertical,
      yAxisMinInterval: value,
    },
    queriesData,
  });

  const { echartOptions } = transformProps(chartProps);
  expect((echartOptions.yAxis as any).minInterval).toBe(expected);
});

test.each<[string | undefined, TimeGranularity]>([
  [undefined, TimeGranularity.DAY],
  [SMART_DATE_ID, TimeGranularity.DAY],
  [SMART_DATE_ID, TimeGranularity.DATE],
  [SMART_DATE_ID, TimeGranularity.WEEK],
  ['%d/%m/%Y', TimeGranularity.DAY],
])(
  '#45489 gives boundaries standalone dates and hides colliding ticks (%s, %s)',
  (xAxisTimeFormat, timeGrainSqla) => {
    getTimeFormatterRegistry().registerValue(
      SMART_DATE_ID,
      createSmartDateFormatter(),
    );
    const timestamps = [
      Date.UTC(2014, 2, 5),
      Date.UTC(2016, 0, 1),
      Date.UTC(2026, 0, 1),
      Date.UTC(2026, 7, 17),
    ];
    const { echartOptions } = transformProps(
      createTestChartProps({
        width: 1200,
        formData: {
          granularity_sqla: 'ds',
          timeGrainSqla,
          xAxisTimeFormat,
        },
        queriesData: [
          createTestQueryData(
            timestamps.map(__timestamp => ({ __timestamp, sales: 1 })),
            {
              colnames: ['__timestamp', 'sales'],
              coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
            },
          ),
        ],
      }),
    );
    const { formatter } = (
      echartOptions.xAxis as {
        axisLabel: { formatter: (value: number) => string };
      }
    ).axisLabel;

    expect(timestamps.map(formatter)).toEqual(
      xAxisTimeFormat === '%d/%m/%Y'
        ? ['05/03/2014', '01/01/2016', '', '17/08/2026']
        : ['Wed 5 Mar 2014', '2016', '', 'Mon 17 Aug 2026'],
    );
  },
);

test.each([0, 500])(
  '#45489 uses the plot width after a %spx Y-axis title margin',
  yAxisTitleMargin => {
    getTimeFormatterRegistry().registerValue(
      SMART_DATE_ID,
      createSmartDateFormatter(),
    );
    const timestamps = [
      Date.UTC(2014, 2, 5),
      Date.UTC(2016, 0, 1),
      Date.UTC(2026, 7, 17),
    ];
    const { echartOptions } = transformProps(
      createTestChartProps({
        width: 1200,
        formData: {
          granularity_sqla: 'ds',
          timeGrainSqla: TimeGranularity.DAY,
          xAxisTimeFormat: SMART_DATE_ID,
          yAxisTitle: 'Sales',
          yAxisTitlePosition: 'Left',
          yAxisTitleMargin,
        },
        queriesData: [
          createTestQueryData(
            timestamps.map(__timestamp => ({ __timestamp, sales: 1 })),
            {
              colnames: ['__timestamp', 'sales'],
              coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
            },
          ),
        ],
      }),
    );
    const { formatter } = (
      echartOptions.xAxis as {
        axisLabel: { formatter: (value: number) => string };
      }
    ).axisLabel;

    expect(timestamps.map(formatter)).toEqual([
      'Wed 5 Mar 2014',
      yAxisTitleMargin === 0 ? '2016' : '',
      'Mon 17 Aug 2026',
    ]);
  },
);

test.each([0, 30])(
  '#45489 retains hour precision at a boundary offset of %s minutes',
  minute => {
    const timestamps = [
      Date.UTC(2026, 7, 17, 9, minute),
      Date.UTC(2026, 7, 17, 15, minute),
    ];
    const { echartOptions } = transformProps(
      createTestChartProps({
        width: 1200,
        formData: {
          granularity_sqla: 'ds',
          timeGrainSqla: TimeGranularity.HOUR,
          xAxisTimeFormat: SMART_DATE_ID,
        },
        queriesData: [
          createTestQueryData(
            timestamps.map(__timestamp => ({ __timestamp, sales: 1 })),
            {
              colnames: ['__timestamp', 'sales'],
              coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
            },
          ),
        ],
      }),
    );
    const { formatter } = (
      echartOptions.xAxis as {
        axisLabel: { formatter: (value: number) => string };
      }
    ).axisLabel;

    expect(timestamps.map(formatter)).toEqual([
      `2026-08-17 09:${minute === 0 ? '00' : '30'}`,
      `2026-08-17 15:${minute === 0 ? '00' : '30'}`,
    ]);
  },
);

type VerboseNameTestSeries = {
  id?: string;
  name?: string;
  stack?: string;
  itemStyle?: { color?: string };
  data: [number, number][];
  label: {
    formatter: (params: {
      value: [number, number];
      dataIndex: number;
      seriesIndex: number;
      seriesName?: string;
    }) => string;
  };
};

const verboseNameQueriesData: ChartDataResponseResult[] = [
  createTestQueryData(
    [
      {
        __timestamp: BASE_TIMESTAMP,
        'sum__sales, PS4': 50,
        'sum__sales, Xbox': 40,
        'count, PS4': 6,
        'count, Xbox': 4,
      },
    ],
    {
      colnames: [
        '__timestamp',
        'sum__sales, PS4',
        'sum__sales, Xbox',
        'count, PS4',
        'count, Xbox',
      ],
      coltypes: [
        GenericDataType.Temporal,
        GenericDataType.Numeric,
        GenericDataType.Numeric,
        GenericDataType.Numeric,
        GenericDataType.Numeric,
      ],
      label_map: {
        'sum__sales, PS4': ['sum__sales', 'PS4'],
        'sum__sales, Xbox': ['sum__sales', 'Xbox'],
        'count, PS4': ['count', 'PS4'],
        'count, Xbox': ['count', 'Xbox'],
      },
    },
  ),
];

test('shows the metric verbose name in series names with several metrics and a groupby', () => {
  const chartProps = createTestChartProps({
    formData: {
      metrics: ['sum__sales', 'count'],
      groupby: ['platform'],
      richTooltip: true,
    },
    queriesData: verboseNameQueriesData,
    datasource: {
      verboseMap: { sum__sales: 'NA Sales' },
      columnFormats: { sum__sales: '.2%' },
    },
  });

  const { echartOptions, labelMap, legendData } = transformProps(chartProps);
  const series = echartOptions.series as VerboseNameTestSeries[];
  // series are ordered by value, so compare the names sorted
  const expectedNames = [
    'NA Sales, PS4',
    'NA Sales, Xbox',
    'count, PS4',
    'count, Xbox',
  ].sort();

  expect(series.map(s => s.name).sort()).toEqual(expectedNames);
  expect(series.map(s => s.id).sort()).toEqual(expectedNames);
  expect([...(legendData ?? [])].sort()).toEqual(expectedNames);
  // cross-filters and drill-by resolve the clicked (rendered) series name
  expect(labelMap['NA Sales, PS4']).toEqual(['sum__sales', 'PS4']);
  expect(labelMap['count, Xbox']).toEqual(['count', 'Xbox']);

  // the tooltip shows the verbose name and keeps the metric's own format
  const { tooltip } = echartOptions as unknown as TooltipFormatterOptions;
  const tooltipHtml = tooltip.formatter([
    {
      seriesId: 'NA Sales, PS4',
      seriesName: 'NA Sales, PS4',
      value: [BASE_TIMESTAMP, 0.5],
    },
    {
      seriesId: 'count, PS4',
      seriesName: 'count, PS4',
      value: [BASE_TIMESTAMP, 6],
    },
  ]);
  expect(tooltipHtml).toContain('NA Sales, PS4');
  expect(tooltipHtml).toContain('50.00%');
  expect(tooltipHtml).not.toContain('sum__sales');
});

test('keeps the label color saved under the raw series name when a metric gains a verbose name', () => {
  const namespace = CategoricalColorNamespace.getNamespace();
  // a dashboard label color saved before the metric had a verbose name
  namespace.setColor('sum__sales, PS4', '#123456');
  try {
    const series = transformProps(
      createTestChartProps({
        formData: { metrics: ['sum__sales', 'count'], groupby: ['platform'] },
        queriesData: verboseNameQueriesData,
        datasource: { verboseMap: { sum__sales: 'NA Sales' } },
      }),
    ).echartOptions.series as VerboseNameTestSeries[];

    expect(series.find(s => s.name === 'NA Sales, PS4')?.itemStyle?.color).toBe(
      '#123456',
    );
    expect(
      series.find(s => s.name === 'NA Sales, Xbox')?.itemStyle?.color,
    ).not.toBe('#123456');
  } finally {
    namespace.resetColors();
  }
});

test('keeps the raw name of a series whose verbose display name is already taken', () => {
  // `sum__sales` and `sum__revenue` share a verbose name, and `count` is
  // given the raw label of `sum__sales`
  const chartProps = createTestChartProps({
    formData: {
      metrics: ['sum__sales', 'sum__revenue', 'count'],
      groupby: ['platform'],
    },
    queriesData: [
      createTestQueryData(
        [
          {
            __timestamp: BASE_TIMESTAMP,
            'sum__sales, PS4': 50,
            'sum__revenue, PS4': 70,
            'count, PS4': 6,
          },
        ],
        {
          label_map: {
            'sum__sales, PS4': ['sum__sales', 'PS4'],
            'sum__revenue, PS4': ['sum__revenue', 'PS4'],
            'count, PS4': ['count', 'PS4'],
          },
        },
      ),
    ],
    datasource: {
      verboseMap: {
        sum__sales: 'Sales',
        sum__revenue: 'Sales',
        count: 'sum__sales',
      },
    },
  });

  const { echartOptions, labelMap, legendData } = transformProps(chartProps);
  const series = echartOptions.series as VerboseNameTestSeries[];
  const names = series.map(s => s.name);

  // every series keeps a distinct name
  expect(new Set(names).size).toBe(3);
  expect([...(legendData ?? [])].sort()).toEqual([...names].sort());
  // one claimant of `Sales, PS4` gets it, the other keeps its raw name
  expect(names.filter(name => name === 'Sales, PS4')).toHaveLength(1);
  const [renamedKey] = labelMap['Sales, PS4'];
  const otherKey = renamedKey === 'sum__sales' ? 'sum__revenue' : 'sum__sales';
  expect(names).toContain(`${otherKey}, PS4`);
  // `count` would take the raw name of a sum__sales series, so it stays raw
  expect(names).toContain('count, PS4');
  // each rendered name resolves to its own series tuple
  names.forEach(name => {
    const [metric] = labelMap[name!];
    const value = series.find(s => s.name === name)?.data[0][1];
    expect(value).toBe({ sum__sales: 50, sum__revenue: 70, count: 6 }[metric]);
  });
});

test('picks the same series to keep a shared verbose name whatever the metric order', () => {
  const metricValues: Record<string, number> = {
    sum__sales: 50,
    sum__revenue: 70,
  };
  const getNames = (metrics: string[]) => {
    const keys = metrics.map(metric => `${metric}, PS4`);
    const { echartOptions, labelMap } = transformProps(
      createTestChartProps({
        formData: { metrics, groupby: ['platform'] },
        queriesData: [
          createTestQueryData(
            [
              {
                __timestamp: BASE_TIMESTAMP,
                ...Object.fromEntries(
                  metrics.map((metric, i) => [keys[i], metricValues[metric]]),
                ),
              },
            ],
            {
              label_map: Object.fromEntries(
                metrics.map((metric, i) => [keys[i], [metric, 'PS4']]),
              ),
            },
          ),
        ],
        datasource: {
          verboseMap: { sum__sales: 'Sales', sum__revenue: 'Sales' },
        },
      }),
    );
    const names = (echartOptions.series as VerboseNameTestSeries[])
      .map(s => s.name)
      .sort();
    return { names, sharedNameOwner: labelMap['Sales, PS4'] };
  };

  const forward = getNames(['sum__sales', 'sum__revenue']);
  const reversed = getNames(['sum__revenue', 'sum__sales']);

  expect(forward.names).toEqual(['Sales, PS4', 'sum__sales, PS4']);
  expect(forward.sharedNameOwner).toEqual(['sum__revenue', 'PS4']);
  expect(reversed).toEqual(forward);
});

test.each([
  ['a legend state', { legendState: { 'Sales, PS4': true } }, {}],
  [
    'a value sort with swapped values',
    {},
    { sortSeriesType: 'sum', sortSeriesAscending: true },
  ],
])(
  'picks the same series to keep a shared verbose name across metric orders with %s',
  (_label, extraProps, extraFormData) => {
    const getNames = (metrics: string[], values: number[]) => {
      const keys = metrics.map(metric => `${metric}, PS4`);
      const { echartOptions, labelMap } = transformProps({
        ...createTestChartProps({
          formData: { metrics, groupby: ['platform'], ...extraFormData },
          queriesData: [
            createTestQueryData(
              [
                {
                  __timestamp: BASE_TIMESTAMP,
                  ...Object.fromEntries(keys.map((key, i) => [key, values[i]])),
                },
              ],
              {
                label_map: Object.fromEntries(
                  metrics.map((metric, i) => [keys[i], [metric, 'PS4']]),
                ),
              },
            ),
          ],
          datasource: {
            verboseMap: { sum__sales: 'Sales', sum__revenue: 'Sales' },
          },
        }),
        ...extraProps,
      });
      const names = (echartOptions.series as VerboseNameTestSeries[])
        .map(s => s.name)
        .sort();
      return { names, sharedNameOwner: labelMap['Sales, PS4'] };
    };

    // the first metric listed is also the smaller one, so a value sort looks
    // it up first in both orders
    const forward = getNames(['sum__sales', 'sum__revenue'], [50, 70]);
    const reversed = getNames(['sum__revenue', 'sum__sales'], [50, 70]);

    expect(forward.names).toEqual(['Sales, PS4', 'sum__sales, PS4']);
    expect(forward.sharedNameOwner).toEqual(['sum__revenue', 'PS4']);
    expect(reversed).toEqual(forward);
  },
);

test('a label map key renamed away in the data does not claim a shared verbose name', () => {
  // the datasource gives `sum__revenue, PS4` a verbose name of its own, so its
  // data column is renamed and only `sum__sales, PS4` renders as `Sales, PS4`
  const { echartOptions, labelMap } = transformProps(
    createTestChartProps({
      formData: {
        metrics: ['sum__sales', 'sum__revenue'],
        groupby: ['platform'],
      },
      queriesData: [
        createTestQueryData(
          [
            {
              __timestamp: BASE_TIMESTAMP,
              'sum__sales, PS4': 50,
              'sum__revenue, PS4': 70,
            },
          ],
          {
            label_map: {
              'sum__sales, PS4': ['sum__sales', 'PS4'],
              'sum__revenue, PS4': ['sum__revenue', 'PS4'],
            },
          },
        ),
      ],
      datasource: {
        verboseMap: {
          sum__sales: 'Sales',
          sum__revenue: 'Sales',
          'sum__revenue, PS4': 'Console revenue',
        },
      },
    }),
  );
  const names = (echartOptions.series as VerboseNameTestSeries[])
    .map(s => s.name)
    .sort();

  expect(names).toEqual(['Console revenue', 'Sales, PS4']);
  expect(labelMap['Sales, PS4']).toEqual(['sum__sales', 'PS4']);
});

test('counts a visible series renamed by a metric verbose name in the stacked total', () => {
  // legendState is keyed by the rendered (verbose) series names
  const chartProps = {
    ...createTestChartProps({
      formData: {
        metrics: ['sum__sales', 'count'],
        groupby: ['platform'],
        stack: StackControlsValue.Stack,
        onlyTotal: true,
        showValue: true,
      },
      queriesData: verboseNameQueriesData,
      datasource: { verboseMap: { sum__sales: 'NA Sales' } },
    }),
    legendState: {
      'NA Sales, PS4': true,
      'NA Sales, Xbox': false,
      'count, PS4': true,
      'count, Xbox': false,
    },
  };

  const series = transformProps(chartProps).echartOptions
    .series as VerboseNameTestSeries[];
  const labels = series.map((s, seriesIndex) =>
    s.label.formatter({
      value: s.data[0],
      dataIndex: 0,
      seriesIndex,
      seriesName: s.name,
    }),
  );

  // 50 (NA Sales, PS4) + 6 (count, PS4); the hidden Xbox series are excluded
  expect(labels.filter(Boolean)).toEqual(['56']);
});

test('ignores legend state saved under the raw name once a metric gains a verbose name', () => {
  // the legend state predates the verbose name, so it is keyed by the raw
  // series names; the legend draws the renamed series as selected
  const chartProps = {
    ...createTestChartProps({
      formData: {
        metrics: ['sum__sales', 'count'],
        groupby: ['platform'],
        stack: StackControlsValue.Stack,
        onlyTotal: true,
        showValue: true,
      },
      queriesData: verboseNameQueriesData,
      datasource: { verboseMap: { sum__sales: 'NA Sales' } },
    }),
    legendState: {
      'sum__sales, PS4': false,
      'sum__sales, Xbox': false,
      'count, PS4': true,
      'count, Xbox': false,
    },
  };

  const { echartOptions } = transformProps(chartProps);
  const series = echartOptions.series as VerboseNameTestSeries[];
  const labels = series.map((s, seriesIndex) =>
    s.label.formatter({
      value: s.data[0],
      dataIndex: 0,
      seriesIndex,
      seriesName: s.name,
    }),
  );

  // 50 (NA Sales, PS4) + 40 (NA Sales, Xbox) + 6 (count, PS4): the stale
  // raw-name entries no longer hide the NA Sales series from the total
  expect(labels.filter(Boolean)).toEqual(['96']);
  // and the legend draws them selected
  const legend = echartOptions.legend as {
    selected?: Record<string, boolean>;
  };
  expect(legend.selected?.['NA Sales, PS4']).not.toBe(false);
  expect(legend.selected?.['NA Sales, Xbox']).not.toBe(false);
});

test('shows the metric verbose name on multi-metric time comparison series', () => {
  // ported from #37229
  const chartProps = createTestChartProps({
    formData: {
      metrics: ['sum__money', 'testing_count'],
      timeCompare: ['1 day ago', '1 week ago'],
      comparisonType: ComparisonType.Values,
    },
    queriesData: [
      createTestQueryData(
        [
          {
            __timestamp: BASE_TIMESTAMP,
            sum__money: 101,
            'sum__money, 1 day ago': 90,
            'sum__money, 1 week ago': 80,
            testing_count: 1,
            'testing_count, 1 day ago': 2,
            'testing_count, 1 week ago': 3,
          },
        ],
        {
          label_map: {
            sum__money: ['sum__money'],
            'sum__money, 1 day ago': ['sum__money', '1 day ago'],
            'sum__money, 1 week ago': ['sum__money', '1 week ago'],
            testing_count: ['testing_count'],
            'testing_count, 1 day ago': ['testing_count', '1 day ago'],
            'testing_count, 1 week ago': ['testing_count', '1 week ago'],
          },
        },
      ),
    ],
    datasource: { verboseMap: { testing_count: 'Testing count' } },
  });

  const { legendData } = transformProps(chartProps);

  expect([...(legendData ?? [])].sort()).toEqual(
    [
      'sum__money',
      'sum__money, 1 day ago',
      'sum__money, 1 week ago',
      'Testing count',
      'Testing count, 1 day ago',
      'Testing count, 1 week ago',
    ].sort(),
  );
});

test('leaves a dimension tuple alone when its first value reads like a metric with a verbose name', () => {
  // a single metric truncated from its columns: the label-map tuple carries
  // only the dimension values, the first of which happens to equal a metric
  const chartProps = createTestChartProps({
    formData: {
      metrics: ['sum__sales'],
      groupby: ['product', 'platform'],
    },
    queriesData: [
      createTestQueryData(
        [{ __timestamp: BASE_TIMESTAMP, 'sum__sales, PS4': 50 }],
        { label_map: { 'sum__sales, PS4': ['sum__sales', 'PS4'] } },
      ),
    ],
    datasource: { verboseMap: { sum__sales: 'NA Sales' } },
  });

  const { legendData } = transformProps(chartProps);

  expect(legendData).toEqual(['sum__sales, PS4']);
});

test('applies metric verbose names safely to dimension values matching prototype properties', () => {
  const chartProps = createTestChartProps({
    formData: {
      metrics: ['sales', 'constructor'],
      groupby: ['category', 'region'],
      stackDimension: 'category',
      stack: StackControlsValue.Stack,
    },
    queriesData: [
      createTestQueryData(
        [
          {
            __timestamp: BASE_TIMESTAMP,
            'sales, __proto__, East': 50,
            'constructor, constructor, East': 60,
          },
        ],
        {
          label_map: {
            'sales, __proto__, East': ['sales', '__proto__', 'East'],
            'constructor, constructor, East': [
              'constructor',
              'constructor',
              'East',
            ],
          },
        },
      ),
    ],
    // `constructor` has no verbose name, so it must not pick up
    // Object.prototype.constructor from a plain-object lookup
    datasource: { verboseMap: { sales: 'Total Sales' } },
  });

  const { echartOptions, labelMap } = transformProps(chartProps);
  const series = echartOptions.series as VerboseNameTestSeries[];

  expect(series.map(s => s.name)).toEqual([
    'Total Sales, __proto__, East',
    'constructor, constructor, East',
  ]);
  expect(series.map(s => s.stack)).toEqual(['__proto__', 'constructor']);
  expect(labelMap['Total Sales, __proto__, East']).toEqual([
    'sales',
    '__proto__',
    'East',
  ]);
});

const rows = [
  {
    __timestamp: BASE_TIMESTAMP,
    a: 1,
    a__yhat: null,
    a__yhat_lower: 0.5,
    a__yhat_upper: 1.5,
    b: 2,
  },
  {
    __timestamp: BASE_TIMESTAMP + 300000000,
    a: 3,
    a__yhat: null,
    a__yhat_lower: 2.5,
    a__yhat_upper: 3.5,
    b: 4,
  },
];

const totalLabels = (formData: Partial<EchartsTimeseriesFormData>) => {
  const chartProps = createTestChartProps({
    formData: {
      x_axis: '__timestamp',
      metrics: ['a', 'b'],
      groupby: [],
      stack: StackControlsValue.Stack,
      showValue: true,
      onlyTotal: true,
      ...formData,
    } as Partial<EchartsTimeseriesFormData>,
    queriesData: [createTestQueryData(rows)],
  });
  const series = transformProps(chartProps).echartOptions.series as {
    id?: string;
    label?: { formatter?: (params: unknown) => string };
    data: unknown[];
  }[];
  // ECharts passes each series' position in the rendered series array.
  return rows.map((_, dataIndex) =>
    series
      .map((entry, seriesIndex) => ({
        id: entry.id,
        label: entry.label?.formatter?.({
          value: entry.data[dataIndex],
          dataIndex,
          seriesIndex,
        }),
      }))
      .filter(({ label }) => label !== '' && label !== undefined),
  );
};

test('stack total labels with forecast confidence bands puts the stack total on the topmost series, not on one shifted by the dropped bands', () => {
  expect(totalLabels({})).toEqual([
    [{ id: 'a', label: '3' }],
    [{ id: 'a', label: '7' }],
  ]);
});

test('stack total labels with forecast confidence bands keeps the total when the stacked chart is also an area', () => {
  expect(totalLabels({ area: true })).toEqual([
    [{ id: 'a', label: '3' }],
    [{ id: 'a', label: '7' }],
  ]);
});

test.each([
  [174, 1],
  [280, 1],
  [174, 10_000_000_000],
  [280, 10_000_000_000],
])(
  'keeps the plot and both time boundaries inside a %ipx card with a right legend (scale %i)',
  (width, scale) => {
    const height = 320;
    const data = [1, 30].map(day => ({
      __timestamp: Date.UTC(2026, 8, day),
      sales: day * scale,
    }));
    const { echartOptions } = transformProps(
      createTestChartProps({
        width,
        height,
        formData: {
          ...formData,
          timeGrainSqla: TimeGranularity.DAY,
          seriesType: EchartsTimeseriesSeriesType.Line,
          legendOrientation: LegendOrientation.Right,
          legendType: LegendType.Scroll,
          showLegend: true,
          xAxisTitle: 'Date of observation (September 2026)',
          ...(scale > 1 && { yAxisFormat: ',.2f' }),
          yAxisTitle: 'Number of observations per group',
        },
        queriesData: [
          createTestQueryData(data, {
            colnames: ['__timestamp', 'sales'],
            coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
          }),
        ],
      }),
    );
    const right = getTimeseriesLegendMaxWidth(width);
    const maxWidth = width - TIMESERIES_CONSTANTS.gridOffsetLeft - right;
    expect(echartOptions.grid).toMatchObject({ right, containLabel: false });
    expect(echartOptions.yAxis).toMatchObject({
      name: 'Number of observations per group',
      axisLabel: { width: right, overflow: 'truncate' },
      nameTextStyle: { align: 'left' },
      nameTruncate: { maxWidth },
      tooltip: { show: true },
    });
    expect(echartOptions.xAxis).toMatchObject({
      name: 'Date of observation (September 2026)',
      nameTruncate: { maxWidth },
      tooltip: { show: true },
    });
    const chart = init(null, null, {
      height,
      width,
      renderer: 'svg',
      ssr: true,
    });
    try {
      chart.setOption(echartOptions);
      const [start, end] = data.map(row =>
        chart.convertToPixel({ xAxisIndex: 0 }, row.__timestamp),
      );
      expect(start).toBeLessThan(end);
      expect(end).toBeGreaterThanOrEqual(width - right);
      const axis = chart
        .getZr()
        .storage.getDisplayList()
        .filter(el => el.type === 'tspan' && !el.ignore);
      expect(axis.length).toBeGreaterThan(0);
      for (const label of axis) {
        const box = label.getBoundingRect().clone();
        if (label.transform) box.applyTransform(label.transform);
        expect(box.x).toBeGreaterThanOrEqual(0);
        expect(box.x + box.width).toBeLessThanOrEqual(width);
      }
    } finally {
      chart.dispose();
    }
  },
);

test.each([
  ['auto', true],
  ['0', false],
] as const)(
  'respects the %s interval for rotated ticks on a narrow time axis',
  (interval, hideOverlap) => {
    const { echartOptions } = transformProps(
      createTestChartProps({
        width: 174,
        height: 320,
        queriesData: [
          createTestQueryData([{ __timestamp: BASE_TIMESTAMP, sales: 1 }], {
            colnames: ['__timestamp', 'sales'],
            coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
          }),
        ],
        formData: {
          ...formData,
          timeGrainSqla: TimeGranularity.DAY,
          seriesType: EchartsTimeseriesSeriesType.Line,
          legendOrientation: LegendOrientation.Right,
          legendType: LegendType.Scroll,
          showLegend: true,
          xAxisLabelRotation: 90,
          xAxisLabelInterval: interval,
        },
      }),
    );
    expect(echartOptions.xAxis).toMatchObject({
      type: AxisType.Time,
      axisLabel: { hideOverlap },
    });
    // The 90° labels reserve 100px on the right, leaving 174 - 20 - 100.
    expect(echartOptions.yAxis).toMatchObject({ axisLabel: { width: 54 } });
  },
);

test.each([
  [640, null, 170],
  [240, 75, 75],
  [240, 0, 0],
] as const)(
  'preserves a wide grid or explicit legend margin at %ipx (margin %s)',
  (width, legendMargin, right) => {
    const { echartOptions } = transformProps(
      createTestChartProps({
        width,
        height: 320,
        formData: {
          ...formData,
          legendOrientation: LegendOrientation.Right,
          legendType: LegendType.Scroll,
          showLegend: true,
          legendMargin,
          yAxisTitle: 'Sales',
        },
      }),
    );
    expect(echartOptions.grid).toMatchObject({ right, containLabel: true });
    expect(echartOptions.yAxis).not.toHaveProperty('nameTruncate');
    expect(echartOptions.yAxis).not.toHaveProperty('axisLabel.width');
  },
);

const trendQueryData = createTestQueryData(
  createTestData([
    { East: 90, East__linear_trend: 86, West: 10, West__linear_trend: 14 },
    { East: 70, East__linear_trend: 78, West: 30, West__linear_trend: 22 },
    { East: 74, East__linear_trend: 70, West: 26, West__linear_trend: 30 },
  ]),
  {
    label_map: {
      East: ['East'],
      East__linear_trend: ['East__linear_trend'],
      West: ['West'],
      West__linear_trend: ['West__linear_trend'],
    },
  },
);

const transformTrends = (
  overrides: Partial<EchartsTimeseriesFormData> = {},
  config: Omit<Parameters<typeof createTestChartProps>[0], 'formData'> = {},
) =>
  transformProps(
    createTestChartProps({
      formData: {
        granularity_sqla: 'ds',
        metrics: ['sum__num'],
        groupby: ['region'],
        sortSeriesAscending: true,
        ...overrides,
      },
      queriesData: [trendQueryData],
      ...config,
    }),
  );

const trendSeriesOf = (transformed: ReturnType<typeof transformProps>) =>
  (transformed.echartOptions.series as SeriesOption[]).filter(({ id }) =>
    String(id).endsWith('__linear_trend'),
  );

test('trend lines are drawn last and share the legend entry of their series', () => {
  const transformed = transformTrends();
  const series = transformed.echartOptions.series as (SeriesOption & {
    itemStyle?: { color?: string };
    lineStyle?: { color?: string };
  })[];
  expect(series.map(({ id, name }) => [id, name])).toEqual([
    ['East', 'East'],
    ['West', 'West'],
    ['East__linear_trend', 'East'],
    ['West__linear_trend', 'West'],
  ]);
  expect(series[2].lineStyle?.color).toBe(series[0].itemStyle?.color);
  expect(series[3].lineStyle?.color).toBe(series[1].itemStyle?.color);
  expect(series[0].lineStyle?.color).not.toBe(series[3].lineStyle?.color);
  expect((series[2].data as number[][]).map(([, value]) => value)).toEqual([
    86, 78, 70,
  ]);
  expect(transformed.legendData).toEqual(['East', 'West']);
  expect(Object.keys(transformed.labelMap)).toEqual(['East', 'West']);
});

test.each([
  ['stacked', { stack: StackControlsValue.Stack }],
  ['100% stacked', { stack: StackControlsValue.Expand }],
  ['stream', { stack: StackControlsValue.Stream }],
  ['percent change', { rebasePercentChange: true }],
])('trend lines do not change a %s chart', (_, overrides) => {
  const plain = createTestQueryData(
    createTestData([
      { East: 90, West: 10 },
      { East: 70, West: 30 },
      { East: 74, West: 26 },
    ]),
    { label_map: { East: ['East'], West: ['West'] } },
  );
  const withTrends = transformTrends({ ...overrides, showValue: true });
  const without = transformTrends(
    { ...overrides, showValue: true },
    { queriesData: [plain] },
  );
  expect(trendSeriesOf(withTrends)).toEqual([]);
  expect(JSON.stringify(withTrends.echartOptions)).toBe(
    JSON.stringify(without.echartOptions),
  );
});

test('trend lines stay straight past the y-axis bounds', () => {
  const [east] = trendSeriesOf(transformTrends({ yAxisBounds: [20, 25] }));
  expect((east.data as number[][]).map(([, value]) => value)).toEqual([
    86, 78, 70,
  ]);
  expect(east).not.toHaveProperty('markPoint');
});

test('trend lines of a horizontal chart put the values on the x-axis', () => {
  const [east] = trendSeriesOf(
    transformTrends({
      orientation: OrientationType.Horizontal,
      seriesType: EchartsTimeseriesSeriesType.Bar,
    }),
  );
  expect((east.data as number[][]).map(([value]) => value)).toEqual([
    86, 78, 70,
  ]);
});

test('a trend line takes the verbose name of its metric', () => {
  const [line] = trendSeriesOf(
    transformTrends(
      { groupby: [] },
      {
        queriesData: [
          createTestQueryData(
            createTestData([
              { sum__num: 10, sum__num__linear_trend: 12 },
              { sum__num: 30, sum__num__linear_trend: 28 },
            ]),
          ),
        ],
        datasource: { verboseMap: { sum__num: 'Births' } },
      },
    ),
  );
  expect(line).toMatchObject({ id: 'Births__linear_trend', name: 'Births' });
});

test('hidden series get no trend line', () => {
  const ids = trendSeriesOf(
    transformTrends(
      { groupby: [], tooltipMetrics: ['hint'] },
      {
        queriesData: [
          createTestQueryData(
            createTestData([
              {
                sum__num: 1,
                sum__num__linear_trend: 1,
                hint: 2,
                hint__linear_trend: 2,
              },
            ]),
          ),
        ],
      },
    ),
  ).map(({ id }) => id);
  expect(ids).toEqual(['sum__num__linear_trend']);
});

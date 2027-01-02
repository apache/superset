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
  AnnotationStyle,
  AnnotationType,
  AnnotationSourceType,
  AxisType,
  ComparisonType,
  DataRecord,
  FormulaAnnotationLayer,
  IntervalAnnotationLayer,
  VizType,
  ChartDataResponseResult,
  TimeGranularity,
  SMART_DATE_ID,
  TooltipTruncationMode,
} from '@superset-ui/core';
import { GenericDataType } from '@apache-superset/core/common';
import {
  LegendOrientation,
  LegendType,
  EchartsTimeseriesSeriesType,
  LabelPositionEnum,
} from '../../src';
import transformProps from '../../src/MixedTimeseries/transformProps';
import * as formatters from '../../src/utils/formatters';
import {
  DEFAULT_FORM_DATA,
  EchartsMixedTimeseriesFormData,
  EchartsMixedTimeseriesProps,
} from '../../src/MixedTimeseries/types';
import { createEchartsTimeseriesTestChartProps } from '../helpers';
import { DERIVED_SERIES_DASH_PATTERNS } from '../../src/utils/series';
import type { BarSeriesOption, LineSeriesOption, SeriesOption } from 'echarts';

type LabelFormatterParams = {
  value: [number, number];
  dataIndex: number;
  seriesIndex: number;
  seriesName: string;
};

type SeriesWithLabelFormatter = SeriesOption & {
  label?: {
    formatter?: (params: LabelFormatterParams) => string | number;
  };
};

type TooltipFormatterOptions = {
  tooltip: {
    formatter: (params: unknown) => string;
  };
};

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

/** Defaults for createEchartsTimeseriesTestChartProps in Mixed Timeseries tests. */
const MIXED_TIMESERIES_CHART_PROPS_DEFAULTS = {
  defaultFormData: DEFAULT_FORM_DATA,
  defaultVizType: 'mixed_timeseries' as const,
};

const formData: EchartsMixedTimeseriesFormData = {
  annotationLayers: [],
  area: false,
  areaB: false,
  legendMargin: null,
  logAxis: false,
  logAxisSecondary: false,
  markerEnabled: false,
  markerEnabledB: false,
  markerSize: 0,
  markerSizeB: 0,
  minorSplitLine: false,
  minorTicks: false,
  gridlines: true,
  axisTicks: true,
  valueAxisLabels: true,
  opacity: 0,
  opacityB: 0,
  orderDesc: false,
  orderDescB: false,
  richTooltip: false,
  rowLimit: 0,
  rowLimitB: 0,
  legendOrientation: LegendOrientation.Top,
  legendType: LegendType.Scroll,
  showLegend: false,
  showSelectorLegend: false,
  showValue: false,
  showValueB: false,
  stack: true,
  stackB: true,
  truncateYAxis: false,
  truncateYAxisSecondary: false,
  xAxisLabelRotation: 0,
  xAxisTitle: '',
  xAxisTitleMargin: 40,
  yAxisBounds: [undefined, undefined],
  yAxisBoundsSecondary: [undefined, undefined],
  yAxisTitle: '',
  yAxisTitleMargin: 50,
  yAxisTitlePosition: '',
  yAxisTitleSecondary: '',
  zoomable: false,
  colorScheme: 'bnbColors',
  datasource: '3__table',
  x_axis: 'ds',
  metrics: ['sum__num'],
  metricsB: ['sum__num'],
  groupby: ['gender'],
  groupbyB: ['gender'],
  seriesType: EchartsTimeseriesSeriesType.Line,
  seriesTypeB: EchartsTimeseriesSeriesType.Bar,
  viz_type: VizType.MixedTimeseries,
  forecastEnabled: false,
  forecastPeriods: [],
  forecastInterval: 0,
  forecastSeasonalityDaily: 0,
  legendSort: null,
};

const defaultQueryRows = [
  { boy: 1, girl: 2, ds: 599616000000 },
  { boy: 3, girl: 4, ds: 599916000000 },
];
const defaultLabelMap = { ds: ['ds'], boy: ['boy'], girl: ['girl'] };

const queriesData: ChartDataResponseResult[] = [
  createTestQueryData(defaultQueryRows, { label_map: defaultLabelMap }),
  createTestQueryData(defaultQueryRows, { label_map: defaultLabelMap }),
];

function getSeriesWithLabelFormatter(
  series: SeriesOption[],
  name: string,
): SeriesWithLabelFormatter {
  const result = series.find(seriesOption => seriesOption.name === name);
  expect(result).toBeDefined();
  expect((result as SeriesWithLabelFormatter).label?.formatter).toBeDefined();
  return result as SeriesWithLabelFormatter;
}

function formatSeriesLabel(
  series: SeriesWithLabelFormatter,
  value: [number, number],
) {
  const formatter = series.label?.formatter;
  expect(formatter).toBeDefined();
  return formatter?.({
    dataIndex: 0,
    seriesIndex: 0,
    seriesName: String(series.name),
    value,
  });
}

test('bar value labels retain their legacy outside position', () => {
  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
    defaultQueriesData: queriesData,
    formData: { ...formData, showValueB: true },
    queriesData,
  });

  const transformed = transformProps(chartProps);
  const barSeries = (transformed.echartOptions.series as SeriesOption[]).filter(
    (series): series is BarSeriesOption => series.type === 'bar',
  );

  expect(barSeries).not.toHaveLength(0);
  barSeries.forEach(series => {
    expect(series.label).toMatchObject({ show: true, position: 'top' });
    // The legacy outside position is kept; the layout callback only applies
    // the legibility floor (suppressing labels on sub-floor segments).
    expect(typeof series.labelLayout).toBe('function');
  });
});

test('negative bar values retain their legacy outside position', () => {
  const negativeRows = [
    { boy: -1, girl: -2, ds: 599616000000 },
    { boy: -3, girl: -4, ds: 599916000000 },
  ];
  const negativeQueriesData = [
    createTestQueryData(negativeRows, { label_map: defaultLabelMap }),
    createTestQueryData(negativeRows, { label_map: defaultLabelMap }),
  ];
  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
    defaultQueriesData: negativeQueriesData,
    formData: { ...formData, showValueB: true },
    queriesData: negativeQueriesData,
  });

  const transformed = transformProps(chartProps);
  const barSeries = (transformed.echartOptions.series as SeriesOption[]).filter(
    (series): series is BarSeriesOption => series.type === 'bar',
  );

  expect(barSeries).not.toHaveLength(0);
  barSeries.forEach(series => {
    expect(series.data?.[0]).toMatchObject({
      label: { position: 'bottom' },
    });
  });
});

test('should transform chart props for viz with showQueryIdentifiers=false', () => {
  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
    defaultQueriesData: queriesData,
    formData: { ...formData, showQueryIdentifiers: false },
    queriesData,
  });
  const transformed = transformProps(chartProps);

  // Check that series IDs don't include query identifiers
  const seriesIds = (transformed.echartOptions.series as any[]).map(
    (s: any) => s.id,
  );
  expect(seriesIds).toContain('sum__num, girl');
  expect(seriesIds).toContain('sum__num, boy');
  expect(seriesIds).not.toContain('sum__num (Query A), girl');
  expect(seriesIds).not.toContain('sum__num (Query A), boy');
  expect(seriesIds).not.toContain('sum__num (Query B), girl');
  expect(seriesIds).not.toContain('sum__num (Query B), boy');

  // Check that series name include query identifiers
  const seriesName = (transformed.echartOptions.series as any[]).map(
    (s: any) => s.name,
  );
  expect(seriesName).toContain('sum__num, girl');
  expect(seriesName).toContain('sum__num, boy');
  expect(seriesName).not.toContain('sum__num (Query A), girl');
  expect(seriesName).not.toContain('sum__num (Query A), boy');
  expect(seriesName).not.toContain('sum__num (Query B), girl');
  expect(seriesName).not.toContain('sum__num (Query B), boy');

  expect((transformed.echartOptions.legend as any).data).toEqual([
    'sum__num, girl',
    'sum__num, boy',
    'sum__num, girl',
    'sum__num, boy',
  ]);
});

test('should transform chart props for viz with showQueryIdentifiers=true', () => {
  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
    defaultQueriesData: queriesData,
    formData: { ...formData, showQueryIdentifiers: true },
    queriesData,
  });
  const transformed = transformProps(chartProps);

  // Check that series IDs include query identifiers
  const seriesIds = (transformed.echartOptions.series as any[]).map(
    (s: any) => s.id,
  );
  expect(seriesIds).toContain('sum__num (Query A), girl');
  expect(seriesIds).toContain('sum__num (Query A), boy');
  expect(seriesIds).toContain('sum__num (Query B), girl');
  expect(seriesIds).toContain('sum__num (Query B), boy');
  expect(seriesIds).not.toContain('sum__num, girl');
  expect(seriesIds).not.toContain('sum__num, boy');

  // Check that series name include query identifiers
  const seriesName = (transformed.echartOptions.series as any[]).map(
    (s: any) => s.name,
  );
  expect(seriesName).toContain('sum__num (Query A), girl');
  expect(seriesName).toContain('sum__num (Query A), boy');
  expect(seriesName).toContain('sum__num (Query B), girl');
  expect(seriesName).toContain('sum__num (Query B), boy');
  expect(seriesName).not.toContain('sum__num, girl');
  expect(seriesName).not.toContain('sum__num, boy');

  expect((transformed.echartOptions.legend as any).data).toEqual([
    'sum__num (Query A), girl',
    'sum__num (Query A), boy',
    'sum__num (Query B), girl',
    'sum__num (Query B), boy',
  ]);
});

test('formats value labels with the formatter for the assigned y-axis', () => {
  const timestamp = 1704067200000;
  const queryAData = createTestQueryData(
    [{ __timestamp: timestamp, lineMetric: 0.25 }],
    {
      colnames: ['__timestamp', 'lineMetric'],
      coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
      label_map: { lineMetric: ['lineMetric'] },
    },
  );
  const queryBData = createTestQueryData(
    [{ __timestamp: timestamp, barMetric: 0.5 }],
    {
      colnames: ['__timestamp', 'barMetric'],
      coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
      label_map: { 'barMetric (1)': ['barMetric'] },
    },
  );
  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
    defaultQueriesData: [queryAData, queryBData],
    formData: {
      ...formData,
      groupby: [],
      groupbyB: [],
      metrics: ['lineMetric'],
      metricsB: ['barMetric'],
      showValue: true,
      showValueB: true,
      stack: null,
      stackB: null,
      x_axis: '__timestamp',
      yAxisFormat: '.0%',
      yAxisFormatSecondary: ',.1f',
      yAxisIndex: 1,
      yAxisIndexB: 0,
    },
    queriesData: [queryAData, queryBData],
  });

  const { echartOptions } = transformProps(chartProps);
  const series = echartOptions.series as SeriesOption[];
  const lineSeries = getSeriesWithLabelFormatter(series, 'lineMetric');
  const barSeries = getSeriesWithLabelFormatter(series, 'barMetric');

  expect(formatSeriesLabel(lineSeries, [timestamp, 0.25])).toBe('0.3');
  expect(formatSeriesLabel(barSeries, [timestamp, 0.5])).toBe('50%');
});

test('formats value labels correctly when y-axis assignments are reversed', () => {
  const timestamp = 1704067200000;
  const queryAData = createTestQueryData(
    [{ __timestamp: timestamp, lineMetric: 0.25 }],
    {
      colnames: ['__timestamp', 'lineMetric'],
      coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
      label_map: { lineMetric: ['lineMetric'] },
    },
  );
  const queryBData = createTestQueryData(
    [{ __timestamp: timestamp, barMetric: 0.5 }],
    {
      colnames: ['__timestamp', 'barMetric'],
      coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
      label_map: { 'barMetric (1)': ['barMetric'] },
    },
  );
  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
    defaultQueriesData: [queryAData, queryBData],
    formData: {
      ...formData,
      groupby: [],
      groupbyB: [],
      metrics: ['lineMetric'],
      metricsB: ['barMetric'],
      showValue: true,
      showValueB: true,
      stack: null,
      stackB: null,
      x_axis: '__timestamp',
      yAxisFormat: '.0%',
      yAxisFormatSecondary: ',.1f',
      yAxisIndex: 0,
      yAxisIndexB: 1,
    },
    queriesData: [queryAData, queryBData],
  });

  const { echartOptions } = transformProps(chartProps);
  const series = echartOptions.series as SeriesOption[];
  const lineSeries = getSeriesWithLabelFormatter(series, 'lineMetric');
  const barSeries = getSeriesWithLabelFormatter(series, 'barMetric');

  expect(formatSeriesLabel(lineSeries, [timestamp, 0.25])).toBe('25%');
  expect(formatSeriesLabel(barSeries, [timestamp, 0.5])).toBe('0.5');
});

test('keeps bar value label clipping aligned with the assigned y-axis', () => {
  const timestamp = 1704067200000;
  const queryAData = createTestQueryData(
    [{ __timestamp: timestamp, lineMetric: 0.25 }],
    {
      colnames: ['__timestamp', 'lineMetric'],
      coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
      label_map: { lineMetric: ['lineMetric'] },
    },
  );
  const queryBData = createTestQueryData(
    [{ __timestamp: timestamp, barMetric: 0.5 }],
    {
      colnames: ['__timestamp', 'barMetric'],
      coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
      label_map: { 'barMetric (1)': ['barMetric'] },
    },
  );
  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
    defaultQueriesData: [queryAData, queryBData],
    formData: {
      ...formData,
      groupby: [],
      groupbyB: [],
      metrics: ['lineMetric'],
      metricsB: ['barMetric'],
      showValue: true,
      showValueB: true,
      stack: null,
      stackB: null,
      x_axis: '__timestamp',
      yAxisBounds: [undefined, 1],
      yAxisBoundsSecondary: [undefined, 0.1],
      yAxisFormat: '.0%',
      yAxisFormatSecondary: ',.1f',
      yAxisIndex: 0,
      yAxisIndexB: 1,
    },
    queriesData: [queryAData, queryBData],
  });

  const { echartOptions } = transformProps(chartProps);
  const series = echartOptions.series as SeriesOption[];
  const barSeries = getSeriesWithLabelFormatter(series, 'barMetric');

  expect(formatSeriesLabel(barSeries, [timestamp, 0.5])).toBe('');
});

test('threads labelPosition and labelPositionB to series A and B', () => {
  const timestamp = 1704067200000;
  const queryAData = createTestQueryData(
    [{ __timestamp: timestamp, lineMetric: 0.25 }],
    {
      colnames: ['__timestamp', 'lineMetric'],
      coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
      label_map: { lineMetric: ['lineMetric'] },
    },
  );
  const queryBData = createTestQueryData(
    [{ __timestamp: timestamp, barMetric: 0.5 }],
    {
      colnames: ['__timestamp', 'barMetric'],
      coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
      label_map: { 'barMetric (1)': ['barMetric'] },
    },
  );
  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
    defaultQueriesData: [queryAData, queryBData],
    formData: {
      ...formData,
      groupby: [],
      groupbyB: [],
      metrics: ['lineMetric'],
      metricsB: ['barMetric'],
      showValue: true,
      showValueB: true,
      labelPosition: LabelPositionEnum.Inside,
      labelPositionB: LabelPositionEnum.Bottom,
      stack: null,
      stackB: null,
      x_axis: '__timestamp',
    },
    queriesData: [queryAData, queryBData],
  });

  const { echartOptions } = transformProps(chartProps);
  // `SeriesOption` is a union across every echarts series type and does not
  // carry `label`; the two series under test are a line and a bar.
  const series = echartOptions.series as (LineSeriesOption | BarSeriesOption)[];
  const seriesA = series.find(s => s.name === 'lineMetric');
  const seriesB = series.find(s => s.name === 'barMetric');

  expect(seriesA?.label?.position).toBe(LabelPositionEnum.Inside);
  expect(seriesB?.label?.position).toBe(LabelPositionEnum.Bottom);
});

function formatFirstValueLabels(series: SeriesOption[]) {
  const labels: Record<string, string | number | undefined> = {};
  // ECharts passes each series' position in the rendered series array.
  series.forEach((option, seriesIndex) => {
    const formatter = (option as SeriesWithLabelFormatter).label?.formatter;
    if (formatter) {
      labels[String(option.name)] = formatter({
        dataIndex: 0,
        seriesIndex,
        seriesName: String(option.name),
        value: (option.data as [number, number][])[0],
      });
    }
  });
  return labels;
}

test('shows the Query B stack total on its topmost series', () => {
  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
    defaultQueriesData: queriesData,
    formData: {
      ...formData,
      showQueryIdentifiers: true,
      stack: false,
      showValueB: true,
      onlyTotalB: true,
    },
    queriesData,
  });

  const { echartOptions } = transformProps(chartProps);

  expect(
    formatFirstValueLabels(echartOptions.series as SeriesOption[]),
  ).toMatchObject({
    'sum__num (Query B), girl': '',
    'sum__num (Query B), boy': '3',
  });
});

test('keeps the Query A stack total on its topmost series when annotations are shown', () => {
  const formula: FormulaAnnotationLayer = {
    name: 'My Formula',
    annotationType: AnnotationType.Formula,
    value: 'x*2',
    style: AnnotationStyle.Solid,
    show: true,
    showLabel: false,
  };
  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
    defaultQueriesData: queriesData,
    formData: {
      ...formData,
      annotationLayers: [formula],
      showQueryIdentifiers: true,
      seriesType: EchartsTimeseriesSeriesType.Bar,
      showValue: true,
      onlyTotal: true,
    },
    queriesData,
  });

  const { echartOptions } = transformProps(chartProps);

  expect(
    formatFirstValueLabels(echartOptions.series as SeriesOption[]),
  ).toMatchObject({
    'sum__num (Query A), girl': '',
    'sum__num (Query A), boy': '3',
  });
});

test('keeps the stack total on the topmost series when confidence bands are dropped', () => {
  const timestamp = 1704067200000;
  const queryAData = createTestQueryData(
    [
      {
        __timestamp: timestamp,
        a: 1,
        a__yhat_lower: 0.5,
        a__yhat_upper: 1.5,
        b: 2,
      },
    ],
    {
      colnames: ['__timestamp', 'a', 'a__yhat_lower', 'a__yhat_upper', 'b'],
      coltypes: [
        GenericDataType.Temporal,
        GenericDataType.Numeric,
        GenericDataType.Numeric,
        GenericDataType.Numeric,
        GenericDataType.Numeric,
      ],
    },
  );
  const queryBData = createTestQueryData([{ __timestamp: timestamp, c: 5 }], {
    colnames: ['__timestamp', 'c'],
    coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
  });
  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
    defaultQueriesData: [queryAData, queryBData],
    formData: {
      ...formData,
      groupby: [],
      groupbyB: [],
      metrics: ['a', 'a__yhat_lower', 'a__yhat_upper', 'b'],
      metricsB: ['c'],
      showValue: true,
      showValueB: true,
      onlyTotal: true,
      onlyTotalB: true,
      stack: true,
      stackB: true,
      x_axis: '__timestamp',
    },
    queriesData: [queryAData, queryBData],
  });

  const { echartOptions } = transformProps(chartProps);

  expect(
    formatFirstValueLabels(echartOptions.series as SeriesOption[]),
  ).toEqual({ a: '3', b: '', c: '5' });
});

const getChartProps = (overrides = {}) =>
  createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
    defaultQueriesData: queriesData,
    formData: {
      ...formData,
      ...overrides,
      showQueryIdentifiers: true,
    },
    queriesData,
  });

test('legend sorting sort legend by data', () => {
  const chartProps = getChartProps({
    legendSort: null,
  });
  const transformed = transformProps(chartProps);

  expect((transformed.echartOptions.legend as any).data).toEqual([
    'sum__num (Query A), girl',
    'sum__num (Query A), boy',
    'sum__num (Query B), girl',
    'sum__num (Query B), boy',
  ]);
});

test('legend sorting sort legend by label ascending', () => {
  const chartProps = getChartProps({
    legendSort: 'asc',
  });
  const transformed = transformProps(chartProps);

  expect((transformed.echartOptions.legend as any).data).toEqual([
    'sum__num (Query A), boy',
    'sum__num (Query A), girl',
    'sum__num (Query B), boy',
    'sum__num (Query B), girl',
  ]);
});

test('legend sorting sort legend by label descending', () => {
  const chartProps = getChartProps({
    legendSort: 'desc',
  });
  const transformed = transformProps(chartProps);

  expect((transformed.echartOptions.legend as any).data).toEqual([
    'sum__num (Query B), girl',
    'sum__num (Query B), boy',
    'sum__num (Query A), girl',
    'sum__num (Query A), boy',
  ]);
});

test('legend margin: top orientation sets grid.top correctly', () => {
  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
    defaultQueriesData: queriesData,
    formData: {
      ...formData,
      legendMargin: 250,
      showLegend: true,
    },
    queriesData,
  });
  const transformed = transformProps(chartProps);

  expect((transformed.echartOptions.grid as any).top).toEqual(270);
});

test('legend margin: bottom orientation sets grid.bottom correctly', () => {
  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
    defaultQueriesData: queriesData,
    formData: {
      ...formData,
      legendMargin: 250,
      showLegend: true,
      legendOrientation: LegendOrientation.Bottom,
    },
    queriesData,
  });
  const transformed = transformProps(chartProps);

  expect((transformed.echartOptions.grid as any).bottom).toEqual(270);
});

test('legend margin: left orientation sets grid.left correctly', () => {
  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
    defaultQueriesData: queriesData,
    formData: {
      ...formData,
      legendMargin: 250,
      showLegend: true,
      legendOrientation: LegendOrientation.Left,
    },
    queriesData,
  });
  const transformed = transformProps(chartProps);

  expect((transformed.echartOptions.grid as any).left).toEqual(270);
});

test('legend margin: right orientation sets grid.right correctly', () => {
  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
    defaultQueriesData: queriesData,
    formData: {
      ...formData,
      legendMargin: 270,
      showLegend: true,
      legendOrientation: LegendOrientation.Right,
    },
    queriesData,
  });
  const transformed = transformProps(chartProps);

  expect((transformed.echartOptions.grid as any).right).toEqual(270);
});

test('should exclude unnamed annotation helper series from legend data', () => {
  const interval: IntervalAnnotationLayer = {
    annotationType: AnnotationType.Interval,
    name: 'My Interval',
    show: true,
    showLabel: true,
    sourceType: AnnotationSourceType.Table,
    titleColumn: '',
    timeColumn: 'start',
    intervalEndColumn: 'end',
    descriptionColumns: [],
    style: AnnotationStyle.Dashed,
    value: 2,
  };

  const annotationData = {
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
  };

  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
    defaultQueriesData: [],
    formData: {
      ...formData,
      annotationLayers: [interval],
      showLegend: true,
      showQueryIdentifiers: true,
    },
    queriesData: [
      createTestQueryData(defaultQueryRows, {
        label_map: defaultLabelMap,
        annotation_data: annotationData,
      }),
      createTestQueryData(defaultQueryRows, {
        label_map: defaultLabelMap,
        annotation_data: annotationData,
      }),
    ],
  });
  const transformed = transformProps(chartProps);

  expect((transformed.echartOptions.legend as any).data).toEqual([
    'sum__num (Query A), girl',
    'sum__num (Query A), boy',
    'sum__num (Query B), girl',
    'sum__num (Query B), boy',
  ]);
});

test('should add a formula annotation when X-axis column has dataset-level label', () => {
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
      [timeColumnLabel]: 599616000000,
      boy: 1,
      girl: 2,
    },
    {
      [timeColumnLabel]: 599916000000,
      boy: 3,
      girl: 4,
    },
  ];
  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
    defaultQueriesData: [],
    formData: {
      ...formData,
      x_axis: timeColumnName,
      annotationLayers: [formula],
    },
    queriesData: [
      createTestQueryData(testData, {
        label_map: {
          [timeColumnName]: [timeColumnLabel],
          boy: ['boy'],
          girl: ['girl'],
        },
      }),
      createTestQueryData(testData, {
        label_map: {
          [timeColumnName]: [timeColumnLabel],
          boy: ['boy'],
          girl: ['girl'],
        },
      }),
    ],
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
  expect(series.data).toBeDefined();
  const data = series.data as unknown[];
  expect(Array.isArray(data)).toBe(true);
  expect(data.length).toBeGreaterThan(0);
});

test('numeric x coltype never gets silently coerced to the Time axis', () => {
  // Regression guard for echarts-timeseries-epoch-x-axis-labels investigation.
  // Mixed Timeseries must follow the reported coltype: Numeric values stay
  // off the Time axis and are not silently reinterpreted as Date instances.
  // A future change that coerces Numeric → Time would bring back the "NaN"
  // label symptom we were investigating. We also assert that whichever
  // formatter is picked, it produces a string and does not emit "NaN".
  const ts1 = 1745784000000;
  const ts2 = 1745870400000;
  const epochRows = [
    { __timestamp: ts1, metric: 10 },
    { __timestamp: ts2, metric: 20 },
  ];
  const epochQueryData = createTestQueryData(epochRows, {
    colnames: ['__timestamp', 'metric'],
    coltypes: [GenericDataType.Numeric, GenericDataType.Numeric],
    label_map: { __timestamp: ['__timestamp'], metric: ['metric'] },
  });

  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
    defaultQueriesData: [epochQueryData, epochQueryData],
    formData: {
      ...formData,
      x_axis: '__timestamp',
      metrics: ['metric'],
      metricsB: ['metric'],
      groupby: [],
      groupbyB: [],
    },
    queriesData: [epochQueryData, epochQueryData],
  });

  const { echartOptions } = transformProps(chartProps);
  const xAxis = echartOptions.xAxis as {
    type: string;
    axisLabel: { formatter: (v: number) => string };
  };

  expect(xAxis.type).not.toBe(AxisType.Time);
  const label = xAxis.axisLabel.formatter(ts1);
  expect(typeof label).toBe('string');
  expect(label).not.toMatch(/NaN/);
});

test('xAxisForceCategorical forces Category axis regardless of Numeric coltype', () => {
  const ts1 = 1745784000000;
  const ts2 = 1745870400000;
  const epochRows = [
    { __timestamp: ts1, metric: 10 },
    { __timestamp: ts2, metric: 20 },
  ];
  const epochQueryData = createTestQueryData(epochRows, {
    colnames: ['__timestamp', 'metric'],
    coltypes: [GenericDataType.Numeric, GenericDataType.Numeric],
    label_map: { __timestamp: ['__timestamp'], metric: ['metric'] },
  });

  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
    defaultQueriesData: [epochQueryData, epochQueryData],
    formData: {
      ...formData,
      x_axis: '__timestamp',
      metrics: ['metric'],
      metricsB: ['metric'],
      groupby: [],
      groupbyB: [],
      xAxisForceCategorical: true,
    },
    queriesData: [epochQueryData, epochQueryData],
  });

  const { echartOptions } = transformProps(chartProps);
  const xAxis = echartOptions.xAxis as { type: string };

  expect(xAxis.type).toBe(AxisType.Category);
});

// labelMap/labelMapB must be keyed by the rendered series names or the
// cross-filter/drill lookups in EchartsMixedTimeseries miss (#41622);
// see the re-key comment in transformProps.ts.
test('cross-filter label maps are keyed by the rendered series names', () => {
  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
    defaultQueriesData: queriesData,
    formData: { ...formData, showQueryIdentifiers: false },
    queriesData,
  });
  const transformed = transformProps(chartProps);

  // The backend label_map is keyed by the flattened column names
  // ("boy"/"girl") while the rendered series are "sum__num, boy" etc.
  expect(transformed.labelMap).toEqual({
    'sum__num, boy': ['boy'],
    'sum__num, girl': ['girl'],
  });
  expect(transformed.labelMapB).toEqual({
    'sum__num, boy': ['boy'],
    'sum__num, girl': ['girl'],
  });
});

test('cross-filter label maps resolve every rendered series name', () => {
  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
    defaultQueriesData: queriesData,
    formData: { ...formData, showQueryIdentifiers: true },
    queriesData,
  });
  const transformed = transformProps(chartProps);

  const names = (transformed.echartOptions.series as SeriesOption[]).map(
    series => String(series.name),
  );
  expect(names).toHaveLength(4);
  names
    .slice(0, transformed.seriesBreakdown)
    .forEach(name => expect(transformed.labelMap[name]).toBeDefined());
  names
    .slice(transformed.seriesBreakdown)
    .forEach(name => expect(transformed.labelMapB[name]).toBeDefined());
});

test('cross-filter label maps resolve verbose series names to raw label_map values', () => {
  const verboseRows = [
    { ds: 599616000000, sum__num: 1 },
    { ds: 599916000000, sum__num: 3 },
  ];
  const verboseQueryData = createTestQueryData(verboseRows, {
    label_map: { ds: ['ds'], sum__num: ['sum__num'] },
  });
  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
    defaultQueriesData: [verboseQueryData, verboseQueryData],
    formData: { ...formData, groupby: [], groupbyB: [] },
    queriesData: [verboseQueryData, verboseQueryData],
    datasource: {
      verboseMap: { sum__num: 'Total Births' },
    },
  });
  const transformed = transformProps(chartProps);

  // rebaseForecastDatum renames data columns to their verbose names, so the
  // rendered series is "Total Births" while label_map stays keyed by
  // "sum__num" — the display-keyed map bridges the two.
  expect(transformed.labelMap['Total Births']).toEqual(['sum__num']);
  expect(transformed.labelMapB['Total Births']).toEqual(['sum__num']);
});

test('tooltip resolves per-metric formats through the display-keyed label map', () => {
  // Multi-metric so getCustomFormatter cannot short-circuit on a single
  // saved metric: the formatter key must come from resolving the rendered
  // series name through the display-keyed map.
  const rows = [{ ds: 599616000000, 'sum__num, boy': 0.5, 'avg__num, boy': 1 }];
  const queryData = createTestQueryData(rows, {
    colnames: ['ds', 'sum__num, boy', 'avg__num, boy'],
    coltypes: [
      GenericDataType.Temporal,
      GenericDataType.Numeric,
      GenericDataType.Numeric,
    ],
    label_map: {
      ds: ['ds'],
      'sum__num, boy': ['sum__num', 'boy'],
      'avg__num, boy': ['avg__num', 'boy'],
    },
  });
  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
    defaultQueriesData: [queryData, queryData],
    formData: {
      ...formData,
      metrics: ['sum__num', 'avg__num'],
      x_axis: 'ds',
      yAxisFormat: undefined,
    },
    queriesData: [queryData, queryData],
    datasource: {
      columnFormats: { sum__num: '.2%' },
    },
  });
  const transformed = transformProps(chartProps);

  const formatter = (transformed.echartOptions.tooltip as any).formatter as (
    params: unknown,
  ) => string;
  const html = formatter({
    value: [599616000000, 0.5],
    seriesId: 'sum__num, boy',
    color: '#333',
  });

  expect(html).toContain('50.00%');
});

test('tooltip resolves per-metric formats for secondary-query series', () => {
  const rowsA = [
    { ds: 599616000000, 'sum__num, boy': 0.5, 'avg__num, boy': 1 },
  ];
  const queryDataA = createTestQueryData(rowsA, {
    colnames: ['ds', 'sum__num, boy', 'avg__num, boy'],
    coltypes: [
      GenericDataType.Temporal,
      GenericDataType.Numeric,
      GenericDataType.Numeric,
    ],
    label_map: {
      ds: ['ds'],
      'sum__num, boy': ['sum__num', 'boy'],
      'avg__num, boy': ['avg__num', 'boy'],
    },
  });
  const rowsB = [{ ds: 599616000000, 'count__num, boy': 2.5 }];
  const queryDataB = createTestQueryData(rowsB, {
    colnames: ['ds', 'count__num, boy'],
    coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
    label_map: {
      ds: ['ds'],
      'count__num, boy': ['count__num', 'boy'],
    },
  });
  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
    defaultQueriesData: [queryDataA, queryDataB],
    formData: {
      ...formData,
      metrics: ['sum__num', 'avg__num'],
      metricsB: ['count__num', 'max__num'],
      x_axis: 'ds',
      yAxisFormat: undefined,
      yAxisFormatSecondary: undefined,
      yAxisIndex: 0,
      yAxisIndexB: 1,
    },
    queriesData: [queryDataA, queryDataB],
    datasource: {
      columnFormats: { count__num: '.1f' },
    },
  });
  const transformed = transformProps(chartProps);

  const formatter = (transformed.echartOptions.tooltip as any).formatter as (
    params: unknown,
  ) => string;
  const html = formatter({
    value: [599616000000, 2.5],
    seriesId: 'count__num, boy',
    color: '#333',
  });

  expect(html).toContain('2.5');
});

test('xAxisForceCategorical runtime fallback enables Category axis for unstacked numeric bars when omitted from payload', () => {
  const ts1 = 1745784000000;
  const ts2 = 1745870400000;
  const epochRows = [
    { __timestamp: ts1, metric: 10 },
    { __timestamp: ts2, metric: 20 },
  ];
  const epochQueryData = createTestQueryData(epochRows, {
    colnames: ['__timestamp', 'metric'],
    coltypes: [GenericDataType.Numeric, GenericDataType.Numeric],
    label_map: { __timestamp: ['__timestamp'], metric: ['metric'] },
  });

  const defaultFormDataOmittingFlag = { ...DEFAULT_FORM_DATA } as any;
  delete defaultFormDataOmittingFlag.xAxisForceCategorical;

  // For unstacked numeric bars, Value axis would be selected if
  // `xAxisForceCategorical` defaults to false. This test simulates a
  // legacy/external payload that omits the control entirely.
  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
    defaultFormData: defaultFormDataOmittingFlag,
    defaultVizType: 'mixed_timeseries',
    defaultQueriesData: [epochQueryData, epochQueryData],
    formData: {
      ...formData,
      x_axis: '__timestamp',
      metrics: ['metric'],
      metricsB: ['metric'],
      groupby: [],
      groupbyB: [],
      stack: false,
      stackB: false,
    },
    queriesData: [epochQueryData, epochQueryData],
  });

  const { echartOptions } = transformProps(chartProps);
  const xAxis = echartOptions.xAxis as { type: string };
  expect(xAxis.type).toBe(AxisType.Category);
});

const numericBarAxisType = (
  formDataOverrides: Partial<EchartsMixedTimeseriesFormData>,
) => {
  const rows = [
    { year: 2001, metric: 10 },
    { year: 2003, metric: 20 },
  ];
  const queryData = createTestQueryData(rows, {
    colnames: ['year', 'metric'],
    coltypes: [GenericDataType.Numeric, GenericDataType.Numeric],
    label_map: { year: ['year'], metric: ['metric'] },
  });
  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
    defaultQueriesData: [queryData, queryData],
    formData: {
      ...formData,
      x_axis: 'year',
      metrics: ['metric'],
      metricsB: ['metric'],
      groupby: [],
      groupbyB: [],
      stack: false,
      stackB: false,
      ...formDataOverrides,
    },
    queriesData: [queryData, queryData],
  });
  return (transformProps(chartProps).echartOptions.xAxis as { type: string })
    .type;
};

test('mixed chart created as Line/Line follows a switch of Query B to Bar', () => {
  // Explore serializes the stored `false` a Line/Line chart starts with, so
  // the category default has to come from the current series types, not
  // from whether the flag is present.
  expect(
    numericBarAxisType({
      seriesType: EchartsTimeseriesSeriesType.Line,
      seriesTypeB: EchartsTimeseriesSeriesType.Bar,
      xAxisForceCategorical: false,
    }),
  ).toBe(AxisType.Category);
  expect(
    numericBarAxisType({
      seriesType: EchartsTimeseriesSeriesType.Line,
      seriesTypeB: EchartsTimeseriesSeriesType.Line,
      xAxisForceCategorical: false,
    }),
  ).toBe(AxisType.Value);
});

test('explicit numeric x-axis opt-out renders mixed bars on a Value axis', () => {
  expect(
    numericBarAxisType({
      seriesType: EchartsTimeseriesSeriesType.Bar,
      seriesTypeB: EchartsTimeseriesSeriesType.Line,
      xAxisForceCategorical: false,
      xAxisContinuousNumeric: true,
    }),
  ).toBe(AxisType.Value);
});

test('temporal x coltype wires the time formatter and Time axis', () => {
  // Regression guard: the happy path for mixed-timeseries charts. Ensures
  // Temporal coltype still routes through the TimeFormatter so the time axis
  // rendering path is exercised by the test suite.
  const ts1 = 1745784000000;
  const ts2 = 1745870400000;
  const temporalRows = [
    { __timestamp: ts1, metric: 10 },
    { __timestamp: ts2, metric: 20 },
  ];
  const temporalQueryData = createTestQueryData(temporalRows, {
    colnames: ['__timestamp', 'metric'],
    coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
    label_map: { __timestamp: ['__timestamp'], metric: ['metric'] },
  });

  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
    defaultQueriesData: [temporalQueryData, temporalQueryData],
    formData: {
      ...formData,
      x_axis: '__timestamp',
      metrics: ['metric'],
      metricsB: ['metric'],
      groupby: [],
      groupbyB: [],
    },
    queriesData: [temporalQueryData, temporalQueryData],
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
});

test('tooltip time grain wiring: dashboard-level extraFormData time grain overrides the chart-level grain in the tooltip', () => {
  const ts = Date.UTC(2021, 0, 7);
  const temporalRows = [{ __timestamp: ts, metric: 100 }];
  const temporalQueryData = createTestQueryData(temporalRows, {
    colnames: ['__timestamp', 'metric'],
    coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
    label_map: { __timestamp: ['__timestamp'], metric: ['metric'] },
  });

  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
    defaultQueriesData: [temporalQueryData, temporalQueryData],
    formData: {
      ...formData,
      x_axis: '__timestamp',
      metrics: ['metric'],
      metricsB: ['metric'],
      groupby: [],
      groupbyB: [],
      // The chart itself is configured with a Day grain...
      timeGrainSqla: TimeGranularity.DAY,
      // ...but a dashboard-level filter/override resolves to Month.
      extraFormData: { time_grain_sqla: TimeGranularity.MONTH },
    },
    queriesData: [temporalQueryData, temporalQueryData],
  });

  const { echartOptions } = transformProps(chartProps);
  const tooltipFormatter = (echartOptions as unknown as TooltipFormatterOptions)
    .tooltip.formatter;

  const result = tooltipFormatter({
    value: [ts, 100],
    seriesName: 'metric',
  });

  // Month grain (the dashboard override) should win, so the tooltip title
  // reads "Jan 2021" rather than the Day-grain "2021-01-07".
  expect(result).toContain('Jan');
  expect(result).toContain('2021');
  expect(result).not.toContain('2021-01-07');
});

test('tooltip time grain wiring: chart-level time grain drives the tooltip when there is no dashboard override', () => {
  const ts = Date.UTC(2021, 0, 7);
  const temporalRows = [{ __timestamp: ts, metric: 100 }];
  const temporalQueryData = createTestQueryData(temporalRows, {
    colnames: ['__timestamp', 'metric'],
    coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
    label_map: { __timestamp: ['__timestamp'], metric: ['metric'] },
  });

  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
    defaultQueriesData: [temporalQueryData, temporalQueryData],
    formData: {
      ...formData,
      x_axis: '__timestamp',
      metrics: ['metric'],
      metricsB: ['metric'],
      groupby: [],
      groupbyB: [],
      timeGrainSqla: TimeGranularity.YEAR,
    },
    queriesData: [temporalQueryData, temporalQueryData],
  });

  const { echartOptions } = transformProps(chartProps);
  const tooltipFormatter = (echartOptions as unknown as TooltipFormatterOptions)
    .tooltip.formatter;

  const result = tooltipFormatter({
    value: [ts, 100],
    seriesName: 'metric',
  });

  expect(result).toContain('2021');
  expect(result).not.toContain('2021-01-07');
});

const createTemporalMixedChartProps = (timeFormat: string) => {
  const rows = [
    { __timestamp: Date.UTC(2003, 4, 1), metric: 10 },
    { __timestamp: Date.UTC(2004, 0, 1), metric: 20 },
    { __timestamp: Date.UTC(2005, 4, 1), metric: 30 },
  ];
  const q = createTestQueryData(rows, {
    colnames: ['__timestamp', 'metric'],
    coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
    label_map: { __timestamp: ['__timestamp'], metric: ['metric'] },
  });
  return createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
    defaultQueriesData: [q, q],
    formData: {
      ...formData,
      x_axis: '__timestamp',
      metrics: ['metric'],
      metricsB: ['metric'],
      groupby: [],
      groupbyB: [],
      timeGrainSqla: TimeGranularity.MONTH,
      xAxisTimeFormat: timeFormat,
    },
    queriesData: [q, q],
  });
};

test('scans the x-axis extent only for a time axis', () => {
  // Epoch-looking x values still belong to a numeric column.
  const nonTemporalRows = [
    { __timestamp: 1745784000000, metric: 10 },
    { __timestamp: 1745870400000, metric: 20 },
  ];
  const nonTemporalQueryData = createTestQueryData(nonTemporalRows, {
    colnames: ['__timestamp', 'metric'],
    coltypes: [GenericDataType.Numeric, GenericDataType.Numeric],
    label_map: { __timestamp: ['__timestamp'], metric: ['metric'] },
  });
  const nonTemporalProps = createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
    defaultQueriesData: [nonTemporalQueryData, nonTemporalQueryData],
    formData: {
      ...formData,
      x_axis: '__timestamp',
      metrics: ['metric'],
      metricsB: ['metric'],
      groupby: [],
      groupbyB: [],
    },
    queriesData: [nonTemporalQueryData, nonTemporalQueryData],
  });

  const getXAxisDomainSpy = jest.spyOn(formatters, 'getXAxisDomain');
  try {
    const { echartOptions } = transformProps(nonTemporalProps);
    const xAxis = echartOptions.xAxis as { type: string };

    expect(xAxis.type).not.toBe(AxisType.Time);
    // A scan would walk both query results without using the extent.
    expect(getXAxisDomainSpy).not.toHaveBeenCalled();

    const temporal = transformProps(createTemporalMixedChartProps('%Y'));
    expect(temporal.echartOptions.xAxis).toMatchObject({ type: AxisType.Time });
    expect(getXAxisDomainSpy).toHaveBeenCalledTimes(1);
  } finally {
    getXAxisDomainSpy.mockRestore();
  }
});

test('x-axis forces showMinLabel for time grains so the beginning date stays visible (mixed)', () => {
  const xAxis = transformProps(createTemporalMixedChartProps('smart_date'))
    .echartOptions.xAxis as any;
  expect(xAxis.axisLabel.showMinLabel).toBe(true);
});

test('floors a forced boundary beyond the mixed chart data extent', () => {
  const { echartOptions } = transformProps(
    createTemporalMixedChartProps('%Y.%L'),
  );
  const xAxis = echartOptions.xAxis as {
    axisLabel: {
      formatter: ReturnType<typeof formatters.createSpacedXAxisFormatter>;
    };
  };
  const { formatter } = xAxis.axisLabel;
  // %L exposes whether the forced boundary bypasses the padding formatter.
  const min = Date.UTC(2003, 4, 1);
  const paddedMax = Date.UTC(2006, 0, 1) + 943;
  formatter.getAxisLayout = () => ({
    domainMin: min,
    domainMax: paddedMax,
    plotWidthPx: 800,
    minLabelValue: min,
    maxLabelValue: paddedMax,
  });

  expect(formatter(paddedMax)).toBe('2006.000');
});

test('x-axis dedup keeps the forced min label when the endpoints format identically (mixed)', () => {
  // May→May range renders "May" at both boundaries; the dedup must reset per
  // ECharts pass so the forced min label survives the second pass.
  const { formatter } = (
    transformProps(createTemporalMixedChartProps('%b')).echartOptions
      .xAxis as any
  ).axisLabel;
  const min = Date.UTC(2003, 4, 1);
  const mid = Date.UTC(2004, 0, 1);
  const max = Date.UTC(2005, 4, 1);

  formatter(min);
  formatter(mid);
  formatter(max);

  expect(formatter(min)).toBe('May');
});

test('#39899 - x-axis dates do not overlap and last label stays visible at 0° rotation (mixed)', () => {
  // When showMaxLabel is active on a time axis with 0° rotation,
  // hideOverlap must be off so ECharts cannot suppress the forced
  // max label (the end-of-axis date).
  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
    defaultQueriesData: [
      createTestQueryData(
        [
          {
            __timestamp: Date.UTC(2026, 0, 1),
            sum__num: 100,
          },
          {
            __timestamp: Date.UTC(2026, 6, 1),
            sum__num: 200,
          },
        ],
        {
          colnames: ['__timestamp', 'sum__num'],
          coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
          label_map: { __timestamp: ['__timestamp'], sum__num: ['sum__num'] },
        },
      ),
      createTestQueryData(
        [
          {
            __timestamp: Date.UTC(2026, 0, 1),
            sum__num: 100,
          },
          {
            __timestamp: Date.UTC(2026, 6, 1),
            sum__num: 200,
          },
        ],
        {
          colnames: ['__timestamp', 'sum__num'],
          coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
          label_map: { __timestamp: ['__timestamp'], sum__num: ['sum__num'] },
        },
      ),
    ],
    formData: {
      ...formData,
      x_axis: '__timestamp',
      metrics: ['sum__num'],
      metricsB: ['sum__num'],
      groupby: [],
      groupbyB: [],
      // Bars skip the edge alignment (#46744), so keep both queries as lines
      // to check alignMaxLabel here.
      seriesTypeB: EchartsTimeseriesSeriesType.Line,
      xAxisLabelRotation: 0,
      // showMaxLabel (and therefore hideOverlap: false) only activates when
      // a time grain resolves, so this needs one set to actually exercise
      // the #39899 fix rather than silently no-op.
      timeGrainSqla: TimeGranularity.MONTH,
    },
    queriesData: [
      createTestQueryData(
        [
          {
            __timestamp: Date.UTC(2026, 0, 1),
            sum__num: 100,
          },
          {
            __timestamp: Date.UTC(2026, 6, 1),
            sum__num: 200,
          },
        ],
        {
          colnames: ['__timestamp', 'sum__num'],
          coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
          label_map: { __timestamp: ['__timestamp'], sum__num: ['sum__num'] },
        },
      ),
      createTestQueryData(
        [
          {
            __timestamp: Date.UTC(2026, 0, 1),
            sum__num: 100,
          },
          {
            __timestamp: Date.UTC(2026, 6, 1),
            sum__num: 200,
          },
        ],
        {
          colnames: ['__timestamp', 'sum__num'],
          coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
          label_map: { __timestamp: ['__timestamp'], sum__num: ['sum__num'] },
        },
      ),
    ],
  });

  const { echartOptions } = transformProps(chartProps);
  const { axisLabel } = echartOptions.xAxis as Record<string, any>;

  expect(axisLabel.showMaxLabel).toBe(true);
  expect(axisLabel.alignMaxLabel).toBe('right');
  expect(axisLabel.hideOverlap).toBe(false);
});

test('#46744 - boundary label alignment is skipped when either query is drawn as bars wide enough for the labels (mixed)', () => {
  const rows = Array.from({ length: 6 }, (_, i) => ({
    __timestamp: Date.UTC(2019 + i, 0, 1),
    sum__num: 100 + i,
  }));
  const queryData = createTestQueryData(rows, {
    colnames: ['__timestamp', 'sum__num'],
    coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
    label_map: { __timestamp: ['__timestamp'], sum__num: ['sum__num'] },
  });
  const getAxisLabel = (
    seriesType: EchartsTimeseriesSeriesType,
    seriesTypeB: EchartsTimeseriesSeriesType,
    data = queryData,
    timeGrainSqla: TimeGranularity = TimeGranularity.YEAR,
  ) => {
    const chartProps = createEchartsTimeseriesTestChartProps<
      EchartsMixedTimeseriesFormData,
      EchartsMixedTimeseriesProps
    >({
      ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
      defaultQueriesData: [data, data],
      formData: {
        ...formData,
        x_axis: '__timestamp',
        metrics: ['sum__num'],
        metricsB: ['sum__num'],
        groupby: [],
        groupbyB: [],
        seriesType,
        seriesTypeB,
        xAxisLabelRotation: 0,
        timeGrainSqla,
      },
      queriesData: [data, data],
    });
    const { echartOptions } = transformProps(chartProps);
    return (echartOptions.xAxis as Record<string, any>).axisLabel;
  };

  const barA = getAxisLabel(
    EchartsTimeseriesSeriesType.Bar,
    EchartsTimeseriesSeriesType.Line,
  );
  const barB = getAxisLabel(
    EchartsTimeseriesSeriesType.Line,
    EchartsTimeseriesSeriesType.Bar,
  );
  [barA, barB].forEach(axisLabel => {
    expect(axisLabel.alignMinLabel).toBeUndefined();
    expect(axisLabel.alignMaxLabel).toBeUndefined();
    expect(axisLabel.showMinLabel).toBe(true);
    expect(axisLabel.showMaxLabel).toBe(true);
  });

  const lines = getAxisLabel(
    EchartsTimeseriesSeriesType.Line,
    EchartsTimeseriesSeriesType.Line,
  );
  expect(lines.alignMinLabel).toBe('left');
  expect(lines.alignMaxLabel).toBe('right');

  // Daily bars over a few months are narrower than the boundary labels, so
  // centering those would clip them; the edge alignment stays.
  const dayData = createTestQueryData(
    Array.from({ length: 92 }, (_, i) => ({
      __timestamp: Date.UTC(2024, 9, 1 + i),
      sum__num: 100 + i,
    })),
    {
      colnames: ['__timestamp', 'sum__num'],
      coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
      label_map: { __timestamp: ['__timestamp'], sum__num: ['sum__num'] },
    },
  );
  const denseBars = getAxisLabel(
    EchartsTimeseriesSeriesType.Bar,
    EchartsTimeseriesSeriesType.Line,
    dayData,
    TimeGranularity.DAY,
  );
  expect(denseBars.alignMinLabel).toBe('left');
  expect(denseBars.alignMaxLabel).toBe('right');
});

test('#39899 - closely spaced x-axis time labels do not visually overlap (mixed)', () => {
  const startTime = Date.UTC(2026, 0, 1);
  const data = Array.from({ length: 20 }, (_, i) => ({
    __timestamp: startTime + i * 60 * 1000,
    sum__num: i,
  }));
  const queryData = createTestQueryData(data, {
    colnames: ['__timestamp', 'sum__num'],
    coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
    label_map: { __timestamp: ['__timestamp'], sum__num: ['sum__num'] },
  });

  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
    width: 300,
    height: 400,
    defaultQueriesData: [queryData, queryData],
    formData: {
      ...formData,
      x_axis: '__timestamp',
      xAxisTimeFormat: '%Y-%m-%d %H:%M:%S',
      metrics: ['sum__num'],
      metricsB: ['sum__num'],
      groupby: [],
      groupbyB: [],
      xAxisLabelRotation: 0,
      timeGrainSqla: TimeGranularity.MINUTE,
    },
    queriesData: [queryData, queryData],
  });

  const { echartOptions } = transformProps(chartProps);
  const { axisLabel } = echartOptions.xAxis as Record<string, any>;
  const labels = data.map(({ __timestamp }) =>
    axisLabel.formatter(__timestamp),
  );

  // hideOverlap must stay off so ECharts' own collision detection can never
  // suppress the forced boundary label (#39899 must not regress).
  expect(axisLabel.hideOverlap).toBe(false);
  // The formatter itself must thin out labels that are too close together to
  // render legibly in the available width.
  expect(labels.filter(label => label === '').length).toBeGreaterThan(0);
  // The first and last labels are the forced axis boundaries and must always
  // stay visible.
  expect(labels[0]).not.toBe('');
  expect(labels[labels.length - 1]).not.toBe('');
});

test('regression #37921: multi-metric Query A with groupby does not duplicate first metric in series names', () => {
  // Regression test for https://github.com/apache/superset/issues/37921
  // ("Residual" follow-up to #37055).
  //
  // When Query A has multiple metrics + at least one Group By dimension,
  // the display-name builder in transformProps.ts used to prepend the FIRST
  // metric's display name to every series that didn't literally contain it:
  //   name: `${MetricDisplayNameA}, ${entryName}`
  // For series belonging to the *second* metric, this produced a
  // cross-contaminated label like `score_one, score_two, A` — the
  // user-visible "first metric duplicated" symptom in the legend / tooltip.
  // The fix derives each series' metric from its label-map tuple instead.
  const multiMetricRows = [
    {
      'score_one, A': 1,
      'score_one, B': 2,
      'score_two, A': 3,
      'score_two, B': 4,
      ds: 599616000000,
    },
    {
      'score_one, A': 5,
      'score_one, B': 6,
      'score_two, A': 7,
      'score_two, B': 8,
      ds: 599916000000,
    },
  ];
  const multiMetricLabelMap = {
    ds: ['ds'],
    'score_one, A': ['score_one', 'A'],
    'score_one, B': ['score_one', 'B'],
    'score_two, A': ['score_two', 'A'],
    'score_two, B': ['score_two', 'B'],
  };

  const queryAData = createTestQueryData(multiMetricRows, {
    label_map: multiMetricLabelMap,
  });
  // Query B keeps the existing single-metric shape — the bug is on
  // Query A's path so we just need a valid Query B alongside.
  const queryBData = createTestQueryData(defaultQueryRows, {
    label_map: defaultLabelMap,
  });

  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
    defaultQueriesData: [queryAData, queryBData],
    formData: {
      ...formData,
      metrics: ['score_one', 'score_two'],
      groupby: ['category'],
    },
    queriesData: [queryAData, queryBData],
  });
  const transformed = transformProps(chartProps);

  const queryASeriesNames = (transformed.echartOptions.series as any[])
    .map((s: any) => String(s.name))
    .filter((n: string) => n.includes('score_'));

  // Each (metric, dim_value) combo from Query A should appear exactly once
  // with the *correct* metric prefix — not the first-metric-prepended-to-
  // everything-else form. Comparing the sorted array (rather than using
  // separate toContain assertions) also catches a regression that emits
  // duplicate series for the same name.
  expect([...queryASeriesNames].sort()).toEqual(
    ['score_one, A', 'score_one, B', 'score_two, A', 'score_two, B'].sort(),
  );

  // And explicitly: no series name should contain *both* metric names —
  // that's the smoking gun for the duplication bug.
  for (const name of queryASeriesNames) {
    expect(name).not.toMatch(/score_one,\s+score_two/);
  }
});

// With "Truncate Metric", the backend returns dimension-only column names for
// a single-metric query with dimensions, as in defaultQueryRows (#38190).
function getSeriesNamesPerQuery(
  formDataOverrides: Partial<EchartsMixedTimeseriesFormData>,
  {
    queryAData = createTestQueryData(defaultQueryRows, {
      label_map: defaultLabelMap,
    }),
    queryBData = createTestQueryData(defaultQueryRows, {
      label_map: defaultLabelMap,
    }),
  }: {
    queryAData?: ChartDataResponseResult;
    queryBData?: ChartDataResponseResult;
  } = {},
) {
  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
    defaultQueriesData: [queryAData, queryBData],
    formData: { ...formData, ...formDataOverrides },
    queriesData: [queryAData, queryBData],
  });
  const transformed = transformProps(chartProps);
  const names = (transformed.echartOptions.series as SeriesOption[]).map(
    series => String(series.name),
  );
  return {
    transformed,
    namesA: names.slice(0, transformed.seriesBreakdown).sort(),
    namesB: names.slice(transformed.seriesBreakdown).sort(),
  };
}

test('truncate metric renders dimension-only series names when the queries do not share them', () => {
  const stateQueryData = createTestQueryData(
    [
      { CA: 5, NY: 6, ds: 599616000000 },
      { CA: 7, NY: 8, ds: 599916000000 },
    ],
    { label_map: { ds: ['ds'], CA: ['CA'], NY: ['NY'] } },
  );
  const { transformed, namesA, namesB } = getSeriesNamesPerQuery(
    { groupbyB: ['state'], truncateMetric: true, truncateMetricB: true },
    { queryBData: stateQueryData },
  );

  expect(namesA).toEqual(['boy', 'girl']);
  expect(namesB).toEqual(['CA', 'NY']);
  expect(transformed.labelMap).toEqual({ boy: ['boy'], girl: ['girl'] });
  expect(transformed.labelMapB).toEqual({ CA: ['CA'], NY: ['NY'] });
});

test('truncate metric keeps only the query identifiers when they are shown', () => {
  const { namesA, namesB } = getSeriesNamesPerQuery({
    showQueryIdentifiers: true,
    truncateMetric: true,
    truncateMetricB: true,
  });

  expect(namesA).toEqual(['boy (Query A)', 'girl (Query A)']);
  expect(namesB).toEqual(['boy (Query B)', 'girl (Query B)']);
});

test('truncate metric keeps the metric when both queries would render the same series names', () => {
  const { namesA, namesB } = getSeriesNamesPerQuery({
    metricsB: ['avg__num'],
    truncateMetric: true,
    truncateMetricB: true,
  });

  expect(namesA).toEqual(['sum__num, boy', 'sum__num, girl']);
  expect(namesB).toEqual(['avg__num, boy', 'avg__num, girl']);
});

test('truncate metric applies to each query on its own', () => {
  const untruncatedQueryData = createTestQueryData(
    [
      { 'avg__num, boy': 1, 'avg__num, girl': 2, ds: 599616000000 },
      { 'avg__num, boy': 3, 'avg__num, girl': 4, ds: 599916000000 },
    ],
    {
      label_map: {
        ds: ['ds'],
        'avg__num, boy': ['avg__num', 'boy'],
        'avg__num, girl': ['avg__num', 'girl'],
      },
    },
  );
  const { namesA, namesB } = getSeriesNamesPerQuery(
    { metricsB: ['avg__num'], truncateMetric: true, truncateMetricB: false },
    { queryBData: untruncatedQueryData },
  );

  expect(namesA).toEqual(['boy', 'girl']);
  expect(namesB).toEqual(['avg__num, boy', 'avg__num, girl']);
});

test('truncate metric keeps the metric on both queries when they share only some series names', () => {
  const queryAData = createTestQueryData(
    [
      { CA: 1, NY: 2, ds: 599616000000 },
      { CA: 3, NY: 4, ds: 599916000000 },
    ],
    { label_map: { ds: ['ds'], CA: ['CA'], NY: ['NY'] } },
  );
  const queryBData = createTestQueryData(
    [
      { NY: 5, TX: 6, ds: 599616000000 },
      { NY: 7, TX: 8, ds: 599916000000 },
    ],
    { label_map: { ds: ['ds'], NY: ['NY'], TX: ['TX'] } },
  );
  const { namesA, namesB } = getSeriesNamesPerQuery(
    {
      groupby: ['state'],
      groupbyB: ['state'],
      metricsB: ['avg__num'],
      truncateMetric: true,
      truncateMetricB: true,
    },
    { queryAData, queryBData },
  );

  expect(namesA).toEqual(['sum__num, CA', 'sum__num, NY']);
  expect(namesB).toEqual(['avg__num, NY', 'avg__num, TX']);
});

// With time comparison the backend keeps the metric and renames the comparison
// columns to their offsets, so a truncated query renders those names as the
// regular Timeseries chart does.
const timeComparisonQueryData = createTestQueryData(
  [
    {
      'sum__num, boy': 1,
      'sum__num, girl': 2,
      '1 year ago, boy': 3,
      '1 year ago, girl': 4,
      ds: 599616000000,
    },
    {
      'sum__num, boy': 5,
      'sum__num, girl': 6,
      '1 year ago, boy': 7,
      '1 year ago, girl': 8,
      ds: 599916000000,
    },
  ],
  {
    label_map: {
      ds: ['ds'],
      'sum__num, boy': ['sum__num', 'boy'],
      'sum__num, girl': ['sum__num', 'girl'],
      '1 year ago, boy': ['1 year ago', 'boy'],
      '1 year ago, girl': ['1 year ago', 'girl'],
    },
  },
);
const timeComparisonFormData = {
  time_compare: ['1 year ago'],
  comparison_type: ComparisonType.Values,
  truncateMetric: true,
  truncateMetricB: false,
};

test('truncate metric renders time comparison series names as the backend returns them', () => {
  const { namesA } = getSeriesNamesPerQuery(timeComparisonFormData, {
    queryAData: timeComparisonQueryData,
  });

  expect(namesA).toEqual([
    '1 year ago, boy',
    '1 year ago, girl',
    'sum__num, boy',
    'sum__num, girl',
  ]);
});

test('truncate metric appends the query identifier to time comparison series names', () => {
  const { namesA } = getSeriesNamesPerQuery(
    { ...timeComparisonFormData, showQueryIdentifiers: true },
    { queryAData: timeComparisonQueryData },
  );

  expect(namesA).toEqual([
    '1 year ago, boy (Query A)',
    '1 year ago, girl (Query A)',
    'sum__num, boy (Query A)',
    'sum__num, girl (Query A)',
  ]);
});

test('y-axis title position: Left sets nameLocation to middle', () => {
  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
    defaultQueriesData: queriesData,
    formData: {
      ...formData,
      yAxisTitlePosition: 'Left',
      yAxisTitleMargin: 20,
    },
    queriesData,
  });
  const transformed = transformProps(chartProps as EchartsMixedTimeseriesProps);
  const yAxis = transformed.echartOptions.yAxis as Array<{
    nameGap: number;
    nameLocation: string;
  }>;

  expect(yAxis[0].nameGap).toEqual(20);
  expect(yAxis[0].nameLocation).toEqual('middle');
  expect(yAxis[1].nameGap).toEqual(20);
  expect(yAxis[1].nameLocation).toEqual('middle');
});

test('y-axis title position: non-Left sets nameLocation to end', () => {
  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
    defaultQueriesData: queriesData,
    formData: {
      ...formData,
      yAxisTitlePosition: 'Top',
      yAxisTitleMargin: 30,
    },
    queriesData,
  });
  const transformed = transformProps(chartProps as EchartsMixedTimeseriesProps);
  const yAxis = transformed.echartOptions.yAxis as Array<{
    nameGap: number;
    nameLocation: string;
  }>;

  expect(yAxis[0].nameGap).toEqual(30);
  expect(yAxis[0].nameLocation).toEqual('end');
  expect(yAxis[1].nameGap).toEqual(30);
  expect(yAxis[1].nameLocation).toEqual('end');
});

const longSeriesName = 'prod-us-east-1-service-checkout-latency-p99';
const color = '#1f77b4';

const buildTooltip = (tooltipTruncation?: TooltipTruncationMode) => {
  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
    defaultQueriesData: queriesData,
    formData: {
      ...formData,
      ...(tooltipTruncation ? { tooltipTruncation } : {}),
    },
    queriesData,
  });
  const { echartOptions } = transformProps(chartProps);
  const { formatter } = echartOptions.tooltip as {
    formatter: (params: unknown) => string;
  };
  // richTooltip is false in this fixture, so the trigger is 'item' and the
  // formatter receives a single param object rather than an array.
  return formatter({
    seriesId: longSeriesName,
    seriesName: longSeriesName,
    value: [599616000000, 1],
    color,
  });
};

test('EchartsMixedTimeseries tooltip truncation keeps full text with the CSS cap by default', () => {
  const html = buildTooltip();
  expect(html.replace(/\s/g, '')).toContain('max-width:300px');
  expect(html).toContain(longSeriesName);
});

test('EchartsMixedTimeseries tooltip truncation removes the cap and keeps full text when off', () => {
  const html = buildTooltip('off');
  expect(html).not.toContain('max-width');
  expect(html).toContain(longSeriesName);
});

test('EchartsMixedTimeseries tooltip truncation drops the shared prefix when truncating from the start', () => {
  const html = buildTooltip('start');
  expect(html).not.toContain('prod-us-east');
  expect(html).toContain('latency-p99');
  expect(html.replace(/\s/g, '')).toContain('style="color:#1f77b4;');
});

test('EchartsMixedTimeseries tooltip truncation keeps both ends when truncating the middle', () => {
  const html = buildTooltip('middle');
  expect(html).toContain('prod-us-east-1-servi…heckout-latency-p99');
  expect(html).not.toContain(longSeriesName);
});

const WEEK_MS = 7 * 24 * 3600 * 1000;
const MONDAYS = Array.from(
  { length: 6 },
  (_, i) => Date.UTC(2026, 3, 6) + i * WEEK_MS,
);
const weeklyLabelMap = { ds: ['ds'], sum__num: ['sum__num'] };

const weeklyQuery = (timestamps: number[]) =>
  createTestQueryData(
    timestamps.map((ds, i) => ({ ds, sum__num: 10 + i })),
    {
      label_map: weeklyLabelMap,
      colnames: ['ds', 'sum__num'],
      coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
    },
  );

const weeklyChartProps = (
  queryA: number[],
  queryB: number[],
  overrides: Partial<EchartsMixedTimeseriesFormData> = {},
) =>
  createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
    defaultQueriesData: [weeklyQuery(queryA), weeklyQuery(queryB)],
    formData: {
      ...formData,
      groupby: [],
      groupbyB: [],
      timeGrainSqla: TimeGranularity.WEEK_STARTING_MONDAY,
      ...overrides,
    },
    queriesData: [weeklyQuery(queryA), weeklyQuery(queryB)],
  });

test('weekly x-axis tick alignment pins ticks, labels and gridlines to the weekly buckets', () => {
  const { xAxis } = transformProps(weeklyChartProps(MONDAYS, MONDAYS))
    .echartOptions as any;

  expect(xAxis.type).toBe(AxisType.Time);
  expect(xAxis.axisLabel.customValues).toEqual(MONDAYS);
  // Gridlines follow axisTick.customValues, so splitLine needs no own copy.
  expect(xAxis.axisTick.customValues).toEqual(MONDAYS);
  expect(xAxis.splitLine).toBeUndefined();
});

test('weekly x-axis tick alignment keeps label thinning on when the labels are rotated', () => {
  const { xAxis } = transformProps(
    weeklyChartProps(MONDAYS, MONDAYS, { xAxisLabelRotation: 45 }),
  ).echartOptions as any;

  expect(xAxis.axisLabel.customValues).toEqual(MONDAYS);
  expect(xAxis.axisLabel.hideOverlap).toBe(true);
});

test('weekly x-axis tick alignment keeps the showMaxLabel override at 0° rotation on pinned axes', () => {
  // hideOverlap stays on for pinned ticks (they label every bucket), but
  // showMaxLabel still shields the boundary label's immediate neighbour
  // so the last bucket isn't silently dropped (#39899).
  const { xAxis } = transformProps(weeklyChartProps(MONDAYS, MONDAYS))
    .echartOptions as any;

  expect(xAxis.axisLabel.showMaxLabel).toBe(true);
  expect(xAxis.axisLabel.hideOverlap).toBe(true);
});

test('weekly x-axis tick alignment covers buckets contributed by either query', () => {
  // The two queries share one axis, so a bucket present in only one of them
  // still needs a tick.
  const { xAxis } = transformProps(
    weeklyChartProps(MONDAYS.slice(0, 3), MONDAYS.slice(2)),
  ).echartOptions as any;

  expect(xAxis.axisLabel.customValues).toEqual(MONDAYS);
});

test('weekly x-axis tick alignment leaves grains ECharts places correctly untouched', () => {
  const { xAxis } = transformProps(
    weeklyChartProps(MONDAYS, MONDAYS, {
      timeGrainSqla: TimeGranularity.MONTH,
    }),
  ).echartOptions as any;

  expect(xAxis.axisLabel.customValues).toBeUndefined();
  expect(xAxis.axisTick?.customValues).toBeUndefined();
});

test('weekly x-axis tick alignment uncaps axisTick to match axisLabel when interval is "0", past the normal 60-mark cap', () => {
  // axisTick normally stays capped (at most 60 marks) even when axisLabel
  // goes uncapped, so a label surviving thinning still lands on a real
  // tick. "All" wants every label to show, so a capped tick set would
  // leave labels beyond the cap without a matching gridline.
  const manyMondays = Array.from(
    { length: 261 },
    (_, i) => Date.UTC(2021, 0, 4) + i * WEEK_MS,
  );
  const { xAxis } = transformProps(
    weeklyChartProps(manyMondays, manyMondays, {
      xAxisLabelInterval: '0',
    }),
  ).echartOptions as any;

  expect(xAxis.axisLabel.customValues).toEqual(manyMondays);
  expect(xAxis.axisTick.customValues).toEqual(manyMondays);
});

function transformWithChrome(
  overrides: Partial<EchartsMixedTimeseriesFormData>,
) {
  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
    defaultQueriesData: queriesData,
    formData: { ...formData, ...overrides },
    queriesData,
  });
  const { echartOptions } = transformProps(chartProps);
  return {
    xAxis: echartOptions.xAxis as any,
    yAxis: echartOptions.yAxis as any[],
  };
}

test('draws gridlines and axis ticks when both are enabled', () => {
  const { xAxis, yAxis } = transformWithChrome({});

  expect(yAxis[0].splitLine.show).toBe(true);
  // Both axes keep ECharts' own default, which the Mixed chart never overrode.
  expect(yAxis[0].axisTick.show).toBe('auto');
  expect(xAxis.axisTick.show).toBe('auto');
});

test('hides the gridlines on the primary axis', () => {
  const { xAxis, yAxis } = transformWithChrome({ gridlines: false });

  expect(yAxis[0].splitLine.show).toBe(false);
  // The secondary axis never draws gridlines, so the two grids cannot double up.
  expect(yAxis[1].splitLine.show).toBe(false);
  expect(xAxis.splitLine.show).toBe(false);
});

test('never turns the secondary axis gridlines on', () => {
  const { xAxis, yAxis } = transformWithChrome({ gridlines: true });

  expect(yAxis[0].splitLine.show).toBe(true);
  expect(yAxis[1].splitLine.show).toBe(false);
  expect(xAxis.splitLine).toBeUndefined();
});

test('hides the ticks on the x axis and both y axes', () => {
  const { xAxis, yAxis } = transformWithChrome({ axisTicks: false });

  expect(xAxis.axisTick.show).toBe(false);
  expect(yAxis[0].axisTick.show).toBe(false);
  expect(yAxis[1].axisTick.show).toBe(false);
});

test('hides the labels on both value axes', () => {
  const { yAxis } = transformWithChrome({ valueAxisLabels: false });

  expect(yAxis[0].axisLabel.show).toBe(false);
  expect(yAxis[1].axisLabel.show).toBe(false);
});

test('shows the labels on both value axes when enabled', () => {
  const { yAxis } = transformWithChrome({ valueAxisLabels: true });

  expect(yAxis[0].axisLabel.show).toBe(true);
  expect(yAxis[1].axisLabel.show).toBe(true);
});

test('should apply a dashed lineStyle to derived (time comparison) series only', () => {
  const queryAData = createTestQueryData(
    [
      {
        sum__num: 100,
        'sum__num__1 week ago': 80,
        ds: 599616000000,
      },
      {
        sum__num: 150,
        'sum__num__1 week ago': 120,
        ds: 599916000000,
      },
    ],
    {
      label_map: {
        ds: ['ds'],
        sum__num: ['sum__num'],
        'sum__num__1 week ago': ['sum__num__1 week ago'],
      },
    },
  );

  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
    defaultQueriesData: [queryAData, queriesData[1]],
    formData: {
      ...formData,
      metrics: ['sum__num'],
      groupby: [],
      time_compare: ['1 week ago'],
      comparison_type: ComparisonType.Values,
      timeShiftColor: true,
    },
    queriesData: [queryAData, queriesData[1]],
  });

  const transformed = transformProps(chartProps);
  const series = (transformed.echartOptions.series as SeriesOption[]) || [];

  const mainSeries = series.find(s => s.name === 'sum__num') as
    | (SeriesOption & { lineStyle?: { type?: number[] | string } })
    | undefined;
  const derivedSeries = series.find(s => s.name === 'sum__num__1 week ago') as
    | (SeriesOption & { lineStyle?: { type?: number[] | string } })
    | undefined;

  expect(mainSeries).toBeDefined();
  expect(derivedSeries).toBeDefined();
  // The primary (non-derived) series should not receive a dash pattern
  expect(mainSeries?.lineStyle?.type).toBeUndefined();
  // The derived (time comparison) series gets the first offset's pattern
  // from the same list the Timeseries chart uses
  expect(derivedSeries?.lineStyle?.type).toEqual(
    DERIVED_SERIES_DASH_PATTERNS[1],
  );
});

test('gives query B derived series the shared dash patterns, one per offset', () => {
  const comparisonRows = [
    {
      sum__num: 100,
      'sum__num__1 week ago': 80,
      'sum__num__1 year ago': 60,
      ds: 599616000000,
    },
    {
      sum__num: 150,
      'sum__num__1 week ago': 120,
      'sum__num__1 year ago': 90,
      ds: 599916000000,
    },
  ];
  const comparisonLabelMap = {
    ds: ['ds'],
    sum__num: ['sum__num'],
    'sum__num__1 week ago': ['sum__num__1 week ago'],
    'sum__num__1 year ago': ['sum__num__1 year ago'],
  };
  const queryData = createTestQueryData(comparisonRows, {
    label_map: comparisonLabelMap,
  });

  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
    defaultQueriesData: [queryData, queryData],
    formData: {
      ...formData,
      metrics: ['sum__num'],
      metricsB: ['sum__num'],
      groupby: [],
      groupbyB: [],
      time_compare: ['1 week ago', '1 year ago'],
      comparison_type: ComparisonType.Values,
      timeShiftColor: true,
    },
    queriesData: [queryData, queryData],
  });

  const series = transformProps(chartProps).echartOptions
    .series as (SeriesOption & {
    lineStyle?: { type?: unknown };
  })[];
  // Query A's series come first, then query B's, with the same names
  expect(series).toHaveLength(6);
  const lineTypesB = Object.fromEntries(
    series.slice(3).map(s => [s.name, s.lineStyle?.type]),
  );
  const lineTypesA = Object.fromEntries(
    series.slice(0, 3).map(s => [s.name, s.lineStyle?.type]),
  );

  expect(lineTypesB.sum__num).toBeUndefined();
  expect(DERIVED_SERIES_DASH_PATTERNS).toContainEqual(
    lineTypesB['sum__num__1 week ago'],
  );
  expect(DERIVED_SERIES_DASH_PATTERNS).toContainEqual(
    lineTypesB['sum__num__1 year ago'],
  );
  // Each offset gets its own pattern...
  expect(lineTypesB['sum__num__1 week ago']).not.toEqual(
    lineTypesB['sum__num__1 year ago'],
  );
  // ...and keeps it across both queries
  expect(lineTypesB).toEqual(lineTypesA);
});

test('should not apply a dashed lineStyle when comparison_type is not Values', () => {
  const queryAData = createTestQueryData(
    [
      {
        sum__num: 100,
        'sum__num__1 week ago': 80,
        ds: 599616000000,
      },
      {
        sum__num: 150,
        'sum__num__1 week ago': 120,
        ds: 599916000000,
      },
    ],
    {
      label_map: {
        ds: ['ds'],
        sum__num: ['sum__num'],
        'sum__num__1 week ago': ['sum__num__1 week ago'],
      },
    },
  );

  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
    defaultQueriesData: [queryAData, queriesData[1]],
    formData: {
      ...formData,
      metrics: ['sum__num'],
      groupby: [],
      time_compare: ['1 week ago'],
      comparison_type: ComparisonType.Difference,
    },
    queriesData: [queryAData, queriesData[1]],
  });

  const transformed = transformProps(chartProps);
  const series = (transformed.echartOptions.series as SeriesOption[]) || [];

  const derivedSeries = series.find(s => s.name === 'sum__num__1 week ago') as
    | (SeriesOption & { lineStyle?: { type?: number[] | string } })
    | undefined;

  expect(derivedSeries).toBeDefined();
  expect(derivedSeries?.lineStyle?.type).toBeUndefined();
});

test('should not apply a dashed lineStyle when timeShiftColor is disabled', () => {
  const queryAData = createTestQueryData(
    [
      {
        sum__num: 100,
        'sum__num__1 week ago': 80,
        ds: 599616000000,
      },
      {
        sum__num: 150,
        'sum__num__1 week ago': 120,
        ds: 599916000000,
      },
    ],
    {
      label_map: {
        ds: ['ds'],
        sum__num: ['sum__num'],
        'sum__num__1 week ago': ['sum__num__1 week ago'],
      },
    },
  );

  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsMixedTimeseriesFormData,
    EchartsMixedTimeseriesProps
  >({
    ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
    defaultQueriesData: [queryAData, queriesData[1]],
    formData: {
      ...formData,
      metrics: ['sum__num'],
      groupby: [],
      time_compare: ['1 week ago'],
      comparison_type: ComparisonType.Values,
      timeShiftColor: false,
    },
    queriesData: [queryAData, queriesData[1]],
  });

  const transformed = transformProps(chartProps);
  const series = (transformed.echartOptions.series as SeriesOption[]) || [];

  const derivedSeries = series.find(s => s.name === 'sum__num__1 week ago') as
    | (SeriesOption & { lineStyle?: { type?: number[] | string } })
    | undefined;

  expect(derivedSeries).toBeDefined();
  expect(derivedSeries?.lineStyle?.type).toBeUndefined();
});

test('converts xAxisLabelInterval string "0" to number 0', () => {
  const { xAxis } = transformWithChrome({ xAxisLabelInterval: '0' });
  expect(xAxis.axisLabel.interval).toBe(0);
  // "All" must also disable hideOverlap so ECharts never drops a label.
  expect(xAxis.axisLabel.hideOverlap).toBe(false);
});

test.each([SMART_DATE_ID, '%d/%m/%Y'])(
  '#45489 Mixed Timeseries gives boundaries standalone dates (%s)',
  xAxisTimeFormat => {
    const min = Date.UTC(2014, 2, 5);
    const max = Date.UTC(2026, 7, 17);
    const query = createTestQueryData(
      [min, max].map(ds => ({ ds, metric: 1 })),
      {
        colnames: ['ds', 'metric'],
        coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
        label_map: { ds: ['ds'], metric: ['metric'] },
      },
    );
    const { echartOptions } = transformProps(
      createEchartsTimeseriesTestChartProps<
        EchartsMixedTimeseriesFormData,
        EchartsMixedTimeseriesProps
      >({
        ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
        width: 1200,
        defaultQueriesData: [query, query],
        queriesData: [query, query],
        formData: {
          ...formData,
          metrics: ['metric'],
          metricsB: ['metric'],
          groupby: [],
          groupbyB: [],
          timeGrainSqla: TimeGranularity.DAY,
          xAxisTimeFormat,
        },
      }),
    );
    const axis = echartOptions.xAxis as {
      axisLabel: { formatter: (value: number) => string };
    };
    expect(axis.axisLabel.formatter(min)).toBe(
      xAxisTimeFormat === SMART_DATE_ID ? 'Wed 5 Mar 2014' : '05/03/2014',
    );
    expect(axis.axisLabel.formatter(max)).toBe(
      xAxisTimeFormat === SMART_DATE_ID ? 'Mon 17 Aug 2026' : '17/08/2026',
    );
  },
);

test('names the time zone of the time axis', () => {
  const withZone = queriesData.map(query => ({
    ...query,
    column_timezones: { ds: 'America/New_York' },
  }));
  const { echartOptions } = transformProps(
    createEchartsTimeseriesTestChartProps<
      EchartsMixedTimeseriesFormData,
      EchartsMixedTimeseriesProps
    >({
      ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
      defaultQueriesData: withZone,
      formData,
      queriesData: withZone,
    }),
  );
  expect(echartOptions.xAxis).toEqual(
    expect.objectContaining({ name: 'America/New_York' }),
  );
});

test('shows both hours when clocks go back', () => {
  const hours = ['T05:00', 'T06:00'].map(time =>
    Date.parse(`2026-11-01${time}Z`),
  );
  const repeated = queriesData.map(query => ({
    ...query,
    data: hours.map(ds => ({ ds, metric: 1 })),
    colnames: ['ds', 'metric'],
    coltypes: [2, 0],
    column_timezones: { ds: 'America/New_York' },
    instant_columns: ['ds'],
  }));
  const { echartOptions, xAxis } = transformProps(
    createEchartsTimeseriesTestChartProps<
      EchartsMixedTimeseriesFormData,
      EchartsMixedTimeseriesProps
    >({
      ...MIXED_TIMESERIES_CHART_PROPS_DEFAULTS,
      defaultQueriesData: repeated,
      formData: { ...formData, timeGrainSqla: TimeGranularity.HOUR },
      queriesData: repeated,
    }),
  );
  const places = ['T01:00', 'T02:00'].map(time =>
    Date.parse(`2026-11-01${time}Z`),
  );
  const { tooltip } = echartOptions as unknown as TooltipFormatterOptions;
  const titles = places.map(place =>
    tooltip.formatter({ seriesId: 'metric', value: [place, 1] }),
  );
  expect(titles[0]).toContain('01:00 -04:00');
  expect(titles[1]).toContain('01:00 -05:00');
  expect(echartOptions.xAxis).toMatchObject({
    name: 'America/New_York, 01:00 twice: -04:00, -05:00',
  });
  expect(places.map(place => xAxis.toWallTime?.(place))).toEqual([
    places[0],
    places[0],
  ]);
});

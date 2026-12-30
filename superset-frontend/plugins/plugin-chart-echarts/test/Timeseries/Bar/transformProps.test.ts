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
  AxisType,
  ChartDataResponseResult,
  ChartProps,
  ContributionType,
  DataRecord,
  SqlaFormData,
} from '@superset-ui/core';
import { GenericDataType } from '@apache-superset/core/common';
import { supersetTheme } from '@apache-superset/core/theme';
import { StackControlsValue } from '../../../src/constants';
import type {
  GridComponentOption,
  LegendComponentOption,
} from 'echarts/components';
import type { BarSeriesOption } from 'echarts/charts';
import {
  EchartsTimeseriesChartProps,
  LegendOrientation,
  LegendType,
} from '../../../src/types';
import transformProps from '../../../src/Timeseries/transformProps';
import { DEFAULT_FORM_DATA } from '../../../src/Timeseries/constants';
import {
  BarValueLabelPosition,
  EchartsTimeseriesFormData,
  OrientationType,
  EchartsTimeseriesSeriesType,
} from '../../../src/Timeseries/types';
import { measureTextWidth } from '../../../src/utils/series';
import {
  createEchartsTimeseriesTestChartProps,
  type EchartsTimeseriesTestDatasource,
} from '../../helpers';

function createTestQueryData(
  data: DataRecord[],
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
    data,
    colnames: [],
    collabels: [],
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
    ...overrides,
  };
}

test('manual Bar value label position flows through transformProps', () => {
  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsTimeseriesFormData,
    EchartsTimeseriesChartProps
  >({
    defaultFormData: DEFAULT_FORM_DATA,
    defaultVizType: 'echarts_timeseries_bar',
    formData: {
      seriesType: EchartsTimeseriesSeriesType.Bar,
      valueLabelPosition: BarValueLabelPosition.OutsideEnd,
      metrics: ['Sales'],
      xAxis: '__timestamp',
      showValue: true,
    },
    queriesData: [
      createTestQueryData([{ Sales: 100, __timestamp: 1609459200000 }], {
        colnames: ['Sales', '__timestamp'],
        coltypes: [GenericDataType.Numeric, GenericDataType.Temporal],
      }),
    ],
  });

  const { echartOptions } = transformProps(chartProps);
  const [series] = echartOptions.series as BarSeriesOption[];

  expect(series.label).toMatchObject({ position: 'top' });
  // Non-stacked bars don't get the stacked-segment legibility floor.
  expect(series.labelLayout).toBeUndefined();
  expect(echartOptions.darkMode).toBeUndefined();
});

test('Auto Bar labels enable theme-aware ECharts contrast', () => {
  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsTimeseriesFormData,
    EchartsTimeseriesChartProps
  >({
    defaultFormData: DEFAULT_FORM_DATA,
    defaultVizType: 'echarts_timeseries_bar',
    formData: {
      seriesType: EchartsTimeseriesSeriesType.Bar,
      valueLabelPosition: BarValueLabelPosition.Auto,
      metrics: ['Sales'],
      xAxis: '__timestamp',
      showValue: true,
    },
    queriesData: [
      createTestQueryData([{ Sales: 100, __timestamp: 1609459200000 }], {
        colnames: ['Sales', '__timestamp'],
        coltypes: [GenericDataType.Numeric, GenericDataType.Temporal],
      }),
    ],
  });

  const { echartOptions } = transformProps(chartProps);
  const [series] = echartOptions.series as BarSeriesOption[];

  expect(typeof series.labelLayout).toBe('function');
  expect(echartOptions.darkMode).toBe(false);
});

test('legacy Bar labels without a saved position keep their pre-existing Outside End placement', () => {
  const legacyFormData: Partial<EchartsTimeseriesFormData> = {
    ...DEFAULT_FORM_DATA,
  };
  delete legacyFormData.valueLabelPosition;
  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsTimeseriesFormData,
    EchartsTimeseriesChartProps
  >({
    defaultFormData: legacyFormData as EchartsTimeseriesFormData,
    defaultVizType: 'echarts_timeseries_bar',
    formData: {
      seriesType: EchartsTimeseriesSeriesType.Bar,
      metrics: ['Sales'],
      xAxis: '__timestamp',
      showValue: true,
    },
    queriesData: [
      createTestQueryData([{ Sales: 100, __timestamp: 1609459200000 }], {
        colnames: ['Sales', '__timestamp'],
        coltypes: [GenericDataType.Numeric, GenericDataType.Temporal],
      }),
    ],
  });

  expect(chartProps.formData).not.toHaveProperty('valueLabelPosition');
  const { echartOptions } = transformProps(chartProps);
  const [series] = echartOptions.series as BarSeriesOption[];

  expect(series.label).toMatchObject({ position: 'top' });
  expect(series.labelLayout).toBeUndefined();

  Reflect.set(chartProps.formData, 'valueLabelPosition', undefined);
  const undefinedPositionOptions = transformProps(chartProps).echartOptions;
  const [undefinedPositionSeries] =
    undefinedPositionOptions.series as BarSeriesOption[];

  expect(undefinedPositionSeries.label).toMatchObject({ position: 'top' });
  expect(undefinedPositionSeries.labelLayout).toBeUndefined();
});

const baseFormData: SqlaFormData = {
  ...DEFAULT_FORM_DATA,
  colorScheme: 'bnbColors',
  datasource: '3__table',
  granularity_sqla: '__timestamp',
  metric: ['Sales', 'Marketing', 'Operations'],
  groupby: [],
  viz_type: 'echarts_timeseries_bar',
  seriesType: EchartsTimeseriesSeriesType.Bar,
  orientation: 'vertical',
};

const timeseriesData = [
  {
    data: [
      { Sales: 100, __timestamp: 1609459200000 }, // 2021-01-01
      { Marketing: 150, __timestamp: 1612137600000 }, // 2021-02-01
      { Operations: 200, __timestamp: 1614556800000 }, // 2021-03-01
    ],
    colnames: ['Sales', 'Marketing', 'Operations', '__timestamp'],
    coltypes: ['BIGINT', 'BIGINT', 'BIGINT', 'TIMESTAMP'],
  },
];

const baseChartPropsConfig = {
  width: 800,
  height: 600,
  queriesData: timeseriesData,
  theme: supersetTheme,
};

test('Bar Chart X-axis Time Formatting Default xAxisTimeFormat should use smart_date as default xAxisTimeFormat', () => {
  const chartProps = new ChartProps({
    ...baseChartPropsConfig,
    formData: baseFormData,
  });

  const transformedProps = transformProps(
    chartProps as EchartsTimeseriesChartProps,
  );

  // Check that the x-axis has a formatter applied
  expect(transformedProps.echartOptions.xAxis).toHaveProperty('axisLabel');
  const xAxis = transformedProps.echartOptions.xAxis as any;
  expect(xAxis.axisLabel).toHaveProperty('formatter');
  expect(typeof xAxis.axisLabel.formatter).toBe('function');
});

test('Bar Chart X-axis Time Formatting Default xAxisTimeFormat should apply xAxisTimeFormat from DEFAULT_FORM_DATA when not explicitly set', () => {
  const formDataWithoutTimeFormat = {
    ...baseFormData,
  };
  delete formDataWithoutTimeFormat.xAxisTimeFormat;

  const chartProps = new ChartProps({
    ...baseChartPropsConfig,
    formData: formDataWithoutTimeFormat,
  });

  const transformedProps = transformProps(
    chartProps as EchartsTimeseriesChartProps,
  );

  // Should still have a formatter since DEFAULT_FORM_DATA includes xAxisTimeFormat
  expect(transformedProps.echartOptions.xAxis).toHaveProperty('axisLabel');
  const xAxis = transformedProps.echartOptions.xAxis as any;
  expect(xAxis.axisLabel).toHaveProperty('formatter');
});

test('Bar Chart X-axis Time Formatting Custom xAxisTimeFormat should respect custom xAxisTimeFormat when explicitly set', () => {
  const customFormData = {
    ...baseFormData,
    xAxisTimeFormat: '%Y-%m-%d',
  };

  const chartProps = new ChartProps({
    ...baseChartPropsConfig,
    formData: customFormData,
  });

  const transformedProps = transformProps(
    chartProps as EchartsTimeseriesChartProps,
  );

  // Verify the formatter function exists and is applied
  expect(transformedProps.echartOptions.xAxis).toHaveProperty('axisLabel');
  const xAxis = transformedProps.echartOptions.xAxis as any;
  expect(xAxis.axisLabel).toHaveProperty('formatter');
  expect(typeof xAxis.axisLabel.formatter).toBe('function');

  // The key test is that a formatter exists - the actual formatting is handled by d3-time-format
  const { formatter } = xAxis.axisLabel;
  expect(formatter).toBeDefined();
  expect(typeof formatter).toBe('function');
});

test('Bar Chart X-axis Time Formatting Custom xAxisTimeFormat should handle different time format options', () => {
  const timeFormats = [
    '%Y-%m-%d',
    '%Y/%m/%d',
    '%m/%d/%Y',
    '%b %d, %Y',
    'smart_date',
  ];

  timeFormats.forEach(timeFormat => {
    const customFormData = {
      ...baseFormData,
      xAxisTimeFormat: timeFormat,
    };

    const chartProps = new ChartProps({
      ...baseChartPropsConfig,
      formData: customFormData,
    });

    const transformedProps = transformProps(
      chartProps as EchartsTimeseriesChartProps,
    );

    const xAxis = transformedProps.echartOptions.xAxis as any;
    expect(xAxis.axisLabel).toHaveProperty('formatter');
    expect(typeof xAxis.axisLabel.formatter).toBe('function');
  });
});

test('Bar Chart X-axis Time Formatting Orientation-specific behavior should apply time formatting to x-axis in vertical bar charts', () => {
  const verticalFormData = {
    ...baseFormData,
    orientation: 'vertical',
    xAxisTimeFormat: '%Y-%m',
  };

  const chartProps = new ChartProps({
    ...baseChartPropsConfig,
    formData: verticalFormData,
  });

  const transformedProps = transformProps(
    chartProps as EchartsTimeseriesChartProps,
  );

  // In vertical orientation, time should be on x-axis
  const xAxis = transformedProps.echartOptions.xAxis as any;
  expect(xAxis.axisLabel).toHaveProperty('formatter');
  expect(typeof xAxis.axisLabel.formatter).toBe('function');
});

test('Bar Chart X-axis Time Formatting Orientation-specific behavior should apply time formatting to y-axis in horizontal bar charts', () => {
  const horizontalFormData = {
    ...baseFormData,
    orientation: 'horizontal',
    xAxisTimeFormat: '%Y-%m',
  };

  const chartProps = new ChartProps({
    ...baseChartPropsConfig,
    formData: horizontalFormData,
  });

  const transformedProps = transformProps(
    chartProps as EchartsTimeseriesChartProps,
  );

  // In horizontal orientation, axes are swapped, so time should be on y-axis
  const yAxis = transformedProps.echartOptions.yAxis as any;
  expect(yAxis.axisLabel).toHaveProperty('formatter');
  expect(typeof yAxis.axisLabel.formatter).toBe('function');
});

test('Bar Chart X-axis Time Formatting Integration with existing features should work with axis bounds', () => {
  const formDataWithBounds = {
    ...baseFormData,
    xAxisTimeFormat: '%Y-%m-%d',
    truncateXAxis: true,
    xAxisBounds: [null, null] as [number | null, number | null],
  };

  const chartProps = new ChartProps({
    ...baseChartPropsConfig,
    formData: formDataWithBounds,
  });

  const transformedProps = transformProps(
    chartProps as EchartsTimeseriesChartProps,
  );

  const xAxis = transformedProps.echartOptions.xAxis as any;
  expect(xAxis.axisLabel).toHaveProperty('formatter');
  // The xAxis should be configured with the time formatting
  expect(transformedProps.echartOptions.xAxis).toBeDefined();
});

test('Bar Chart X-axis Time Formatting Integration with existing features should work with label rotation', () => {
  const formDataWithRotation = {
    ...baseFormData,
    xAxisTimeFormat: '%Y-%m-%d',
    xAxisLabelRotation: 45,
  };

  const chartProps = new ChartProps({
    ...baseChartPropsConfig,
    formData: formDataWithRotation,
  });

  const transformedProps = transformProps(
    chartProps as EchartsTimeseriesChartProps,
  );

  const xAxis = transformedProps.echartOptions.xAxis as any;
  expect(xAxis.axisLabel).toHaveProperty('formatter');
  expect(xAxis.axisLabel).toHaveProperty('rotate', 45);
});

test('Bar Chart X-axis Time Formatting Integration with existing features should maintain time formatting consistency with tooltip', () => {
  const formDataWithTooltip = {
    ...baseFormData,
    xAxisTimeFormat: '%Y-%m-%d',
    tooltipTimeFormat: '%Y-%m-%d',
  };

  const chartProps = new ChartProps({
    ...baseChartPropsConfig,
    formData: formDataWithTooltip,
  });

  const transformedProps = transformProps(
    chartProps as EchartsTimeseriesChartProps,
  );

  // Both axis and tooltip should have formatters
  const xAxis = transformedProps.echartOptions.xAxis as any;
  expect(xAxis.axisLabel).toHaveProperty('formatter');
  expect(transformedProps.xValueFormatter).toBeDefined();
  expect(typeof transformedProps.xValueFormatter).toBe('function');
});

test('Bar Chart X-axis Time Formatting Regression test for Issue #30373 should not be stuck on adaptive formatting', () => {
  // Test the exact scenario described in the issue
  const issueFormData = {
    ...baseFormData,
    xAxisTimeFormat: '%Y-%m-%d %H:%M:%S', // Non-adaptive format
  };

  const chartProps = new ChartProps({
    ...baseChartPropsConfig,
    formData: issueFormData,
  });

  const transformedProps = transformProps(
    chartProps as EchartsTimeseriesChartProps,
  );

  // Verify formatter exists - this is the key fix, ensuring xAxisTimeFormat is used
  const xAxis = transformedProps.echartOptions.xAxis as any;
  const { formatter } = xAxis.axisLabel;

  expect(formatter).toBeDefined();
  expect(typeof formatter).toBe('function');

  // The important part is that the xAxisTimeFormat is being used from formData
  // The actual formatting is handled by the underlying time formatter
});

test('Bar Chart X-axis Time Formatting Regression test for Issue #30373 should allow changing from smart_date to other formats', () => {
  // First create with smart_date (default)
  const smartDateFormData = {
    ...baseFormData,
    xAxisTimeFormat: 'smart_date',
  };

  const smartDateChartProps = new ChartProps({
    ...baseChartPropsConfig,
    formData: smartDateFormData,
  });

  const smartDateProps = transformProps(
    smartDateChartProps as EchartsTimeseriesChartProps,
  );

  // Then change to a different format
  const customFormatFormData = {
    ...baseFormData,
    xAxisTimeFormat: '%b %Y',
  };

  const customFormatChartProps = new ChartProps({
    ...baseChartPropsConfig,
    formData: customFormatFormData,
  });

  const customFormatProps = transformProps(
    customFormatChartProps as EchartsTimeseriesChartProps,
  );

  // Both should have formatters - the key is that they're not undefined
  const smartDateXAxis = smartDateProps.echartOptions.xAxis as any;
  const customFormatXAxis = customFormatProps.echartOptions.xAxis as any;

  expect(smartDateXAxis.axisLabel.formatter).toBeDefined();
  expect(customFormatXAxis.axisLabel.formatter).toBeDefined();

  // Both should be functions that can format time
  expect(typeof smartDateXAxis.axisLabel.formatter).toBe('function');
  expect(typeof customFormatXAxis.axisLabel.formatter).toBe('function');
});

test('Bar Chart X-axis Time Formatting Regression test for Issue #30373 should have xAxisTimeFormat in formData by default', () => {
  // This test specifically verifies our fix - that DEFAULT_FORM_DATA includes xAxisTimeFormat
  const chartProps = new ChartProps({
    ...baseChartPropsConfig,
    formData: baseFormData,
  });

  expect(chartProps.formData.xAxisTimeFormat).toBeDefined();
  expect(chartProps.formData.xAxisTimeFormat).toBe('smart_date');
});

const categoricalData = [
  {
    data: [
      { category: 'A', value: 100 },
      { category: 'B', value: 150 },
      { category: 'C', value: 200 },
    ],
    colnames: ['category', 'value'],
    coltypes: ['STRING', 'BIGINT'],
  },
];

test('Bar Chart X-axis Time Formatting Color By X-Axis Feature should apply color by x-axis when enabled with no dimensions', () => {
  const formData = {
    ...baseFormData,
    colorByPrimaryAxis: true,
    groupby: [],
    x_axis: 'category',
    metric: 'value',
  };

  const chartProps = new ChartProps({
    ...baseChartPropsConfig,
    queriesData: categoricalData,
    formData,
  });

  const transformedProps = transformProps(
    chartProps as unknown as EchartsTimeseriesChartProps,
  );

  // Should have hidden legend series for each x-axis value
  const series = transformedProps.echartOptions.series as any[];
  expect(series.length).toBeGreaterThan(3); // Original series + hidden legend series

  // Check that legend data contains x-axis values
  const legendData = transformedProps.legendData as string[];
  expect(legendData).toContain('A');
  expect(legendData).toContain('B');
  expect(legendData).toContain('C');

  // Check that legend items have roundRect icons
  const legend = transformedProps.echartOptions.legend as any;
  expect(legend.data).toBeDefined();
  expect(Array.isArray(legend.data)).toBe(true);
  if (legend.data.length > 0 && typeof legend.data[0] === 'object') {
    expect(legend.data[0].icon).toBe('roundRect');
  }
});

test('Bar Chart X-axis Time Formatting Color By X-Axis Feature should NOT apply color by x-axis when dimensions are present', () => {
  const formData = {
    ...baseFormData,
    colorByPrimaryAxis: true,
    groupby: ['region'],
    x_axis: 'category',
    metric: 'value',
  };

  const chartProps = new ChartProps({
    ...baseChartPropsConfig,
    queriesData: categoricalData,
    formData,
  });

  const transformedProps = transformProps(
    chartProps as unknown as EchartsTimeseriesChartProps,
  );

  // Legend data should NOT contain x-axis values when dimensions exist
  const legendData = transformedProps.legendData as string[];
  // Should use series names, not x-axis values
  expect(legendData.length).toBeLessThan(10);
});

test('Bar Chart X-axis Time Formatting Color By X-Axis Feature should use x-axis values as color keys for consistent colors', () => {
  const formData = {
    ...baseFormData,
    colorByPrimaryAxis: true,
    groupby: [],
    x_axis: 'category',
    metric: 'value',
  };

  const chartProps = new ChartProps({
    ...baseChartPropsConfig,
    queriesData: categoricalData,
    formData,
  });

  const transformedProps = transformProps(
    chartProps as unknown as EchartsTimeseriesChartProps,
  );

  const series = transformedProps.echartOptions.series as any[];

  // Find the data series (not the hidden legend series)
  const dataSeries = series.find(
    s => s.data && s.data.length > 0 && s.type === 'bar',
  );
  expect(dataSeries).toBeDefined();

  // Check that data points have individual itemStyle with colors
  if (dataSeries && Array.isArray(dataSeries.data)) {
    const [dataPoint] = dataSeries.data;
    if (
      dataPoint &&
      typeof dataPoint === 'object' &&
      'itemStyle' in dataPoint
    ) {
      expect(dataPoint.itemStyle).toBeDefined();
      expect(dataPoint.itemStyle.color).toBeDefined();
    }
  }
});

test('Bar Chart X-axis Time Formatting Color By X-Axis Feature should disable legend selection when color by x-axis is enabled', () => {
  const formData = {
    ...baseFormData,
    colorByPrimaryAxis: true,
    groupby: [],
    x_axis: 'category',
    metric: 'value',
  };

  const chartProps = new ChartProps({
    ...baseChartPropsConfig,
    queriesData: categoricalData,
    formData,
  });

  const transformedProps = transformProps(
    chartProps as unknown as EchartsTimeseriesChartProps,
  );

  const legend = transformedProps.echartOptions.legend as any;
  expect(legend.selectedMode).toBe(false);
  expect(legend.selector).toBe(false);
});

test('Bar Chart X-axis Time Formatting Color By X-Axis Feature marks custom Plain legend items non-interactive when color by x-axis is enabled', () => {
  const chartProps = new ChartProps({
    ...baseChartPropsConfig,
    formData: {
      ...baseFormData,
      colorByPrimaryAxis: true,
      groupby: [],
      legendOrientation: LegendOrientation.Top,
      legendType: LegendType.Plain,
      metric: 'value',
      showLegend: true,
      x_axis: 'category',
    },
    queriesData: categoricalData,
  });

  const transformedProps = transformProps(
    chartProps as unknown as EchartsTimeseriesChartProps,
  );
  const { customLegend } = transformedProps as unknown as {
    customLegend?: {
      items: { interactive: boolean; name: string }[];
      showSelectors: boolean;
    };
  };

  expect(customLegend?.showSelectors).toBe(false);
  expect(customLegend?.items.map(item => item.name)).toEqual(['A', 'B', 'C']);
  expect(customLegend?.items.every(item => !item.interactive)).toBe(true);
});

test('Bar Chart X-axis Time Formatting Color By X-Axis Feature should work without stacking enabled', () => {
  const formData = {
    ...baseFormData,
    colorByPrimaryAxis: true,
    groupby: [],
    stack: null,
    x_axis: 'category',
    metric: 'value',
  };

  const chartProps = new ChartProps({
    ...baseChartPropsConfig,
    queriesData: categoricalData,
    formData,
  });

  const transformedProps = transformProps(
    chartProps as unknown as EchartsTimeseriesChartProps,
  );

  // Should still create legend with x-axis values
  const legendData = transformedProps.legendData as string[];
  expect(legendData.length).toBeGreaterThan(0);
  expect(legendData).toContain('A');
});

test('Bar Chart X-axis Time Formatting Color By X-Axis Feature should handle when colorByPrimaryAxis is disabled', () => {
  const formData = {
    ...baseFormData,
    colorByPrimaryAxis: false,
    groupby: [],
    x_axis: 'category',
    metric: 'value',
  };

  const chartProps = new ChartProps({
    ...baseChartPropsConfig,
    queriesData: categoricalData,
    formData,
  });

  const transformedProps = transformProps(
    chartProps as unknown as EchartsTimeseriesChartProps,
  );

  // Legend should not be disabled when feature is off
  const legend = transformedProps.echartOptions.legend as any;
  expect(legend.selectedMode).not.toBe(false);
});

test('Bar Chart X-axis Time Formatting Color By X-Axis Feature should use category axis (Y) as color key for horizontal bar charts', () => {
  const formData = {
    ...baseFormData,
    colorByPrimaryAxis: true,
    groupby: [],
    orientation: 'horizontal',
    x_axis: 'category',
    metric: 'value',
  };

  const chartProps = new ChartProps({
    ...baseChartPropsConfig,
    queriesData: categoricalData,
    formData,
  });

  const transformedProps = transformProps(
    chartProps as unknown as EchartsTimeseriesChartProps,
  );

  // Legend should contain category values (A, B, C), not numeric values
  const legendData = transformedProps.legendData as string[];
  expect(legendData).toContain('A');
  expect(legendData).toContain('B');
  expect(legendData).toContain('C');
});

test('Bar Chart X-axis Time Formatting Color By X-Axis Feature should preserve source order for color-by-primary-axis legends when label sorting is enabled', () => {
  const unsortedCategoricalData = [
    {
      data: [
        { category: 'Zulu', value: 100 },
        { category: 'Alpha', value: 150 },
        { category: 'Mike', value: 200 },
      ],
      colnames: ['category', 'value'],
      coltypes: ['STRING', 'BIGINT'],
    },
  ];

  const formData = {
    ...baseFormData,
    colorByPrimaryAxis: true,
    groupby: [],
    legendSort: 'asc',
    x_axis: 'category',
    metric: 'value',
  };

  const chartProps = new ChartProps({
    ...baseChartPropsConfig,
    queriesData: unsortedCategoricalData,
    formData,
  });

  const transformedProps = transformProps(
    chartProps as unknown as EchartsTimeseriesChartProps,
  );

  const legend = transformedProps.echartOptions.legend as {
    data: { name: string }[];
  };
  expect(legend.data.map(item => item.name)).toEqual(['Zulu', 'Alpha', 'Mike']);
});

test('Bar Chart X-axis Time Formatting Color By X-Axis Feature should deduplicate legend entries when x-axis has repeated values', () => {
  const repeatedData = [
    {
      data: [
        { category: 'A', value: 100 },
        { category: 'A', value: 200 },
        { category: 'B', value: 150 },
      ],
      colnames: ['category', 'value'],
      coltypes: ['STRING', 'BIGINT'],
    },
  ];

  const formData = {
    ...baseFormData,
    colorByPrimaryAxis: true,
    groupby: [],
    x_axis: 'category',
    metric: 'value',
  };

  const chartProps = new ChartProps({
    ...baseChartPropsConfig,
    queriesData: repeatedData,
    formData,
  });

  const transformedProps = transformProps(
    chartProps as unknown as EchartsTimeseriesChartProps,
  );

  const legendData = transformedProps.legendData as string[];
  // 'A' should appear only once despite being in the data twice
  expect(legendData.filter(v => v === 'A').length).toBe(1);
  expect(legendData).toContain('B');
});

test('Bar Chart X-axis Time Formatting Color By X-Axis Feature should create exactly one hidden legend series per unique category', () => {
  const formData = {
    ...baseFormData,
    colorByPrimaryAxis: true,
    groupby: [],
    x_axis: 'category',
    metric: 'value',
  };

  const chartProps = new ChartProps({
    ...baseChartPropsConfig,
    queriesData: categoricalData,
    formData,
  });

  const transformedProps = transformProps(
    chartProps as unknown as EchartsTimeseriesChartProps,
  );

  const series = transformedProps.echartOptions.series as any[];
  const hiddenSeries = series.filter(
    s => s.type === 'line' && Array.isArray(s.data) && s.data.length === 0,
  );
  // One hidden series per unique category (A, B, C)
  expect(hiddenSeries.length).toBe(3);
});

// Dataset where each series max = 4 but stacked total max = 8
const stackedData: ChartDataResponseResult[] = [
  createTestQueryData(
    [
      { team: 'Team A', High: 2, Low: 2, Medium: 4 },
      { team: 'Team B', High: null, Low: null, Medium: 3 },
      { team: 'Team C', High: null, Low: null, Medium: 1 },
    ],
    {
      colnames: ['team', 'High', 'Low', 'Medium'],
      coltypes: [
        GenericDataType.String,
        GenericDataType.Numeric,
        GenericDataType.Numeric,
        GenericDataType.Numeric,
      ],
    },
  ),
];

const horizontalStackedFormData: EchartsTimeseriesFormData = {
  ...(baseFormData as EchartsTimeseriesFormData),
  x_axis: 'team',
  metric: ['High', 'Low', 'Medium'],
  groupby: [],
  orientation: OrientationType.Horizontal,
  seriesType: EchartsTimeseriesSeriesType.Bar,
  stack: StackControlsValue.Stack,
  truncateYAxis: true,
};

test('Bar Chart X-axis Time Formatting Horizontal stacked bar chart axis bounds xAxis.max uses stacked total, not individual series max', () => {
  // Individual series max = 4 (Medium), stacked total for Team A = 8
  // Without the fix, xAxis.max would be 4, clipping bars and duplicating labels
  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsTimeseriesFormData,
    EchartsTimeseriesChartProps
  >({
    defaultFormData: horizontalStackedFormData,
    defaultVizType: 'echarts_timeseries_bar',
    defaultQueriesData: stackedData,
  });

  const { echartOptions } = transformProps(chartProps);
  const xAxis = echartOptions.xAxis as any;

  // xAxis.max must be >= stacked total (8), not capped at individual series max (4)
  expect(xAxis.max).toBeGreaterThanOrEqual(8);
});

test('Bar Chart X-axis Time Formatting Horizontal stacked bar chart axis bounds xAxis.max is not set to individual series max when stacking', () => {
  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsTimeseriesFormData,
    EchartsTimeseriesChartProps
  >({
    defaultFormData: horizontalStackedFormData,
    defaultVizType: 'echarts_timeseries_bar',
    defaultQueriesData: stackedData,
  });

  const { echartOptions } = transformProps(chartProps);
  const xAxis = echartOptions.xAxis as any;

  // 4 is the individual series max — the axis should not be clipped there
  expect(xAxis.max).not.toBe(4);
});

test('Bar Chart X-axis Time Formatting Horizontal stacked bar chart axis bounds non-stacked horizontal bar chart still uses individual series max', () => {
  const nonStackedFormData: EchartsTimeseriesFormData = {
    ...horizontalStackedFormData,
    stack: null,
  };

  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsTimeseriesFormData,
    EchartsTimeseriesChartProps
  >({
    defaultFormData: nonStackedFormData,
    defaultVizType: 'echarts_timeseries_bar',
    defaultQueriesData: stackedData,
  });

  const { echartOptions } = transformProps(chartProps);
  const xAxis = echartOptions.xAxis as any;

  // Without stacking, xAxis.max should be based on individual series values
  expect(xAxis.max).toBe(4);
});

test('Bar Chart X-axis Time Formatting Legend layout regressions honors an explicit List selection with a custom horizontal bottom legend', () => {
  const legendLabels = [
    'This is a long sales legend',
    'This is a long marketing legend',
    'This is a long operations legend',
  ];
  const longLegendData: ChartDataResponseResult[] = [
    createTestQueryData(
      [
        {
          [legendLabels[0]]: 100,
          [legendLabels[1]]: null,
          [legendLabels[2]]: null,
          __timestamp: 1609459200000,
        },
        {
          [legendLabels[0]]: null,
          [legendLabels[1]]: 150,
          [legendLabels[2]]: null,
          __timestamp: 1612137600000,
        },
        {
          [legendLabels[0]]: null,
          [legendLabels[1]]: null,
          [legendLabels[2]]: 200,
          __timestamp: 1614556800000,
        },
      ],
      {
        colnames: [...legendLabels, '__timestamp'],
        coltypes: [
          GenericDataType.Numeric,
          GenericDataType.Numeric,
          GenericDataType.Numeric,
          GenericDataType.Temporal,
        ],
      },
    ),
  ];
  const regressionFormData: EchartsTimeseriesFormData = {
    ...(baseFormData as EchartsTimeseriesFormData),
    metric: legendLabels,
    orientation: OrientationType.Horizontal,
    legendOrientation: LegendOrientation.Bottom,
    legendType: LegendType.Plain,
    showLegend: true,
  };
  // A narrow chart forces the long-label bottom legend to wrap onto
  // multiple rows — the case that previously flipped List to scroll.
  const chartWidth = 320;
  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsTimeseriesFormData,
    EchartsTimeseriesChartProps
  >({
    defaultFormData: regressionFormData,
    defaultVizType: 'echarts_timeseries_bar',
    defaultQueriesData: longLegendData,
    width: chartWidth,
    height: baseChartPropsConfig.height,
  });

  const transformedProps = transformProps(chartProps);
  const legend = transformedProps.echartOptions.legend as LegendComponentOption;
  const grid = transformedProps.echartOptions.grid as GridComponentOption;
  const { customLegend } = transformedProps as unknown as {
    customLegend?: {
      items: { name: string }[];
      orientation: LegendOrientation;
    };
  };
  const resolvedLegendItems = (
    legend.data as Array<string | { name: string }>
  ).map(item => (typeof item === 'string' ? item : item.name));

  // The explicit List selection is honored end-to-end (never flips).
  expect(legend.type).toBe(LegendType.Plain);
  expect(legend.show).toBe(false);
  expect(customLegend?.orientation).toBe(LegendOrientation.Bottom);
  expect(customLegend?.items.map(item => item.name)).toEqual(
    resolvedLegendItems,
  );
  // The plot canvas no longer reserves native legend rows; the independently
  // scrolling HTML legend consumes space outside the ECharts grid.
  expect(grid.bottom).toBe(20);
});

const numericXAxisData = [
  {
    data: [
      { x_value: 1000, metric: 10 },
      { x_value: 2000, metric: 20 },
      { x_value: 3000, metric: 30 },
    ],
    colnames: ['x_value', 'metric'],
    coltypes: [GenericDataType.Numeric, GenericDataType.Numeric],
  },
];

const categoricalXAxisData = [
  {
    data: [
      { category: 'A', metric: 10 },
      { category: 'B', metric: 20 },
      { category: 'C', metric: 30 },
    ],
    colnames: ['category', 'metric'],
    coltypes: [GenericDataType.String, GenericDataType.Numeric],
  },
];

test('Bar Chart X-axis Time Formatting Regression test for Issue #42560 custom X Axis Title is preserved verbatim, not overwritten by the axis number/currency format ("unit")', () => {
  // Uses a numeric (non-temporal) x-axis column so `xAxisNumberFormat`
  // actually drives `getNumberFormatter` in the axis-label formatter
  // path, rather than being ignored in favor of the temporal formatter.
  const formData = {
    ...baseFormData,
    orientation: 'vertical',
    groupby: [],
    x_axis: 'x_value',
    metric: 'metric',
    xAxisTitle: 'My X Axis',
    xAxisNumberFormat: 'SMART_NUMBER',
    yAxisFormat: '$,.2f',
  };

  const chartProps = new ChartProps({
    ...baseChartPropsConfig,
    queriesData: numericXAxisData,
    formData,
  });

  const transformedProps = transformProps(
    chartProps as unknown as EchartsTimeseriesChartProps,
  );
  const xAxis = transformedProps.echartOptions.xAxis as any;

  expect(xAxis.name).toBe('My X Axis');
});

test('Bar Chart X-axis Time Formatting Regression test for Issue #42560 X Axis Title control maps onto the rendered category (left) axis in horizontal orientation, not the bottom axis', () => {
  // Documents the axis swap for horizontal bar charts: `xAxisTitle` ends
  // up on `echartOptions.yAxis.name` (the vertical category axis) and
  // `yAxisTitle` ends up on `echartOptions.xAxis.name` (the horizontal
  // value axis). This is existing, intentional swap behavior, not the
  // "unit" overwrite described in the issue. Uses categorical x-axis
  // data so the rendered left axis is actually type `category`, matching
  // what the test name claims.
  const formData = {
    ...baseFormData,
    orientation: 'horizontal',
    groupby: [],
    x_axis: 'category',
    metric: 'metric',
    xAxisTitle: 'My X Axis',
    yAxisTitle: 'My Y Axis',
  };

  const chartProps = new ChartProps({
    ...baseChartPropsConfig,
    queriesData: categoricalXAxisData,
    formData,
  });

  const transformedProps = transformProps(
    chartProps as unknown as EchartsTimeseriesChartProps,
  );
  const renderedXAxis = transformedProps.echartOptions.xAxis as any;
  const renderedYAxis = transformedProps.echartOptions.yAxis as any;

  expect(renderedYAxis.type).toBe('category');
  expect(renderedYAxis.name).toBe('My X Axis');
  expect(renderedXAxis.name).toBe('My Y Axis');
});

// Two metrics (count, sum), two groupby columns (region, size).
// stackDimension = 'size' (the SECOND groupby), so the correct label-map
// tuple index is 1 (metric prefix) + 1 (indexOf 'size') = 2.
// Before the fix, idxSelectedDimension was hard-coded to 1 for multi-metric
// charts, which always picked 'region' (the first groupby) as the stack
// discriminator and caused all Only-Total labels to render on a single bar.
const stackDimensionData: ChartDataResponseResult[] = [
  createTestQueryData(
    [
      {
        __timestamp: 1609459200000,
        'count, East, Large': 10,
        'revenue, East, Large': 100,
        'count, East, Small': 5,
        'revenue, East, Small': 50,
        'count, West, Large': 8,
        'revenue, West, Large': 80,
        'count, West, Small': 4,
        'revenue, West, Small': 40,
      },
    ],
    {
      colnames: [
        '__timestamp',
        'count, East, Large',
        'revenue, East, Large',
        'count, East, Small',
        'revenue, East, Small',
        'count, West, Large',
        'revenue, West, Large',
        'count, West, Small',
        'revenue, West, Small',
      ],
      coltypes: [
        GenericDataType.Temporal,
        GenericDataType.Numeric,
        GenericDataType.Numeric,
        GenericDataType.Numeric,
        GenericDataType.Numeric,
        GenericDataType.Numeric,
        GenericDataType.Numeric,
        GenericDataType.Numeric,
        GenericDataType.Numeric,
      ],
      label_map: {
        'count, East, Large': ['count', 'East', 'Large'],
        'revenue, East, Large': ['revenue', 'East', 'Large'],
        'count, East, Small': ['count', 'East', 'Small'],
        'revenue, East, Small': ['revenue', 'East', 'Small'],
        'count, West, Large': ['count', 'West', 'Large'],
        'revenue, West, Large': ['revenue', 'West', 'Large'],
        'count, West, Small': ['count', 'West', 'Small'],
        'revenue, West, Small': ['revenue', 'West', 'Small'],
      },
    },
  ),
];

const stackDimensionFormData: EchartsTimeseriesFormData = {
  ...(baseFormData as EchartsTimeseriesFormData),
  x_axis: 'region',
  metric: ['count', 'revenue'],
  metrics: ['count', 'revenue'],
  groupby: ['region', 'size'],
  stack: StackControlsValue.Stack,
  stackDimension: 'size',
  showValue: true,
  onlyTotal: true,
};

test('Bar Chart X-axis Time Formatting Regression test for Issue #33882 — stackDimension label grouping each size stack group gets its own Only-Total label', () => {
  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsTimeseriesFormData,
    EchartsTimeseriesChartProps
  >({
    defaultFormData: stackDimensionFormData,
    defaultVizType: 'echarts_timeseries_bar',
    defaultQueriesData: stackDimensionData,
  });

  const { echartOptions } = transformProps(chartProps);
  const series = echartOptions.series as any[];

  const stackedSeries = series.filter(s => s.stack !== undefined);
  expect(stackedSeries.length).toBeGreaterThan(0);

  const stackKeys = new Set(stackedSeries.map((s: any) => s.stack));
  expect(stackKeys.has('Large')).toBe(true);
  expect(stackKeys.has('Small')).toBe(true);

  // There must be at least two distinct stack groups — one per size value —
  // so that Only-Total can render a separate label on each.
  expect(stackKeys.size).toBeGreaterThanOrEqual(2);
});

const barAxisType = (
  formDataOverrides: Partial<EchartsTimeseriesFormData>,
  xAxisType: GenericDataType = GenericDataType.Numeric,
  defaultFormData: Partial<EchartsTimeseriesFormData> = DEFAULT_FORM_DATA,
) => {
  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsTimeseriesFormData,
    EchartsTimeseriesChartProps
  >({
    defaultFormData: defaultFormData as EchartsTimeseriesFormData,
    defaultVizType: 'echarts_timeseries_bar',
    formData: {
      seriesType: EchartsTimeseriesSeriesType.Bar,
      metrics: ['Sales'],
      x_axis: 'year',
      ...formDataOverrides,
    },
    queriesData: [
      createTestQueryData(
        [
          { year: 2001, Sales: 100 },
          { year: 2003, Sales: 200 },
        ],
        {
          colnames: ['year', 'Sales'],
          coltypes: [xAxisType, GenericDataType.Numeric],
        },
      ),
    ],
  });
  return (transformProps(chartProps).echartOptions.xAxis as { type: string })
    .type;
};

test('saved numeric bar chart that stored xAxisForceCategorical=false keeps a Category axis', () => {
  // The control always defaulted to `false` and Explore serializes defaults,
  // so `false` alone is not an opt-out.
  expect(barAxisType({ xAxisForceCategorical: false })).toBe(AxisType.Category);
});

test('numeric bar payload that omits the axis flags gets a Category axis', () => {
  const { xAxisForceCategorical, ...withoutFlag } = DEFAULT_FORM_DATA;
  expect(xAxisForceCategorical).toBe(false);
  expect(barAxisType({}, GenericDataType.Numeric, withoutFlag)).toBe(
    AxisType.Category,
  );
});

test('explicit numeric x-axis opt-out renders bars on a Value axis', () => {
  expect(
    barAxisType({ xAxisForceCategorical: false, xAxisContinuousNumeric: true }),
  ).toBe(AxisType.Value);
});

test('Force categorical still wins over the numeric x-axis opt-out', () => {
  expect(
    barAxisType({ xAxisForceCategorical: true, xAxisContinuousNumeric: true }),
  ).toBe(AxisType.Category);
});

test('temporal bar chart keeps a Time axis with the bar control defaults', () => {
  expect(
    barAxisType({ xAxisForceCategorical: false }, GenericDataType.Temporal),
  ).toBe(AxisType.Time);
});

type AverageLine = {
  precision: number;
  data: { xAxis?: number; yAxis?: number }[];
  lineStyle: { type: string };
  label: { show: boolean; position: string; formatter: string };
};

const getAverageOptions = (
  rows: DataRecord[],
  formData: Partial<EchartsTimeseriesFormData> = {},
  {
    legendState,
    labelMap = {},
    height,
    datasource,
    xAxisColType = GenericDataType.String,
  }: {
    legendState?: Record<string, boolean>;
    height?: number;
    datasource?: EchartsTimeseriesTestDatasource;
    labelMap?: Record<string, string[]>;
    xAxisColType?: GenericDataType;
  } = {},
) => {
  const xAxisCol = (formData.x_axis as string) ?? 'month';
  const colnames = Object.keys(rows[0]);
  const chartProps = createEchartsTimeseriesTestChartProps<
    EchartsTimeseriesFormData,
    EchartsTimeseriesChartProps
  >({
    defaultFormData: DEFAULT_FORM_DATA,
    defaultVizType: 'echarts_timeseries_bar',
    formData: {
      seriesType: EchartsTimeseriesSeriesType.Bar,
      x_axis: 'month',
      metrics: ['sales'],
      showAverageLine: true,
      ...formData,
    },
    height,
    datasource,
    queriesData: [
      createTestQueryData(rows, {
        colnames,
        coltypes: colnames.map(name =>
          name === xAxisCol ? xAxisColType : GenericDataType.Numeric,
        ),
        label_map: labelMap,
      }),
    ],
  });
  return transformProps({ ...chartProps, legendState }).echartOptions;
};

const getAverageLine = (...args: Parameters<typeof getAverageOptions>) => {
  const series = getAverageOptions(...args).series as {
    markLine?: AverageLine;
  }[];
  const lines = series.filter(({ markLine }) => markLine);
  expect(lines.length).toBeLessThanOrEqual(1);
  return lines[0]?.markLine as AverageLine;
};

const salesByMonth = [
  { month: 'Jan', sales: 100 },
  { month: 'Feb', sales: 200 },
  { month: 'Mar', sales: 600 },
];

const salesByMonthAndRegion = [
  { month: 'Jan', East: 10, West: 20 },
  { month: 'Feb', East: 20, West: 30 },
];

test('average line is horizontal and dashed for vertical bars', () => {
  const markLine = getAverageLine(salesByMonth);

  expect(markLine.data).toEqual([{ yAxis: 300 }]);
  expect(markLine.lineStyle.type).toBe('dashed');
  expect(markLine.label.formatter).toBe('Average: 300');
});

test('average line is vertical for horizontal bars', () => {
  const markLine = getAverageLine(salesByMonth, {
    orientation: OrientationType.Horizontal,
  });

  expect(markLine.data).toEqual([{ xAxis: 300 }]);
});

test('grouped bars share one average line across every bar', () => {
  const markLine = getAverageLine(salesByMonthAndRegion, {
    groupby: ['region'],
  });

  expect(markLine.data).toEqual([{ yAxis: 20 }]);
});

test.each([
  [OrientationType.Vertical, { yAxis: 40 }],
  [OrientationType.Horizontal, { xAxis: 40 }],
])('stacked %s bars average the bar totals', (orientation, expected) => {
  const markLine = getAverageLine(salesByMonthAndRegion, {
    groupby: ['region'],
    stack: StackControlsValue.Stack,
    orientation,
  });

  expect(markLine.data).toEqual([expected]);
});

test('average line counts each stack when the stack is split by a dimension', () => {
  const markLine = getAverageLine(
    [{ month: 'Jan', 'A, East': 10, 'B, East': 20, 'A, West': 50 }],
    {
      groupby: ['product', 'region'],
      stack: StackControlsValue.Stack,
      stackDimension: 'region',
    },
    {
      labelMap: {
        'A, East': ['A', 'East'],
        'B, East': ['B', 'East'],
        'A, West': ['A', 'West'],
      },
    },
  );

  // East totals 30 and West totals 50
  expect(markLine.data).toEqual([{ yAxis: 40 }]);
});

test('average line ignores series hidden from the legend', () => {
  const markLine = getAverageLine(
    salesByMonthAndRegion,
    { groupby: ['region'] },
    { legendState: { East: true, West: false } },
  );

  expect(markLine.data).toEqual([{ yAxis: 15 }]);
});

test('average line ignores missing values but counts zeros', () => {
  const markLine = getAverageLine([
    { month: 'Jan', sales: 100 },
    { month: 'Feb', sales: null },
    { month: 'Mar', sales: 0 },
  ]);

  expect(markLine.data).toEqual([{ yAxis: 50 }]);
});

test('average line ignores time comparison series', () => {
  const markLine = getAverageLine(
    [
      { month: 'Jan', sales: 100, 'sales__1 year ago': 1000 },
      { month: 'Feb', sales: 200, 'sales__1 year ago': 2000 },
    ],
    { time_compare: ['1 year ago'], comparison_type: 'values' },
  );

  expect(markLine.data).toEqual([{ yAxis: 150 }]);
});

test.each([
  ['the control is off', salesByMonth, { showAverageLine: false }],
  [
    'the series are not bars',
    salesByMonth,
    { seriesType: EchartsTimeseriesSeriesType.Line },
  ],
  ['there are no values', [{ month: 'Jan', sales: null }], {}],
  [
    'a logarithmic axis cannot place the mean',
    [
      { month: 'Jan', sales: 5 },
      { month: 'Feb', sales: -10 },
    ],
    { logAxis: true },
  ],
])('average line is not drawn when %s', (_, rows, formData) => {
  expect(getAverageLine(rows, formData)).toBeUndefined();
});

test('stacked average line does not count missing values as empty bars', () => {
  const markLine = getAverageLine(
    [
      { month: 'Jan', East: 10, West: 20 },
      { month: 'Feb', East: null, West: 30 },
      { month: 'Mar', East: 30, West: 40 },
    ],
    { groupby: ['region'], stack: StackControlsValue.Stack },
    { legendState: { East: true, West: false } },
  );

  expect(markLine.data).toEqual([{ yAxis: 20 }]);
});

test('split stack average line does not count a missing stack as an empty bar', () => {
  const markLine = getAverageLine(
    [
      { month: 'Jan', 'A, East': 10, 'B, East': 30, 'A, West': 40 },
      { month: 'Feb', 'A, East': 10, 'B, East': 30, 'A, West': null },
      { month: 'Mar', 'A, East': 10, 'B, East': 30, 'A, West': 120 },
    ],
    {
      groupby: ['product', 'region'],
      stack: StackControlsValue.Stack,
      stackDimension: 'region',
    },
    {
      labelMap: {
        'A, East': ['A', 'East'],
        'B, East': ['B', 'East'],
        'A, West': ['A', 'West'],
      },
    },
  );

  // East totals 40 every month, West totals 40 and 120
  expect(markLine.data).toEqual([{ yAxis: 56 }]);
});

test('average line keeps the exact position of small averages', () => {
  const markLine = getAverageLine([
    { month: 'Jan', sales: 0.002 },
    { month: 'Feb', sales: 0.004 },
  ]);

  // ECharts rounds marker positions to 2 decimals unless precision is negative
  expect(markLine.precision).toBe(-1);
  expect(markLine.data).toEqual([{ yAxis: 0.003 }]);
});

test('average line never exceeds the tallest bar', () => {
  const markLine = getAverageLine(
    ['Jan', 'Feb', 'Mar'].map(month => ({ month, sales: 0.1 })),
  );

  expect(markLine.data).toEqual([{ yAxis: 0.1 }]);
});

test('average line is not drawn with a forecast', () => {
  expect(
    getAverageLine(
      [
        { month: 'Jan', sales: 100, sales__yhat: 90 },
        { month: 'Feb', sales: 200, sales__yhat: 210 },
      ],
      { forecastEnabled: true },
    ),
  ).toBeUndefined();
});

test('average line counts the stack of each time offset as its own bar', () => {
  const markLine = getAverageLine(
    [{ month: 'Jan', '1 year ago, East': 0.1, '2 years ago, East': 0.2 }],
    {
      groupby: ['region'],
      stack: StackControlsValue.Stack,
      time_compare: ['1 year ago', '2 years ago'],
      comparison_type: 'percentage',
    },
  );

  expect(markLine.data[0].yAxis).toBeCloseTo(0.15);
});

test('average line label uses percentages in contribution mode', () => {
  const markLine = getAverageLine(
    [
      { month: 'Jan', sales: 0.25 },
      { month: 'Feb', sales: 0.75 },
    ],
    { contributionMode: ContributionType.Column },
  );

  expect(markLine.label.formatter).toBe('Average: 50%');
});

test.each([
  [100, false],
  [320, true],
])('average line label on a %ipx high chart: %s', (height, show) => {
  expect(getAverageLine(salesByMonth, {}, { height }).label.show).toBe(show);
});

test('average label moves beside the plot when vertical bars show their values', () => {
  const { label } = getAverageLine(salesByMonth, { showValue: true });

  expect(label.position).toBe('end');
  expect(label.formatter).toBe('Average:\n300');
});

test('the plot leaves room for the whole average label beside it', () => {
  const getRight = (showAverageLine: boolean) => {
    const { grid } = getAverageOptions([{ month: 'Jan', sales: 3230275 }], {
      showValue: true,
      showAverageLine,
      yAxisFormat: '$,.2f',
    });
    return Number((grid as GridComponentOption).right);
  };

  expect(getRight(true) - getRight(false)).toBeGreaterThanOrEqual(
    measureTextWidth('$3,230,275.00', supersetTheme),
  );
});

test('average line ignores a renamed series hidden from the legend', () => {
  const markLine = getAverageLine(
    [
      { month: 'Jan', 'sales, East': 10, 'sales, West': 100 },
      { month: 'Feb', 'sales, East': 20, 'sales, West': 200 },
    ],
    { groupby: ['region'] },
    {
      // the legend uses the verbose name while the data keys keep the raw one
      legendState: { 'Total sales, East': true, 'Total sales, West': false },
      labelMap: {
        'sales, East': ['sales', 'East'],
        'sales, West': ['sales', 'West'],
      },
      datasource: { verboseMap: { sales: 'Total sales' } },
    },
  );

  expect(markLine.data).toEqual([{ yAxis: 15 }]);
});

test('average line is not drawn when every series is hidden from the legend', () => {
  expect(
    getAverageLine(
      salesByMonthAndRegion,
      { groupby: ['region'] },
      { legendState: { East: false, West: false } },
    ),
  ).toBeUndefined();
});

test('average label uses the currency format of the metric', () => {
  const { label } = getAverageLine(
    salesByMonth,
    {},
    {
      datasource: {
        columnFormats: { sales: ',.2f' },
        currencyFormats: { sales: { symbol: 'USD', symbolPosition: 'prefix' } },
      },
    },
  );

  expect(label.formatter).toBe('Average: $ 300.00');
});

test.each([
  ['percentage', 'Average: 15.00%'],
  ['ratio', 'Average: 0.15'],
])('average label of a %s comparison has no currency', (type, expected) => {
  const { label } = getAverageLine(
    [{ month: 'Jan', '1 year ago, East': 0.1, '1 year ago, West': 0.2 }],
    {
      groupby: ['region'],
      time_compare: ['1 year ago'],
      comparison_type: type,
      yAxisFormat: '$,.2f',
    },
    {
      labelMap: {
        '1 year ago, East': ['1 year ago', 'East'],
        '1 year ago, West': ['1 year ago', 'West'],
      },
    },
  );

  expect(label.formatter).toBe(expected);
});

test('a hidden average label takes no room from horizontal bars', () => {
  const getRight = (showAverageLine: boolean) => {
    const { grid } = getAverageOptions(
      salesByMonth,
      { orientation: OrientationType.Horizontal, showAverageLine },
      { height: 100 },
    );
    return Number((grid as GridComponentOption).right);
  };

  expect(getRight(true)).toBe(getRight(false));
});

test('average label keeps a currency shared by several metrics', () => {
  const { label } = getAverageLine(
    [{ month: 'Jan', revenue: 200, cost: 400 }],
    { metrics: ['revenue', 'cost'] },
    {
      datasource: {
        columnFormats: { revenue: ',.2f', cost: ',.2f' },
        currencyFormats: {
          revenue: { symbol: 'USD', symbolPosition: 'prefix' },
          cost: { symbol: 'USD', symbolPosition: 'prefix' },
        },
      },
    },
  );

  expect(label.formatter).toBe('Average: $ 300.00');
});

test.each([
  [OrientationType.Vertical, { yAxis: 150 }],
  [OrientationType.Horizontal, { xAxis: 150 }],
])(
  'average line skips rows with a NULL date on a %s time axis',
  (orientation, expected) => {
    const markLine = getAverageLine(
      [
        { ds: null, sales: 1000 },
        { ds: 1704067200000, sales: 100 },
        { ds: 1706745600000, sales: 200 },
      ],
      {
        x_axis: 'ds',
        xAxisForceCategorical: false,
        orientation,
      },
      { xAxisColType: GenericDataType.Temporal },
    );

    expect(markLine.data).toEqual([expected]);
  },
);

test('average line keeps a dimension named like a time offset', () => {
  const markLine = getAverageLine(
    [
      {
        month: 'Jan',
        'sales, 1 week ago': 100,
        '1 week ago, 1 week ago': 1000,
      },
      {
        month: 'Feb',
        'sales, 1 week ago': 200,
        '1 week ago, 1 week ago': 2000,
      },
    ],
    {
      groupby: ['region'],
      time_compare: ['1 week ago'],
      timeCompare: ['1 week ago'],
      comparison_type: 'values',
    },
    {
      labelMap: {
        'sales, 1 week ago': ['sales', '1 week ago'],
        '1 week ago, 1 week ago': ['1 week ago', '1 week ago'],
      },
    },
  );

  expect(markLine.data).toEqual([{ yAxis: 150 }]);
});

test('average line keeps a truncated dimension named like an offset', () => {
  const markLine = getAverageLine(
    [
      { month: 'Jan', '1 week ago': 100, '1 week ago, 1 week ago': 1000 },
      { month: 'Feb', '1 week ago': 200, '1 week ago, 1 week ago': 2000 },
    ],
    {
      groupby: ['region'],
      time_compare: ['1 week ago'],
      timeCompare: ['1 week ago'],
      comparison_type: 'values',
    },
    {
      labelMap: {
        '1 week ago': ['1 week ago'],
        '1 week ago, 1 week ago': ['1 week ago', '1 week ago'],
      },
    },
  );

  expect(markLine.data).toEqual([{ yAxis: 150 }]);
});

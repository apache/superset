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
  CategoricalColorNamespace,
  CategoricalColorScale,
  ChartProps,
  DataRecord,
  SqlaFormData,
  VizType,
} from '@superset-ui/core';
import type { GaugeSeriesOption } from 'echarts/charts';
import type { GaugeDataItemOption } from 'echarts/types/src/chart/gauge/GaugeSeries';
import { supersetTheme } from '@apache-superset/core/theme';
import transformProps, {
  getIntervalBoundsAndColors,
} from '../../src/Gauge/transformProps';
import { FONT_SIZE_MULTIPLIERS, OFFSETS } from '../../src/Gauge/constants';
import { EchartsGaugeChartProps } from '../../src/Gauge/types';

type GaugeTestSeries = Omit<GaugeSeriesOption, 'radius' | 'data'> & {
  radius: number;
  data: GaugeDataItemOption[];
};

const extractFirstGaugeSeries = (
  echartOptions: ReturnType<typeof transformProps>['echartOptions'],
): GaugeTestSeries => {
  const [series] = echartOptions.series as GaugeTestSeries[];
  return series;
};

describe('Echarts Gauge transformProps', () => {
  const baseFormData: SqlaFormData = {
    datasource: '26__table',
    viz_type: VizType.Gauge,
    metric: 'count',
    adhocFilters: [],
    rowLimit: 10,
    minVal: 0,
    maxVal: 100,
    startAngle: 225,
    endAngle: -45,
    colorScheme: 'SUPERSET_DEFAULT',
    fontSize: 14,
    numberFormat: 'SMART_NUMBER',
    valueFormatter: '{value}',
    showPointer: true,
    animation: true,
    showAxisTick: false,
    showSplitLine: false,
    splitNumber: 10,
    showProgress: true,
    overlap: true,
    roundCap: false,
  };

  test('should transform chart props for no group by column', () => {
    const formData: SqlaFormData = { ...baseFormData, groupby: [] };
    const queriesData = [
      {
        colnames: ['count'],
        data: [
          {
            count: 16595,
          },
        ],
      },
    ];

    const chartPropsConfig = {
      formData,
      width: 800,
      height: 600,
      queriesData,
      theme: supersetTheme,
    };

    const chartProps = new ChartProps(chartPropsConfig);
    const result = transformProps(chartProps as EchartsGaugeChartProps);

    // Test core properties
    expect(result.width).toBe(800);
    expect(result.height).toBe(600);

    // Test series data
    const seriesData = (result.echartOptions as any).series[0].data;
    expect(seriesData).toHaveLength(1);
    expect(seriesData[0].value).toBe(16595);
    expect(seriesData[0].name).toBe('');
    expect(seriesData[0].itemStyle.color).toBe('#1f77b4');

    // Test detail and title positions
    expect(seriesData[0].title.offsetCenter).toEqual(['0%', '20%']);
    expect(seriesData[0].title.fontSize).toBe(14);
    expect(seriesData[0].detail.offsetCenter).toEqual(['0%', '32.6%']);
    expect(seriesData[0].detail.fontSize).toBe(16.8);
  });

  test('should transform chart props for single group by column', () => {
    const formData: SqlaFormData = {
      ...baseFormData,
      groupby: ['year'],
    };
    const queriesData = [
      {
        colnames: ['year', 'count'],
        data: [
          {
            year: 1988,
            count: 15,
          },
          {
            year: 1995,
            count: 219,
          },
        ],
      },
    ];

    const chartPropsConfig = {
      formData,
      width: 800,
      height: 600,
      queriesData,
      theme: supersetTheme,
    };

    const chartProps = new ChartProps(chartPropsConfig);
    const result = transformProps(chartProps as EchartsGaugeChartProps);

    // Test core properties
    expect(result.width).toBe(800);
    expect(result.height).toBe(600);

    // Test series data
    const seriesData = (result.echartOptions as any).series[0].data;
    expect(seriesData).toHaveLength(2);

    // First data point
    expect(seriesData[0].value).toBe(15);
    expect(seriesData[0].name).toBe('year: 1988');
    expect(seriesData[0].itemStyle.color).toBe('#1f77b4');
    expect(seriesData[0].title.offsetCenter).toEqual(['0%', '20%']);
    expect(seriesData[0].title.fontSize).toBe(14);
    expect(seriesData[0].detail.offsetCenter).toEqual(['0%', '32.6%']);
    expect(seriesData[0].detail.fontSize).toBe(16.8);

    // Second data point
    expect(seriesData[1].value).toBe(219);
    expect(seriesData[1].name).toBe('year: 1995');
    expect(seriesData[1].itemStyle.color).toBe('#ff7f0e');
    expect(seriesData[1].title.offsetCenter).toEqual(['0%', '48%']);
    expect(seriesData[1].title.fontSize).toBe(14);
    expect(seriesData[1].detail.offsetCenter).toEqual(['0%', '60.6%']);
    expect(seriesData[1].detail.fontSize).toBe(16.8);
  });

  test('should transform chart props for multiple group by columns', () => {
    const formData: SqlaFormData = {
      ...baseFormData,
      groupby: ['year', 'platform'],
    };
    const queriesData = [
      {
        colnames: ['year', 'platform', 'count'],
        data: [
          {
            year: 2011,
            platform: 'PC',
            count: 140,
          },
          {
            year: 2008,
            platform: 'PC',
            count: 76,
          },
        ],
      },
    ];

    const chartPropsConfig = {
      formData,
      width: 800,
      height: 600,
      queriesData,
      theme: supersetTheme,
    };

    const chartProps = new ChartProps(chartPropsConfig);
    const result = transformProps(chartProps as EchartsGaugeChartProps);

    // Test core properties
    expect(result.width).toBe(800);
    expect(result.height).toBe(600);

    // Test series data
    const seriesData = (result.echartOptions as any).series[0].data;
    expect(seriesData).toHaveLength(2);

    // First data point
    expect(seriesData[0].value).toBe(140);
    expect(seriesData[0].name).toBe('year: 2011, platform: PC');
    expect(seriesData[0].itemStyle.color).toBe('#1f77b4');
    expect(seriesData[0].title.offsetCenter).toEqual(['0%', '20%']);
    expect(seriesData[0].title.fontSize).toBe(14);
    expect(seriesData[0].detail.offsetCenter).toEqual(['0%', '32.6%']);
    expect(seriesData[0].detail.fontSize).toBe(16.8);

    // Second data point
    expect(seriesData[1].value).toBe(76);
    expect(seriesData[1].name).toBe('year: 2008, platform: PC');
    expect(seriesData[1].itemStyle.color).toBe('#ff7f0e');
    expect(seriesData[1].title.offsetCenter).toEqual(['0%', '48%']);
    expect(seriesData[1].title.fontSize).toBe(14);
    expect(seriesData[1].detail.offsetCenter).toEqual(['0%', '60.6%']);
    expect(seriesData[1].detail.fontSize).toBe(16.8);
  });

  test('should transform chart props for intervals', () => {
    const formData: SqlaFormData = {
      ...baseFormData,
      groupby: ['year', 'platform'],
      intervals: '60,100',
      intervalColorIndices: '1,2',
      minVal: 20,
    };
    const queriesData = [
      {
        colnames: ['year', 'platform', 'count'],
        data: [
          {
            year: 2011,
            platform: 'PC',
            count: 140,
          },
          {
            year: 2008,
            platform: 'PC',
            count: 76,
          },
        ],
      },
    ];

    const chartPropsConfig = {
      formData,
      width: 800,
      height: 600,
      queriesData,
      theme: supersetTheme,
    };

    const chartProps = new ChartProps(chartPropsConfig);
    const result = transformProps(chartProps as EchartsGaugeChartProps);

    // Test core properties
    expect(result.width).toBe(800);
    expect(result.height).toBe(600);

    // Test axisLine intervals
    const [{ axisLine }] = (result.echartOptions as any).series;
    expect(axisLine.roundCap).toBe(false);
    expect(axisLine.lineStyle.width).toBe(14);
    expect(axisLine.lineStyle.color).toEqual([
      [0.5, '#1f77b4'],
      [1, '#ff7f0e'],
    ]);

    // Test series data
    const seriesData = (result.echartOptions.series as any)[0].data;
    expect(seriesData).toHaveLength(2);

    // First data point
    expect(seriesData[0].value).toBe(140);
    expect(seriesData[0].name).toBe('year: 2011, platform: PC');
    expect(seriesData[0].itemStyle.color).toBe('#1f77b4');

    // Second data point
    expect(seriesData[1].value).toBe(76);
    expect(seriesData[1].name).toBe('year: 2008, platform: PC');
    expect(seriesData[1].itemStyle.color).toBe('#ff7f0e');
  });

  test('should use interval_colors (real hex values) instead of legacy interval_color_indices when present', () => {
    const formData: SqlaFormData = {
      ...baseFormData,
      groupby: ['year', 'platform'],
      intervals: '60,100',
      // Legacy field is intentionally still set to verify the new field
      // takes precedence rather than requiring the old one to be cleared.
      intervalColorIndices: '1,2',
      intervalColors: ['#ff0000', '#00ff00'],
      minVal: 20,
    };
    const queriesData = [
      {
        colnames: ['year', 'platform', 'count'],
        data: [
          { year: 2011, platform: 'PC', count: 140 },
          { year: 2008, platform: 'PC', count: 76 },
        ],
      },
    ];

    const chartProps = new ChartProps({
      formData,
      width: 800,
      height: 600,
      queriesData,
      theme: supersetTheme,
    });

    const result = transformProps(chartProps as EchartsGaugeChartProps);
    const [{ axisLine }] = (result.echartOptions as any).series;

    expect(axisLine.lineStyle.color).toEqual([
      [0.5, '#ff0000'],
      [1, '#00ff00'],
    ]);
  });

  test('a chart saved before interval_colors existed still renders using legacy interval_color_indices', () => {
    // Simulates form_data persisted by a Gauge chart saved before this
    // feature: only the legacy fields are present, `intervalColors` is
    // absent entirely (not just empty).
    const formData: SqlaFormData = {
      ...baseFormData,
      groupby: ['year', 'platform'],
      intervals: '60,100',
      intervalColorIndices: '1,2',
      minVal: 20,
    };
    const queriesData = [
      {
        colnames: ['year', 'platform', 'count'],
        data: [
          { year: 2011, platform: 'PC', count: 140 },
          { year: 2008, platform: 'PC', count: 76 },
        ],
      },
    ];

    const chartProps = new ChartProps({
      formData,
      width: 800,
      height: 600,
      queriesData,
      theme: supersetTheme,
    });

    const result = transformProps(chartProps as EchartsGaugeChartProps);
    const [{ axisLine }] = (result.echartOptions as any).series;

    expect(axisLine.lineStyle.color).toEqual([
      [0.5, '#1f77b4'],
      [1, '#ff7f0e'],
    ]);
  });
});

describe('Min/Max calculation and axis labels', () => {
  const baseFormData: SqlaFormData = {
    datasource: '26__table',
    viz_type: VizType.Gauge,
    metric: 'count',
    adhocFilters: [],
    rowLimit: 10,
    startAngle: 225,
    endAngle: -45,
    colorScheme: 'SUPERSET_DEFAULT',
    fontSize: 14,
    numberFormat: 'SMART_NUMBER',
    valueFormatter: '{value}',
    showPointer: true,
    animation: true,
    showAxisTick: false,
    showSplitLine: false,
    splitNumber: 10,
    showProgress: true,
    overlap: true,
    roundCap: false,
    groupby: [],
  };

  test('should use provided minVal and maxVal when valid numbers', () => {
    const formData: SqlaFormData = {
      ...baseFormData,
      minVal: 10,
      maxVal: 100,
    };
    const queriesData = [
      {
        colnames: ['count'],
        data: [{ count: 50 }, { count: 75 }],
      },
    ];

    const chartProps = new ChartProps({
      formData,
      width: 800,
      height: 600,
      queriesData,
      theme: supersetTheme,
    });

    const result = transformProps(chartProps as EchartsGaugeChartProps);
    const [series] = (result.echartOptions as any).series;

    expect(series.min).toBe(10);
    expect(series.max).toBe(100);
  });

  test('should calculate min/max from data when minVal is null', () => {
    const formData: SqlaFormData = {
      ...baseFormData,
      minVal: null,
      maxVal: 100,
    };
    const queriesData = [
      {
        colnames: ['count'],
        data: [{ count: 20 }, { count: 80 }],
      },
    ];

    const chartProps = new ChartProps({
      formData,
      width: 800,
      height: 600,
      queriesData,
      theme: supersetTheme,
    });

    const result = transformProps(chartProps as EchartsGaugeChartProps);
    const [series] = (result.echartOptions as any).series;

    expect(series.min).toBe(0);
    expect(series.max).toBe(100);
  });

  test('should calculate min/max from data when maxVal is null', () => {
    const formData: SqlaFormData = {
      ...baseFormData,
      minVal: 0,
      maxVal: null,
    };
    const queriesData = [
      {
        colnames: ['count'],
        data: [{ count: 20 }, { count: 80 }],
      },
    ];

    const chartProps = new ChartProps({
      formData,
      width: 800,
      height: 600,
      queriesData,
      theme: supersetTheme,
    });

    const result = transformProps(chartProps as EchartsGaugeChartProps);
    const [series] = (result.echartOptions as any).series;

    expect(series.min).toBe(0);
    expect(series.max).toBe(160);
  });

  test('should calculate min/max from data when both are null', () => {
    const formData: SqlaFormData = {
      ...baseFormData,
      minVal: null,
      maxVal: null,
    };
    const queriesData = [
      {
        colnames: ['count'],
        data: [{ count: 15 }, { count: 45 }],
      },
    ];

    const chartProps = new ChartProps({
      formData,
      width: 800,
      height: 600,
      queriesData,
      theme: supersetTheme,
    });

    const result = transformProps(chartProps as EchartsGaugeChartProps);
    const [series] = (result.echartOptions as any).series;

    expect(series.min).toBe(0);
    expect(series.max).toBe(90);
  });

  test('should calculate min/max from data when minVal is empty string', () => {
    const formData: SqlaFormData = {
      ...baseFormData,
      minVal: '' as any,
      maxVal: 200,
    };
    const queriesData = [
      {
        colnames: ['count'],
        data: [{ count: 30 }, { count: 60 }],
      },
    ];

    const chartProps = new ChartProps({
      formData,
      width: 800,
      height: 600,
      queriesData,
      theme: supersetTheme,
    });

    const result = transformProps(chartProps as EchartsGaugeChartProps);
    const [series] = (result.echartOptions as any).series;

    expect(series.min).toBe(0);
    expect(series.max).toBe(200);
  });

  test('should calculate min/max from data when maxVal is invalid string', () => {
    const formData: SqlaFormData = {
      ...baseFormData,
      minVal: 0,
      maxVal: 'invalid' as any,
    };
    const queriesData = [
      {
        colnames: ['count'],
        data: [{ count: 25 }, { count: 75 }],
      },
    ];

    const chartProps = new ChartProps({
      formData,
      width: 800,
      height: 600,
      queriesData,
      theme: supersetTheme,
    });

    const result = transformProps(chartProps as EchartsGaugeChartProps);
    const [series] = (result.echartOptions as any).series;

    expect(series.min).toBe(0);
    expect(series.max).toBe(150);
  });

  test('should handle negative values in min/max calculation', () => {
    const formData: SqlaFormData = {
      ...baseFormData,
      minVal: null,
      maxVal: null,
    };
    const queriesData = [
      {
        colnames: ['count'],
        data: [{ count: -20 }, { count: 40 }],
      },
    ];

    const chartProps = new ChartProps({
      formData,
      width: 800,
      height: 600,
      queriesData,
      theme: supersetTheme,
    });

    const result = transformProps(chartProps as EchartsGaugeChartProps);
    const [series] = (result.echartOptions as any).series;

    expect(series.min).toBe(-40);
    expect(series.max).toBe(80);
  });

  test('should generate axis labels correctly based on min, max, and splitNumber', () => {
    const formData: SqlaFormData = {
      ...baseFormData,
      minVal: 0,
      maxVal: 100,
      splitNumber: 5,
    };
    const queriesData = [
      {
        colnames: ['count'],
        data: [{ count: 50 }],
      },
    ];

    const chartProps = new ChartProps({
      formData,
      width: 800,
      height: 600,
      queriesData,
      theme: supersetTheme,
    });

    const result = transformProps(chartProps as EchartsGaugeChartProps);
    const [series] = (result.echartOptions as any).series;

    expect(series.min).toBe(0);
    expect(series.max).toBe(100);
    expect(series.splitNumber).toBe(5);
    expect(series.axisLabel).toBeDefined();
    expect(series.axisLabel.formatter).toBeDefined();
  });

  test('should calculate axis label length correctly for different number formats', () => {
    const formData: SqlaFormData = {
      ...baseFormData,
      minVal: 0,
      maxVal: 1000,
      splitNumber: 10,
      numberFormat: ',d',
    };
    const queriesData = [
      {
        colnames: ['count'],
        data: [{ count: 500 }],
      },
    ];

    const chartProps = new ChartProps({
      formData,
      width: 800,
      height: 600,
      queriesData,
      theme: supersetTheme,
    });

    const result = transformProps(chartProps as EchartsGaugeChartProps);
    const [series] = (result.echartOptions as any).series;

    expect(series.axisLabel).toBeDefined();
    expect(series.axisLabel.formatter).toBeDefined();
    expect(typeof series.axisLabel.formatter).toBe('function');
  });

  test('should integrate interval bounds and colors with calculated min/max', () => {
    const formData: SqlaFormData = {
      ...baseFormData,
      minVal: null,
      maxVal: null,
      intervals: '20,60',
      intervalColorIndices: '1,2',
    };
    const queriesData = [
      {
        colnames: ['count'],
        data: [{ count: 10 }, { count: 50 }],
      },
    ];

    const chartProps = new ChartProps({
      formData,
      width: 800,
      height: 600,
      queriesData,
      theme: supersetTheme,
    });

    const result = transformProps(chartProps as EchartsGaugeChartProps);
    const [series] = (result.echartOptions as any).series;

    expect(series.min).toBe(0);
    expect(series.max).toBe(100);

    const { axisLine } = series;
    expect(axisLine.lineStyle.color).toEqual(
      expect.arrayContaining([
        expect.arrayContaining([expect.any(Number), expect.any(String)]),
      ]),
    );
  });

  test('should handle zero values in data correctly', () => {
    const formData: SqlaFormData = {
      ...baseFormData,
      minVal: null,
      maxVal: null,
    };
    const queriesData = [
      {
        colnames: ['count'],
        data: [{ count: 0 }, { count: 0 }],
      },
    ];

    const chartProps = new ChartProps({
      formData,
      width: 800,
      height: 600,
      queriesData,
      theme: supersetTheme,
    });

    const result = transformProps(chartProps as EchartsGaugeChartProps);
    const [series] = (result.echartOptions as any).series;

    expect(series.min).toBe(0);
    expect(series.max).toBe(0);
  });

  test('should handle string minVal/maxVal that can be converted to numbers', () => {
    const formData: SqlaFormData = {
      ...baseFormData,
      minVal: '10' as any,
      maxVal: '200' as any,
    };
    const queriesData = [
      {
        colnames: ['count'],
        data: [{ count: 50 }],
      },
    ];

    const chartProps = new ChartProps({
      formData,
      width: 800,
      height: 600,
      queriesData,
      theme: supersetTheme,
    });

    const result = transformProps(chartProps as EchartsGaugeChartProps);
    const [series] = (result.echartOptions as any).series;

    expect(series.min).toBe(10);
    expect(series.max).toBe(200);
  });

  test('should handle different splitNumber values', () => {
    const formData: SqlaFormData = {
      ...baseFormData,
      minVal: 0,
      maxVal: 100,
      splitNumber: 20,
    };
    const queriesData = [
      {
        colnames: ['count'],
        data: [{ count: 50 }],
      },
    ];

    const chartProps = new ChartProps({
      formData,
      width: 800,
      height: 600,
      queriesData,
      theme: supersetTheme,
    });

    const result = transformProps(chartProps as EchartsGaugeChartProps);
    const [series] = (result.echartOptions as any).series;

    expect(series.splitNumber).toBe(20);
  });

  test('should use the widest bound metric values across groups', () => {
    const formData: SqlaFormData = {
      ...baseFormData,
      groupby: ['region'],
      minMetric: 'floor',
      maxMetric: 'quota',
    };
    const queriesData = [
      {
        colnames: ['region', 'count', 'floor', 'quota'],
        data: [
          { region: 'West', count: 84, floor: 10, quota: 90 },
          { region: 'East', count: 70, floor: 5, quota: 75 },
        ],
      },
    ];

    const chartProps = new ChartProps({
      formData,
      width: 800,
      height: 600,
      queriesData,
      theme: supersetTheme,
    });

    const result = transformProps(chartProps as EchartsGaugeChartProps);
    const [series] = (result.echartOptions as any).series;

    expect(series.min).toBe(5);
    expect(series.max).toBe(90);
  });

  test('should keep a usable axis when the max metric is at or below the min', () => {
    const formData: SqlaFormData = {
      ...baseFormData,
      minVal: 0,
      maxMetric: 'quota',
    };
    const queriesData = [
      {
        colnames: ['count', 'quota'],
        data: [{ count: 5, quota: 0 }],
      },
    ];

    const chartProps = new ChartProps({
      formData,
      width: 800,
      height: 600,
      queriesData,
      theme: supersetTheme,
    });

    const result = transformProps(chartProps as EchartsGaugeChartProps);
    const [series] = (result.echartOptions as any).series;

    expect(series.max).toBeGreaterThan(series.min);
  });

  test('defaults axisLabel.show to true when showAxisLabel is omitted (legacy charts) or true', () => {
    const queriesData = [{ colnames: ['count'], data: [{ count: 50 }] }];

    const legacyProps = new ChartProps({
      formData: {
        ...baseFormData,
        minVal: 0,
        maxVal: 100,
      },
      width: 800,
      height: 600,
      queriesData,
      theme: supersetTheme,
    });
    const legacyResult = transformProps(legacyProps as EchartsGaugeChartProps);
    const legacySeries = extractFirstGaugeSeries(legacyResult.echartOptions);
    expect(legacySeries.axisLabel?.show).toBe(true);

    const explicitFormData: SqlaFormData = {
      ...baseFormData,
      minVal: 0,
      maxVal: 100,
      showAxisLabel: true,
    };
    const explicitProps = new ChartProps({
      formData: explicitFormData,
      width: 800,
      height: 600,
      queriesData,
      theme: supersetTheme,
    });
    const explicitResult = transformProps(
      explicitProps as EchartsGaugeChartProps,
    );
    const explicitSeries = extractFirstGaugeSeries(
      explicitResult.echartOptions,
    );
    expect(explicitSeries.axisLabel?.show).toBe(true);

    const undefinedFormData: SqlaFormData = {
      ...baseFormData,
      minVal: 0,
      maxVal: 100,
      showAxisLabel: undefined,
    };
    const undefinedProps = new ChartProps({
      formData: undefinedFormData,
      width: 800,
      height: 600,
      queriesData,
      theme: supersetTheme,
    });
    const undefinedResult = transformProps(
      undefinedProps as EchartsGaugeChartProps,
    );
    const undefinedSeries = extractFirstGaugeSeries(
      undefinedResult.echartOptions,
    );
    expect(undefinedSeries.axisLabel?.show).toBe(true);
  });

  test('sets axisLabel.show to false when showAxisLabel is false while keeping detail and title intact', () => {
    const formData: SqlaFormData = {
      ...baseFormData,
      minVal: 0,
      maxVal: 100,
      showAxisLabel: false,
      groupby: ['year'],
    };
    const queriesData = [
      {
        colnames: ['year', 'count'],
        data: [{ year: 2024, count: 50 }],
      },
    ];

    const chartProps = new ChartProps({
      formData,
      width: 800,
      height: 600,
      queriesData,
      theme: supersetTheme,
    });

    const result = transformProps(chartProps as EchartsGaugeChartProps);
    const series = extractFirstGaugeSeries(result.echartOptions);

    expect(series.axisLabel?.show).toBe(false);
    expect(series.detail).toBeDefined();
    expect(series.data[0].detail?.show).not.toBe(false);
    expect(series.data[0].title?.show).not.toBe(false);
    expect(series.data[0].name).toBe('year: 2024');
  });

  test('keeps axisLabel.show false when intervals are configured while preserving interval arc colors', () => {
    const formData: SqlaFormData = {
      ...baseFormData,
      minVal: 0,
      maxVal: 100,
      showAxisLabel: false,
      intervals: '50,100',
      intervalColors: ['#ff0000', '#00ff00'],
    };
    const queriesData = [{ colnames: ['count'], data: [{ count: 50 }] }];

    const chartProps = new ChartProps({
      formData,
      width: 800,
      height: 600,
      queriesData,
      theme: supersetTheme,
    });

    const result = transformProps(chartProps as EchartsGaugeChartProps);
    const series = extractFirstGaugeSeries(result.echartOptions);

    expect(series.axisLabel?.show).toBe(false);
    expect(series.axisLine?.lineStyle?.color).toEqual([
      [0.5, '#ff0000'],
      [1, '#00ff00'],
    ]);
  });
});

const fontSize = 14;
const defaultWidth = 800;
const defaultHeight = 600;
const halfMinDimension = Math.min(defaultWidth, defaultHeight) / 2;
const splitLineLength = FONT_SIZE_MULTIPLIERS.splitLineLength * fontSize;
const axisTickLength = FONT_SIZE_MULTIPLIERS.axisTickLength * fontSize;

const radiusBaseFormData: SqlaFormData = {
  datasource: '26__table',
  viz_type: VizType.Gauge,
  metric: 'count',
  adhocFilters: [],
  rowLimit: 10,
  minVal: 0,
  maxVal: 100,
  startAngle: 225,
  endAngle: -45,
  colorScheme: 'SUPERSET_DEFAULT',
  fontSize,
  numberFormat: 'SMART_NUMBER',
  valueFormatter: '{value}',
  showPointer: true,
  animation: true,
  showAxisTick: false,
  showSplitLine: false,
  splitNumber: 10,
  showProgress: true,
  overlap: true,
  roundCap: false,
  groupby: [],
};

const getGaugeSeries = (
  formDataOverrides: Partial<SqlaFormData> = {},
  {
    width = defaultWidth,
    height = defaultHeight,
    queriesData = [{ colnames: ['count'], data: [{ count: 50 }] }],
  }: {
    width?: number;
    height?: number;
    queriesData?: Array<{ colnames: string[]; data: DataRecord[] }>;
  } = {},
) => {
  const chartProps = new ChartProps({
    formData: {
      ...radiusBaseFormData,
      ...formDataOverrides,
    },
    width,
    height,
    queriesData,
    theme: supersetTheme,
  });
  const result = transformProps(chartProps as EchartsGaugeChartProps);
  return extractFirstGaugeSeries(result.echartOptions);
};

test('preserves the exact legacy radius when showAxisLabel is true, omitted, or null', () => {
  const legacySeries = getGaugeSeries();
  const explicitTrueSeries = getGaugeSeries({ showAxisLabel: true });
  const undefinedSeries = getGaugeSeries({ showAxisLabel: undefined });
  const nullSeries = getGaugeSeries({
    showAxisLabel: null as unknown as boolean,
  });

  // For width=800, height=600, fontSize=14, min=0, max=100, splitNumber=10:
  // axisLabelLength=2, axisLineWidth=14, axisTickLength=3.5
  // axisLabelDistance = 1.5*14*0.35*2 + 10 - 14 = 10.7
  // axisTickDistance = 14 + 3.5 + 10 = 27.5
  // legacy radius = 300 - 10.7 - 27.5 = 261.8
  const expectedLegacyRadius = 261.8;

  expect(legacySeries.radius).toBeCloseTo(expectedLegacyRadius, 5);
  expect(explicitTrueSeries.radius).toBe(legacySeries.radius);
  expect(undefinedSeries.radius).toBe(legacySeries.radius);
  expect(nullSeries.axisLabel?.show).toBe(true);
  expect(nullSeries.radius).toBe(legacySeries.radius);
});

test('expands radius with minimal ticksFromLine margin when showAxisLabel, showSplitLine, and showAxisTick are false, preserving center, detail, and title', () => {
  const labeledSeries = getGaugeSeries(
    {
      showAxisLabel: true,
      groupby: ['year'],
    },
    {
      queriesData: [
        { colnames: ['year', 'count'], data: [{ year: 2024, count: 50 }] },
      ],
    },
  );
  const hiddenSeries = getGaugeSeries(
    {
      showAxisLabel: false,
      showSplitLine: false,
      showAxisTick: false,
      groupby: ['year'],
    },
    {
      queriesData: [
        { colnames: ['year', 'count'], data: [{ year: 2024, count: 50 }] },
      ],
    },
  );

  expect(hiddenSeries.radius).toBe(halfMinDimension - OFFSETS.ticksFromLine);
  expect(hiddenSeries.radius).toBeGreaterThan(labeledSeries.radius);
  expect(hiddenSeries.center).toEqual(['50%', '55%']);
  expect(hiddenSeries.data[0].title).toEqual(labeledSeries.data[0].title);
  expect(hiddenSeries.data[0].detail).toEqual(labeledSeries.data[0].detail);
});

test.each([
  ['showAxisTick is false', false],
  ['showAxisTick is true', true],
])(
  'reserves splitLineLength + ticksFromLine when showAxisLabel is false, showSplitLine is true, and %s',
  (_label, showAxisTick) => {
    const series = getGaugeSeries({
      showAxisLabel: false,
      showSplitLine: true,
      showAxisTick,
    });

    expect(series.radius).toBe(
      halfMinDimension - (splitLineLength + OFFSETS.ticksFromLine),
    );
  },
);

test('reserves axisTickLength + ticksFromLine when showAxisLabel is false, showSplitLine is false, and showAxisTick is true', () => {
  const series = getGaugeSeries({
    showAxisLabel: false,
    showSplitLine: false,
    showAxisTick: true,
  });

  expect(series.radius).toBe(
    halfMinDimension - (axisTickLength + OFFSETS.ticksFromLine),
  );
});

test('does not shrink outer radius by stacked axisLineWidth for multi-series overlap: false when showAxisLabel is false', () => {
  const singleSeries = getGaugeSeries({
    showAxisLabel: false,
    showSplitLine: false,
    showAxisTick: false,
    overlap: false,
  });
  const multiSeries = getGaugeSeries(
    {
      showAxisLabel: false,
      showSplitLine: false,
      showAxisTick: false,
      overlap: false,
      groupby: ['year'],
    },
    {
      queriesData: [
        {
          colnames: ['year', 'count'],
          data: [
            { year: 2022, count: 25 },
            { year: 2023, count: 50 },
            { year: 2024, count: 75 },
          ],
        },
      ],
    },
  );

  expect(multiSeries.axisLine?.lineStyle?.width).toBe(3 * fontSize);
  expect(multiSeries.radius).toBe(singleSeries.radius);
  expect(multiSeries.radius).toBe(halfMinDimension - OFFSETS.ticksFromLine);
});

test('clamps radius to 0 in a tiny container when showAxisLabel is false', () => {
  const series = getGaugeSeries(
    {
      showAxisLabel: false,
      showSplitLine: true,
      showAxisTick: true,
    },
    { width: 10, height: 10 },
  );

  expect(series.radius).toBe(0);
});

test('expands radius based on width in a portrait container (width < height) when showAxisLabel is false', () => {
  const portraitWidth = 300;
  const portraitHeight = 600;
  const series = getGaugeSeries(
    {
      showAxisLabel: false,
      showSplitLine: false,
      showAxisTick: false,
    },
    { width: portraitWidth, height: portraitHeight },
  );

  expect(series.radius).toBe(portraitWidth / 2 - OFFSETS.ticksFromLine);
});

test('caps radius to bottom edge when arc crosses the bottom (270 to -90) with showAxisLabel false', () => {
  const series = getGaugeSeries({
    showAxisLabel: false,
    showSplitLine: false,
    showAxisTick: false,
    startAngle: 270,
    endAngle: -90,
  });

  expect(series.radius).toBe(260);
  expect(0.55 * defaultHeight + series.radius + OFFSETS.ticksFromLine).toBe(
    defaultHeight,
  );
});

test('caps radius to bottom edge with splitLine margin when arc crosses the bottom (270 to -90)', () => {
  const series = getGaugeSeries({
    showAxisLabel: false,
    showSplitLine: true,
    showAxisTick: false,
    startAngle: 270,
    endAngle: -90,
  });

  expect(series.radius).toBe(270 - (splitLineLength + OFFSETS.ticksFromLine));
  expect(series.radius).toBe(246);
});

test('caps radius proportionally when arc approaches the bottom (260 to -80) with showAxisLabel false', () => {
  const series = getGaugeSeries({
    showAxisLabel: false,
    showSplitLine: false,
    showAxisTick: false,
    startAngle: 260,
    endAngle: -80,
  });

  const bottomY =
    0.55 * defaultHeight +
    (series.radius + OFFSETS.ticksFromLine) * Math.sin((80 * Math.PI) / 180);
  expect(bottomY).toBeLessThanOrEqual(defaultHeight);
  expect(bottomY).toBeCloseTo(defaultHeight, 5);
});

test('keeps full radius for top semicircle (180 to 0) when showAxisLabel is false', () => {
  const series = getGaugeSeries({
    showAxisLabel: false,
    showSplitLine: false,
    showAxisTick: false,
    startAngle: 180,
    endAngle: 0,
  });

  expect(series.radius).toBe(290);
});

test('keeps full radius for default arc (225 to -45) when showAxisLabel is false', () => {
  const series = getGaugeSeries({
    showAxisLabel: false,
    showSplitLine: false,
    showAxisTick: false,
    startAngle: 225,
    endAngle: -45,
  });

  expect(series.radius).toBe(290);
});

test('falls back conservatively to bottom-clearance cap for blank or null TextControl angles', () => {
  const blankSeries = getGaugeSeries({
    showAxisLabel: false,
    showSplitLine: false,
    showAxisTick: false,
    startAngle: '' as unknown as number,
    endAngle: 0,
  });
  const nullSeries = getGaugeSeries({
    showAxisLabel: false,
    showSplitLine: false,
    showAxisTick: false,
    startAngle: null as unknown as number,
    endAngle: 0,
  });

  expect(blankSeries.radius).toBe(260);
  expect(nullSeries.radius).toBe(260);
});

test('caps radius to bottom edge for multi-turn wrap (0 to 400) when showAxisLabel is false', () => {
  const series = getGaugeSeries({
    showAxisLabel: false,
    showSplitLine: false,
    showAxisTick: false,
    startAngle: 0,
    endAngle: 400,
  });

  expect(series.radius).toBe(260);
});

test.each([
  [0, 360],
  [90, 450],
  [0, 720],
])(
  'caps radius to bottom edge for whole-turn full circle (%i to %i) when showAxisLabel is false',
  (startAngle, endAngle) => {
    const series = getGaugeSeries({
      showAxisLabel: false,
      showSplitLine: false,
      showAxisTick: false,
      startAngle,
      endAngle,
    });

    expect(series.radius).toBe(260);
  },
);

test('caps radius to bottom edge for single-turn clockwise wrap (45 to 135) when showAxisLabel is false', () => {
  const series = getGaugeSeries({
    showAxisLabel: false,
    showSplitLine: false,
    showAxisTick: false,
    startAngle: 45,
    endAngle: 135,
  });

  expect(series.radius).toBe(260);
});

test('remains width-bound for bottom-crossing arc (270 to -90) in a portrait container when showAxisLabel is false', () => {
  const series = getGaugeSeries(
    {
      showAxisLabel: false,
      showSplitLine: false,
      showAxisTick: false,
      startAngle: 270,
      endAngle: -90,
    },
    { width: 300, height: 600 },
  );

  expect(series.radius).toBe(140);
});

describe('getIntervalBoundsAndColors', () => {
  test('should generate correct interval bounds and colors from legacy indices', () => {
    const colorFn = CategoricalColorNamespace.getScale(
      'supersetColors' as string,
    );
    expect(
      getIntervalBoundsAndColors('', '', undefined, colorFn, 0, 10),
    ).toEqual([]);
    expect(
      getIntervalBoundsAndColors('4, 10', '1, 2', undefined, colorFn, 0, 10),
    ).toEqual([
      [0.4, '#1f77b4'],
      [1, '#ff7f0e'],
    ]);
    expect(
      getIntervalBoundsAndColors(
        '4, 8, 10',
        '9, 8, 7',
        undefined,
        colorFn,
        0,
        10,
      ),
    ).toEqual([
      [0.4, '#bcbd22'],
      [0.8, '#7f7f7f'],
      [1, '#e377c2'],
    ]);
    expect(
      getIntervalBoundsAndColors('4, 10', '1, 2', undefined, colorFn, 2, 10),
    ).toEqual([
      [0.25, '#1f77b4'],
      [1, '#ff7f0e'],
    ]);
    expect(
      getIntervalBoundsAndColors('-4, 0', '1, 2', undefined, colorFn, -10, 0),
    ).toEqual([
      [0.6, '#1f77b4'],
      [1, '#ff7f0e'],
    ]);
    expect(
      getIntervalBoundsAndColors('-4, -2', '1, 2', undefined, colorFn, -10, -2),
    ).toEqual([
      [0.75, '#1f77b4'],
      [1, '#ff7f0e'],
    ]);
  });

  test('keeps the bounds, with positional colors, when legacy indices are unparseable', () => {
    const colorFn = CategoricalColorNamespace.getScale(
      'supersetColors' as string,
    );
    expect(
      getIntervalBoundsAndColors('4, 10', '2,1,', undefined, colorFn, 0, 10),
    ).toEqual([
      [0.4, '#1f77b4'],
      [1, '#ff7f0e'],
    ]);
  });

  test('should prefer interval_colors (real hex values) over legacy indices when present', () => {
    const colorFn = CategoricalColorNamespace.getScale(
      'supersetColors' as string,
    );
    expect(
      getIntervalBoundsAndColors(
        '4, 10',
        '1, 2',
        ['#ff0000', '#00ff00'],
        colorFn,
        0,
        10,
      ),
    ).toEqual([
      [0.4, '#ff0000'],
      [1, '#00ff00'],
    ]);
  });

  test('should fall back to the color scheme for bounds missing an explicit interval_colors entry', () => {
    const colorFn = CategoricalColorNamespace.getScale(
      'supersetColors' as string,
    );
    expect(
      getIntervalBoundsAndColors('4, 8, 10', '', ['#ff0000'], colorFn, 0, 10),
    ).toEqual([
      [0.4, '#ff0000'],
      [0.8, colorFn.colors[1]],
      [1, colorFn.colors[2]],
    ]);
  });

  test('wraps the interval_colors fallback around the scheme like the editor does', () => {
    // With more bounds than colors in the scheme, a bound past the end of
    // `intervalColors` must wrap around the scheme the same way
    // `IntervalColorsControl`'s own display does (`index % schemeColors.length`),
    // rather than indexing straight off the end into `undefined`.
    const colorFn = new CategoricalColorScale([
      '#1f77b4',
      '#ff7f0e',
      '#2ca02c',
    ]);
    expect(
      getIntervalBoundsAndColors(
        '4, 6, 8, 10',
        '',
        ['#ff0000'],
        colorFn,
        0,
        10,
      ),
    ).toEqual([
      [0.4, '#ff0000'],
      [0.6, '#ff7f0e'],
      [0.8, '#2ca02c'],
      [1, '#1f77b4'],
    ]);
  });

  test('an empty interval_colors array falls back to legacy indices', () => {
    const colorFn = CategoricalColorNamespace.getScale(
      'supersetColors' as string,
    );
    expect(
      getIntervalBoundsAndColors('4, 10', '2, 1', [], colorFn, 0, 10),
    ).toEqual([
      [0.4, '#ff7f0e'],
      [1, '#1f77b4'],
    ]);
  });

  test('reads relative interval bounds as percentages of the axis', () => {
    const colorFn = CategoricalColorNamespace.getScale(
      'supersetColors' as string,
    );
    expect(
      getIntervalBoundsAndColors(
        '50, 100',
        '1, 2',
        undefined,
        colorFn,
        0,
        90000,
        true,
      ),
    ).toEqual([
      [0.5, '#1f77b4'],
      [1, '#ff7f0e'],
    ]);
  });
});

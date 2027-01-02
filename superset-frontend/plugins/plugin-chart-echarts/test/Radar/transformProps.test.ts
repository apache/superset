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
import { ChartProps } from '@superset-ui/core';
import { supersetTheme } from '@apache-superset/core/theme';
import { RadarSeriesOption } from 'echarts/charts';
import transformProps from '../../src/Radar/transformProps';
import {
  EchartsRadarChartProps,
  EchartsRadarFormData,
} from '../../src/Radar/types';
import { LabelPositionEnum, LegendOrientation } from '../../src/types';
import { NULL_STRING } from '../../src/constants';

interface RadarIndicator {
  name: string;
  max: number;
  min: number;
}

type RadarShape = 'circle' | 'polygon';

interface RadarChartConfig {
  shape: RadarShape;
  indicator: RadarIndicator[];
}

interface RadarSeriesData {
  value: number[];
  name: string;
  label?: {
    formatter: (params: {
      name: string;
      value: number | null;
      dimensionIndex: number;
    }) => string;
  };
}

const formData: Partial<EchartsRadarFormData> = {
  colorScheme: 'supersetColors',
  datasource: '3__table',
  granularity_sqla: 'ds',
  columnConfig: {
    'MAX(na_sales)': {
      radarMetricMaxValue: null,
      radarMetricMinValue: 0,
    },
    'SUM(eu_sales)': {
      radarMetricMaxValue: 5000,
    },
  },
  groupby: [],
  metrics: [
    'MAX(na_sales)',
    'SUM(jp_sales)',
    'SUM(other_sales)',
    'SUM(eu_sales)',
  ],
  viz_type: 'radar',
  numberFormat: 'SMART_NUMBER',
  dateFormat: 'smart_date',
  showLegend: true,
  showLabels: true,
  isCircle: false,
};

const queriesData = [
  {
    data: [
      {
        'MAX(na_sales)': 41.49,
        'SUM(jp_sales)': 1290.99,
        'SUM(other_sales)': 797.73,
        'SUM(eu_sales)': 2434.13,
      },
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

test('Radar transformProps should transform chart props for normalized radar chart & normalize all metrics except the ones with custom min & max', () => {
  const transformedProps = transformProps(chartProps as EchartsRadarChartProps);
  const series = transformedProps.echartOptions.series as RadarSeriesOption[];
  const radar = transformedProps.echartOptions.radar as RadarChartConfig;

  expect((series[0].data as RadarSeriesData[])[0].value).toEqual([
    0.0170451044, 0.5303701939, 0.3277269497, 2434.13,
  ]);

  expect(radar.indicator).toEqual([
    {
      name: 'MAX(na_sales)',
      max: 1,
      min: 0,
    },
    {
      name: 'SUM(jp_sales)',
      max: 1,
      min: 0,
    },
    {
      name: 'SUM(other_sales)',
      max: 1,
      min: 0,
    },
    {
      name: 'SUM(eu_sales)',
      max: 5000,
      min: 0,
    },
  ]);
});

const legendSortData = [
  {
    data: [
      {
        name: 'Sylvester sales',
        'SUM(jp_sales)': 1290.99,
        'SUM(other_sales)': 797.73,
        'SUM(eu_sales)': 2434.13,
      },
      {
        name: 'Arnold sales',
        'SUM(jp_sales)': 290.99,
        'SUM(other_sales)': 627.73,
        'SUM(eu_sales)': 434.13,
      },
      {
        name: 'Mark sales',
        'SUM(jp_sales)': 2290.99,
        'SUM(other_sales)': 1297.73,
        'SUM(eu_sales)': 934.13,
      },
    ],
  },
];
const createChartProps = (overrides = {}) =>
  new ChartProps({
    ...chartProps,
    formData: {
      ...formData,
      groupby: ['name'],
      metrics: ['SUM(jp_sales)', 'SUM(other_sales)', 'SUM(eu_sales)'],
      ...overrides,
    },
    queriesData: legendSortData,
  });

test('legend sorting preserves original data order when no sort specified', () => {
  const props = createChartProps({ legendSort: null });
  const result = transformProps(props as EchartsRadarChartProps);

  const legendData = (result.echartOptions.legend as any).data;
  expect(legendData).toEqual(['Sylvester sales', 'Arnold sales', 'Mark sales']);
});

test('legend sorting sorts alphabetically ascending when legendSort is "asc"', () => {
  const props = createChartProps({ legendSort: 'asc' });
  const result = transformProps(props as EchartsRadarChartProps);

  const legendData = (result.echartOptions.legend as any).data;
  expect(legendData).toEqual(['Arnold sales', 'Mark sales', 'Sylvester sales']);
});

test('legend sorting sorts alphabetically descending when legendSort is "desc"', () => {
  const props = createChartProps({ legendSort: 'desc' });
  const result = transformProps(props as EchartsRadarChartProps);

  const legendData = (result.echartOptions.legend as any).data;
  expect(legendData).toEqual(['Sylvester sales', 'Mark sales', 'Arnold sales']);
});

// Regression for #30270: "Wrong visualization of missing values in radar
// charts". A null metric value must NOT be transformed into 0. In
// `normalizeArray`, `null / max` coerces the null to 0, so a missing data
// point ends up plotted at the center of the radar as if it were a real
// zero, instead of being left out (a gap). This test feeds a datum with a
// null metric and asserts the null is preserved in the normalized series
// value rather than silently becoming 0.
const missingValueData = [
  {
    data: [
      {
        name: 'Series A',
        'SUM(jp_sales)': 10,
        'SUM(other_sales)': null,
        'SUM(eu_sales)': 30,
      },
    ],
  },
];

const missingValueProps = new ChartProps({
  formData: {
    ...formData,
    // No columnConfig custom bounds so every metric is normalized.
    columnConfig: {},
    groupby: ['name'],
    metrics: ['SUM(jp_sales)', 'SUM(other_sales)', 'SUM(eu_sales)'],
  },
  width: 800,
  height: 600,
  queriesData: missingValueData,
  theme: supersetTheme,
});

test('preserves a null metric instead of plotting it as 0', () => {
  const result = transformProps(missingValueProps as EchartsRadarChartProps);
  const series = result.echartOptions.series as RadarSeriesOption[];
  const value = (series[0].data as RadarSeriesData[])[0].value as (
    | number
    | null
  )[];

  // Index 1 corresponds to 'SUM(other_sales)', which was null in the datum.
  // The correct behavior is to keep the gap (null/undefined) so ECharts does
  // not draw a point at the center. On master this is 0, so this fails.
  expect(value[1]).not.toBe(0);
  expect(value[1] == null).toBe(true);
});

test('keeps a lone zero metric as 0 instead of NaN when all others are null', () => {
  // Edge case: when a series' only non-null metric is a real 0, the
  // per-series max is 0 and `0 / 0` is NaN. The zero must survive
  // normalization as a plottable 0 while the nulls stay gaps.
  const props = new ChartProps({
    formData: {
      ...formData,
      columnConfig: {},
      groupby: ['name'],
      metrics: ['SUM(jp_sales)', 'SUM(other_sales)', 'SUM(eu_sales)'],
    },
    width: 800,
    height: 600,
    queriesData: [
      {
        data: [
          {
            name: 'Series A',
            'SUM(jp_sales)': null,
            'SUM(other_sales)': 0,
            'SUM(eu_sales)': null,
          },
        ],
      },
    ],
    theme: supersetTheme,
  });

  const result = transformProps(props as EchartsRadarChartProps);
  const series = result.echartOptions.series as RadarSeriesOption[];
  const value = (series[0].data as RadarSeriesData[])[0].value as (
    | number
    | null
  )[];

  expect(value[0] == null).toBe(true);
  expect(value[1]).toBe(0);
  expect(value[2] == null).toBe(true);
});

test('label formatter renders a missing metric as blank instead of NaN', () => {
  const result = transformProps(missingValueProps as EchartsRadarChartProps);
  const series = result.echartOptions.series as RadarSeriesOption[];
  const [seriesData] = series[0].data as RadarSeriesData[];
  const { label } = seriesData;
  if (!label) throw new Error('expected series data to have a label config');

  // Index 1 corresponds to 'SUM(other_sales)', which is null. Denormalizing
  // it must not fall through to `Number('null')` (NaN) in the label text.
  const formatted = label.formatter({
    name: 'Series A',
    value: null,
    dimensionIndex: 1,
  });

  expect(formatted).not.toContain('NaN');
});

const getCenter = (overrides: Partial<EchartsRadarFormData> = {}) => {
  const props = new ChartProps({
    formData: {
      ...formData,
      showLegend: true,
      legendMargin: 100,
      ...overrides,
    },
    width: 800,
    height: 600,
    queriesData,
    theme: supersetTheme,
  });
  const result = transformProps(props as EchartsRadarChartProps);
  const { center } = result.echartOptions.radar as {
    center: [string, string];
  };
  return {
    x: parseFloat(center[0]),
    y: parseFloat(center[1]),
  };
};

test('radar center positioning keeps the center when the legend is hidden', () => {
  const { x, y } = getCenter({ showLegend: false });
  expect(x).toBe(50);
  expect(y).toBe(50);
});

test('radar center positioning shifts the center right (away from the legend) when legend is on the left', () => {
  const { x, y } = getCenter({ legendOrientation: LegendOrientation.Left });
  expect(x).toBeGreaterThan(50);
  expect(y).toBe(50);
});

test('radar center positioning shifts the center left (away from the legend) when legend is on the right', () => {
  const { x, y } = getCenter({ legendOrientation: LegendOrientation.Right });
  expect(x).toBeLessThan(50);
  expect(y).toBe(50);
});

test('radar center positioning shifts the center down (away from the legend) when legend is on the top', () => {
  const { x, y } = getCenter({ legendOrientation: LegendOrientation.Top });
  expect(x).toBe(50);
  expect(y).toBeGreaterThan(50);
});

test('radar center positioning shifts the center up (away from the legend) when legend is on the bottom', () => {
  const { x, y } = getCenter({ legendOrientation: LegendOrientation.Bottom });
  expect(x).toBe(50);
  expect(y).toBeLessThan(50);
});

const createChartPropsWithLabelPosition = (position: LabelPositionEnum) =>
  new ChartProps({
    ...chartProps,
    formData: {
      ...formData,
      groupby: ['name'],
      metrics: ['SUM(eu_sales)'],
      labelPosition: position,
      showLabels: true,
    },
    queriesData: [
      {
        data: [
          {
            name: 'Test Series',
            'SUM(eu_sales)': 2434.13,
          },
        ],
      },
    ],
  });

test('label position configuration should apply top label position to radar series data items', () => {
  const props = createChartPropsWithLabelPosition(LabelPositionEnum.Top);
  const result = transformProps(props as EchartsRadarChartProps);
  const series = result.echartOptions.series as RadarSeriesOption[];

  expect((series[0].data as any)[0].label.position).toBe('top');
});

test('label position configuration should apply left label position to radar series data items', () => {
  const props = createChartPropsWithLabelPosition(LabelPositionEnum.Left);
  const result = transformProps(props as EchartsRadarChartProps);
  const series = result.echartOptions.series as RadarSeriesOption[];

  expect((series[0].data as any)[0].label.position).toBe('left');
});

test('label position configuration should apply right label position to radar series data items', () => {
  const props = createChartPropsWithLabelPosition(LabelPositionEnum.Right);
  const result = transformProps(props as EchartsRadarChartProps);
  const series = result.echartOptions.series as RadarSeriesOption[];

  expect((series[0].data as any)[0].label.position).toBe('right');
});

test('label position configuration should apply bottom label position to radar series data items', () => {
  const props = createChartPropsWithLabelPosition(LabelPositionEnum.Bottom);
  const result = transformProps(props as EchartsRadarChartProps);
  const series = result.echartOptions.series as RadarSeriesOption[];

  expect((series[0].data as any)[0].label.position).toBe('bottom');
});

test('label position configuration should apply inside label position to radar series data items', () => {
  const props = createChartPropsWithLabelPosition(LabelPositionEnum.Inside);
  const result = transformProps(props as EchartsRadarChartProps);
  const series = result.echartOptions.series as RadarSeriesOption[];

  expect((series[0].data as any)[0].label.position).toBe('inside');
});

// ZRender anchors an "inside*" label to the named edge of the point symbol
// and grows the text inward, so on a symbol smaller than its label the text
// overflows out the opposite side ("Inside Top" lands below the point,
// "Inside Left" lands to its right, corners land on the opposite diagonal).
// transformProps maps each directional inside position to its opposite
// before handing it to ECharts, so the dropdown choice renders where its
// name says.
test.each([
  [LabelPositionEnum.InsideTop, 'insideBottom'],
  [LabelPositionEnum.InsideBottom, 'insideTop'],
  [LabelPositionEnum.InsideLeft, 'insideRight'],
  [LabelPositionEnum.InsideRight, 'insideLeft'],
  [LabelPositionEnum.InsideTopLeft, 'insideBottomRight'],
  [LabelPositionEnum.InsideBottomLeft, 'insideTopRight'],
  [LabelPositionEnum.InsideTopRight, 'insideBottomLeft'],
  [LabelPositionEnum.InsideBottomRight, 'insideTopLeft'],
])(
  'label position configuration should swap %s to the ECharts position %s to compensate for the reversed rendering',
  (selected, expectedEchartsPosition) => {
    const props = createChartPropsWithLabelPosition(selected);
    const result = transformProps(props as EchartsRadarChartProps);
    const series = result.echartOptions.series as RadarSeriesOption[];

    expect((series[0].data as any)[0].label.position).toBe(
      expectedEchartsPosition,
    );
  },
);

test('label position configuration should hide labels when showLabels is false', () => {
  const props = new ChartProps({
    ...chartProps,
    formData: {
      ...formData,
      groupby: ['name'],
      metrics: ['SUM(eu_sales)'],
      labelPosition: LabelPositionEnum.Top,
      showLabels: false,
    },
    queriesData: [
      {
        data: [
          {
            name: 'Test Series',
            'SUM(eu_sales)': 2434.13,
          },
        ],
      },
    ],
  });
  const result = transformProps(props as EchartsRadarChartProps);
  const series = result.echartOptions.series as RadarSeriesOption[];

  expect((series[0].data as any)[0].label.show).toBe(false);
});

// #43547: a SQL NULL dimension must be labelled <NULL> (NULL_STRING) in the
// legend, the on-chart labels and the tooltip title, like the other ECharts
// plugins.
test('renders a NULL dimension as <NULL> in the legend, labels and tooltip', () => {
  const props = new ChartProps({
    formData: {
      ...formData,
      groupby: ['category'],
      metrics: ['SUM(jp_sales)', 'SUM(eu_sales)'],
      columnConfig: {},
      labelType: 'key_value',
    },
    width: 800,
    height: 600,
    queriesData: [
      {
        data: [
          { category: 'alpha', 'SUM(jp_sales)': 10, 'SUM(eu_sales)': 20 },
          { category: null, 'SUM(jp_sales)': 12, 'SUM(eu_sales)': 22 },
        ],
      },
    ],
    theme: supersetTheme,
  });
  const result = transformProps(props as EchartsRadarChartProps);
  const series = result.echartOptions.series as RadarSeriesOption[];
  const [, nullSeries] = series[0].data as RadarSeriesData[];
  const legend = result.echartOptions.legend as { data: string[] };

  expect(nullSeries.name).toBe(NULL_STRING);
  expect(legend.data).toEqual(['alpha', NULL_STRING]);

  const label = nullSeries.label?.formatter({
    name: nullSeries.name,
    value: nullSeries.value[0],
    dimensionIndex: 0,
  });
  expect(label).toBe(`${NULL_STRING}: 12`);

  const { formatter } = result.echartOptions.tooltip as {
    formatter: (params: {
      color: string;
      name: string;
      value: number[];
    }) => string;
  };
  const tooltip = document.createElement('div');
  tooltip.innerHTML = formatter({
    color: 'red',
    name: nullSeries.name,
    value: nullSeries.value,
  });
  expect(tooltip.firstElementChild?.textContent).toBe(NULL_STRING);
  expect(tooltip.textContent).toContain('12');
  expect(tooltip.textContent).toContain('22');
});

test('plots numeric-string metric values from text MIN/MAX', () => {
  const props = new ChartProps({
    formData: {
      ...formData,
      columnConfig: {},
      metrics: ['MAX(zip)', 'SUM(b)'],
    },
    width: 800,
    height: 600,
    queriesData: [{ data: [{ 'MAX(zip)': '50', 'SUM(b)': 100 }] }],
    theme: supersetTheme,
  });
  const result = transformProps(props as EchartsRadarChartProps);
  const series = result.echartOptions.series as RadarSeriesOption[];

  expect((series[0].data as RadarSeriesData[])[0].value).toEqual([0.5, 1]);
});

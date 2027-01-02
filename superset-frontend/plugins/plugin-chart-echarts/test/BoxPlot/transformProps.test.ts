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
import { ChartProps, SqlaFormData } from '@superset-ui/core';
import { supersetTheme } from '@apache-superset/core/theme';
import type { CustomSeriesOption } from 'echarts';
import {
  DensityCurve,
  EchartsBoxPlotChartProps,
} from '../../src/BoxPlot/types';
import transformProps from '../../src/BoxPlot/transformProps';
import { allEventHandlers } from '../../src/utils/eventHandlers';

interface QueryData {
  type: string;
  region: string;
  'AVG(averageprice)__mean': number;
  'AVG(averageprice)__median': number;
  'AVG(averageprice)__max': number;
  'AVG(averageprice)__min': number;
  'AVG(averageprice)__q1': number;
  'AVG(averageprice)__q3': number;
  'AVG(averageprice)__count': number;
  'AVG(averageprice)__outliers': number[];
  'AVG(averageprice)__density': DensityCurve;
}

interface QuerySeriesData {
  data: QueryData[];
}

const charlotteDensity: [number, number][] = [
  [1.4775, 0],
  [1.7, 0.45],
  [1.9025, 1],
  [2.2, 0.55],
  [2.735, 0.1],
];

const hartfordDensity: [number, number][] = [
  [1.862, 0],
  [2.1285, 0.4],
  [2.265, 0.35],
  [2.595, 0.1],
];

const formData: SqlaFormData = {
  datasource: '5__table',
  granularity_sqla: 'ds',
  time_grain_sqla: 'P1Y',
  columns: [],
  metrics: ['AVG(averageprice)'],
  groupby: ['type', 'region'],
  whiskerOptions: 'Tukey',
  yAxisFormat: 'SMART_NUMBER',
  viz_type: 'my_chart',
  zoomable: true,
};

const buildChartPropsExt = (
  formDataOverrides: Partial<SqlaFormData> = {},
  queriesData?: QuerySeriesData[],
  filterState?: { selectedValues: string[] },
) =>
  new ChartProps({
    formData: { ...formData, ...formDataOverrides },
    width: 800,
    height: 600,
    queriesData,
    filterState,
    theme: supersetTheme,
  }) as unknown as EchartsBoxPlotChartProps;

const seriesWithDensity = (chartProps: ChartProps) =>
  (chartProps.queriesData[0].data as QueryData[]).map((row, i) => ({
    ...row,
    'AVG(averageprice)__density': i === 0 ? charlotteDensity : hartfordDensity,
  }));

const chartProps = new ChartProps({
  formData,
  width: 800,
  height: 600,
  queriesData: [
    {
      data: [
        {
          type: 'organic',
          region: 'Charlotte',
          'AVG(averageprice)__mean': 1.9405512820512825,
          'AVG(averageprice)__median': 1.9025,
          'AVG(averageprice)__max': 2.505,
          'AVG(averageprice)__min': 1.4775,
          'AVG(averageprice)__q1': 1.73875,
          'AVG(averageprice)__q3': 2.105,
          'AVG(averageprice)__count': 39,
          'AVG(averageprice)__outliers': [2.735],
        },
        {
          type: 'organic',
          region: 'Hartford Springfield',
          'AVG(averageprice)__mean': 2.231141025641026,
          'AVG(averageprice)__median': 2.265,
          'AVG(averageprice)__max': 2.595,
          'AVG(averageprice)__min': 1.862,
          'AVG(averageprice)__q1': 2.1285,
          'AVG(averageprice)__q3': 2.32625,
          'AVG(averageprice)__count': 39,
          'AVG(averageprice)__outliers': [],
        },
      ],
    },
  ] as QuerySeriesData[],
  theme: supersetTheme,
});

const buildChartProps = (formDataOverrides: Partial<SqlaFormData> = {}) =>
  new ChartProps({
    formData: { ...formData, ...formDataOverrides },
    width: 800,
    height: 600,
    queriesData: chartProps.queriesData,
    theme: supersetTheme,
  }) as EchartsBoxPlotChartProps;

test('BoxPlot transformProps should transform chart props for viz', () => {
  expect(transformProps(chartProps as EchartsBoxPlotChartProps)).toEqual(
    expect.objectContaining({
      width: 800,
      height: 600,
      echartOptions: expect.objectContaining({
        dataZoom: expect.arrayContaining([
          {
            moveOnMouseWheel: true,
            type: 'inside',
            zoomOnMouseWheel: false,
          },
        ]),
        series: expect.arrayContaining([
          expect.objectContaining({
            name: 'boxplot',
            data: expect.arrayContaining([
              expect.objectContaining({
                name: 'organic, Charlotte',
                value: [
                  1.4775,
                  1.73875,
                  1.9025,
                  2.105,
                  2.505,
                  1.9405512820512825,
                  39,
                  [2.735],
                ],
              }),
              expect.objectContaining({
                name: 'organic, Hartford Springfield',
                value: [
                  1.862,
                  2.1285,
                  2.265,
                  2.32625,
                  2.595,
                  2.231141025641026,
                  39,
                  [],
                ],
              }),
            ]),
          }),
          expect.objectContaining({
            name: 'outlier',
            data: [[0, 2.735]],
          }),
        ]),
      }),
    }),
  );
});

test('BoxPlot transformProps should add a vertical Y-axis slider to dataZoom when yAxisSlider is enabled', () => {
  const { echartOptions } = transformProps(
    buildChartProps({ yAxisSlider: true }),
  );
  expect((echartOptions as any).dataZoom).toEqual(
    expect.arrayContaining([
      expect.objectContaining({
        type: 'slider',
        show: true,
        yAxisIndex: [0],
        filterMode: 'none',
      }),
    ]),
  );
});

test('BoxPlot transformProps should not add a Y-axis slider when yAxisSlider is disabled', () => {
  const { echartOptions } = transformProps(
    buildChartProps({ yAxisSlider: false }),
  );
  expect((echartOptions as any).dataZoom).not.toContainEqual(
    expect.objectContaining({ type: 'slider' }),
  );
});

test('BoxPlot transformProps should combine zoomable and yAxisSlider dataZoom entries', () => {
  const { echartOptions } = transformProps(
    buildChartProps({ zoomable: true, yAxisSlider: true }),
  );
  expect((echartOptions as any).dataZoom).toEqual(
    expect.arrayContaining([
      expect.objectContaining({ type: 'inside' }),
      expect.objectContaining({ type: 'slider', yAxisIndex: [0] }),
    ]),
  );
});

test('BoxPlot transformProps box mode ignores __density', () => {
  const withoutDensity = transformProps(
    buildChartPropsExt(
      { distributionStyle: 'box' },
      chartProps.queriesData as QuerySeriesData[],
    ),
  );
  const withUnusedDensity = transformProps(
    buildChartPropsExt({ distributionStyle: 'box' }, [
      { data: seriesWithDensity(chartProps) },
    ]),
  );
  const withDensityEchartOptions = withUnusedDensity.echartOptions as any;
  const withoutDensityEchartOptions = withoutDensity.echartOptions as any;
  //assert that the relevant props will be the same
  expect(withDensityEchartOptions.series.map((s: any) => s.data)).toEqual(
    withoutDensityEchartOptions.series.map((s: any) => s.data),
  );
  expect(withDensityEchartOptions.series.map((s: any) => s.type)).toEqual(
    withoutDensityEchartOptions.series.map((s: any) => s.type),
  );
  expect(withDensityEchartOptions.xAxis.data).toEqual(
    withoutDensityEchartOptions.xAxis.data,
  );
  expect(withUnusedDensity.labelMap).toEqual(withoutDensity.labelMap);
});

test('BoxPlot transformProps missing distribution style defaults to box', () => {
  const plotProps = transformProps(
    buildChartPropsExt({}, [{ data: seriesWithDensity(chartProps) }]),
  );

  const { series } = plotProps.echartOptions as any;

  expect(series[0].name).toBe('boxplot');
  expect(series[0].type).toBe('boxplot');
});

test('violins use separate category slots when formatted labels repeat', () => {
  const data = seriesWithDensity(chartProps).map(row => ({
    ...row,
    region: 'Charlotte',
  }));
  const { echartOptions } = transformProps(
    buildChartPropsExt({ distributionStyle: 'violin' }, [{ data }]),
  );
  const [violin] = echartOptions.series as CustomSeriesOption[];

  expect(echartOptions).toMatchObject({
    xAxis: { data: ['organic, Charlotte', 'organic, Charlotte'] },
  });
  expect(violin.data).toEqual([
    { name: 'organic, Charlotte', value: [0, 1.4775, 2.735] },
    { name: 'organic, Charlotte', value: [1, 1.862, 2.595] },
  ]);
});

const mockApi = {
  value: jest.fn(() => 0),
  size: jest.fn(() => [10, 10]),
  coord: jest.fn(([, y]: [number, number]) => [100, y * 10]),
};

test('ViolinPlot transformProps should return a violin plot when distribution style is specified as violin', () => {
  //create plot props with density metric in the query series and specifying the distribution style as violin
  const plotProps = transformProps(
    buildChartPropsExt({ distributionStyle: 'violin' }, [
      { data: seriesWithDensity(chartProps) },
    ]),
  );

  const { series } = plotProps.echartOptions as any;
  expect(series[0].name).toBe('violin');
  expect(series[0].type).toBe('custom');
});

test('ViolinPlot transformProps violin mode shows inner box only when showInnerBox is true', () => {
  const distributionStyle = { distributionStyle: 'violin' } as const;
  const withInnerBox = transformProps(
    buildChartPropsExt({ ...distributionStyle, showInnerBox: true }, [
      { data: seriesWithDensity(chartProps) },
    ]),
  );
  const typesWithInnerBox = (withInnerBox.echartOptions as any).series.map(
    (s: any) => s.type,
  );
  expect(typesWithInnerBox).toContain('boxplot');

  const withoutInnerBox = transformProps(
    buildChartPropsExt({ ...distributionStyle, showInnerBox: false }, [
      { data: seriesWithDensity(chartProps) },
    ]),
  );
  const typesWithoutInnerBox = (
    withoutInnerBox.echartOptions as any
  ).series.map((s: any) => s.type);
  expect(typesWithoutInnerBox).not.toContain('boxplot');
});

test('ViolinPlot transformProps violin with empty density curve renders nothing', () => {
  const plotProps = transformProps(
    buildChartPropsExt({ distributionStyle: 'violin' }, [
      {
        data: seriesWithDensity(chartProps).map((row, i) =>
          i === 0 ? { ...row, 'AVG(averageprice)__density': [] } : row,
        ),
      },
    ]),
  );
  const { series } = plotProps.echartOptions as any;
  const [seriesFirstIndex] = series;
  const { renderItem } = seriesFirstIndex;

  expect(renderItem({ dataIndex: 0 }, mockApi)).toBeNull();
  expect(renderItem({ dataIndex: 1 }, mockApi)).not.toBeNull();
});

test('ViolinPlot transformProps single-point density renders a circle', () => {
  const plotProps = transformProps(
    buildChartPropsExt({ distributionStyle: 'violin' }, [
      {
        data: seriesWithDensity(chartProps).map((row, i) =>
          i === 0
            ? { ...row, 'AVG(averageprice)__density': [[1.4775, 0.2]] }
            : row,
        ),
      },
    ]),
  );

  const { series } = plotProps.echartOptions as any;
  const [seriesFirstIndex] = series;
  const { renderItem } = seriesFirstIndex;
  expect(renderItem({ dataIndex: 0 }, mockApi)).toEqual(
    expect.objectContaining({
      type: 'circle',
      shape: expect.objectContaining({
        cx: 100,
        cy: 14.775,
        r: 4,
      }),
    }),
  );
});

test('ViolinPlot transformProps violin series enables clipping for y-axis zoom', () => {
  const plotProps = transformProps(
    buildChartPropsExt(
      { distributionStyle: 'violin', yAxisSlider: true, zoomable: true },
      [{ data: seriesWithDensity(chartProps) }],
    ),
  );
  const clipSettings = (plotProps.echartOptions as any).series.map(
    (s: any) => s.clip,
  );
  expect(clipSettings).toContain(true);
});

test('ViolinPlot transformProps violin width stays bounded for different density magnitudes', () => {
  const scales = [0.5, 1, 1.5, 2, 3, 4, 5];

  scales.forEach(scale => {
    const plotProps = transformProps(
      buildChartPropsExt({ distributionStyle: 'violin' }, [
        {
          data: seriesWithDensity(chartProps).map(row => ({
            ...row,
            'AVG(averageprice)__density': charlotteDensity.map(
              ([value, density]) =>
                [value, density * scale] as [number, number],
            ),
          })),
        },
      ]),
    );

    const { series } = plotProps.echartOptions as any;
    const [seriesFirstIndex] = series;
    const { renderItem } = seriesFirstIndex;
    const result = renderItem({ dataIndex: 0 }, mockApi);

    expect(result.type).toBe('polygon');

    const [bandwidth] = mockApi.size();
    const maxWidthOfTheBand = 0.4;
    const widthLimit = maxWidthOfTheBand * bandwidth;
    const cx = 100;

    const xValues = result.shape.points.map(([x]: number[]) => x);
    expect(Math.min(...xValues)).toBeGreaterThanOrEqual(cx - widthLimit);
    expect(Math.max(...xValues)).toBeLessThanOrEqual(cx + widthLimit);
  });
});

const ridgelineOptions = (
  overrides: Partial<SqlaFormData> = {},
  density?: DensityCurve,
) =>
  transformProps(
    buildChartPropsExt({ distributionStyle: 'ridgeline', ...overrides }, [
      {
        data: seriesWithDensity(chartProps).map((row, i) =>
          i === 0 && density
            ? { ...row, 'AVG(averageprice)__density': density }
            : row,
        ),
      },
    ]),
  ).echartOptions as any;

// value axis: 100px per unit; category axis: 50px rows centred on 25, 75, ...
const ridgelineApi = (category: number) => ({
  value: () => category,
  coord: ([value, row]: number[]) => [value * 100, row * 50 + 25],
  size: () => [100, 50],
});

test('ridgeline puts values on the x-axis and groups on the y-axis', () => {
  const { legend, series, xAxis, yAxis } = ridgelineOptions({
    ridgelineOverlap: 0,
  });
  expect(series.map((s: any) => s.name)).toEqual(['ridgeline']);
  expect(legend.show).toBe(false);
  expect(series[0].encode).toEqual({ x: [1, 2], y: 0 });
  expect(xAxis.type).toBe('value');
  expect(yAxis.type).toBe('category');
  expect(yAxis.inverse).toBe(true);
  expect(yAxis.data).toEqual([
    'organic, Charlotte',
    'organic, Hartford Springfield',
  ]);
});

test('ridgeline curves sit on the row baseline and rise by the overlap', () => {
  const peakY = (overlap: number) => {
    const { series } = ridgelineOptions({ ridgelineOverlap: overlap });
    const { points } = series[0].renderItem(
      { dataIndex: 0 },
      ridgelineApi(2),
    ).shape;
    // row 2 spans 100..150, so the baseline is at 150
    expect(points[0][1]).toBe(150);
    expect(points[points.length - 1][1]).toBe(150);
    return Math.min(...points.map((point: number[]) => point[1]));
  };
  expect(peakY(0)).toBe(100);
  expect(peakY(1)).toBe(50);
});

test('ridgeline adds blank rows so the first curve is not clipped', () => {
  const { series, yAxis } = ridgelineOptions({ ridgelineOverlap: 1.5 });
  expect(yAxis.data.slice(0, 2)).toEqual(['', '']);
  expect(series[0].data[0].value[0]).toBe(2);
});

test('ridgeline handles empty and single-point densities', () => {
  const draw = (density: DensityCurve) =>
    ridgelineOptions({}, density).series[0].renderItem(
      { dataIndex: 0 },
      ridgelineApi(0),
    );
  expect(draw([])).toBeNull();
  expect(draw([[1.5, 0]])).toEqual(expect.objectContaining({ type: 'circle' }));
});

test('ridgeline keeps partly visible curves when zooming and ignores the y-axis slider', () => {
  const { dataZoom } = ridgelineOptions({ yAxisSlider: true });
  expect(dataZoom).toEqual([
    expect.objectContaining({ type: 'inside', filterMode: 'none' }),
  ]);
});

test.each(['box', 'violin', 'ridgeline'])(
  '%s with two metrics cross-filters and drills by the group',
  distributionStyle => {
    const setDataMask = jest.fn();
    const onContextMenu = jest.fn();
    const transformed = transformProps(
      new ChartProps({
        formData: {
          ...formData,
          distributionStyle,
          groupby: ['region'],
          metrics: ['sales', 'profit'],
        },
        width: 800,
        height: 600,
        queriesData: [{ data: [{ region: 'North' }, { region: 'South' }] }],
        hooks: { setDataMask, onContextMenu },
        emitCrossFilters: true,
        theme: supersetTheme,
      }) as unknown as EchartsBoxPlotChartProps,
    );
    const { click, contextmenu } = allEventHandlers(transformed) as any;
    const [{ name }] = (transformed.echartOptions as any).series[0].data;
    expect(name).toBe('North, sales');

    click({ name });
    expect(setDataMask).toHaveBeenCalledWith({
      extraFormData: { filters: [{ col: 'region', op: 'IN', val: ['North'] }] },
      filterState: { value: [['North']], selectedValues: ['North, sales'] },
    });

    contextmenu({
      name,
      event: { stop: jest.fn(), event: { clientX: 1, clientY: 2 } },
    });
    expect(onContextMenu).toHaveBeenCalledWith(
      1,
      2,
      expect.objectContaining({
        drillToDetail: [
          expect.objectContaining({ col: 'region', op: '==', val: 'North' }),
        ],
        crossFilter: expect.objectContaining({ isCurrentValueSelected: false }),
      }),
    );
  },
);

test('ridgeline draws every baseline and keeps a top y-axis title at the top', () => {
  const { yAxis } = ridgelineOptions({
    yAxisTitle: 'Region',
    yAxisTitlePosition: 'Top',
  });
  expect(yAxis.splitLine).toEqual({ show: true, interval: 0 });
  expect(yAxis.nameLocation).toBe('start');
});

test('axis titles stay with their axes when switching to ridgeline', () => {
  const titles = { xAxisTitle: 'Region', yAxisTitle: 'Price' };
  const box = ridgelineOptions({ ...titles, distributionStyle: 'box' });
  expect([box.xAxis.name, box.yAxis.name]).toEqual(['Region', 'Price']);
  const ridgeline = ridgelineOptions(titles);
  expect([ridgeline.xAxis.name, ridgeline.yAxis.name]).toEqual([
    'Price',
    'Region',
  ]);
});

test('ridgeline truncates long group names to a quarter of the chart', () => {
  const { yAxis } = ridgelineOptions();
  expect(yAxis.axisLabel).toEqual({ width: 200, overflow: 'truncate' });
});

const row = {
  team: 'a',
  lo: 1,
  q1: 2,
  med: 3,
  q3: 4,
  hi: 5,
  outs: [9, 10],
};
const precomputedFormData = {
  stats_input: 'precomputed',
  groupby: ['team'],
  metrics: [],
  lower_whisker_column: 'lo',
  q1_column: 'q1',
  median_column: 'med',
  q3_column: 'q3',
  upper_whisker_column: 'hi',
  outliers_column: 'outs',
};
const transform = (data: Record<string, unknown>[], overrides = {}) =>
  transformProps(
    buildChartPropsExt({ ...precomputedFormData, ...overrides }, [
      { data },
    ] as unknown as QuerySeriesData[]),
  );

const build = (data: Record<string, unknown>[], overrides = {}) =>
  transform(data, overrides).echartOptions as any;

test('BoxPlot transformProps precomputed mode reads the mapped columns, one box per row', () => {
  const options = build([row, { ...row, team: 'b', med: 30 }]);
  expect(options.xAxis.data).toEqual(['a', 'b']);
  expect(options.series[0].data[1].value.slice(0, 5)).toEqual([1, 2, 30, 4, 5]);
  expect(options.series[1].data).toEqual([
    [0, 9],
    [0, 10],
  ]);
});

test.each(['violin', 'ridgeline'])(
  'precomputed mode draws boxes when the saved distribution style is %s',
  distributionStyle => {
    const options = build([row], {
      distribution_style: distributionStyle,
      show_inner_box: false,
    });
    expect(options.series[0].type).toBe('boxplot');
  },
);

test('BoxPlot transformProps precomputed mode places the outliers of same-named boxes by box index', () => {
  const options = build([row, { ...row, outs: [11] }]);
  expect(options.series[1].data).toEqual([
    [0, 9],
    [0, 10],
  ]);
  expect(options.series[2].data).toEqual([[1, 11]]);
});

test('BoxPlot transformProps precomputed mode accepts outliers as a JSON string and tolerates bad values', () => {
  const outliers = (value: unknown) =>
    build([{ ...row, outs: value }]).series[1]?.data ?? [];
  expect(outliers('[9, 10]')).toEqual([
    [0, 9],
    [0, 10],
  ]);
  expect(outliers('not json')).toEqual([]);
  expect(outliers(null)).toEqual([]);
});

test.each([[[1, 2]], ['low'], ['']])(
  'BoxPlot transformProps precomputed mode reports a nonnumeric Lower whisker value (%j)',
  value => {
    expect(transform([row, { ...row, lo: value }]).dataError).toBe(
      'Lower whisker requires numeric values. Check column "lo".',
    );
  },
);

test('BoxPlot transformProps precomputed mode reads numeric text, such as DECIMAL values returned as strings', () => {
  const result = transform([
    { ...row, lo: '1.50', med: '3', outs: ['9.5', 10] },
  ]);
  expect(result.dataError).toBeUndefined();
  const options = result.echartOptions as any;
  expect(options.series[0].data[0].value.slice(0, 5)).toEqual([
    1.5, 2, 3, 4, 5,
  ]);
  expect(options.series[1].data).toEqual([
    [0, 9.5],
    [0, 10],
  ]);
});

test('BoxPlot transformProps precomputed mode reports nonnumeric items inside the outliers, as an array or JSON', () => {
  const message = 'Outliers requires numeric values. Check column "outs".';
  expect(transform([{ ...row, outs: [9, 'x'] }]).dataError).toBe(message);
  expect(transform([{ ...row, outs: '[9, "x"]' }]).dataError).toBe(message);
  expect(transform([{ ...row, outs: [] }]).dataError).toBeUndefined();
  expect(transform([{ ...row, outs: null }]).dataError).toBeUndefined();
});

test('BoxPlot transformProps precomputed mode skips a null inside the outliers', () => {
  const result = transform([{ ...row, outs: [3.2, null] }]);
  expect(result.dataError).toBeUndefined();
  expect((result.echartOptions as any).series[1].data).toEqual([[0, 3.2]]);
});

test('BoxPlot transformProps precomputed mode validates mapped optional numeric statistics and accepts nulls', () => {
  const overrides = { mean_column: 'avg' };
  expect(transform([{ ...row, avg: 'low' }], overrides).dataError).toBe(
    'Mean requires numeric values. Check column "avg".',
  );
  expect(
    transform([{ ...row, avg: null }], overrides).dataError,
  ).toBeUndefined();
});

test('BoxPlot transformProps precomputed mode renders without the optional columns and omits them in the tooltip', () => {
  const options = build([row], { outliers_column: undefined });
  const html = options.series[0].tooltip.formatter({
    name: 'a',
    value: [0, ...options.series[0].data[0].value],
  });
  expect(html).toContain('Median: 3');
  expect(html).not.toContain('Mean');
  expect(html).not.toContain('Observations');
  expect(options.series[1].data).toEqual([]);
});

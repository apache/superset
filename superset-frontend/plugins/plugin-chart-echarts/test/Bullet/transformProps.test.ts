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
  getNumberFormatterRegistry,
  NumberFormatter,
  SqlaFormData,
  VizType,
} from '@superset-ui/core';
import { t } from '@apache-superset/core/translation';
import { supersetTheme } from '@apache-superset/core/theme';
import transformProps from '../../src/Bullet/transformProps';
import { EchartsBulletChartProps } from '../../src/Bullet/types';

jest.mock('@apache-superset/core/translation', () => {
  const translation = jest.requireActual<
    typeof import('@apache-superset/core/translation')
  >('@apache-superset/core/translation');
  return { ...translation, t: jest.fn(translation.t) };
});

const formData: SqlaFormData = {
  datasource: '5__table',
  viz_type: VizType.Bullet,
  metric: 'sum__num',
  ranges: '100,200,300',
  rangeLabels: 'low,mid,high',
  markers: '150',
  markerLabels: 'goal',
  markerLines: '250',
  markerLineLabels: 'stretch',
};

const chartProps = (
  overrides: Partial<SqlaFormData> = {},
  data: Array<Record<string, string | number | null>> = [{ sum__num: 120 }],
) =>
  new ChartProps({
    width: 800,
    height: 200,
    formData: { ...formData, ...overrides },
    theme: supersetTheme,
    queriesData: [{ data }],
    hooks: {},
  }) as unknown as EchartsBulletChartProps;

test('renders the measure bar with markers, marker lines and range bands', () => {
  const { echartOptions } = transformProps(chartProps());
  const { series } = echartOptions as any;

  // measure bar
  expect(series[0].type).toBe('bar');
  expect(series[0].data).toEqual([120]);

  // marker lines are their own named series so the legend can toggle them
  const lineSeries = series.filter((x: any) => x.type === 'line');
  expect(lineSeries).toHaveLength(1);
  expect(lineSeries[0].markLine.data[0].xAxis).toBe(250);

  // nested range bands, largest drawn first
  const bandEnds = series[0].markArea.data.map((d: any) => d[1].xAxis);
  expect(bandEnds).toEqual([300, 200, 100]);

  // triangle markers, one named series each
  const markerSeries = series.filter((x: any) => x.symbol === 'triangle');
  expect(markerSeries).toHaveLength(1);
  expect(markerSeries[0].data[0].value).toEqual([150, 0]);

  // axis spans all values
  expect((echartOptions as any).xAxis.max).toBe(300);

  // markers sit below the bar (pixel offset); legend off unless enabled
  const marker = series.find((x: any) => x.symbol === 'triangle');
  expect(marker.symbolOffset[1]).toBeGreaterThan(0);
  expect((echartOptions as any).legend.show).toBe(false);

  // range thresholds get their own named hover-target series
  const rangeSeries = series.filter((x: any) => x.symbol === 'rect');
  const rangeTips = rangeSeries.map((x: any) => x.data[0].tooltip.formatter());
  expect(rangeTips.join(' ')).toContain('low');
  expect(rangeTips.join(' ')).toContain('high');
});

test('defaults the band to 110% of the measure when no ranges are set', () => {
  const { echartOptions } = transformProps(
    chartProps({
      ranges: '',
      rangeLabels: '',
      markers: '',
      markerLabels: '',
      markerLines: '',
      markerLineLabels: '',
    }),
  );
  const { series } = echartOptions as any;
  expect(series[0].data).toEqual([120]);
  const bandEnds = series[0].markArea.data.map((d: any) => d[1].xAxis);
  expect(bandEnds).toEqual([120 * 1.1]);
  expect(series.filter((x: any) => x.symbol === 'triangle')).toHaveLength(0);
});

test('keeps distinct labels for duplicate marker and marker-line values', () => {
  const { echartOptions } = transformProps(
    chartProps({
      markers: '150,150',
      markerLabels: 'goal,forecast',
      markerLines: '250,250',
      markerLineLabels: 'stretch,ceiling',
    }),
  );
  const { series } = echartOptions as any;

  const markLineLabels = series
    .filter((x: any) => x.type === 'line')
    .map((x: any) => x.markLine.data[0].label.formatter());
  expect(markLineLabels).toEqual(['stretch', 'ceiling']);

  const markerTooltips = series
    .filter((x: any) => x.symbol === 'triangle')
    .map((x: any) => x.data[0].tooltip.formatter());
  expect(markerTooltips[0]).toContain('goal');
  expect(markerTooltips[1]).toContain('forecast');
});

test('keeps the tooltip enabled regardless of the label and legend toggles', () => {
  const { echartOptions } = transformProps(
    chartProps({ showLabels: true, showLegend: true }),
  );
  expect((echartOptions as any).tooltip.show).not.toBe(false);
});

test('names the containing range in the measure bar tooltip', () => {
  const { echartOptions } = transformProps(chartProps());
  // measure 120 falls within the 100..200 band labelled "mid"
  expect((echartOptions as any).series[0].tooltip.formatter()).toContain('mid');
});

test('marks a measure beyond every range as past the last label', () => {
  const props = new ChartProps({
    width: 800,
    height: 200,
    formData,
    theme: supersetTheme,
    queriesData: [{ data: [{ sum__num: 450 }] }],
    hooks: {},
  }) as unknown as EchartsBulletChartProps;
  const { echartOptions } = transformProps(props);
  expect((echartOptions as any).series[0].tooltip.formatter()).toContain(
    '&gt; high',
  );
});

test('uses sorted inclusive range boundaries and omits unavailable labels', () => {
  const tooltip = (measure: number, ranges: string, rangeLabels: string) => {
    const { echartOptions } = transformProps(
      chartProps({ ranges, rangeLabels }, [{ sum__num: measure }]),
    );
    const series = echartOptions.series as Array<{
      tooltip: { formatter: () => string };
    }>;
    return series[0].tooltip.formatter();
  };

  expect(tooltip(100, '300,100,200', 'high,low,mid')).toContain('Range: low');
  expect(tooltip(120, '300,100,200', 'high,low,mid')).toContain('Range: mid');
  expect(tooltip(-5, '10,-10,0', 'positive,negative,zero')).toContain(
    'Range: zero',
  );
  expect(tooltip(50, '100,200', ',high')).not.toContain('Range:');
  expect(tooltip(250, '100,200', 'low,')).not.toContain('Range:');
  expect(tooltip(120, '100,200', '')).not.toContain('Range:');
});

test('renders range labels inside the top-right corner of their bands', () => {
  const { echartOptions } = transformProps(chartProps({ showLabels: true }));
  const { series } = echartOptions as any;

  // band labels live on the markArea items, not on the hover-target points
  const bandLabels = series[0].markArea.data.map((d: any) => d[0].label);
  bandLabels.forEach((label: any) => {
    expect(label.show).toBe(true);
    expect(label.position).toBe('insideTopRight');
  });
  const rangeSeries = series.filter((x: any) => x.symbol === 'rect');
  rangeSeries.forEach((x: any) => {
    expect(x.data[0].label).toBeUndefined();
  });

  // labels hide with the toggle off or when the range has no label
  const { echartOptions: unlabelled } = transformProps(
    chartProps({ showLabels: false }),
  );
  (unlabelled as any).series[0].markArea.data.forEach((d: any) => {
    expect(d[0].label.show).toBe(false);
  });
});

test('reserves more grid space when the legend wraps onto extra rows', () => {
  const wide = transformProps(chartProps({ showLegend: true }))
    .echartOptions as any;
  const narrow = transformProps(
    new ChartProps({
      width: 220,
      height: 200,
      formData: { ...formData, showLegend: true },
      theme: supersetTheme,
      queriesData: [{ data: [{ sum__num: 120 }] }],
      hooks: {},
    }) as unknown as EchartsBulletChartProps,
  ).echartOptions as any;

  expect(narrow.grid.top).toBeGreaterThan(wide.grid.top);
  // without a legend the grid keeps its slim top margin
  const noLegend = transformProps(chartProps()).echartOptions as any;
  expect(noLegend.grid.top).toBeLessThan(wide.grid.top);
});

test('sanitizes HTML in metric and marker labels before rendering tooltips', () => {
  const { echartOptions } = transformProps(
    chartProps({
      markers: '150',
      markerLabels: '<img src=x onerror=alert(1)>',
    }),
  );
  const { series } = echartOptions as any;

  expect(series[0].tooltip.formatter()).not.toContain('onerror');
  expect(series[2].data[0].tooltip.formatter()).not.toContain('onerror');
});

test('handles an empty query result without crashing', () => {
  const props = new ChartProps({
    width: 800,
    height: 200,
    formData,
    theme: supersetTheme,
    queriesData: [{ data: [] }],
    hooks: {},
  }) as unknown as EchartsBulletChartProps;
  const { echartOptions } = transformProps(props);
  expect((echartOptions as any).series[0].data).toEqual([0]);
  // the axis domain must not collapse to zero width
  const { min, max } = (echartOptions as any).xAxis;
  expect(max).toBeGreaterThan(min);
});

test('coerces grouped categories with JavaScript String semantics', () => {
  const props = new ChartProps({
    width: 800,
    height: 400,
    formData: { ...formData, groupby: ['state'] },
    theme: supersetTheme,
    queriesData: [
      {
        data: [
          { state: null, sum__num: 1 },
          { state: '', sum__num: 2 },
          { state: true, sum__num: 3 },
          { state: false, sum__num: 4 },
          { state: 12.0, sum__num: 5 },
          { state: 12.5, sum__num: 6 },
          { state: -0, sum__num: 7 },
          // Chart Data serializes date/datetime values as epoch-ms JSON
          // numbers before ECharts applies String(value).
          { state: JSON.parse('1788307200000'), sum__num: 8 },
          { state: JSON.parse('1788318245000'), sum__num: 9 },
          { state: JSON.parse('1699162200000'), sum__num: 10 },
          { state: JSON.parse('1699165800000'), sum__num: 11 },
          { state: '12345678-1234-5678-1234-567812345678', sum__num: 12 },
        ],
      },
    ],
    hooks: {},
  }) as unknown as EchartsBulletChartProps;
  const { echartOptions } = transformProps(props);
  const { data } = (echartOptions as { yAxis: { data: string[] } }).yAxis;
  expect(data).toEqual([
    'null',
    '',
    'true',
    'false',
    '12',
    '12.5',
    '0',
    '1788307200000',
    '1788318245000',
    '1699162200000',
    '1699165800000',
    '12345678-1234-5678-1234-567812345678',
  ]);
});

test('coerces JSON number boundaries through IEEE-754 before String', () => {
  const wireNumbers = [
    '9007199254740993',
    '9007199254740995',
    '1.0000000000000001',
    '1.0000000000000002',
    '1e20',
    '1e21',
    '1e-6',
    '1e-7',
    '1.7976931348623157e308',
    '1.7976931348623159e308',
    '-1e309',
    '-0',
  ].map(value => JSON.parse(value) as number);
  const props = new ChartProps({
    width: 800,
    height: 400,
    formData: { ...formData, groupby: ['state'] },
    theme: supersetTheme,
    queriesData: [
      {
        data: wireNumbers.map((state, index) => ({
          state,
          sum__num: index + 1,
        })),
      },
    ],
    hooks: {},
  }) as unknown as EchartsBulletChartProps;

  const { echartOptions } = transformProps(props);
  const { data } = (echartOptions as { yAxis: { data: string[] } }).yAxis;
  expect(data).toEqual([
    '9007199254740992',
    '9007199254740996',
    '1',
    '1.0000000000000002',
    '100000000000000000000',
    '1e+21',
    '0.000001',
    '1e-7',
    '1.7976931348623157e+308',
    'Infinity',
    '-Infinity',
    '0',
  ]);
});

test('splits into one bullet row per group value with shared markers', () => {
  const props = new ChartProps({
    width: 800,
    height: 400,
    formData: { ...formData, groupby: ['state'] },
    theme: supersetTheme,
    queriesData: [
      {
        data: [
          { state: 'CA', sum__num: 120 },
          { state: 'NY', sum__num: 90 },
        ],
      },
    ],
    hooks: {},
  }) as unknown as EchartsBulletChartProps;
  const { echartOptions } = transformProps(props);
  const { series, yAxis } = echartOptions as any;

  // one category and one bar value per group
  expect(yAxis.data).toEqual(['CA', 'NY']);
  expect(yAxis.axisLabel.show).toBe(true);
  expect(series[0].data).toEqual([120, 90]);

  // the same marker repeats on every row
  const marker = series.find((x: any) => x.symbol === 'triangle');
  expect(marker.data.map((d: any) => d.value)).toEqual([
    [150, 0],
    [150, 1],
  ]);

  // grouped bar tooltips name the row
  expect(series[0].tooltip.formatter({ dataIndex: 1 })).toContain('NY');
});

test('keeps exact-case dimensions and uses per-index fallbacks for short labels', () => {
  const { echartOptions } = transformProps(
    chartProps(
      {
        groupby: ['Region', 'region'],
        ranges: '100,200,300',
        rangeLabels: 'low',
        markers: '150,160',
        markerLabels: 'goal',
        markerLines: '250,260',
        markerLineLabels: 'stretch',
        showLabels: true,
        yAxisFormat: '.1f',
      },
      [{ Region: 1, region: 2, sum__num: 120 }],
    ),
  );
  type Label = { show?: boolean; formatter: () => string };
  const options = echartOptions as {
    yAxis: { data: string[] };
    series: Array<{
      type: string;
      symbol?: string;
      label?: Label;
      markArea?: { data: Array<[{ label: Label }, { xAxis: number }]> };
      markLine?: { data: Array<{ label: Label }> };
      data: Array<{ label?: Label }>;
    }>;
  };
  expect(options.yAxis.data).toEqual(['1, 2']);
  const bands = options.series[0].markArea?.data;
  expect(bands?.map(band => band[0].label.show)).toEqual([false, false, true]);
  expect(bands?.map(band => band[0].label.formatter())).toEqual([
    '',
    '',
    'low',
  ]);
  expect(
    options.series
      .filter(series => series.symbol === 'triangle')
      .map(series => series.label?.formatter()),
  ).toEqual(['goal', '160.0']);
  expect(
    options.series
      .filter(series => series.type === 'line')
      .map(series => series.markLine?.data[0].label.formatter()),
  ).toEqual(['stretch', '260.0']);
});

test('escapes literal comparison text in every Bullet tooltip', () => {
  const label = 'Users <30 & <img src=x>';
  const metric = '<b>Total <3</b>';
  const range = '<b>Range</b>';
  jest.mocked(t).mockReturnValueOnce(range);
  const value = '<b>120</b>';
  const yAxisFormat = 'bullet-tooltip-markup';
  getNumberFormatterRegistry().registerValue(
    yAxisFormat,
    new NumberFormatter({ id: yAxisFormat, formatFunc: () => value }),
  );
  const props = chartProps(
    {
      metric,
      yAxisFormat,
      rangeLabels: label,
      ranges: '200',
      markerLabels: label,
      markers: '150',
      groupby: ['group'],
    },
    [{ [metric]: 120, group: label }],
  );
  const { echartOptions } = transformProps(props);
  const series = echartOptions.series as Array<{
    tooltip?: { formatter: () => string };
    data: Array<{ tooltip?: { formatter: () => string } }>;
  }>;
  const tips = [
    series[0].tooltip!.formatter(),
    ...series.slice(1).flatMap(s => s.data.map(d => d.tooltip!.formatter())),
  ];
  getNumberFormatterRegistry().remove(yAxisFormat);
  tips.forEach(html => {
    const element = document.createElement('div');
    element.innerHTML = html;
    expect(element.textContent).toContain(label);
    expect(element.textContent).toContain(value);
    expect(element.querySelectorAll('b')).toHaveLength(1);
    expect(element.querySelector('img')).toBeNull();
  });
  const element = document.createElement('div');
  [element.innerHTML] = tips;
  expect(element.textContent).toContain(metric);
  expect(element.textContent).toContain(`${range}: ${label}`);
  expect(element.querySelector('b')).not.toBeNull();
});

test('applies custom range_colors to their bands, matched by original (pre-sort) range order', () => {
  const { echartOptions } = transformProps(
    chartProps({ rangeColors: ['#ff0000', '#00ff00', '#0000ff'] }),
  );
  const { series } = echartOptions as any;

  // bands are drawn largest-threshold-first (300, 200, 100), but colors
  // must stay pinned to their original range value (100 -> red, 200 ->
  // green, 300 -> blue), not to the post-sort draw order.
  const bandColors = series[0].markArea.data.map(
    (d: any) => d[0].itemStyle.color,
  );
  expect(bandColors).toEqual(['#0000ff', '#00ff00', '#ff0000']);
});

test('picks a contrasting label color for custom range fills', () => {
  const { echartOptions } = transformProps(
    chartProps({ showLabels: true, rangeColors: ['#000000', '#ffffff', ''] }),
  );
  const labelColors = (echartOptions as any).series[0].markArea.data.map(
    (d: any) => d[0].label.color,
  );
  // bands are drawn largest-threshold-first: unset, white, black
  expect(labelColors).toEqual([
    supersetTheme.colorTextSecondary,
    '#1f1f1f',
    '#ffffff',
  ]);
});

test('uses the nearest outer custom fill to pick an uncolored band label color', () => {
  const { echartOptions } = transformProps(
    chartProps({ showLabels: true, rangeColors: ['', '#000000', ''] }),
  );
  const labelColors = (echartOptions as any).series[0].markArea.data.map(
    (d: any) => d[0].label.color,
  );
  // drawn largest-first: unset (outermost), black, unset sitting on black
  expect(labelColors).toEqual([
    supersetTheme.colorTextSecondary,
    '#ffffff',
    '#ffffff',
  ]);
});

test('labels a translucent band from the opaque custom fill beneath it', () => {
  const { echartOptions } = transformProps(
    chartProps({ showLabels: true, rangeColors: ['#ffffff33', '#000000', ''] }),
  );
  const labelColors = (echartOptions as any).series[0].markArea.data.map(
    (d: any) => d[0].label.color,
  );
  // drawn largest-first: unset, black, translucent white over black
  expect(labelColors).toEqual([
    supersetTheme.colorTextSecondary,
    '#ffffff',
    '#ffffff',
  ]);
});

test('keeps the default label color for an opaque fill it cannot parse', () => {
  const { echartOptions } = transformProps(
    chartProps({
      showLabels: true,
      rangeColors: ['not-a-color', '#000000', ''],
    }),
  );
  const labelColors = (echartOptions as any).series[0].markArea.data.map(
    (d: any) => d[0].label.color,
  );
  // drawn largest-first: unset, black, an unparseable value covering the black band
  expect(labelColors).toEqual([
    supersetTheme.colorTextSecondary,
    '#ffffff',
    supersetTheme.colorTextSecondary,
  ]);
});

test('derives the label color from a named fill', () => {
  const { echartOptions } = transformProps(
    chartProps({ showLabels: true, rangeColors: ['yellow', '#000000', ''] }),
  );
  const labelColors = (echartOptions as any).series[0].markArea.data.map(
    (d: any) => d[0].label.color,
  );
  // drawn largest-first: unset, black, yellow covering the black band
  expect(labelColors).toEqual([
    supersetTheme.colorTextSecondary,
    '#ffffff',
    '#1f1f1f',
  ]);
});

test('derives the label color from the fill itself, including near-opaque alpha', () => {
  const { echartOptions } = transformProps(
    chartProps({
      showLabels: true,
      rangeColors: ['#000000fc', '#ffffff', '#00000033'],
    }),
  );
  const labelColors = (echartOptions as any).series[0].markArea.data.map(
    (d: any) => d[0].label.color,
  );
  // drawn largest-threshold-first: mostly transparent, white, near-opaque black
  expect(labelColors).toEqual([
    supersetTheme.colorTextSecondary,
    '#1f1f1f',
    '#ffffff',
  ]);
});

test('picks the dark foreground for a mid-tone fill where it actually contrasts better', () => {
  // '#999999' has WCAG relative luminance ~0.32: above the old, wrong 0.4
  // cutoff's "light" side, but well above the ~0.21 luminance where white
  // and the dark foreground actually have equal contrast against a fill.
  // The dark foreground (#1f1f1f) contrasts far better here (~5.8:1 vs
  // ~2.85:1), so it must be the one picked.
  const { echartOptions } = transformProps(
    chartProps({ showLabels: true, rangeColors: ['#999999'] }),
  );
  const labelColors = (echartOptions as any).series[0].markArea.data.map(
    (d: any) => d[0].label.color,
  );
  expect(labelColors[labelColors.length - 1]).toBe('#1f1f1f');
});

test('falls back to the default theme-token ramp when range_colors is absent (backward compatibility)', () => {
  const { echartOptions } = transformProps(chartProps());
  const { series } = echartOptions as any;

  const bandColors = series[0].markArea.data.map(
    (d: any) => d[0].itemStyle.color,
  );
  expect(bandColors).toEqual([
    supersetTheme.colorFillQuaternary,
    supersetTheme.colorFillTertiary,
    supersetTheme.colorFillSecondary,
  ]);
});

test('falls back to the default ramp for individual ranges left unset in range_colors', () => {
  const { echartOptions } = transformProps(
    chartProps({ rangeColors: ['', '#00ff00', ''] }),
  );
  const { series } = echartOptions as any;

  const bandColors = series[0].markArea.data.map(
    (d: any) => d[0].itemStyle.color,
  );
  // draw order is 300, 200, 100 -> only the 200 threshold (index 1) has a
  // custom color; the other two fall back to the ramp at their draw index.
  expect(bandColors).toEqual([
    supersetTheme.colorFillQuaternary,
    '#00ff00',
    supersetTheme.colorFillSecondary,
  ]);
});

test('drops a range value that overflows to Infinity instead of shifting range_colors onto the wrong bands', () => {
  // BulletRangeColorsControl parses `ranges` itself (dropping non-finite
  // tokens) to render one color row per threshold, so `rangeColors` here is
  // authored against only the two finite thresholds (100, 300) -- index 1
  // means "300", not "the third comma-separated token". `ranges` must drop
  // the same overflowing token the same way, or that color lands on the
  // wrong band.
  const { echartOptions } = transformProps(
    chartProps({
      ranges: '100,1e999,300',
      rangeColors: ['#ff0000', '#00ff00'],
    }),
  );
  const { series } = echartOptions as any;

  const bandColors = series[0].markArea.data.map(
    (d: any) => d[0].itemStyle.color,
  );
  expect(bandColors).toEqual(['#00ff00', '#ff0000']);
});

test('ignores range_colors when ranges is empty and the automatic fallback band is used', () => {
  const { echartOptions } = transformProps(
    chartProps({ ranges: '', rangeColors: ['#ff0000', '#00ff00'] }),
  );
  const { series } = echartOptions as any;

  const bandColors = series[0].markArea.data.map(
    (d: any) => d[0].itemStyle.color,
  );
  expect(bandColors).toEqual([supersetTheme.colorFillQuaternary]);
});

const targetRows = [
  { region: 'West', sum__num: 84, quota: 90 },
  { region: 'East', sum__num: 70, quota: 60 },
];

test('draws a target tick on each row that has a target value', () => {
  const { echartOptions } = transformProps(
    chartProps(
      {
        groupby: ['region'],
        targetMetric: 'quota',
        ranges: '50',
        markers: '',
        markerLines: '',
      },
      [...targetRows, { region: 'North', sum__num: 50, quota: null }],
    ),
  );
  const { series, xAxis } = echartOptions as any;

  const targets = series.find((s: any) => s.name === 'quota');
  expect(targets.data.map((d: any) => d.value)).toEqual([
    [90, 0],
    [60, 1],
  ]);
  // the axis stretches to fit the largest target
  expect(xAxis.max).toBe(90);
});

test('scales relative ranges with each row target', () => {
  const { echartOptions } = transformProps(
    chartProps(
      {
        groupby: ['region'],
        targetMetric: 'quota',
        ranges: '50,100',
        rangesRelative: true,
      },
      targetRows,
    ),
  );
  const { series } = echartOptions as any;

  // per-row bands replace the chart-wide markArea
  expect(series[0].markArea.data).toEqual([]);
  const bands = series.filter((s: any) => s.type === 'custom');
  // largest band first, one [start, end, row] item per row
  expect(bands[0].data).toEqual([
    [0, 90, 0],
    [0, 60, 1],
  ]);
  expect(bands[1].data).toEqual([
    [0, 45, 0],
    [0, 30, 1],
  ]);
});

test('treats relative ranges as absolute without a target metric', () => {
  const { echartOptions } = transformProps(
    chartProps({ ranges: '50,100', rangesRelative: true }),
  );
  const { series } = echartOptions as any;

  expect(series.filter((s: any) => s.type === 'custom')).toHaveLength(0);
  expect(series[0].markArea.data.map((d: any) => d[1].xAxis)).toEqual([
    100, 50,
  ]);
});

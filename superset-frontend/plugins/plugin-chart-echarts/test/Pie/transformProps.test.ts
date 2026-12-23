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
  getNumberFormatter,
  SqlaFormData,
} from '@superset-ui/core';
import { supersetTheme } from '@apache-superset/core/theme';
import { configure, t } from '@apache-superset/core/translation';
import type { PieSeriesOption } from 'echarts/charts';
import type { LegendComponentOption } from 'echarts/components';
import type {
  LabelFormatterCallback,
  CallbackDataParams,
} from 'echarts/types/src/util/types';
import transformProps, {
  parseParams,
  getArcBoundingBox,
  getPieLayout,
} from '../../src/Pie/transformProps';
import { EchartsPieChartProps, PieChartDataItem } from '../../src/Pie/types';
import { LegendOrientation, LegendType } from '../../src/types';
import { OpacityEnum } from '../../src/constants';
import { allEventHandlers } from '../../src/utils/eventHandlers';
import { measureTextWidth } from '../../src/utils/series';

const getGraphic = (transformed: ReturnType<typeof transformProps>) =>
  transformed.echartOptions.graphic as {
    type: string;
    x: number;
    y: number;
    style: { text: string; align: string; verticalAlign: string };
  };

const formData: SqlaFormData = {
  colorScheme: 'bnbColors',
  datasource: '3__table',
  granularity_sqla: 'ds',
  metric: 'sum__num',
  groupby: ['foo', 'bar'],
  viz_type: 'my_viz',
};
const chartProps = new ChartProps({
  formData,
  width: 800,
  height: 600,
  queriesData: [
    {
      data: [
        {
          foo: 'Sylvester',
          bar: 1,
          sum__num: 10,
          sum__num__contribution: 0.8,
        },
        { foo: 'Arnold', bar: 2, sum__num: 2.5, sum__num__contribution: 0.2 },
      ],
    },
  ],
  theme: supersetTheme,
});

test('Pie transformProps should transform chart props for viz', () => {
  expect(transformProps(chartProps as EchartsPieChartProps)).toEqual(
    expect.objectContaining({
      width: 800,
      height: 600,
      echartOptions: expect.objectContaining({
        series: [
          expect.objectContaining({
            avoidLabelOverlap: true,
            data: expect.arrayContaining([
              expect.objectContaining({
                name: 'Arnold, 2',
                value: 2.5,
              }),
              expect.objectContaining({
                name: 'Sylvester, 1',
                value: 10,
              }),
            ]),
          }),
        ],
      }),
    }),
  );
});

test('Pie transformProps renders every slice when a NULL group value is mixed with named ones', () => {
  // Regression guard for https://github.com/apache/superset/issues/33174:
  // a Pie chart whose groupby dimension contains a NULL/empty value alongside
  // named values reportedly dropped the named slices (or rendered only the
  // NULL one). This asserts the transform keeps one slice per row, mapping the
  // NULL group to the `<NULL>` placeholder and preserving every other slice.
  const nullMixedChartProps = new ChartProps({
    formData: {
      colorScheme: 'bnbColors',
      datasource: '3__table',
      granularity_sqla: 'ds',
      metric: 'sum__num',
      groupby: ['region'],
      viz_type: 'pie',
    } as SqlaFormData,
    width: 800,
    height: 600,
    queriesData: [
      {
        data: [
          { region: '국내', sum__num: 817280006121 },
          { region: '해외', sum__num: 118777753521 },
          { region: null, sum__num: 20596314924 },
        ],
      },
    ],
    theme: supersetTheme,
  });

  const [series] = transformProps(nullMixedChartProps as EchartsPieChartProps)
    .echartOptions.series as PieSeriesOption[];
  const data = series.data as PieChartDataItem[];

  // every input row must still produce a slice -- none are dropped
  expect(data).toHaveLength(3);
  expect(data.map(d => d.name)).toEqual(['국내', '해외', '<NULL>']);
  expect(data.map(d => d.value)).toEqual([
    817280006121, 118777753521, 20596314924,
  ]);
});

test('Pie transformProps honors an explicit List selection for plain legends with overlong labels', () => {
  const longLegendChartProps = new ChartProps({
    formData: {
      colorScheme: 'bnbColors',
      datasource: '3__table',
      granularity_sqla: 'ds',
      metric: 'sum__num',
      groupby: ['category'],
      viz_type: 'pie',
      legendType: LegendType.Plain,
      legendOrientation: LegendOrientation.Top,
      showLegend: true,
    } as SqlaFormData,
    width: 320,
    height: 600,
    queriesData: [
      {
        data: [
          {
            category: 'This is a very long pie legend label one',
            sum__num: 10,
          },
          {
            category: 'This is a very long pie legend label two',
            sum__num: 20,
          },
          {
            category: 'This is a very long pie legend label three',
            sum__num: 30,
          },
        ],
      },
    ],
    theme: supersetTheme,
  });

  const transformed = transformProps(
    longLegendChartProps as EchartsPieChartProps,
  );

  expect((transformed.echartOptions.legend as any).type).toBe(LegendType.Plain);
});

test('formatPieLabel should generate a valid pie chart label', () => {
  const numberFormatter = getNumberFormatter();
  const params = { name: 'My Label', value: 1234, percent: 12.34 };
  expect(
    parseParams({
      params,
      numberFormatter,
    }),
  ).toEqual(['My Label', '1.23k', '12.34%']);
  expect(
    parseParams({
      params: { ...params, name: '<NULL>' },
      numberFormatter,
    }),
  ).toEqual(['<NULL>', '1.23k', '12.34%']);
  expect(
    parseParams({
      params: { ...params, name: '<NULL>' },
      numberFormatter,
      sanitizeName: true,
    }),
  ).toEqual(['&lt;NULL&gt;', '1.23k', '12.34%']);
});

const params: CallbackDataParams = {
  componentType: '',
  componentSubType: '',
  componentIndex: 0,
  seriesType: 'pie',
  seriesIndex: 0,
  seriesId: 'seriesId',
  seriesName: 'test',
  name: 'Tablet',
  dataIndex: 0,
  data: {},
  value: 123456,
  percent: 55.5,
  $vars: [],
};

const getChartProps = (form: Partial<SqlaFormData>): EchartsPieChartProps => {
  const formData: SqlaFormData = {
    colorScheme: 'bnbColors',
    datasource: '3__table',
    granularity_sqla: 'ds',
    metric: 'sum__num',
    groupby: ['foo', 'bar'],
    viz_type: 'my_viz',
    ...form,
  };

  return new ChartProps({
    formData,
    width: 800,
    height: 600,
    queriesData: [
      {
        data: [
          { foo: 'Sylvester', bar: 1, sum__num: 10 },
          { foo: 'Arnold', bar: 2, sum__num: 2.5 },
        ],
      },
    ],
    theme: supersetTheme,
  }) as EchartsPieChartProps;
};

const format = (form: Partial<SqlaFormData>) => {
  const props = transformProps(getChartProps(form));
  expect(props).toEqual(
    expect.objectContaining({
      width: 800,
      height: 600,
      echartOptions: expect.objectContaining({
        series: [
          expect.objectContaining({
            avoidLabelOverlap: true,
            data: expect.arrayContaining([
              expect.objectContaining({
                name: 'Arnold, 2',
                value: 2.5,
              }),
              expect.objectContaining({
                name: 'Sylvester, 1',
                value: 10,
              }),
            ]),
            label: expect.objectContaining({
              formatter: expect.any(Function),
            }),
          }),
        ],
      }),
    }),
  );

  const formatter = (props.echartOptions.series as PieSeriesOption[])[0]!.label
    ?.formatter;

  return (formatter as LabelFormatterCallback)(params);
};

test('Pie label string template should generate a valid pie chart label with template', () => {
  expect(
    format({
      label_type: 'template',
      label_template: '{name}:{value}\n{percent}',
    }),
  ).toEqual('Tablet:123k\n55.50%');
});

test('Pie label string template should be formatted using the number formatter', () => {
  expect(
    format({
      label_type: 'template',
      label_template: '{name}:{value}\n{percent}',
      number_format: ',d',
    }),
  ).toEqual('Tablet:123,456\n55.50%');
});

test('Pie label string template should format percentages using a percentage number format', () => {
  expect(
    format({
      label_type: 'template',
      label_template: '{name}:{value}\n{percent}',
      number_format: '.1%',
    }),
  ).toEqual('Tablet:12345600.0%\n55.5%');
});

test('Pie label string template should use the default percentage format when number format is absent', () => {
  expect(
    format({
      label_type: 'template',
      label_template: '{name}:{value}\n{percent}',
      number_format: undefined,
    }),
  ).toEqual('Tablet:123k\n55.50%');
});

test('Pie label string template should be compatible with ECharts raw variable syntax', () => {
  expect(
    format({
      label_type: 'template',
      label_template: '{b}:{c}\n{d}',
      number_format: ',d',
    }),
  ).toEqual('Tablet:123456\n55.5');
});

const getChartPropsWithLegend = (
  showTotal = true,
  showLegend = true,
  legendOrientation = 'right',
  donut = true,
): EchartsPieChartProps => {
  const formData: SqlaFormData = {
    colorScheme: 'bnbColors',
    datasource: '3__table',
    granularity_sqla: 'ds',
    metric: 'sum__num',
    groupby: ['category'],
    viz_type: 'pie',
    show_total: showTotal,
    show_legend: showLegend,
    legend_orientation: legendOrientation,
    donut,
  };

  return new ChartProps({
    formData,
    width: 800,
    height: 600,
    queriesData: [
      {
        data: [
          { category: 'A', sum__num: 10, sum__num__contribution: 0.4 },
          { category: 'B', sum__num: 15, sum__num__contribution: 0.6 },
        ],
      },
    ],
    theme: supersetTheme,
  }) as EchartsPieChartProps;
};

test('Total value positioning with legends should center total text when legend is on the right', () => {
  const props = getChartPropsWithLegend(true, true, 'right', true);
  const graphic = getGraphic(transformProps(props));

  expect(graphic.type).toBe('text');
  expect(graphic.style.text).toContain('Total:');
  expect(graphic.style.align).toBe('center');
  expect(graphic.style.verticalAlign).toBe('middle');
  // Anchored on the pie origin, which shifts left of the container center
  // because the right legend narrows the series rect.
  expect(graphic.x).toBeLessThan(400);
  expect(graphic.y).toBe(300);
});

test('Total value positioning with legends should center total text when legend is on the left', () => {
  const props = getChartPropsWithLegend(true, true, 'left', true);
  const graphic = getGraphic(transformProps(props));

  // The left legend pads the rect, pushing the pie origin right.
  expect(graphic.x).toBeGreaterThan(400);
  expect(graphic.y).toBe(300);
});

test('Total value positioning with legends should center total text when legend is on top', () => {
  const props = getChartPropsWithLegend(true, true, 'top', true);
  const graphic = getGraphic(transformProps(props));

  expect(graphic.x).toBe(400);
  expect(graphic.y).toBeGreaterThan(300);
});

test('Total value positioning with legends should center total text when legend is on bottom', () => {
  const props = getChartPropsWithLegend(true, true, 'bottom', true);
  const graphic = getGraphic(transformProps(props));

  expect(graphic.x).toBe(400);
  expect(graphic.y).toBeLessThan(300);
});

test('Total value positioning with legends should center on the pie origin when no legend is shown', () => {
  const props = getChartPropsWithLegend(true, false, 'right', true);
  const graphic = getGraphic(transformProps(props));

  expect(graphic.x).toBe(400);
  expect(graphic.y).toBe(300);
  expect(graphic.style.verticalAlign).toBe('middle');
});

test('Total value positioning with legends should park total at the top of the rect for non-donut charts', () => {
  const props = getChartPropsWithLegend(true, true, 'right', false);
  const graphic = getGraphic(transformProps(props));

  expect(graphic.y).toBe(0);
  expect(graphic.style.verticalAlign).toBe('top');
  // Horizontally centered over the narrowed rect, not the container.
  expect(graphic.x).toBeLessThan(400);
});

test('Total value positioning with legends should not show total graphic when showTotal is false', () => {
  const props = getChartPropsWithLegend(false, true, 'right', true);
  const transformed = transformProps(props);

  expect(transformed.echartOptions.graphic).toBeNull();
});

const otherDefaultFormData: SqlaFormData = {
  colorScheme: 'bnbColors',
  datasource: '3__table',
  granularity_sqla: 'ds',
  metric: 'metric',
  groupby: ['foo', 'bar'],
  viz_type: 'my_viz',
};

const getOtherChartProps = (formData: Partial<SqlaFormData>) =>
  new ChartProps({
    formData: {
      ...otherDefaultFormData,
      ...formData,
    },
    width: 800,
    height: 600,
    queriesData: [
      {
        data: [
          {
            foo: 'foo 1',
            bar: 'bar 1',
            metric: 1,
            metric__contribution: 1 / 15, // 6.7%
          },
          {
            foo: 'foo 2',
            bar: 'bar 2',
            metric: 2,
            metric__contribution: 2 / 15, // 13.3%
          },
          {
            foo: 'foo 3',
            bar: 'bar 3',
            metric: 3,
            metric__contribution: 3 / 15, // 20%
          },
          {
            foo: 'foo 4',
            bar: 'bar 4',
            metric: 4,
            metric__contribution: 4 / 15, // 26.7%
          },
          {
            foo: 'foo 5',
            bar: 'bar 5',
            metric: 5,
            metric__contribution: 5 / 15, // 33.3%
          },
        ],
      },
    ],
    theme: supersetTheme,
  });

test('Other category generates Other category', () => {
  const chartProps = getOtherChartProps({
    threshold_for_other: 20,
  });
  const transformed = transformProps(chartProps as EchartsPieChartProps);
  const series = transformed.echartOptions.series as PieSeriesOption[];
  const data = series[0].data as PieChartDataItem[];
  expect(data).toHaveLength(4);
  expect(data[0].value).toBe(3);
  expect(data[1].value).toBe(4);
  expect(data[2].value).toBe(5);
  expect(data[3].value).toBe(1 + 2);
  expect(data[3].name).toBe('Other');
  expect(data[3].isOther).toBe(true);
});

const legendDefaultFormData: SqlaFormData = {
  colorScheme: 'bnbColors',
  datasource: '3__table',
  granularity_sqla: 'ds',
  metric: 'metric',
  groupby: ['foo', 'bar'],
  viz_type: 'my_viz',
};

const getLegendChartProps = (formData: Partial<SqlaFormData>) =>
  new ChartProps({
    formData: {
      ...legendDefaultFormData,
      ...formData,
    },
    width: 800,
    height: 600,
    queriesData: [
      {
        data: [
          {
            foo: 'A foo',
            bar: 'A bar',
            metric: 1,
          },
          {
            foo: 'D foo',
            bar: 'D bar',
            metric: 2,
          },

          {
            foo: 'C foo',
            bar: 'C bar',
            metric: 3,
          },
          {
            foo: 'B foo',
            bar: 'B bar',
            metric: 4,
          },

          {
            foo: 'E foo',
            bar: 'E bar',
            metric: 5,
          },
        ],
      },
    ],
    theme: supersetTheme,
  });

test('legend sorting sort legend by data', () => {
  const chartProps = getLegendChartProps({
    legendSort: null,
  });
  const transformed = transformProps(chartProps as EchartsPieChartProps);

  expect((transformed.echartOptions.legend as any).data).toEqual([
    'A foo, A bar',
    'D foo, D bar',
    'C foo, C bar',
    'B foo, B bar',
    'E foo, E bar',
  ]);
});

const getOtherCollisionProps = (selectedValues?: string[]) => {
  const setDataMask = jest.fn();
  const transformed = transformProps(
    new ChartProps({
      formData: {
        colorScheme: 'bnbColors',
        datasource: '3__table',
        granularity_sqla: 'ds',
        metric: 'metric',
        groupby: ['category'],
        viz_type: 'pie',
        threshold_for_other: 10,
      } as SqlaFormData,
      width: 800,
      height: 600,
      emitCrossFilters: true,
      hooks: { setDataMask },
      filterState: selectedValues ? { selectedValues } : {},
      queriesData: [
        {
          data: [
            // Real categories spelled like keys of the aggregated slice
            ['__other__Other', 40],
            ['__other____other__Other', 30],
            ['Other', 20],
            ['SmallA', 5],
            ['SmallB', 5],
          ].map(([category, metric]) => ({
            category,
            metric,
            metric__contribution: Number(metric) / 100,
          })),
        },
      ],
      theme: supersetTheme,
    }) as EchartsPieChartProps,
  );
  const [{ data }] = transformed.echartOptions.series as {
    data: PieChartDataItem[];
  }[];
  return { transformed, data, setDataMask };
};

test.each([
  [0, ['__other__Other']],
  [1, ['__other____other__Other']],
  [2, ['Other']],
  [3, ['SmallA', 'SmallB']],
])(
  'pie slice %i keeps its own cross-filter identity next to the Other slice',
  (sliceIndex, expectedCategories) => {
    const { transformed, data, setDataMask } = getOtherCollisionProps();
    const slice = data[sliceIndex];
    allEventHandlers(transformed).click({ name: slice.name, data: slice });

    expect(setDataMask).toHaveBeenCalledTimes(1);
    const [[{ extraFormData, filterState }]] = setDataMask.mock.calls;
    expect(extraFormData.filters).toEqual([
      { col: 'category', op: 'IN', val: expectedCategories },
    ]);

    // Feeding the emitted state back in restores exactly the clicked slice
    const restored = getOtherCollisionProps(filterState.selectedValues);
    expect(Object.keys(restored.transformed.selectedValues)).toEqual([
      String(sliceIndex),
    ]);
    expect(restored.data.map(({ itemStyle }) => itemStyle.opacity)).toEqual(
      data.map((_, index) =>
        index === sliceIndex
          ? OpacityEnum.NonTransparent
          : OpacityEnum.SemiTransparent,
      ),
    );

    // Clicking the restored slice again clears the cross-filter
    allEventHandlers(restored.transformed).click({
      name: slice.name,
      data: restored.data[sliceIndex],
    });
    expect(restored.setDataMask).toHaveBeenCalledWith({
      extraFormData: { filters: [] },
      filterState: { value: null, selectedValues: null },
    });
  },
);

test('a saved Other selection still highlights under a translated label', () => {
  const { transformed, data, setDataMask } = getOtherCollisionProps();
  const otherIndex = data.findIndex(({ isOther }) => isOther);
  allEventHandlers(transformed).click({
    name: data[otherIndex].name,
    data: data[otherIndex],
  });
  const [[{ filterState }]] = setDataMask.mock.calls;

  configure({
    languagePack: {
      domain: 'superset',
      locale_data: {
        superset: {
          '': {
            domain: 'superset',
            lang: 'fr',
            plural_forms: 'nplurals=2; plural=(n != 1)',
          },
          Other: ['Autre'],
        },
      },
    },
  });
  try {
    const restored = getOtherCollisionProps(filterState.selectedValues);
    expect(restored.data[otherIndex].name).toBe('Autre');
    expect(Object.keys(restored.transformed.selectedValues)).toEqual([
      String(otherIndex),
    ]);
    expect(restored.data[otherIndex].itemStyle.opacity).toBe(
      OpacityEnum.NonTransparent,
    );
  } finally {
    configure();
  }
});

test('keeps a NULL metric as NULL while converting numeric strings', () => {
  const transformed = transformProps(
    new ChartProps({
      formData: {
        colorScheme: 'bnbColors',
        datasource: '3__table',
        granularity_sqla: 'ds',
        metric: 'metric',
        groupby: ['category'],
        viz_type: 'pie',
      } as SqlaFormData,
      width: 800,
      height: 600,
      queriesData: [
        {
          data: [
            { category: 'A', metric: '7' },
            { category: 'B', metric: null },
            { category: 'C', metric: 3 },
          ],
        },
      ],
      theme: supersetTheme,
    }) as EchartsPieChartProps,
  );
  const [{ data }] = transformed.echartOptions.series as {
    data: PieChartDataItem[];
  }[];

  expect(data.map(({ name, value }) => [name, value])).toEqual([
    ['A', 7],
    ['B', null],
    ['C', 3],
  ]);
});

test('legend sorting sort legend by label ascending', () => {
  const chartProps = getLegendChartProps({
    legendSort: 'asc',
  });
  const transformed = transformProps(chartProps as EchartsPieChartProps);

  expect((transformed.echartOptions.legend as any).data).toEqual([
    'A foo, A bar',
    'B foo, B bar',
    'C foo, C bar',
    'D foo, D bar',
    'E foo, E bar',
  ]);
});

test('legend sorting sort legend by label descending', () => {
  const chartProps = getLegendChartProps({
    legendSort: 'desc',
  });
  const transformed = transformProps(chartProps as EchartsPieChartProps);

  expect((transformed.echartOptions.legend as any).data).toEqual([
    'E foo, E bar',
    'D foo, D bar',
    'C foo, C bar',
    'B foo, B bar',
    'A foo, A bar',
  ]);
});

const LONG_CATEGORY = 'A very long category name that keeps on going';
const OTHER_LONG_CATEGORY = 'Another very long category name for the pie';

const getLongNameChartProps = (form: Partial<SqlaFormData> = {}, width = 800) =>
  new ChartProps({
    formData: {
      colorScheme: 'bnbColors',
      datasource: '3__table',
      granularity_sqla: 'ds',
      metric: 'sum__num',
      groupby: ['category'],
      viz_type: 'pie',
      show_labels: true,
      ...form,
    } as SqlaFormData,
    width,
    height: 600,
    queriesData: [
      {
        data: [
          { category: LONG_CATEGORY, sum__num: 10 },
          { category: OTHER_LONG_CATEGORY, sum__num: 20 },
        ],
      },
    ],
    theme: supersetTheme,
  }) as EchartsPieChartProps;

const formatLongNameLabel = (
  form: Partial<SqlaFormData>,
  name = LONG_CATEGORY,
) => {
  const formatter = (
    transformProps(getLongNameChartProps(form)).echartOptions
      .series as PieSeriesOption[]
  )[0]!.label?.formatter;
  if (typeof formatter !== 'function') {
    throw new Error('Expected a pie label formatter function');
  }
  return formatter({
    name,
    value: 10,
    percent: 33.3,
  } as CallbackDataParams);
};

const getLongNameLegend = (form: Partial<SqlaFormData> = {}, width = 800) =>
  transformProps(getLongNameChartProps(form, width)).echartOptions
    .legend as LegendComponentOption;

test('pie labels are unchanged when label_max_width is 0', () => {
  expect(
    formatLongNameLabel({ label_max_width: 0, label_overflow: 'truncate' }),
  ).toBe(LONG_CATEGORY);
});

test('pie labels never set ECharts label.width, keeping its viewport-aware limit', () => {
  const { label } = (
    transformProps(
      getLongNameChartProps({
        label_max_width: 120,
        label_overflow: 'truncate',
        labels_outside: true,
      }),
    ).echartOptions.series as PieSeriesOption[]
  )[0]!;
  expect(label).not.toHaveProperty('width');
  expect(label).not.toHaveProperty('overflow');
  expect(label).toEqual(
    expect.objectContaining({ fontSize: supersetTheme.fontSizeSM }),
  );
});

test('pie labels are truncated with an ellipsis to fit label_max_width', () => {
  const formatted = formatLongNameLabel({
    label_max_width: 120,
    label_overflow: 'truncate',
  });
  expect(formatted).toMatch(/\.\.\.$/);
  expect(LONG_CATEGORY.startsWith(formatted.slice(0, -3))).toBe(true);
  expect(measureTextWidth(formatted, supersetTheme)).toBeLessThanOrEqual(120);
});

test('pie labels default to truncation when label_overflow is not set', () => {
  expect(formatLongNameLabel({ label_max_width: 120 })).toMatch(/\.\.\.$/);
});

test('pie labels wrap onto lines that each fit label_max_width when breaking', () => {
  const formatted = formatLongNameLabel({
    label_max_width: 80,
    label_overflow: 'break',
  });
  const lines = formatted.split('\n');
  expect(lines.length).toBeGreaterThan(1);
  expect(lines.join(' ')).toBe(LONG_CATEGORY);
  lines.forEach(line =>
    expect(measureTextWidth(line, supersetTheme)).toBeLessThanOrEqual(80),
  );
});

test('pie label overflow keeps the line structure of multiline templates', () => {
  const formatted = formatLongNameLabel({
    label_max_width: 100,
    label_overflow: 'truncate',
    label_type: 'template',
    label_template: '{name}\n{percent}',
  });
  const [nameLine, percentLine, ...rest] = formatted.split('\n');
  expect(rest).toEqual([]);
  expect(nameLine).toMatch(/\.\.\.$/);
  expect(percentLine).toBe('33.30%');
});

test('pie legend truncates long names and shows them in a tooltip', () => {
  const legend = getLongNameLegend();
  // 800px wide scroll legend with selectors: well above the 250px cap.
  expect(legend.textStyle).toEqual({ overflow: 'truncate', width: 250 });
  const formatter = legend.tooltip?.formatter;
  expect(typeof formatter).toBe('function');
  expect(
    typeof formatter === 'function' &&
      formatter(
        {
          componentType: 'legend',
          legendIndex: 0,
          name: `${LONG_CATEGORY} ${LONG_CATEGORY} ${LONG_CATEGORY}`,
          $vars: ['name'],
        },
        '',
      ),
  ).toBe(`${LONG_CATEGORY} ${LONG_CATEGORY} ${LONG_CATEGORY}`);
});

test('pie legend text budget shrinks on narrow charts to leave room for legend controls', () => {
  const legend = getLongNameLegend({}, 300);
  // 300 - 16 gutter - 30 icon/gap - 80 pager - 122 selectors = 52
  expect(legend.textStyle).toEqual({ overflow: 'truncate', width: 52 });
});

test('pie vertical legends are truncated to the margin reserved for them', () => {
  const legend = getLongNameLegend({
    legendOrientation: LegendOrientation.Left,
    legendType: LegendType.Scroll,
    legendMargin: 150,
  });
  // 150px margin - 45px gutter
  expect(legend.textStyle).toEqual({ overflow: 'truncate', width: 105 });
  expect(legend.tooltip).toEqual(expect.objectContaining({ show: true }));
});

test('pie legend keeps the hidden-slice legend state', () => {
  const props = getLongNameChartProps();
  props.legendState = { [LONG_CATEGORY]: false };
  const legend = transformProps(props).echartOptions
    .legend as LegendComponentOption;
  expect(legend.selected).toEqual({ [LONG_CATEGORY]: false });
});

test('pie charts with a legend expose full slice names through ECharts ARIA', () => {
  expect(transformProps(getLongNameChartProps()).echartOptions.aria).toEqual({
    enabled: true,
    label: { data: { maxCount: 2 } },
  });
  expect(
    transformProps(getLongNameChartProps({ show_legend: false })).echartOptions
      .aria,
  ).toBeUndefined();
});

const getAngleChartProps = (
  donut: boolean,
  sweptAngle: number,
  startAngle: number = 180,
) => {
  const formData: SqlaFormData = {
    colorScheme: 'bnbColors',
    datasource: '3__table',
    granularity_sqla: 'ds',
    metric: 'sum__num',
    groupby: ['category'],
    viz_type: 'pie',
    donut,
    startAngle,
    sweptAngle,
    show_total: true,
    show_legend: false,
  };

  return new ChartProps({
    formData,
    width: 800,
    height: 600,
    queriesData: [
      {
        data: [
          { category: 'A', sum__num: 10, sum__num__contribution: 0.5 },
          { category: 'B', sum__num: 10, sum__num__contribution: 0.5 },
        ],
      },
    ],
    theme: supersetTheme,
  }) as EchartsPieChartProps;
};

const getSeries = (props: EchartsPieChartProps) =>
  transformProps(props).echartOptions.series as PieSeriesOption[];

test('keeps ECharts default layout for a full donut', () => {
  const series = getSeries(getAngleChartProps(true, 360, 90));
  expect(series[0].center).toEqual([400, 300]);
  expect(series[0].radius).toEqual(['30%', '70%']);
});

test('recenters and scales up a top half-donut', () => {
  // Bounding box is 2 wide x 1 tall, so an 800x600 canvas fits a radius
  // basis of min(800/2, 600/1) = 400 instead of 300: scale 4/3.
  const series = getSeries(getAngleChartProps(true, 180, 180));
  expect(series[0].center).toEqual([400, 440]);
  expect(series[0].radius).toEqual(['40%', '93.33%']);
});

test('recenters a bottom half-donut upwards', () => {
  const series = getSeries(getAngleChartProps(true, 180, 0));
  expect(series[0].center).toEqual([400, 160]);
});

test('recenters a right half-donut leftwards without scaling', () => {
  // A lateral half is 1 wide x 2 tall; height binds at the full-circle
  // basis, so the radius stays put and only the center shifts.
  const series = getSeries(getAngleChartProps(true, 180, 90));
  expect(series[0].center).toEqual([295, 300]);
  expect(series[0].radius).toEqual(['30%', '70%']);
});

test('recenters a left half-donut rightwards', () => {
  const series = getSeries(getAngleChartProps(true, 180, 270));
  expect(series[0].center).toEqual([505, 300]);
});

test('recenters non-cardinal start angles too', () => {
  const series = getSeries(getAngleChartProps(true, 180, 170));
  expect(series[0].center).not.toEqual([400, 300]);
});

test('scales a quarter donut to the fit cap', () => {
  const series = getSeries(getAngleChartProps(true, 90, 180));
  expect(series[0].center).toEqual([610, 510]);
  expect(series[0].radius).toEqual(['60%', '140%']);
});

test('passes startAngle through and derives endAngle from the sweep', () => {
  const series = getSeries(getAngleChartProps(true, 180, 90));
  expect(series[0].startAngle).toBe(90);
  expect(series[0].endAngle).toBe(-90);
});

test('anchors the total on the pie origin for a top half-donut', () => {
  const graphic = getGraphic(
    transformProps(getAngleChartProps(true, 180, 180)),
  );
  expect(graphic.x).toBe(400);
  expect(graphic.y).toBe(440);
});

test.each([
  ['full circle', 90, 360, 0.3, { minX: -1, maxX: 1, minY: -1, maxY: 1 }],
  ['top half', 180, 180, 0, { minX: -1, maxX: 1, minY: 0, maxY: 1 }],
  ['bottom half', 0, 180, 0, { minX: -1, maxX: 1, minY: -1, maxY: 0 }],
  ['right half', 90, 180, 0, { minX: 0, maxX: 1, minY: -1, maxY: 1 }],
  ['left half', 270, 180, 0, { minX: -1, maxX: 0, minY: -1, maxY: 1 }],
  ['top-left quarter', 180, 90, 0.5, { minX: -1, maxX: 0, minY: 0, maxY: 1 }],
])('getArcBoundingBox: %s', (_label, start, sweep, inner, expected) => {
  const box = getArcBoundingBox(start, sweep, inner);
  expect(box.minX).toBeCloseTo(expected.minX, 10);
  expect(box.maxX).toBeCloseTo(expected.maxX, 10);
  expect(box.minY).toBeCloseTo(expected.minY, 10);
  expect(box.maxY).toBeCloseTo(expected.maxY, 10);
});

test('getArcBoundingBox includes inner arc endpoints for narrow donuts', () => {
  // A 20-degree sliver straddling 12 o'clock: the lowest point of the
  // annular sector is an inner endpoint, not an outer one.
  const box = getArcBoundingBox(100, 20, 0.5);
  expect(box.minY).toBeCloseTo(0.5 * Math.sin((80 * Math.PI) / 180), 10);
  expect(box.maxY).toBeCloseTo(1, 10);
});

test('getPieLayout centers the bounding box within legend padding', () => {
  const layout = getPieLayout({
    width: 800,
    height: 600,
    padding: { top: 0, bottom: 0, left: 0, right: 200 },
    startAngle: 90,
    sweptAngle: 360,
    donut: true,
    innerRadius: 30,
    outerRadius: 70,
  });
  // Rect is 600x600; the pie centers within it and the total anchor is
  // reported in container coordinates.
  expect(layout.center).toEqual([300, 300]);
  expect(layout.totalAnchor).toEqual({ x: 300, y: 300 });
});

test('clamps the total anchor into the arc box for narrow arcs', () => {
  // A 20-degree sliver's pie origin falls far below the drawn wedge; the
  // anchor must stay within the arc's bounding box so the text is visible.
  const graphic = getGraphic(transformProps(getAngleChartProps(true, 20, 100)));
  expect(graphic.x).toBe(400);
  expect(graphic.y).toBeCloseTo(421.37, 1);
});

// The Cartodiagram transforms props without a size and renders each pie at
// a zoom-dependent size later.
const getUnsizedAngleChartProps = (
  donut: boolean,
  sweptAngle: number,
  startAngle?: number,
) =>
  ({
    ...getAngleChartProps(donut, sweptAngle, startAngle),
    width: null,
    height: null,
  }) as unknown as EchartsPieChartProps;

test('centers a full pie with percentages when the chart size is unknown', () => {
  const series = getSeries(getUnsizedAngleChartProps(false, 360, 90));
  expect(series[0].center).toEqual(['50%', '50%']);
  expect(series[0].radius).toEqual(['0%', '70%']);
});

test('recenters a top half-donut with percentages when the chart size is unknown', () => {
  // Laid out in a square rect: the 2x1 box doesn't scale, and the origin
  // shifts down by half the box height (0.5 * 70% of the 50% basis).
  const series = getSeries(getUnsizedAngleChartProps(true, 180, 180));
  expect(series[0].center).toEqual(['50%', '67.5%']);
  expect(series[0].radius).toEqual(['30%', '70%']);
});

test('anchors the total on the pie origin when the chart size is unknown', () => {
  const donutGraphic = getGraphic(
    transformProps(getUnsizedAngleChartProps(true, 360, 90)),
  );
  expect(donutGraphic).toMatchObject({
    type: 'group',
    left: '50%',
    top: '50%',
    bounding: 'raw',
  });
  expect(donutGraphic).not.toHaveProperty('x');

  // The text is centered on the group's origin, not offset by its own size.
  const halfDonutGraphic = getGraphic(
    transformProps(getUnsizedAngleChartProps(true, 180, 180)),
  ) as unknown as {
    left: string;
    top: string;
    children: ReturnType<typeof getGraphic>[];
  };
  expect(halfDonutGraphic).toMatchObject({ left: '50%', top: '67.5%' });
  expect(halfDonutGraphic.children[0]).toMatchObject({
    type: 'text',
    style: { align: 'center', verticalAlign: 'middle' },
  });
  expect(halfDonutGraphic.children[0]).not.toHaveProperty('left');

  const pieGraphic = getGraphic(
    transformProps(getUnsizedAngleChartProps(false, 360, 90)),
  );
  expect(pieGraphic).toMatchObject({ left: 'center', top: 0 });
  expect(pieGraphic.style.verticalAlign).toBe('top');
});

test('clamps the percentage total anchor for narrow arcs when the chart size is unknown', () => {
  const graphic = getGraphic(
    transformProps(getUnsizedAngleChartProps(true, 20, 100)),
  );
  expect(graphic).toMatchObject({ left: '50%', top: '70.23%' });
});

test('getPieLayout returns a percentage total anchor when the chart size is unknown', () => {
  const layout = getPieLayout({
    width: null,
    height: null,
    padding: { top: 0, bottom: 0, left: 0, right: 0 },
    startAngle: 90,
    sweptAngle: 360,
    donut: true,
    innerRadius: 30,
    outerRadius: 70,
  });
  expect(layout.center).toEqual(['50%', '50%']);
  expect(layout.radius).toEqual(['30%', '70%']);
  expect(layout.totalAnchor).toEqual({ left: '50%', top: '50%' });
});

const getDynamicTotalChartProps = ({
  showTotal = true,
  donut = true,
  legendState,
  filterState,
  formData = {},
  queriesData,
}: {
  showTotal?: boolean;
  donut?: boolean;
  legendState?: Record<string, boolean>;
  filterState?: { selectedValues?: string[] };
  formData?: Partial<SqlaFormData>;
  queriesData?: Array<{ data: Array<Record<string, string | number>> }>;
} = {}): EchartsPieChartProps =>
  new ChartProps({
    formData: {
      colorScheme: 'bnbColors',
      datasource: '3__table',
      granularity_sqla: 'ds',
      metric: 'sum__num',
      groupby: ['category'],
      viz_type: 'pie',
      show_total: showTotal,
      donut,
      ...formData,
    } as SqlaFormData,
    width: 800,
    height: 600,
    queriesData: queriesData || [
      {
        data: [
          { category: 'A', sum__num: 10, sum__num__contribution: 0.1 },
          { category: 'B', sum__num: 20, sum__num__contribution: 0.2 },
          { category: 'C', sum__num: 30, sum__num__contribution: 0.3 },
          { category: 'D', sum__num: 40, sum__num__contribution: 0.4 },
        ],
      },
    ],
    theme: supersetTheme,
    legendState,
    filterState,
  }) as EchartsPieChartProps;

test('dynamic total sums all slices when legendState is undefined or all visible', () => {
  const propsUndefined = getDynamicTotalChartProps();
  expect(getGraphic(transformProps(propsUndefined)).style.text).toBe(
    'Total: 100',
  );

  const propsAllTrue = getDynamicTotalChartProps({
    legendState: { A: true, B: true, C: true, D: true },
  });
  expect(getGraphic(transformProps(propsAllTrue)).style.text).toBe(
    'Total: 100',
  );
});

test('dynamic total updates when one category is hidden', () => {
  const props = getDynamicTotalChartProps({
    legendState: { B: false },
  });
  const graphic = getGraphic(transformProps(props));
  expect(graphic.style.text).toBe('Total: 80');
});

test('dynamic total works on both donut and standard pie', () => {
  const donutProps = getDynamicTotalChartProps({
    donut: true,
    legendState: { A: false },
  });
  const donutGraphic = getGraphic(transformProps(donutProps));
  expect(donutGraphic.style.text).toBe('Total: 90');

  const pieProps = getDynamicTotalChartProps({
    donut: false,
    legendState: { A: false },
  });
  const pieGraphic = getGraphic(transformProps(pieProps));
  expect(pieGraphic.style.text).toBe('Total: 90');
});

test('dynamic total treats slices omitted from partial legendState as visible', () => {
  const props = getDynamicTotalChartProps({
    legendState: { A: true, C: false },
  });
  const graphic = getGraphic(transformProps(props));
  // A(10) + B(20) + D(40) = 70
  expect(graphic.style.text).toBe('Total: 70');
});

test('dynamic total displays Total: 0 when all slices are hidden in legendState', () => {
  const props = getDynamicTotalChartProps({
    legendState: { A: false, B: false, C: false, D: false },
  });
  const graphic = getGraphic(transformProps(props));
  expect(graphic.style.text).toBe('Total: 0');
});

test('dynamic total reflects legend isolation (single visible slice)', () => {
  const props = getDynamicTotalChartProps({
    legendState: { A: true, B: false, C: false, D: false },
  });
  expect(getGraphic(transformProps(props)).style.text).toBe('Total: 10');
});

test('dynamic total excludes or includes Other category value based on legendState when threshold_for_other is used', () => {
  const otherQueriesData = [
    {
      data: [
        { category: 'A', sum__num: 40, sum__num__contribution: 0.4 },
        { category: 'B', sum__num: 35, sum__num__contribution: 0.35 },
        { category: 'C', sum__num: 15, sum__num__contribution: 0.15 },
        { category: 'D', sum__num: 10, sum__num__contribution: 0.1 },
      ],
    },
  ];

  // Keeping Other visible (no legendState or Other: true) includes otherSum (25)
  const propsOtherVisible = getDynamicTotalChartProps({
    formData: { threshold_for_other: 20 },
    queriesData: otherQueriesData,
    legendState: { [t('Other')]: true },
  });
  expect(getGraphic(transformProps(propsOtherVisible)).style.text).toBe(
    'Total: 100',
  );

  // Hiding regular category 'A' while Other is visible
  const propsHideA = getDynamicTotalChartProps({
    formData: { threshold_for_other: 20 },
    queriesData: otherQueriesData,
    legendState: { A: false },
  });
  expect(getGraphic(transformProps(propsHideA)).style.text).toBe('Total: 60');

  // Hiding Other in legendState excludes otherSum (25)
  const propsOtherHidden = getDynamicTotalChartProps({
    formData: { threshold_for_other: 20 },
    queriesData: otherQueriesData,
    legendState: { [t('Other')]: false },
  });
  expect(getGraphic(transformProps(propsOtherHidden)).style.text).toBe(
    'Total: 75',
  );
});

test('dynamic total does not affect total value when filterState.selectedValues is set', () => {
  const propsWithFilter = getDynamicTotalChartProps({
    filterState: { selectedValues: ['A'] },
  });
  expect(getGraphic(transformProps(propsWithFilter)).style.text).toBe(
    'Total: 100',
  );

  const propsWithFilterAndLegend = getDynamicTotalChartProps({
    filterState: { selectedValues: ['A'] },
    legendState: { B: false },
  });
  expect(getGraphic(transformProps(propsWithFilterAndLegend)).style.text).toBe(
    'Total: 80',
  );
});

test('dynamic total keeps graphic as null when showTotal is false regardless of legendState', () => {
  const props = getDynamicTotalChartProps({
    showTotal: false,
    legendState: { A: false },
  });
  const transformed = transformProps(props);
  expect(transformed.echartOptions.graphic).toBeNull();
});

const getTooltipRow = (verboseMap?: Record<string, string>) => {
  const props = new ChartProps({
    formData: {
      colorScheme: 'bnbColors',
      datasource: '3__table',
      granularity_sqla: 'ds',
      metric: 'sum__num',
      groupby: ['category'],
      viz_type: 'pie',
    } as SqlaFormData,
    width: 800,
    height: 600,
    datasource: verboseMap ? { verboseMap } : {},
    queriesData: [
      {
        data: [
          { category: 'A', sum__num: 10 },
          { category: 'B', sum__num: 30 },
        ],
      },
    ],
    theme: supersetTheme,
  }) as EchartsPieChartProps;
  const tooltip = transformProps(props).echartOptions.tooltip as {
    formatter: (params: unknown) => string;
  };
  return tooltip.formatter({
    name: 'A',
    value: 10,
    percent: 25,
    data: { name: 'A', value: 10 },
  });
};

test('pie tooltip shows the saved metric label from the verbose map', () => {
  const html = getTooltipRow({ sum__num: 'Total Births' });
  expect(html).toContain('Total Births');
  expect(html).not.toContain('sum__num');
});

test('pie tooltip falls back to the metric name without a verbose label', () => {
  expect(getTooltipRow()).toContain('sum__num');
});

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
import type { SupersetTheme } from '@apache-superset/core/theme';
import { init } from 'echarts';
import { themedOption } from './themedOption';

const theme = {
  colorText: '#eee',
  colorTextSecondary: '#aaa',
  colorTextDisabled: '#666',
  colorTextHeading: '#fff',
  colorBgContainer: '#141414',
  colorBgElevated: '#1f1f1f',
  colorBorder: '#444',
  colorBorderSecondary: '#333',
  colorSplit: '#333',
  colorPrimary: '#20a7c9',
  fontFamily: 'Inter',
  sizeUnit: 4,
} as unknown as SupersetTheme;

test('styles text and only the components the option uses', () => {
  const option = themedOption(
    {
      title: { text: 'T' },
      xAxis: { type: 'category' },
      series: [{ type: 'bar' }],
    },
    theme,
    ['#111', '#222'],
  );

  expect(option.color).toEqual(['#111', '#222']);
  expect(option.textStyle).toEqual({ color: '#eee', fontFamily: 'Inter' });
  expect(option.title).toMatchObject({
    text: 'T',
    textStyle: { color: '#eee' },
  });
  expect(option.xAxis).toMatchObject({
    type: 'category',
    axisLabel: { color: '#aaa' },
  });
  expect(option).not.toHaveProperty('yAxis');
  expect(option).not.toHaveProperty('calendar');
});

test('outlines series labels in the background color unless set', () => {
  const option = themedOption(
    {
      series: [
        { type: 'bar', label: { show: true } },
        { type: 'bar', label: { textBorderColor: 'red' } },
      ],
    },
    theme,
    [],
  );

  expect(option.series).toEqual([
    { type: 'bar', label: { show: true, textBorderColor: '#141414' } },
    { type: 'bar', label: { textBorderColor: 'red' } },
  ]);
});

test('colors labels outside shapes with the theme text color', () => {
  const option = themedOption(
    {
      series: [
        { type: 'bar', label: { show: true, position: 'top' } },
        { type: 'bar', label: { show: true, position: 'inside' } },
        { type: 'pie', label: { show: true } },
      ],
    },
    theme,
    [],
  );

  expect(option.series).toEqual([
    {
      type: 'bar',
      label: {
        show: true,
        position: 'top',
        color: '#eee',
        textBorderColor: '#141414',
      },
    },
    {
      type: 'bar',
      label: { show: true, position: 'inside', textBorderColor: '#141414' },
    },
    {
      type: 'pie',
      label: { show: true, color: '#eee', textBorderColor: '#141414' },
      center: ['50%', '44%'],
    },
  ]);
});

test('the option wins over theme defaults, and theme overrides win last', () => {
  const option = themedOption(
    { color: ['#abc'], textStyle: { color: 'pink' } },
    {
      ...theme,
      echartsOptionsOverrides: { textStyle: { fontSize: 14 } },
    } as SupersetTheme,
    ['#111'],
  );

  expect(option.color).toEqual(['#abc']);
  expect(option.textStyle).toEqual({
    color: 'pink',
    fontFamily: 'Inter',
    fontSize: 14,
  });
});

test('a cartesian chart gets a tight grid, its labels flush with the title', () => {
  const { grid } = themedOption(
    { xAxis: { type: 'category' }, yAxis: {}, legend: { show: false } },
    theme,
    [],
  );

  expect(grid).toEqual({
    top: 20,
    right: 20,
    bottom: 20,
    left: 0,
    outerBoundsMode: 'same',
    outerBoundsContain: 'all',
  });
});

test('the grid leaves room for a legend and a slider zoom', () => {
  const { grid } = themedOption(
    {
      xAxis: {},
      yAxis: {},
      legend: { top: 0 },
      dataZoom: [{ type: 'slider' }],
    },
    theme,
    [],
  );

  expect(grid).toMatchObject({ top: 40, bottom: 60 });
});

test('an unplaced legend gets its room at the bottom, where ECharts 6 draws it', () => {
  const { grid } = themedOption({ xAxis: {}, yAxis: {} }, theme, []);

  expect(grid).toMatchObject({ top: 20, bottom: 60 });
});

test('a legend placed at the bottom gets its room there', () => {
  const { grid } = themedOption(
    { xAxis: {}, yAxis: {}, legend: { top: 'bottom', left: 'center' } },
    theme,
    [],
  );

  expect(grid).toMatchObject({ top: 20, bottom: 60 });
});

test('a legend the theme places at the top gets its room there', () => {
  const { grid } = themedOption(
    { xAxis: {}, yAxis: {} },
    { ...theme, echartsOptionsOverrides: { legend: { top: 0 } } },
    [],
  );

  expect(grid).toMatchObject({ top: 40, bottom: 20 });
});

test("the option's own grid wins over the default", () => {
  const { grid } = themedOption(
    { xAxis: {}, yAxis: {}, grid: { left: 80 } },
    theme,
    [],
  );

  expect(grid).toMatchObject({ left: 80, right: 20 });
});

test.each(
  [
    { left: 0 },
    { right: 30 },
    { top: 20 },
    { bottom: 40 },
    { width: '80%' },
    { height: 200 },
    { containLabel: false },
    { outerBounds: { left: 10 } },
  ].flatMap(grid => [false, true].map(fromTheme => ({ grid, fromTheme }))),
)(
  'contains authored grid $grid against the chart, theme=$fromTheme',
  ({ grid, fromTheme }) => {
    const result = themedOption(
      { xAxis: {}, ...(fromTheme ? {} : { grid }) },
      fromTheme ? { ...theme, echartsOptionsOverrides: { grid } } : theme,
      [],
    );
    expect(result.grid).toMatchObject({
      ...grid,
      outerBoundsMode: 'auto',
      outerBoundsContain: 'all',
    });
  },
);

test.each([
  { outerBoundsClampWidth: '10%' },
  { outerBoundsMode: 'none' },
  { outerBoundsContain: 'axisLabel' },
])('preserves explicit containment without treating %j as a box', grid => {
  expect(themedOption({ xAxis: {}, grid }, theme, []).grid).toMatchObject({
    outerBoundsMode: 'same',
    outerBoundsContain: 'all',
    ...grid,
  });
});

test.each([false, true])(
  'preserves grid arrays exactly, theme=%s',
  fromTheme => {
    const grid = [{ left: 60 }, { right: 60, outerBoundsContain: 'all' }];
    expect(
      themedOption(
        { xAxis: {}, ...(fromTheme ? {} : { grid }) },
        fromTheme ? { ...theme, echartsOptionsOverrides: { grid } } : theme,
        [],
      ).grid,
    ).toEqual(grid);
  },
);

// Select server-side metrics before any ECharts draw caches a canvas context.
let context: jest.SpyInstance;
beforeAll(() => {
  context = jest
    .spyOn(HTMLCanvasElement.prototype, 'getContext')
    .mockReturnValue(null);
});
afterAll(() => context.mockRestore());

test.each([
  ...[620, 320].flatMap(width =>
    [false, true].flatMap(horizontal =>
      // Long horizontal end names can exceed the engine's 25% shrink clamp.
      [
        'end',
        'middle',
        ...(!horizontal || width === 620 ? ['mixed'] : []),
      ].flatMap(nameLocation =>
        [0, 45].map(rotate => ({
          width,
          horizontal,
          nameLocation,
          rotate,
          grid: undefined as Record<string, unknown> | undefined,
          extras: false,
        })),
      ),
    ),
  ),
  ...[
    { top: 40 },
    { bottom: 80 },
    { containLabel: false },
    { left: 100, right: 100 },
  ].map(grid => ({
    width: 620,
    horizontal: false,
    nameLocation: 'mixed',
    rotate: 45,
    grid,
    extras: true,
  })),
])(
  'contains rendered axis names at $width px, horizontal=$horizontal, $nameLocation, rotation=$rotate, grid=$grid',
  ({ width, horizontal, nameLocation, rotate, grid, extras }) => {
    const chart = init(null, null, {
      renderer: 'svg',
      ssr: true,
      width,
      height: 360,
    });
    const names = ['Revenue (currency unspecified)', 'Country'];
    const valueAxis = {
      type: 'value',
      name: names[0],
      nameLocation: nameLocation === 'mixed' ? 'end' : nameLocation,
    };
    const categoryAxis = {
      type: 'category',
      name: names[1],
      nameLocation: nameLocation === 'mixed' ? 'middle' : nameLocation,
      data: ['USA', 'Spain', 'France', 'Australia', 'UK'],
      axisLabel: { rotate },
    };
    try {
      chart.setOption(
        themedOption(
          {
            animation: false,
            grid,
            xAxis: horizontal ? valueAxis : categoryAxis,
            yAxis: [
              horizontal ? categoryAxis : valueAxis,
              { type: 'value', name: 'Units', offset: 20 },
            ],
            legend: extras ? { top: 0 } : { show: false },
            dataZoom: extras ? [{ type: 'slider' }] : [],
            series: [
              { type: 'bar', name: 'Sales', data: [390, 110, 98, 71, 23] },
              ...(extras
                ? [
                    {
                      type: 'line',
                      name: 'Orders',
                      yAxisIndex: 1,
                      data: [12000, 24000, 10000, 33000, 46000],
                    },
                  ]
                : []),
            ],
          },
          theme,
          [],
        ),
      );
      // ECharts/zrender internals expose rendered bounds; revisit on upgrades.
      const model = (
        chart as unknown as {
          getModel(): {
            getComponent(type: string): {
              coordinateSystem: { getRect(): { width: number; x: number } };
            };
          };
        }
      )
        .getModel()
        .getComponent('grid');
      const plot = model.coordinateSystem.getRect();
      expect(plot.width).toBeGreaterThanOrEqual((width - 20) * 0.25);
      if (grid?.left === 100) expect(plot.x).toBe(100);
      const svg = chart.renderToSVGString();
      const spans = chart
        .getZr()
        .storage.getDisplayList()
        .filter(element => element.type === 'tspan');
      for (const name of [...names, 'Units']) {
        expect(svg).toContain(`>${name}</text>`);
        const text = spans.filter(span => span.style.text === name);
        expect(text).toHaveLength(1);
        const bounds = text[0].getBoundingRect().clone();
        bounds.applyTransform(text[0].getComputedTransform());
        expect(bounds.width).toBeGreaterThan(0);
        expect(bounds.x).toBeGreaterThanOrEqual(0);
        expect(bounds.y).toBeGreaterThanOrEqual(0);
        expect(bounds.x + bounds.width).toBeLessThanOrEqual(width);
        expect(bounds.y + bounds.height).toBeLessThanOrEqual(360);
      }
    } finally {
      chart.dispose();
    }
  },
);

test.todo(
  'contains horizontal mixed end/middle names at 320px without collapsing the plot',
);

test('axis labels get an explicit size and a line height from their own size', () => {
  expect(
    themedOption({ xAxis: { type: 'category' } }, theme, []).xAxis,
  ).toMatchObject({
    axisLabel: { fontSize: 12, lineHeight: 12 },
  });
  const result = themedOption(
    {
      xAxis: [{ type: 'category' }, { axisLabel: { fontSize: 16 } }],
      yAxis: { axisLabel: { fontSize: 14, lineHeight: 20 } },
    },
    theme,
    [],
  );
  expect(result.xAxis).toEqual([
    { type: 'category' },
    { axisLabel: { fontSize: 16, lineHeight: 16 } },
  ]);
  expect(result.yAxis).toMatchObject({
    axisLabel: { fontSize: 14, lineHeight: 20 },
  });
  expect(
    themedOption(
      { xAxis: {} },
      {
        ...theme,
        echartsOptionsOverrides: { xAxis: { axisLabel: { fontSize: 11 } } },
      },
      [],
    ).xAxis,
  ).toMatchObject({ axisLabel: { fontSize: 11, lineHeight: 11 } });
});

test('a chart without axes gets no grid', () => {
  expect(
    themedOption({ series: [{ type: 'pie' }] }, theme, []),
  ).not.toHaveProperty('grid');
});

test('defaults to a scrolling legend', () => {
  expect(themedOption({}, theme, []).legend).toMatchObject({ type: 'scroll' });
  expect(
    themedOption({ legend: { type: 'plain' } }, theme, []).legend,
  ).toMatchObject({ type: 'plain' });
});

test('moves a pie away from its legend unless the option places it', () => {
  const pie = (legend: Record<string, unknown>, series = {}) =>
    (
      themedOption({ legend, series: [{ type: 'pie', ...series }] }, theme, [])
        .series as Record<string, unknown>[]
    )[0];

  expect(pie({})).toMatchObject({ center: ['50%', '44%'] });
  expect(pie({})).not.toHaveProperty('radius');
  expect(pie({ top: 'bottom' })).toMatchObject({ center: ['50%', '44%'] });
  expect(pie({ top: 'top' })).toMatchObject({ center: ['50%', '56%'] });
  expect(pie({ top: 0 })).toMatchObject({ center: ['50%', '56%'] });
  expect(pie({ orient: 'vertical', left: 'left' })).toMatchObject({
    center: ['58%', '50%'],
  });
  expect(pie({ top: 'middle', left: 'right' })).toMatchObject({
    center: ['42%', '50%'],
  });
  expect(pie({ show: false })).not.toHaveProperty('center');
  expect(pie({}, { radius: ['40%', '70%'] })).toMatchObject({
    radius: ['40%', '70%'],
  });
  expect(pie({}, { radius: ['40%', '70%'] })).not.toHaveProperty('center');
  expect(pie({}, { center: ['30%', '50%'] })).toMatchObject({
    center: ['30%', '50%'],
  });
  expect(pie({}, { center: ['30%', '50%'] })).not.toHaveProperty('radius');
});

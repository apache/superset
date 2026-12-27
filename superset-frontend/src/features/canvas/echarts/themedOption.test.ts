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
import { graphic, init } from 'echarts';
import { updateCategoryLabels } from './categoryLabelLayout';
import { themedOption } from './themedOption';
import { withNumberFormats } from './numberFormat';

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
    outerBoundsContain: 'axisLabel',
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

test.each([
  { outerBoundsClampWidth: '10%' },
  { outerBoundsMode: 'none' },
  { outerBoundsContain: 'all' },
])('preserves explicit containment %j', grid => {
  expect(themedOption({ xAxis: {}, grid }, theme, []).grid).toMatchObject({
    outerBoundsMode: 'same',
    outerBoundsContain: 'axisLabel',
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

const categories = ['USA', 'Spain', 'France', 'Australia', 'UK'];
const NAMES = ['Revenue (currency unspecified)', 'Country of the customer'];
const measure = (text: string, font: string) =>
  new graphic.Text({ style: { text, font } }).getBoundingRect().width;
// The containment Canvas shipped before axis names were managed, as the
// baseline every plot below is compared with.
const MASTER_CONTAINMENT = {
  outerBoundsMode: 'same',
  outerBoundsContain: 'axisLabel',
};

type Drawn = ReturnType<typeof init>;
const bounds = (element: { getBoundingRect(): unknown }) => {
  const text = element as unknown as {
    getBoundingRect(): {
      clone(): {
        applyTransform(m: unknown): void;
        x: number;
        y: number;
        width: number;
        height: number;
      };
    };
    getComputedTransform(): unknown;
  };
  const rect = text.getBoundingRect().clone();
  rect.applyTransform(text.getComputedTransform());
  return rect;
};
const plotWidth = (chart: Drawn) =>
  (
    chart as unknown as {
      getModel(): {
        getComponent(type: string): {
          coordinateSystem: { getRect(): { width: number } };
        };
      };
    }
  )
    .getModel()
    .getComponent('grid')
    .coordinateSystem.getRect().width;

interface Case {
  width: number;
  horizontal: boolean;
  valueLocation?: string;
  categoryLocation?: string;
  rotate?: number;
  grid?: Record<string, unknown>;
  extras?: boolean;
  secondary?: boolean;
}

/** The chart as drawn after the layout pass, and the same option drawn with master's containment and no layout pass. */
function draw({
  width,
  horizontal,
  valueLocation,
  categoryLocation,
  rotate = 0,
  grid,
  extras = false,
  secondary = true,
}: Case) {
  const valueAxis = {
    type: 'value',
    name: NAMES[0],
    ...(valueLocation ? { nameLocation: valueLocation } : {}),
  };
  const categoryAxis = {
    type: 'category',
    name: NAMES[1],
    ...(categoryLocation ? { nameLocation: categoryLocation } : {}),
    data: categories,
    axisLabel: { rotate },
  };
  const input = themedOption(
    {
      animation: false,
      grid,
      xAxis: horizontal ? valueAxis : categoryAxis,
      yAxis: [
        horizontal ? categoryAxis : valueAxis,
        ...(secondary ? [{ type: 'value', name: 'Units', offset: 20 }] : []),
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
  );
  const open = () =>
    init(null, null, { renderer: 'svg', ssr: true, width, height: 360 });
  const master = open();
  const chart = open();
  try {
    master.setOption({
      ...input,
      grid: { ...(input.grid as object), ...MASTER_CONTAINMENT },
    });
    const baseline = plotWidth(master);
    chart.setOption(input);
    updateCategoryLabels(chart, input, measure);
    const svg = chart.renderToSVGString();
    const spans = chart
      .getZr()
      .storage.getDisplayList()
      .filter(element => element.type === 'tspan');
    const named = (name: string) =>
      spans.filter(span =>
        [name, ...[...name].map((_, i) => `${name.slice(0, i)}...`)].includes(
          String(span.style.text),
        ),
      );
    return {
      baseline,
      plot: plotWidth(chart),
      svg,
      named,
      option: chart.getOption(),
    };
  } finally {
    master.dispose();
    chart.dispose();
  }
}

/** Every name drawn once, whole and inside the chart. */
function expectNamesInside(
  named: (name: string) => { getBoundingRect(): unknown }[],
  width: number,
  names: string[],
) {
  for (const name of names) {
    const drawn = named(name);
    expect(drawn).toHaveLength(1);
    const rect = bounds(drawn[0]);
    expect(rect.width).toBeGreaterThan(0);
    expect(rect.x).toBeGreaterThanOrEqual(-0.5);
    expect(rect.y).toBeGreaterThanOrEqual(-0.5);
    expect(rect.x + rect.width).toBeLessThanOrEqual(width + 0.5);
    expect(rect.y + rect.height).toBeLessThanOrEqual(360.5);
  }
}

test.each([false, true])(
  'an authored grid key keeps the slider reservation and containment, theme=%s',
  fromTheme => {
    const grid = { left: 40 };
    const option = {
      animation: false,
      legend: { show: false },
      dataZoom: [{ type: 'slider' }],
      xAxis: { type: 'category', data: categories },
      yAxis: { type: 'value' },
      series: [{ type: 'bar', data: [5, 4, 3, 2, 1] }],
      ...(fromTheme ? {} : { grid }),
    };
    const result = themedOption(
      option,
      fromTheme ? { ...theme, echartsOptionsOverrides: { grid } } : theme,
      [],
    );
    expect(result.grid).toEqual({
      top: 20,
      right: 20,
      bottom: 60,
      left: 40,
      outerBoundsMode: 'same',
      outerBoundsContain: 'axisLabel',
    });
    const chart = init(null, null, {
      renderer: 'svg',
      ssr: true,
      width: 620,
      height: 360,
    });
    try {
      chart.setOption(result);
      chart.renderToSVGString();
      // Tick labels stay above the 60px the slider is given.
      const ticks = chart
        .getZr()
        .storage.getDisplayList()
        .filter(
          element =>
            element.type === 'tspan' &&
            categories.includes(String(element.style.text)),
        )
        .map(bounds)
        // The slider's own end labels sit inside its band.
        .filter(tick => tick.y < 300);
      expect(ticks).toHaveLength(categories.length);
      ticks.forEach(tick =>
        expect(tick.y + tick.height).toBeLessThanOrEqual(300),
      );
    } finally {
      chart.dispose();
    }
  },
);

test.each(
  [620, 320].flatMap(width =>
    [false, true].flatMap(horizontal =>
      [undefined, 'end'].flatMap(location =>
        [0, 45].flatMap(rotate =>
          [false, true].map(secondary => ({
            width,
            horizontal,
            location,
            rotate,
            secondary,
          })),
        ),
      ),
    ),
  ),
)(
  'end names at $width px, horizontal=$horizontal, location=$location, rotation=$rotate, secondary=$secondary stay whole and inside a usable plot',
  ({ width, horizontal, location, rotate, secondary }) => {
    const { baseline, plot, svg, named } = draw({
      width,
      horizontal,
      valueLocation: location,
      categoryLocation: location,
      rotate,
      secondary,
    });
    // A usable plot: within 10% of master's at the same size, far above
    // ECharts' own 25% shrink floor.
    expect(plot).toBeGreaterThanOrEqual(baseline * 0.9);
    const names = [...NAMES, ...(secondary ? ['Units'] : [])];
    for (const name of names) expect(svg).toContain(`>${name}</text>`);
    expectNamesInside(named, width, names);
  },
);

test.each([
  { top: 40 },
  { bottom: 80 },
  { containLabel: false },
  { left: 100, right: 100 },
])(
  'authored grid %j with a legend and slider keeps names inside a usable plot',
  grid => {
    const { baseline, plot, named } = draw({
      width: 620,
      horizontal: false,
      rotate: 45,
      grid,
      extras: true,
    });
    expect(plot).toBeGreaterThanOrEqual(baseline * 0.9);
    expectNamesInside(named, 620, [...NAMES, 'Units']);
  },
);

test.each([false, true])(
  'end/middle names at 320px, horizontal=%s, keep the plot and move only the end name',
  horizontal => {
    const { baseline, plot, svg, named, option } = draw({
      width: 320,
      horizontal,
      valueLocation: 'end',
      categoryLocation: 'middle',
    });
    expect(plot).toBeGreaterThanOrEqual(baseline * 0.9);
    expect(svg).toContain(`>${NAMES[0]}</text>`);
    expectNamesInside(named, 320, [NAMES[0]]);
    // The authored middle placement is drawn as written, as on master.
    const [categoryAxis] = (horizontal ? option.yAxis : option.xAxis) as Record<
      string,
      unknown
    >[];
    expect(categoryAxis).toMatchObject({ nameLocation: 'middle' });
    expect(categoryAxis.nameTruncate).toMatchObject({ maxWidth: null });
    expect(categoryAxis.nameGap).toBe(15);
  },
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

// A bar chart placed 4 rows tall: its plot is a few pixels high, and ECharts
// keeps every value tick.
const shortBarChart = (yAxis: Record<string, unknown>) =>
  withNumberFormats(
    themedOption(
      {
        animation: false,
        xAxis: {
          type: 'category',
          data: [
            'Classic Cars',
            'Vintage Cars',
            'Motorcycles',
            'Trucks and Buses',
            'Planes',
          ],
        },
        yAxis,
        series: [
          {
            type: 'bar',
            name: 'Total Sales',
            data: [3919616, 1903151, 1166388, 1127790, 975004],
          },
        ],
      },
      theme,
      [],
    ),
  );

const valueLabelRects = (option: Record<string, unknown>, height: number) => {
  const chart = init(null, null, {
    renderer: 'svg',
    ssr: true,
    width: 656,
    height,
  });
  try {
    chart.setOption(option);
    chart.renderToSVGString();
    return chart
      .getZr()
      .storage.getDisplayList()
      .filter(
        element =>
          element.type === 'tspan' &&
          /^\d+(\.\d+)?M?$/.test(String(element.style.text)),
      )
      .map(bounds);
  } finally {
    chart.dispose();
  }
};

test.each([140, 360])(
  'value-axis labels never overlap in a %i px tall chart',
  height => {
    const rects = valueLabelRects(shortBarChart({ type: 'value' }), height);
    expect(rects.length).toBeGreaterThan(1);
    rects.forEach((rect, index) =>
      rects.slice(index + 1).forEach(other => {
        expect(
          rect.y + rect.height <= other.y || other.y + other.height <= rect.y,
        ).toBe(true);
      }),
    );
    // A tall chart keeps every tick: only overlapping labels are hidden.
    if (height === 360) expect(rects).toHaveLength(5);
  },
);

test('only value axes hide overlapping labels, unless the option says otherwise', () => {
  const hideOverlap = (axis: unknown) =>
    (axis as { axisLabel?: Record<string, unknown> }).axisLabel?.hideOverlap;
  const themed = themedOption(
    {
      xAxis: { type: 'category', data: categories },
      yAxis: [
        { type: 'value' },
        { type: 'log' },
        { type: 'value', axisLabel: { hideOverlap: false } },
        { type: 'category', data: categories },
      ],
      series: [{ type: 'bar', data: [1, 2, 3, 4, 5] }],
    },
    theme,
    [],
  );
  // The category label layout leaves an axis alone once it sets hideOverlap.
  expect(hideOverlap(themed.xAxis)).toBeUndefined();
  const [value, log, authored, category] = themed.yAxis as unknown[];
  expect(hideOverlap(value)).toBe(true);
  expect(hideOverlap(log)).toBe(true);
  expect(hideOverlap(authored)).toBe(false);
  expect(hideOverlap(category)).toBeUndefined();
  // An x axis without a type is a category axis; a y axis is a value axis.
  const untyped = themedOption(
    { xAxis: {}, yAxis: {}, series: [{ type: 'bar', data: [1] }] },
    theme,
    [],
  );
  expect(hideOverlap(untyped.xAxis)).toBeUndefined();
  expect(hideOverlap(untyped.yAxis)).toBe(true);
});

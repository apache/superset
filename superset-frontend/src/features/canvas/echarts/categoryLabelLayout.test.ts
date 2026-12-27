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

import { graphic, init } from 'echarts';
import { getTimeFormatter } from '@superset-ui/core';
import type { SupersetTheme } from '@apache-superset/core/theme';
import {
  axisNamePatch,
  categoryLabelPatch,
  unmanagedCategoryAxes,
  updateCategoryLabels,
  withNullCategoryNames,
} from './categoryLabelLayout';
import { themedOption } from './themedOption';
import { withNumberFormats } from './numberFormat';

const categories = [
  'Classic Cars',
  'Motorcycles',
  'Planes',
  'Ships',
  'Trains',
  'Trucks and Buses',
  'Vintage Cars',
];
const measure = (text: string, font: string) =>
  new graphic.Text({ style: { text, font } }).getBoundingRect().width;
const theme = { sizeUnit: 4, fontFamily: 'sans-serif' } as SupersetTheme;
const option = {
  xAxis: { type: 'category', data: categories },
  yAxis: { type: 'value' },
  series: [
    { type: 'bar', name: 'Sales', data: [390, 110, 98, 71, 23, 110, 190] },
  ],
};
const context = {
  width: 620,
  height: 360,
  bands: { xAxis: [80], yAxis: [40] },
  measure,
};
let canvasContext: jest.SpyInstance;
beforeAll(() => {
  canvasContext = jest
    .spyOn(HTMLCanvasElement.prototype, 'getContext')
    .mockReturnValue(null);
});
afterAll(() => canvasContext.mockRestore());

test.each([620, 320])(
  'renders all seven full labels at %i px and preserves order',
  width => {
    const chart = init(null, null, {
      renderer: 'svg',
      ssr: true,
      width,
      height: 360,
    });
    const input = withNumberFormats(
      themedOption(
        { ...option, animation: false, legend: { show: false } },
        theme,
        [],
      ),
    );
    const before = JSON.stringify(input);
    try {
      chart.setOption(input);
      updateCategoryLabels(chart, input, measure);
      const svg = chart.renderToSVGString();
      // Real zrender text bounds, not the chart canvas's DOM box.
      const texts = chart
        .getZr()
        .storage.getDisplayList()
        .filter(e => e.type === 'tspan');
      for (const label of categories) {
        const words = label.split(' ');
        expect(words.every(word => svg.includes(word))).toBe(true);
      }
      const ticks = texts.filter(
        e => typeof e.style.text === 'string' && /[A-Za-z]/.test(e.style.text),
      );
      expect(ticks.length).toBeGreaterThanOrEqual(7);
      for (const tick of ticks) {
        const rect = tick.getBoundingRect().clone();
        rect.applyTransform(tick.getComputedTransform());
        // Allow subpixel rounding at the SVG viewport edge.
        expect(rect.x).toBeGreaterThanOrEqual(-0.5);
        expect(rect.x + rect.width).toBeLessThanOrEqual(width + 0.01);
        expect(rect.y + rect.height).toBeLessThanOrEqual(360.01);
      }
      expect(JSON.stringify(input)).toBe(before);
      expect(chart.getOption().xAxis).toEqual([
        expect.objectContaining({ data: categories }),
      ]);
    } finally {
      chart.dispose();
    }
  },
);

test('grow, shrink and font remeasurement reset rotation without resetting interactions', () => {
  const chart = init(null, null, {
    renderer: 'svg',
    ssr: true,
    width: 620,
    height: 360,
  });
  const input = themedOption(
    { ...option, animation: false, legend: {}, dataZoom: [{ type: 'inside' }] },
    theme,
    [],
  );
  try {
    chart.setOption(input);
    chart.dispatchAction({ type: 'legendUnSelect', name: 'Sales' });
    chart.dispatchAction({ type: 'dataZoom', start: 10, end: 90 });
    for (const width of [320, 620, 320, 620]) {
      chart.resize({ width, height: 360 });
      updateCategoryLabels(chart, input, measure);
      expect(chart.getOption().xAxis).toEqual([
        expect.objectContaining({
          axisLabel: expect.objectContaining({
            rotate: width === 320 ? 45 : 0,
          }),
        }),
      ]);
      expect(chart.getOption().legend).toEqual([
        expect.objectContaining({ selected: { Sales: false } }),
      ]);
      expect(chart.getOption().dataZoom).toEqual([
        expect.objectContaining({ start: 10, end: 90 }),
      ]);
    }
    updateCategoryLabels(chart, input, (text, font) => measure(text, font) * 3);
    expect(chart.getOption().xAxis).toEqual([
      expect.objectContaining({
        axisLabel: expect.objectContaining({ rotate: 45 }),
      }),
    ]);
  } finally {
    chart.dispose();
  }
});

test.each([
  'interval',
  'rotate',
  'width',
  'overflow',
  'hideOverlap',
  'inside',
  'show',
  'rich',
])('keeps explicit %s untouched', key => {
  expect(
    categoryLabelPatch(
      { ...option, xAxis: { ...option.xAxis, axisLabel: { [key]: 0 } } },
      context,
    ),
  ).toEqual({});
});

test.each([
  {
    ...option,
    xAxis: {
      ...option.xAxis,
      data: Array.from({ length: 30 }, (_, i) => `Category ${i}`),
    },
  },
  { ...option, xAxis: { ...option.xAxis, data: ['2024-01', '2024-02'] } },
  { ...option, xAxis: { ...option.xAxis, axisLabel: { formatter: () => '' } } },
  { ...option, xAxis: { type: 'category' } },
  { ...option, media: [] },
])(
  'leaves dense, temporal, custom or unresolved axes to ECharts (%j)',
  input => {
    expect(categoryLabelPatch(input, context)).toEqual({});
  },
);

test('keeps temporal result columns and initially zero-sized charts unmanaged', () => {
  expect(
    categoryLabelPatch(option, {
      ...context,
      unmanagedAxes: { xAxis: [true] },
    }),
  ).toEqual({});
  expect(categoryLabelPatch(option, { ...context, width: 0 })).toEqual({});
  expect(
    categoryLabelPatch(option, { ...context, measure: () => NaN }),
  ).toEqual({});
});

test.each([false, true])(
  'horizontal inverse=%s categories keep their orientation',
  inverse => {
    const chart = init(null, null, {
      renderer: 'svg',
      ssr: true,
      width: 320,
      height: 360,
    });
    const input = themedOption(
      {
        ...option,
        animation: false,
        xAxis: { type: 'value' },
        yAxis: { type: 'category', data: categories, inverse },
        legend: { show: false },
      },
      theme,
      [],
    );
    try {
      chart.setOption(input);
      updateCategoryLabels(chart, input, measure);
      const svg = chart.renderToSVGString();
      categories.forEach(label => expect(svg).toContain(label));
      expect(chart.getOption().yAxis).toEqual([
        expect.objectContaining({ inverse, data: categories }),
      ]);
    } finally {
      chart.dispose();
    }
  },
);

test.each([
  [36, 45],
  [22, 90],
])(
  'rotation follows parallel label clearance at a %i px band',
  (band, rotate) => {
    expect(
      categoryLabelPatch(
        { xAxis: { data: ['Donaudampfschifffahrt', 'Véhicules utilitaires'] } },
        { ...context, bands: { xAxis: [band] } },
      ),
    ).toHaveProperty('xAxis.axisLabel.rotate', rotate);
  },
);

test('an authored grid is not changed and template formatting is measured', () => {
  const input = {
    ...option,
    grid: { left: 100, right: 100 },
    xAxis: { ...option.xAxis, axisLabel: { formatter: '{value} category' } },
  };
  const patch = categoryLabelPatch(input, context);
  expect(patch).not.toHaveProperty('grid');
  expect(patch.xAxis).toHaveProperty('axisLabel.interval', 0);
  expect(patch.xAxis).not.toHaveProperty('axisLabel.formatter');
});

test.each([false, true])(
  'uses drawn spacing for boundaryGap=%s and duplicate categories',
  boundaryGap => {
    const chart = init(null, null, {
      renderer: 'svg',
      ssr: true,
      width: 620,
      height: 360,
    });
    const data = ['Classic Cars', 'Classic Cars', 'Planes'];
    const input = themedOption(
      {
        ...option,
        animation: false,
        xAxis: { type: 'category', data, boundaryGap, inverse: true },
        legend: { show: false },
      },
      theme,
      [],
    );
    try {
      chart.setOption(input);
      updateCategoryLabels(chart, input, measure);
      expect(
        chart.renderToSVGString().match(/>Classic Cars<\/text>/g),
      ).toHaveLength(2);
      const extent = Math.abs(
        (chart.convertToPixel({ xAxisIndex: 0 }, 0) as number) -
          (chart.convertToPixel({ xAxisIndex: 0 }, 2) as number),
      );
      expect(extent).toBeGreaterThan(620 * 0.25);
    } finally {
      chart.dispose();
    }
  },
);

test.each([320, 620])(
  'renders localized labels and leaves dense labels automatic at %i px',
  width => {
    const chart = init(null, null, {
      renderer: 'svg',
      ssr: true,
      width,
      height: 360,
    });
    try {
      const input = themedOption(
        {
          ...option,
          animation: false,
          xAxis: { type: 'category', data: ['Voitures', 'Camions', '飛行機'] },
          legend: { show: false },
        },
        theme,
        [],
      );
      chart.setOption(input);
      updateCategoryLabels(chart, input, measure);
      for (const text of ['Voitures', 'Camions', '飛行機'])
        expect(chart.renderToSVGString()).toContain(`>${text}</text>`);
      const dense = {
        ...input,
        xAxis: {
          type: 'category',
          data: Array.from({ length: 50 }, (_, i) => `Category ${i}`),
        },
      };
      chart.setOption(dense, { notMerge: true });
      updateCategoryLabels(chart, dense, measure);
      expect(chart.getOption().xAxis).toEqual([
        expect.objectContaining({
          axisLabel: expect.objectContaining({ interval: 'auto' }),
        }),
      ]);
      expect(
        (chart.renderToSVGString().match(/>Category /g) ?? []).length,
      ).toBeLessThan(50);
    } finally {
      chart.dispose();
    }
  },
);

test('a zero-sized chart lays out when visible and skips identical later patches', () => {
  const chart = init(null, null, {
    renderer: 'svg',
    ssr: true,
    width: 0,
    height: 0,
  });
  const input = themedOption(
    { ...option, animation: false, legend: { show: false } },
    theme,
    [],
  );
  try {
    chart.setOption(input);
    expect(updateCategoryLabels(chart, input, measure)).toBe('');
    chart.resize({ width: 320, height: 360 });
    let key = updateCategoryLabels(chart, input, measure);
    key = updateCategoryLabels(chart, input, measure, {}, key);
    const spy = jest.spyOn(chart, 'setOption');
    expect(updateCategoryLabels(chart, input, measure, {}, key)).toBe(key);
    expect(spy).not.toHaveBeenCalled();
    expect(chart.renderToSVGString()).toContain('Motorcycles');
  } finally {
    chart.dispose();
  }
});

test('a layout that no longer applies undoes the keys it set', () => {
  const chart = init(null, null, {
    renderer: 'svg',
    ssr: true,
    width: 320,
    height: 360,
  });
  const long = categories.map(
    label => `${label} commercial distribution operations`,
  );
  const input = themedOption(
    {
      ...option,
      animation: false,
      legend: { show: false },
      xAxis: { type: 'category', data: long },
    },
    theme,
    [],
  );
  try {
    chart.setOption(input);
    const key = updateCategoryLabels(chart, input, measure);
    expect(chart.getOption().xAxis).toEqual([
      expect.objectContaining({
        triggerEvent: true,
        axisLabel: expect.objectContaining({
          rotate: 45,
          overflow: 'truncate',
        }),
      }),
    ]);
    // The drawn bands become unreadable, so this pass manages nothing.
    const unreadable = jest
      .spyOn(chart, 'convertToPixel')
      .mockReturnValue(undefined as unknown as number);
    expect(updateCategoryLabels(chart, input, measure, {}, key)).toBe('');
    unreadable.mockRestore();
    expect(chart.getOption().xAxis).toEqual([
      expect.objectContaining({
        triggerEvent: false,
        axisLabel: expect.objectContaining({
          interval: 'auto',
          rotate: 0,
          overflow: 'none',
        }),
      }),
    ]);
  } finally {
    chart.dispose();
  }
});

test.each([
  ['2024', '2025'],
  ['2024 Q1', '2024 Q2'],
  ['2024-01', '2024-02'],
  ['2024-01-01', '2024-01-02'],
  ['2024-01-01 13:00', '2024-01-01 14:00'],
  ['2024-01-01T13:00:00.000Z', '2024-01-01T14:00:00.000Z'],
  ['January', 'February'],
])('leaves temporal labels %s / %s automatic', (a, b) => {
  expect(categoryLabelPatch({ xAxis: { data: [a, b] } }, context)).toEqual({});
});

test('nominal numeric suffixes remain eligible, but untyped y axes do not', () => {
  const axis = { data: ['Store 1', 'Region 12'] };
  const patch = categoryLabelPatch({ xAxis: axis, yAxis: axis }, context);
  expect(patch).not.toHaveProperty('yAxis');
  expect(patch).toHaveProperty(
    'xAxis.axisLabel',
    expect.objectContaining({ interval: 0, rotate: 0, overflow: 'break' }),
  );
  // Wrapped labels stay narrower than their 80px band, so neighbours don't touch.
  const { width } = (patch.xAxis as { axisLabel: { width: number } }).axisLabel;
  expect(width).toBeGreaterThan(0);
  expect(width).toBeLessThan(80);
});

test.each([
  ['a null', null],
  ['a number', 3],
  ['an object', { value: 'Planes' }],
])('%s category leaves the axis to ECharts', (_, value) => {
  expect(
    categoryLabelPatch(
      { xAxis: { data: ['Classic Cars', value, 'Ships'] } },
      context,
    ),
  ).toEqual({});
});

test.each([
  [12, true],
  [13, false],
])('%i categories are managed: %s', (count, managed) => {
  const data = Array.from({ length: count }, (_, i) => `Store ${i}`);
  expect(Object.keys(categoryLabelPatch({ xAxis: { data } }, context))).toEqual(
    managed ? ['xAxis'] : [],
  );
});

test('whitespace-only categories leave the axis to ECharts', () => {
  expect(
    categoryLabelPatch({ xAxis: { data: [' ', '   '] } }, context),
  ).toEqual({});
});

test.each([
  // 10px band: 4px of clearance cannot hold a 12px line, even at 90°. The
  // width stays the longest label's (≈96px) so ECharts thins to whole labels.
  ['xAxis', 10, 104],
  // 15px band: 9px of clearance cannot hold a 12px line of text; the width
  // covers the longest label, not the whole 200px budget.
  ['yAxis', 15, 104],
])(
  'a %s band of %i px thins ticks at 0° with a %i px label width',
  (dimension, band, width) => {
    const axis = { type: 'category', data: categories };
    expect(
      categoryLabelPatch(
        { [dimension]: axis },
        { ...context, width: 620, height: 520, bands: { [dimension]: [band] } },
      ),
    ).toHaveProperty(`${dimension}.axisLabel`, {
      interval: 'auto',
      rotate: 0,
      width,
      overflow: 'truncate',
    });
  },
);

test('CJK labels wrap at 0° where whole-word Latin labels rotate', () => {
  const cjk = ['東京都中央区銀座', '大阪府大阪市北区', '愛知県名古屋市'];
  expect(
    categoryLabelPatch(
      { xAxis: { data: cjk } },
      { ...context, bands: { xAxis: [60] } },
    ),
  ).toHaveProperty(
    'xAxis.axisLabel',
    expect.objectContaining({ rotate: 0, overflow: 'break', interval: 0 }),
  );
  expect(
    categoryLabelPatch(
      {
        xAxis: { data: ['Donaudampfschifffahrt', 'Kraftfahrzeughaftpflicht'] },
      },
      { ...context, bands: { xAxis: [60] } },
    ),
  ).toHaveProperty('xAxis.axisLabel.rotate', 45);
});

test('only a temporal binding or a non-zero saved rotation opts an axis out', () => {
  const raw = {
    xAxis: [
      { data: { $bind: { source: 'dimension', alias: 'store' } } },
      { data: { $bind: { source: 'dimension', alias: 'date' } } },
    ],
  };
  const unmanagedAxes = unmanagedCategoryAxes(raw, new Set(['date']));
  expect(unmanagedAxes.xAxis).toEqual([false, true]);
  expect(
    unmanagedCategoryAxes(raw, new Set(), { xAxisRotate: 0 }).xAxis,
  ).toEqual([false, false]);
  expect(
    unmanagedCategoryAxes(raw, new Set(), { xAxisRotate: 45 }).xAxis,
  ).toEqual([true, false]);
  expect(
    unmanagedCategoryAxes(raw, new Set(['date']), { xAxisRotate: -30 }).xAxis,
  ).toEqual([true, true]);
  expect(
    categoryLabelPatch(
      { xAxis: [option.xAxis, option.xAxis] },
      {
        ...context,
        unmanagedAxes,
        bands: { xAxis: [80, 80] },
      },
    ),
  ).toHaveProperty('xAxis', [
    expect.objectContaining({ axisLabel: expect.anything() }),
    {},
  ]);
});

test('a normalized chrome payload with zero rotations keeps the automatic layout', () => {
  const chrome = {
    titleText: '',
    legendShow: true,
    legendPosition: null,
    tooltipTrigger: null,
    tooltipTemplate: '',
    xAxisName: '',
    xAxisRotate: 0,
    xAxisFormat: '',
    yAxisName: '',
    yAxisRotate: 0,
    yAxisFormat: '',
  };
  const unmanagedAxes = unmanagedCategoryAxes(option, new Set(), chrome);
  expect(unmanagedAxes).toEqual({ xAxis: [false], yAxis: [false] });
  expect(
    categoryLabelPatch(option, { ...context, unmanagedAxes }),
  ).toHaveProperty('xAxis.axisLabel', expect.anything());
});

test('padded category values still lay out', () => {
  const padded = {
    ...option,
    xAxis: {
      type: 'category',
      data: [' Classic Cars ', 'Motorcycles  ', '  Trucks  and   Buses'],
    },
  };
  expect(categoryLabelPatch(padded, context)).toEqual(
    categoryLabelPatch(
      {
        ...option,
        xAxis: {
          type: 'category',
          data: ['Classic Cars', 'Motorcycles', 'Trucks and Buses'],
        },
      },
      context,
    ),
  );
  expect(categoryLabelPatch(padded, context)).toHaveProperty(
    'xAxis.axisLabel',
    expect.anything(),
  );
});

test('measures with the axis label size, not the root text size', () => {
  const measured = jest.fn(measure);
  categoryLabelPatch(
    {
      ...option,
      textStyle: { fontSize: 20, fontFamily: 'Inter', fontWeight: 'bold' },
    },
    { ...context, measure: measured },
  );
  expect(measured).toHaveBeenCalledWith(
    'Classic Cars',
    'normal bold 12px Inter',
  );
  expect(measured).not.toHaveBeenCalledWith(
    expect.anything(),
    expect.stringContaining('20px'),
  );
  categoryLabelPatch(
    {
      ...option,
      xAxis: { ...option.xAxis, axisLabel: { fontSize: 14 } },
    },
    { ...context, measure: measured },
  );
  expect(measured).toHaveBeenCalledWith(
    'Classic Cars',
    'normal normal 14px sans-serif',
  );
});

test.each([
  // Clearance for 45° is a 12px line × √2 ≈ 17px, not a 14.4px line's 20.4px.
  [23, 45],
  // A 13px clearance still fits a 12px line at 90° instead of thinning.
  [19, 90],
])('a %i px band with ECharts line spacing rotates %i°', (band, rotate) => {
  expect(
    categoryLabelPatch(
      { xAxis: { data: ['Donaudampfschifffahrt', 'Véhicules utilitaires'] } },
      { ...context, bands: { xAxis: [band] } },
    ),
  ).toHaveProperty(
    'xAxis.axisLabel',
    expect.objectContaining({ interval: 0, rotate }),
  );
});

type ModelView = {
  getModel(): {
    getComponent(
      type: string,
      index?: number,
    ): {
      get(path: string[]): unknown;
      coordSysAxesInfo?: { axesInfo: Record<string, unknown> };
    };
  };
};
const model = (chart: ReturnType<typeof init>) =>
  (chart as unknown as ModelView).getModel();

test('truncated labels are hoverable and show their full-text tooltip', () => {
  const open = () =>
    init(null, null, { renderer: 'svg', ssr: true, width: 320, height: 360 });
  const long = categories.map(
    label => `${label} commercial distribution operations`,
  );
  const input = themedOption(
    {
      ...option,
      animation: false,
      legend: { show: false },
      tooltip: { trigger: 'axis' },
      xAxis: { type: 'category', data: long },
    },
    theme,
    [],
  );
  const plain = open();
  const chart = open();
  try {
    plain.setOption(input);
    chart.setOption(input);
    updateCategoryLabels(chart, input, measure);
    expect(chart.getOption().xAxis).toEqual([
      expect.objectContaining({
        triggerEvent: true,
        tooltip: expect.objectContaining({ show: true }),
        axisLabel: expect.objectContaining({ overflow: 'truncate' }),
      }),
    ]);
    // ECharts reads the axis model's tooltip.show to show the label tooltip.
    expect(model(chart).getComponent('xAxis').get(['tooltip', 'show'])).toBe(
      true,
    );
    chart.renderToSVGString();
    const truncated = chart
      .getZr()
      .storage.getDisplayList()
      .filter(
        element =>
          element.type === 'tspan' &&
          String(element.style.text).startsWith('Classic'),
      );
    expect(truncated.length).toBeGreaterThan(0);
    truncated.forEach(span => expect(span.parent?.silent).toBe(false));
    // The series' axis tooltip comes from the grid and global tooltip, so the
    // axis-level tooltip leaves its trigger axes and settings unchanged.
    const tooltipAxes = (drawn: ReturnType<typeof init>) =>
      Object.keys(
        model(drawn).getComponent('axisPointer').coordSysAxesInfo?.axesInfo ??
          {},
      );
    expect(tooltipAxes(chart)).toEqual(tooltipAxes(plain));
    expect(tooltipAxes(chart).length).toBeGreaterThan(0);
    expect(chart.getOption().tooltip).toEqual(plain.getOption().tooltip);
  } finally {
    plain.dispose();
    chart.dispose();
  }
  expect(categoryLabelPatch(option, context)).toMatchObject({
    xAxis: { triggerEvent: false, tooltip: { show: false } },
  });
  expect(
    categoryLabelPatch(
      {
        ...option,
        xAxis: {
          ...option.xAxis,
          triggerEvent: true,
          tooltip: { show: true },
        },
      },
      context,
    ),
  ).toMatchObject({ xAxis: { triggerEvent: true, tooltip: { show: true } } });
});

test('a 240px chart with 12 countries still draws thinned, whole labels', () => {
  const countries = [
    'USA',
    'France',
    'Spain',
    'Australia',
    'New Zealand',
    'Germany',
    'Italy',
    'Finland',
    'Norway',
    'Mexico',
    'Singapore',
    'Japan',
  ];
  const input = themedOption(
    {
      animation: false,
      legend: { show: false },
      xAxis: { type: 'category', data: countries },
      yAxis: { type: 'value' },
      series: [{ type: 'bar', data: countries.map((_, i) => 12 - i) }],
    },
    theme,
    [],
  );
  const drawnLabels = (laidOut: boolean) => {
    const chart = init(null, null, {
      renderer: 'svg',
      ssr: true,
      width: 240,
      height: 360,
    });
    try {
      chart.setOption(input);
      if (laidOut)
        expect(updateCategoryLabels(chart, input, measure)).not.toBe('');
      chart.renderToSVGString();
      return chart
        .getZr()
        .storage.getDisplayList()
        .filter(element => element.type === 'tspan')
        .map(element => String(element.style.text))
        .filter(text => /[A-Za-z]/.test(text));
    } finally {
      chart.dispose();
    }
  };
  const master = drawnLabels(false);
  const laidOut = drawnLabels(true);
  expect(master.length).toBeGreaterThan(0);
  expect(laidOut).toEqual(master);
  laidOut.forEach(label => expect(countries).toContain(label));
});

test('short horizontal labels reserve their own width, not the whole budget', () => {
  const short = ['UK', 'USA', 'Spain'];
  const patch = categoryLabelPatch(
    { yAxis: { type: 'category', data: short } },
    { ...context, bands: { yAxis: [40] } },
  );
  const { width } = (patch.yAxis as { axisLabel: { width: number } }).axisLabel;
  const longest = Math.max(
    ...short.map(label => measure(label, 'normal normal 12px sans-serif')),
  );
  expect(width).toBeGreaterThan(longest);
  expect(width).toBeLessThan(longest + 8);
});

test.each([320, 620])(
  'horizontal labels keep the plot as wide as ECharts alone at %i px',
  width => {
    const chart = init(null, null, {
      renderer: 'svg',
      ssr: true,
      width,
      height: 360,
    });
    const input = themedOption(
      {
        animation: false,
        legend: { show: false },
        xAxis: { type: 'value' },
        yAxis: { type: 'category', data: ['USA', 'Spain', 'Australia'] },
        series: [{ type: 'bar', data: [3, 2, 1] }],
      },
      theme,
      [],
    );
    // The plot's left edge is the first band's pixel extent on the x axis.
    const plotLeft = () => chart.convertToPixel({ xAxisIndex: 0 }, 0) as number;
    try {
      chart.setOption(input);
      const before = plotLeft();
      updateCategoryLabels(chart, input, measure);
      expect(chart.getOption().yAxis).toEqual([
        expect.objectContaining({
          axisLabel: expect.objectContaining({ interval: 0 }),
        }),
      ]);
      // Only the few pixels of truncation slack, not the 35% label budget.
      expect(plotLeft()).toBeLessThan(before + 8);
    } finally {
      chart.dispose();
    }
  },
);

test('subpixel band changes do not rewrite identical rounded widths', () => {
  expect(
    categoryLabelPatch(option, { ...context, bands: { xAxis: [80.2] } }),
  ).toEqual(
    categoryLabelPatch(option, { ...context, bands: { xAxis: [80.8] } }),
  );
});

test.each([
  [categories],
  [
    ['Alpha', 'Bravo', 'Delta', 'Gamma', 'Omega', 'Sigma', 'Theta'].map(
      suffix =>
        `Commercial automotive distribution operations purchasing department ${suffix}`,
    ),
  ],
])('horizontal category text does not overlap adjacent labels (%j)', data => {
  const chart = init(null, null, {
    renderer: 'svg',
    ssr: true,
    width: 320,
    height: 520,
  });
  try {
    const input = themedOption(
      {
        animation: false,
        textStyle: { fontSize: 12, fontFamily: 'sans-serif' },
        legend: { show: false },
        xAxis: { type: 'value' },
        yAxis: { type: 'category', data },
        series: [{ type: 'bar', data: [1, 2, 3, 4, 5, 6, 7] }],
      },
      theme,
      [],
    );
    chart.setOption(input);
    updateCategoryLabels(chart, input, measure);
    chart.renderToSVGString();
    // ECharts' display tree exposes each label's Text parent; these internal
    // geometry assertions intentionally test the real renderer, not a DOM mock.
    const labels = new Set(
      chart
        .getZr()
        .storage.getDisplayList()
        .filter(
          e => e.type === 'tspan' && /[A-Za-z]/.test(String(e.style.text)),
        )
        .map(e => e.parent),
    );
    expect(labels.size).toBe(7);
    const bounds = [...labels]
      .map(label => {
        const rect = label!.getBoundingRect().clone();
        rect.applyTransform(label!.getComputedTransform());
        return rect;
      })
      .sort((a, b) => a.y - b.y);
    bounds
      .slice(1)
      .forEach((rect, i) =>
        expect(bounds[i].y + bounds[i].height).toBeLessThanOrEqual(rect.y),
      );
  } finally {
    chart.dispose();
  }
});

test.each([320, 620])(
  'month display formatting survives layout at %i px',
  width => {
    const chart = init(null, null, {
      renderer: 'svg',
      ssr: true,
      width,
      height: 360,
    });
    const data = ['2003-01', '2003-02'];
    const formatter = (value: string) =>
      getTimeFormatter('%b %Y')(new Date(`${value}-01T00:00:00.000Z`));
    const input = themedOption(
      {
        animation: false,
        legend: { show: false },
        xAxis: { type: 'category', data, axisLabel: { formatter } },
        yAxis: { type: 'value' },
        series: [{ type: 'bar', data: [1, 2] }],
      },
      theme,
      [],
    );
    const measured = jest.fn(measure);
    try {
      // Temporal presentation is established before the layout pass. Callable
      // formatters remain engine-managed, never measured as canonical strings.
      chart.setOption(input);
      expect(updateCategoryLabels(chart, input, measured)).toBe('');
      expect(measured).not.toHaveBeenCalled();
      expect(chart.renderToSVGString()).toContain('Jan 2003');
      expect(chart.renderToSVGString()).toContain('Feb 2003');
      expect(chart.getOption().xAxis).toEqual([
        expect.objectContaining({
          data,
          axisLabel: expect.objectContaining({ formatter }),
        }),
      ]);

      // If the input already contains presentation strings, measure those
      // strings and emit only layout keys, without creating a formatter.
      const displayed = {
        ...input,
        xAxis: { type: 'category', data: data.map(formatter) },
      };
      chart.setOption(displayed, { notMerge: true });
      const patch = JSON.parse(
        updateCategoryLabels(chart, displayed, measured),
      );
      expect(Object.keys(patch.xAxis.axisLabel).sort()).toEqual([
        'interval',
        'overflow',
        'rotate',
        'width',
      ]);
      expect(measured).toHaveBeenCalledWith('Jan 2003', expect.any(String));
      expect(measured).not.toHaveBeenCalledWith('2003-01', expect.any(String));
      expect(chart.renderToSVGString()).toContain('Jan 2003');
      expect(chart.getOption().xAxis).toEqual([
        expect.objectContaining({ data: ['Jan 2003', 'Feb 2003'] }),
      ]);
    } finally {
      chart.dispose();
    }
  },
);

// A 6px-per-character metric keeps the name geometry below easy to follow.
const nameContext = {
  width: 320,
  height: 360,
  plots: [{ left: 40, right: 300, top: 20, bottom: 320 }],
  measure: (text: string) => text.length * 6,
};
const longName = 'Revenue (currency unspecified)'; // 180px

test('an x-axis end name that fits beside the plot is left alone', () => {
  expect(
    axisNamePatch(
      { grid: { bottom: 20 }, xAxis: { name: 'Units' }, yAxis: {} },
      {
        ...nameContext,
        plots: [{ left: 40, right: 200, top: 20, bottom: 320 }],
      },
    ),
  ).toEqual({});
});

test('an x-axis end name without room moves below the labels, whole', () => {
  expect(
    axisNamePatch(
      { grid: { bottom: 20 }, xAxis: { name: longName }, yAxis: {} },
      nameContext,
    ),
  ).toEqual({
    // Centred on the plot (170px) with 150px to the right edge.
    xAxis: { nameLocation: 'middle', nameTruncate: { maxWidth: 300 } },
  });
});

test('a name longer than the centred room truncates and becomes hoverable', () => {
  expect(
    axisNamePatch(
      { grid: { bottom: 20 }, xAxis: { name: longName.repeat(2) } },
      nameContext,
    ),
  ).toEqual({
    xAxis: {
      nameLocation: 'middle',
      nameTruncate: { maxWidth: 300 },
      triggerEvent: true,
      tooltip: { show: true },
    },
  });
});

test('with too little room below the labels, an x-axis end name truncates in place', () => {
  expect(
    axisNamePatch(
      { grid: { bottom: 12 }, xAxis: { name: longName } },
      nameContext,
    ),
  ).toEqual({
    // 320 - 300 - the 15px name gap.
    xAxis: {
      nameTruncate: { maxWidth: 5 },
      triggerEvent: true,
      tooltip: { show: true },
    },
  });
});

test('a y axis at the end side leaves no room there, so the name moves', () => {
  // ECharts would push the name past the right axis' labels.
  expect(
    axisNamePatch(
      {
        grid: { bottom: 20 },
        xAxis: { name: 'Units' },
        yAxis: [{}, { type: 'value' }],
      },
      {
        ...nameContext,
        plots: [{ left: 40, right: 200, top: 40, bottom: 320 }],
      },
    ),
  ).toHaveProperty('xAxis.nameLocation', 'middle');
});

test.each([
  ['left', 0, 'left', 280],
  ['right', 1, 'right', 300],
])(
  'a %s y-axis end name that overflows centred turns toward the plot',
  (_, index, align, maxWidth) => {
    const yAxis = [{}, {}];
    yAxis[index] = { name: longName };
    const patch = axisNamePatch({ yAxis }, nameContext);
    expect((patch.yAxis as Record<string, unknown>[])[index]).toEqual({
      nameGap: 8,
      nameTextStyle: { align },
      nameTruncate: { maxWidth },
    });
  },
);

test('a short y-axis name only closes its gap to the chart top', () => {
  expect(axisNamePatch({ yAxis: { name: 'Units' } }, nameContext)).toEqual({
    yAxis: {
      nameGap: 8,
      nameTextStyle: { align: null },
      nameTruncate: { maxWidth: null },
    },
  });
  expect(
    axisNamePatch(
      { yAxis: { name: 'Units' } },
      {
        ...nameContext,
        plots: [{ left: 40, right: 300, top: 40, bottom: 320 }],
      },
    ),
  ).toEqual({});
});

test.each([
  { nameLocation: 'middle' },
  { nameLocation: 'start' },
  { nameGap: 30 },
  { nameRotate: 0 },
  { nameTruncate: { maxWidth: 80 } },
  { nameTextStyle: { align: 'right' } },
  { nameTextStyle: { padding: 4 } },
  { show: false },
  { position: 'top' },
])('authored name placement %j is left as drawn', settings => {
  expect(
    axisNamePatch(
      {
        grid: { bottom: 20 },
        xAxis: { name: longName, ...settings },
        yAxis: { name: longName, ...settings },
      },
      nameContext,
    ),
  ).not.toHaveProperty('xAxis');
});

test('a relocated name returns to the end once it fits again', () => {
  const chart = init(null, null, {
    renderer: 'svg',
    ssr: true,
    width: 620,
    height: 360,
  });
  const input = themedOption(
    {
      animation: false,
      legend: { show: false },
      xAxis: { type: 'value', name: longName },
      yAxis: { type: 'category', data: ['USA', 'Spain'] },
      series: [{ type: 'bar', data: [2, 1] }],
    },
    theme,
    [],
  );
  try {
    chart.setOption(input);
    const key = updateCategoryLabels(chart, input, measure);
    expect(chart.getOption().xAxis).toEqual([
      expect.objectContaining({ nameLocation: 'middle' }),
    ]);
    // The same option drawn with room beside the plot.
    chart.setOption({ grid: { right: 240 } });
    updateCategoryLabels(chart, input, measure, {}, key);
    expect(chart.getOption().xAxis).toEqual([
      expect.objectContaining({
        nameLocation: 'end',
        nameTruncate: expect.objectContaining({ maxWidth: null }),
      }),
    ]);
  } finally {
    chart.dispose();
  }
});

test('null categories are named <NULL> on every category axis, values untouched', () => {
  const input = {
    xAxis: [
      { type: 'category', data: ['EMEA', null, 'APAC'] },
      { type: 'value' },
    ],
    yAxis: { type: 'category', data: [undefined, 'Japan'] },
    series: [{ type: 'bar', data: [3, null, 1] }],
  };

  const named = withNullCategoryNames(input);

  expect(named.xAxis).toEqual([
    { type: 'category', data: ['EMEA', '<NULL>', 'APAC'] },
    { type: 'value' },
  ]);
  expect(named.yAxis).toEqual({ type: 'category', data: ['<NULL>', 'Japan'] });
  expect(named.series).toBe(input.series);
  expect(input.xAxis[0].data).toEqual(['EMEA', null, 'APAC']);
});

test('an option without a null category comes back as is', () => {
  const values = { xAxis: { data: ['EMEA'] }, yAxis: { data: [null] } };
  expect(withNullCategoryNames(option)).toBe(option);
  // A y axis without a type is a value axis, whose data ECharts ignores.
  expect(withNullCategoryNames(values)).toBe(values);
});

test('a named null category no longer keeps the label layout off its axis', () => {
  const regions = {
    ...option,
    xAxis: { type: 'category', data: ['EMEA', null, 'APAC', 'Japan'] },
  };
  expect(categoryLabelPatch(regions, context)).toEqual({});
  expect(
    categoryLabelPatch(withNullCategoryNames(regions), context),
  ).toHaveProperty('xAxis.axisLabel');
});

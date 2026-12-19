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

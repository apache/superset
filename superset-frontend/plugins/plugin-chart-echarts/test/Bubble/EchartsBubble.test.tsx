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
  render,
  screen,
  userEvent,
} from '../../../../spec/helpers/testing-library';
import type { ReactNode } from 'react';
import { ChartProps, SqlaFormData } from '@superset-ui/core';
import { supersetTheme } from '@apache-superset/core/theme';
import EchartsBubble from '../../src/Bubble/EchartsBubble';
import transformProps from '../../src/Bubble/transformProps';
import type { EchartsBubbleChartProps } from '../../src/Bubble/types';
import Echart from '../../src/components/Echart';
import { LegendType } from '../../src/types';
import type { EchartsProps, EventHandlers } from '../../src/types';

jest.mock('../../src/components/Echart', () => ({
  __esModule: true,
  default: jest.fn(() => null),
}));

jest.mock('@superset-ui/core', () => {
  const core =
    jest.requireActual<typeof import('@superset-ui/core')>('@superset-ui/core');
  const React = jest.requireActual<typeof import('react')>('react');

  return {
    ...core,
    WithLegend: (props: {
      height: number | string;
      width: number | string;
      renderChart: (size: { width: number; height: number }) => ReactNode;
      renderLegend?: (args: { direction: string }) => ReactNode;
    }) =>
      React.createElement(
        React.Fragment,
        null,
        props.renderLegend?.({ direction: 'row' }),
        props.renderChart({
          height: Number(props.height),
          width: Number(props.width),
        }),
      ),
  };
});

const mockedEchart = jest.mocked(Echart);

const formData: SqlaFormData = {
  datasource: '1__table',
  viz_type: 'bubble_v2',
  entity: 'customer_name',
  x: 'count',
  y: 'price',
  size: 'sales',
};

const queriesData = [
  {
    data: [
      {
        customer_name: 'AV Stores, Co.',
        status: 'open',
        count: 10,
        price: 20,
        sales: 30,
      },
      {
        customer_name: 'Alpha Cognac',
        status: 'closed',
        count: 40,
        price: 50,
        sales: 60,
      },
    ],
  },
];

function setup(
  overrides: {
    emitCrossFilters?: boolean;
    filterState?: { selectedValues?: string[] | null };
    series?: string;
    highlight?: boolean;
    showHighlight?: boolean;
    legendType?: LegendType;
  } = {},
) {
  const onContextMenu = jest.fn();
  const setDataMask = jest.fn();
  const chartProps = {
    ...new ChartProps({
      formData: {
        ...formData,
        ...(overrides.series ? { series: overrides.series } : {}),
        ...(overrides.legendType ? { legendType: overrides.legendType } : {}),
        ...(overrides.highlight
          ? {
              highlightDeselectedSeries: ['Alpha Cognac'],
              highlightOpacity: 0.2,
              showHighlightLegend: true,
            }
          : {}),
        ...(overrides.showHighlight !== undefined
          ? { showHighlightLegend: overrides.showHighlight }
          : {}),
      },
      width: 800,
      height: 600,
      queriesData,
      theme: supersetTheme,
      hooks: { onContextMenu, setDataMask },
      filterState: overrides.filterState ?? {},
      emitCrossFilters: overrides.emitCrossFilters ?? true,
    }),
    emitCrossFilters: overrides.emitCrossFilters ?? true,
    filterState: overrides.filterState ?? {},
  } as unknown as EchartsBubbleChartProps;

  const transformed = transformProps(chartProps);
  render(
    <EchartsBubble
      {...transformed}
      onContextMenu={onContextMenu}
      setDataMask={setDataMask}
      emitCrossFilters={overrides.emitCrossFilters ?? true}
      filterState={overrides.filterState ?? {}}
    />,
  );

  const lastCall = [...mockedEchart.mock.calls]
    .reverse()
    .find(([props]) => props !== undefined);
  if (!lastCall) {
    throw new Error('Bubble chart did not render');
  }
  const { eventHandlers } = lastCall[0] as {
    eventHandlers: EventHandlers;
  };
  return { eventHandlers, onContextMenu, setDataMask, transformed };
}

beforeEach(() => {
  mockedEchart.mockClear();
});

test('click emits a cross-filter on the bubble entity', () => {
  const { eventHandlers, setDataMask } = setup();

  eventHandlers.click({
    data: [40, 50, 60, 'Alpha Cognac', null],
  });

  expect(setDataMask).toHaveBeenCalledWith({
    extraFormData: {
      filters: [{ col: 'customer_name', op: 'IN', val: ['Alpha Cognac'] }],
    },
    filterState: {
      label: 'Alpha Cognac',
      value: 'Alpha Cognac',
      selectedValues: ['["Alpha Cognac"]'],
    },
  });
});

test('click clears the cross-filter when the same bubble is already selected', () => {
  const { eventHandlers, setDataMask } = setup({
    filterState: { selectedValues: ['["Alpha Cognac"]'] },
  });

  eventHandlers.click({
    data: [40, 50, 60, 'Alpha Cognac', null],
  });

  expect(setDataMask).toHaveBeenCalledWith({
    extraFormData: { filters: [] },
    filterState: {
      label: null,
      value: null,
      selectedValues: null,
    },
  });
});

test('keeps legend handlers next to the cross-filter handlers', () => {
  const { eventHandlers } = setup();

  expect(eventHandlers.click).toEqual(expect.any(Function));
  expect(eventHandlers.contextmenu).toEqual(expect.any(Function));
  expect(eventHandlers.legendselectchanged).toEqual(expect.any(Function));
});

test('keeps the native ECharts legend for Scroll mode', () => {
  const { transformed } = setup();
  const { legend } = transformed.echartOptions;

  expect(legend).toMatchObject({
    show: true,
    type: LegendType.Scroll,
    selector: false,
  });
});

test('reserves the measured width of Scroll controls in the native legend', () => {
  const getBoundingClientRect = jest
    .spyOn(HTMLElement.prototype, 'getBoundingClientRect')
    .mockImplementation(function getControlsRect(this: HTMLElement) {
      const measuredControlsWidth = this.querySelector(
        'button[aria-label="Highlight"]',
      )
        ? 128
        : 96;
      return {
        bottom: 32,
        height: 32,
        left: 0,
        right: measuredControlsWidth,
        top: 0,
        width: measuredControlsWidth,
        x: 0,
        y: 0,
        toJSON: () => ({}),
      };
    });

  setup({ showHighlight: false });

  const withoutHighlightCall = [...mockedEchart.mock.calls]
    .reverse()
    .find(([props]) => props !== undefined);
  if (!withoutHighlightCall) {
    throw new Error('Bubble chart did not render');
  }
  const [withoutHighlightProps] = withoutHighlightCall as [EchartsProps];

  mockedEchart.mockClear();
  setup({ showHighlight: true });

  const withHighlightCall = [...mockedEchart.mock.calls]
    .reverse()
    .find(([props]) => props !== undefined);
  if (!withHighlightCall) {
    throw new Error('Bubble chart did not render');
  }
  const [withHighlightProps] = withHighlightCall as [EchartsProps];

  expect(withoutHighlightProps.echartOptions.legend).toMatchObject({
    right: 96 + 8 + 8,
  });
  expect(withHighlightProps.echartOptions.legend).toMatchObject({
    right: 128 + 8 + 8,
  });
  getBoundingClientRect.mockRestore();
});

test('uses the custom legend layout for List mode', () => {
  const { transformed } = setup({ legendType: LegendType.Plain });
  const { legend } = transformed.echartOptions;

  expect(legend).toMatchObject({ show: false });
  expect(screen.getByText('Alpha Cognac')).toBeInTheDocument();
  expect(screen.getByText('AV Stores, Co.')).toBeInTheDocument();
});

test('the legend Highlight button applies the author-selected series opacity', async () => {
  const user = userEvent.setup();
  setup({ highlight: true });

  await user.click(screen.getByRole('button', { name: 'Highlight' }));

  const lastCall = [...mockedEchart.mock.calls]
    .reverse()
    .find(([props]) => props !== undefined);
  if (!lastCall) {
    throw new Error('Bubble chart did not render');
  }
  const [chartProps] = lastCall as [EchartsProps];
  const { series: chartSeries } = chartProps.echartOptions;
  expect(Array.isArray(chartSeries)).toBe(true);
  if (!Array.isArray(chartSeries)) {
    throw new Error('Bubble chart series did not render as a list');
  }
  const fadedSeries = chartSeries.find(
    seriesOption =>
      'name' in seriesOption && seriesOption.name === 'Alpha Cognac',
  );
  expect(fadedSeries).toHaveProperty('itemStyle.opacity', 0.12);
});

test('click does not emit a cross-filter when cross-filtering is disabled', () => {
  const { eventHandlers, setDataMask } = setup({ emitCrossFilters: false });

  eventHandlers.click({
    data: [10, 20, 30, 'AV Stores, Co.', null],
  });

  expect(setDataMask).not.toHaveBeenCalled();
});

test('click filters by entity and series when a series dimension is set', () => {
  const { eventHandlers, setDataMask } = setup({ series: 'status' });

  eventHandlers.click({
    data: [10, 20, 30, 'AV Stores, Co.', 'open'],
  });

  expect(setDataMask).toHaveBeenCalledWith({
    extraFormData: {
      filters: [
        { col: 'customer_name', op: 'IN', val: ['AV Stores, Co.'] },
        { col: 'status', op: 'IN', val: ['open'] },
      ],
    },
    filterState: {
      label: 'AV Stores, Co., open',
      value: 'AV Stores, Co., open',
      selectedValues: ['["AV Stores, Co.","open"]'],
    },
  });
});

test('click filters null entity values with IS NULL', () => {
  const { eventHandlers, setDataMask } = setup();

  eventHandlers.click({
    data: [10, 20, 30, null, null],
  });

  expect(setDataMask).toHaveBeenCalledWith({
    extraFormData: {
      filters: [{ col: 'customer_name', op: 'IS NULL' }],
    },
    filterState: {
      label: '<NULL>',
      value: '<NULL>',
      selectedValues: ['[null]'],
    },
  });
});

test('click filters empty-string entity values with IN and a distinct label', () => {
  const { eventHandlers, setDataMask } = setup();

  eventHandlers.click({
    data: [10, 20, 30, '', null],
  });

  expect(setDataMask).toHaveBeenCalledWith({
    extraFormData: {
      filters: [{ col: 'customer_name', op: 'IN', val: [''] }],
    },
    filterState: {
      label: '<empty string>',
      value: '<empty string>',
      selectedValues: ['[""]'],
    },
  });
});

test('click filters null series values with IS NULL', () => {
  const { eventHandlers, setDataMask } = setup({ series: 'status' });

  eventHandlers.click({
    data: [10, 20, 30, 'AV Stores, Co.', null],
  });

  expect(setDataMask).toHaveBeenCalledWith({
    extraFormData: {
      filters: [
        { col: 'customer_name', op: 'IN', val: ['AV Stores, Co.'] },
        { col: 'status', op: 'IS NULL' },
      ],
    },
    filterState: {
      label: 'AV Stores, Co., <NULL>',
      value: 'AV Stores, Co., <NULL>',
      selectedValues: ['["AV Stores, Co.",null]'],
    },
  });
});

test('click ignores events without a bubble datum', () => {
  const { eventHandlers, setDataMask } = setup();

  eventHandlers.click({ data: undefined });

  expect(setDataMask).not.toHaveBeenCalled();
});

test('context menu exposes cross-filter, drill to detail, and drill by', () => {
  const { eventHandlers, onContextMenu } = setup({ series: 'status' });

  eventHandlers.contextmenu({
    data: [10, 20, 30, 'AV Stores, Co.', 'open'],
    event: { stop: jest.fn(), event: { clientX: 12, clientY: 24 } },
  });

  expect(onContextMenu).toHaveBeenCalledTimes(1);
  const [[x, y, payload]] = onContextMenu.mock.calls;
  expect(x).toBe(12);
  expect(y).toBe(24);
  expect(payload.drillToDetail).toEqual([
    expect.objectContaining({
      col: 'customer_name',
      op: '==',
      val: 'AV Stores, Co.',
      formattedVal: 'AV Stores, Co.',
    }),
    expect.objectContaining({
      col: 'status',
      op: '==',
      val: 'open',
      formattedVal: 'open',
    }),
  ]);
  expect(payload.drillBy).toEqual({
    filters: payload.drillToDetail,
    groupbyFieldName: 'entity',
  });
  expect(payload.crossFilter.dataMask.extraFormData.filters).toEqual([
    { col: 'customer_name', op: 'IN', val: ['AV Stores, Co.'] },
    { col: 'status', op: 'IN', val: ['open'] },
  ]);
  expect(payload.crossFilter.isCurrentValueSelected).toBe(false);
});

test('context menu stores a bigint dimension as a string', () => {
  const { eventHandlers, onContextMenu } = setup();

  eventHandlers.contextmenu({
    data: [10, 20, 30, BigInt(10), null],
    event: { stop: jest.fn(), event: { clientX: 1, clientY: 2 } },
  });

  const [[, , payload]] = onContextMenu.mock.calls;
  expect(payload.drillToDetail).toEqual([
    expect.objectContaining({
      col: 'customer_name',
      op: '==',
      val: '10',
    }),
  ]);
  expect(JSON.stringify(payload.crossFilter.dataMask)).toContain('"10"');
});

test('context menu uses IS NULL for an empty bubble dimension', () => {
  const { eventHandlers, onContextMenu } = setup({ series: 'status' });

  eventHandlers.contextmenu({
    data: [10, 20, 30, null, 'open'],
    event: { stop: jest.fn(), event: { clientX: 1, clientY: 2 } },
  });

  const [[, , payload]] = onContextMenu.mock.calls;
  expect(payload.drillToDetail).toEqual([
    expect.objectContaining({
      col: 'customer_name',
      op: 'IS NULL',
      formattedVal: '<NULL>',
    }),
    expect.objectContaining({
      col: 'status',
      op: '==',
      val: 'open',
    }),
  ]);
});

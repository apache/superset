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
import { ChartProps, SqlaFormData } from '@superset-ui/core';
import { supersetTheme } from '@apache-superset/core/theme';
import EchartsBubble from '../../src/Bubble/EchartsBubble';
import transformProps from '../../src/Bubble/transformProps';
import { EchartsBubbleChartProps } from '../../src/Bubble/types';
import Echart from '../../src/components/Echart';
import {
  type EchartsProps,
  LegendOrientation,
  LegendType,
} from '../../src/types';

jest.mock('../../src/components/Echart', () => ({
  __esModule: true,
  default: jest.fn(() => null),
}));

const mockedEchart = jest.mocked(Echart);

const formData: SqlaFormData = {
  datasource: '1__table',
  viz_type: 'bubble_v2',
  entity: 'customer_name',
  x: 'count',
  y: 'price',
  size: 'sales',
  showLegend: false,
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

function getLatestEchartProps(): EchartsProps {
  const lastCall = [...mockedEchart.mock.calls]
    .reverse()
    .find(([props]) => props !== undefined);
  if (!lastCall) {
    throw new Error('Bubble chart did not render');
  }
  return lastCall[0] as EchartsProps;
}

function setup(
  overrides: {
    emitCrossFilters?: boolean;
    filterState?: { selectedValues?: string[] | null };
    series?: string;
    highlight?: boolean;
    showLegend?: boolean;
    legendOrientation?: LegendOrientation;
  } = {},
) {
  const onContextMenu = jest.fn();
  const setDataMask = jest.fn();
  const chartProps = {
    ...new ChartProps({
      formData: {
        ...formData,
        ...(overrides.series ? { series: overrides.series } : {}),
        ...(overrides.showLegend !== undefined
          ? {
              showLegend: overrides.showLegend,
              legendType: LegendType.Scroll,
              legendOrientation:
                overrides.legendOrientation ?? LegendOrientation.Top,
            }
          : {}),
        ...(overrides.highlight
          ? {
              showSelectorLegend: true,
              showHighlightLegend: true,
              highlightDeselectedSeries: ['Alpha Cognac'],
              highlightOpacity: 0.25,
            }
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

  const { eventHandlers } = getLatestEchartProps();
  if (!eventHandlers) {
    throw new Error('Bubble chart rendered without event handlers');
  }
  return { eventHandlers, onContextMenu, setDataMask };
}

beforeEach(() => {
  mockedEchart.mockClear();
});

test('highlight applies author-selected opacity and restores the original chart', async () => {
  const user = userEvent.setup();
  setup({ highlight: true, showLegend: true });
  const originalSeries = getLatestEchartProps().echartOptions.series;

  await user.click(screen.getByRole('button', { name: 'Highlight' }));
  expect(getLatestEchartProps().echartOptions.series).toEqual(
    expect.arrayContaining([
      expect.objectContaining({
        name: 'Alpha Cognac',
        itemStyle: expect.objectContaining({ opacity: 0.15 }),
      }),
    ]),
  );

  await user.click(screen.getByRole('button', { name: 'Highlight' }));
  expect(getLatestEchartProps().echartOptions.series).toEqual(originalSeries);
});

test('bottom scroll legend uses the shared controls instead of native selectors', () => {
  setup({
    highlight: true,
    showLegend: true,
    legendOrientation: LegendOrientation.Bottom,
  });

  expect(screen.getByRole('button', { name: 'All' })).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Inverse' })).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Highlight' })).toBeInTheDocument();
  const { legend } = getLatestEchartProps().echartOptions;
  expect(legend).toEqual(
    expect.objectContaining({
      bottom: 2,
      left: 0,
      selector: false,
      width: expect.any(Number),
    }),
  );
  expect(legend).toEqual(
    expect.objectContaining({ right: expect.any(Number) }),
  );
});

test('shows scroll legend selectors when saved form data omits the selector setting', () => {
  setup({ showLegend: true });

  expect(screen.getByRole('button', { name: 'All' })).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Inverse' })).toBeInTheDocument();
});

test('left scroll legend is bottom-anchored beneath the controls', () => {
  setup({
    highlight: true,
    showLegend: true,
    legendOrientation: LegendOrientation.Left,
  });

  expect(getLatestEchartProps().echartOptions.legend).toEqual(
    expect.objectContaining({ bottom: 0, height: 40 }),
  );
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

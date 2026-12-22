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
import { QueryFormData } from '@superset-ui/core';
import {
  BaseTransformedProps,
  CrossFilterTransformedProps,
} from '../../src/types';
import { allEventHandlers } from '../../src/utils/eventHandlers';

type EventHandlerProps = BaseTransformedProps<QueryFormData> &
  CrossFilterTransformedProps<string[] | string[][]>;

function buildProps(overrides: Partial<EventHandlerProps>): EventHandlerProps {
  return {
    formData: {} as QueryFormData,
    height: 400,
    width: 800,
    queriesData: [],
    filterState: {},
    onContextMenu: jest.fn(),
    setDataMask: jest.fn(),
    emitCrossFilters: true,
    groupby: [],
    labelMap: {} as Record<string, string[] | string[][]>,
    selectedValues: {},
    coltypeMapping: {},
    ...overrides,
  } as EventHandlerProps;
}

test('cross-filter emits dimension value, not metric label, for single-metric chart', () => {
  const setDataMask = jest.fn();
  const props = buildProps({
    groupby: ['topics'],
    labelMap: {
      cancellations: ['cancellations'],
    },
    selectedValues: {},
    setDataMask,
  });

  const handlers = allEventHandlers(props);
  handlers.click({ name: 'cancellations' });

  expect(setDataMask).toHaveBeenCalledWith(
    expect.objectContaining({
      extraFormData: {
        filters: [
          {
            col: 'topics',
            op: 'IN',
            val: ['cancellations'],
          },
        ],
      },
    }),
  );
});

test('cross-filter emits dimension value, not metric label, for multi-metric stacked chart', () => {
  const setDataMask = jest.fn();
  // For multi-metric stacked bars, labelMap values include
  // [metricLabel, ...dimensionValues]
  const props = buildProps({
    groupby: ['topics'],
    labelMap: {
      'Intent, cancellations': ['Intent', 'cancellations'],
      'Intent, renewals': ['Intent', 'renewals'],
      'Volume, cancellations': ['Volume', 'cancellations'],
      'Volume, renewals': ['Volume', 'renewals'],
    },
    selectedValues: {},
    setDataMask,
  });

  const handlers = allEventHandlers(props);
  handlers.click({ name: 'Intent, cancellations' });

  expect(setDataMask).toHaveBeenCalledWith(
    expect.objectContaining({
      extraFormData: {
        filters: [
          {
            col: 'topics',
            op: 'IN',
            val: ['cancellations'],
          },
        ],
      },
    }),
  );
});

test('cross-filter emits correct values for multi-metric chart with multiple groupby columns', () => {
  const setDataMask = jest.fn();
  const props = buildProps({
    groupby: ['region', 'topics'],
    labelMap: {
      'Intent, US, cancellations': ['Intent', 'US', 'cancellations'],
    },
    selectedValues: {},
    setDataMask,
  });

  const handlers = allEventHandlers(props);
  handlers.click({ name: 'Intent, US, cancellations' });

  expect(setDataMask).toHaveBeenCalledWith(
    expect.objectContaining({
      extraFormData: {
        filters: [
          {
            col: 'region',
            op: 'IN',
            val: ['US'],
          },
          {
            col: 'topics',
            op: 'IN',
            val: ['cancellations'],
          },
        ],
      },
    }),
  );
});

test('cross-filter deselects previously selected value', () => {
  const setDataMask = jest.fn();
  const props = buildProps({
    groupby: ['topics'],
    labelMap: {
      cancellations: ['cancellations'],
    },
    selectedValues: { 0: 'cancellations' },
    setDataMask,
  });

  const handlers = allEventHandlers(props);
  handlers.click({ name: 'cancellations' });

  expect(setDataMask).toHaveBeenCalledWith(
    expect.objectContaining({
      extraFormData: {
        filters: [],
      },
    }),
  );
});

test('cross-filter does nothing when emitCrossFilters is false', () => {
  const setDataMask = jest.fn();
  const props = buildProps({
    groupby: ['topics'],
    labelMap: { cancellations: ['cancellations'] },
    selectedValues: {},
    setDataMask,
    emitCrossFilters: false,
  });

  const handlers = allEventHandlers(props);
  handlers.click({ name: 'cancellations' });

  expect(setDataMask).not.toHaveBeenCalled();
});

test('cross-filter does not emit when pie Total pseudo-element is clicked (name not in labelMap)', () => {
  const setDataMask = jest.fn();
  const props = buildProps({
    groupby: ['category'],
    labelMap: {
      Electronics: ['Electronics'],
      Clothing: ['Clothing'],
    },
    selectedValues: {},
    setDataMask,
  });

  const handlers = allEventHandlers(props);
  // "Total" is a graphic text element rendered by showTotal; it is never a
  // labelMap key, so clicking it must not emit any cross-filter.
  handlers.click({ name: 'Total' });

  expect(setDataMask).not.toHaveBeenCalled();
});

test('cross-filter does not emit when pie Other slice is clicked (name not in labelMap)', () => {
  const setDataMask = jest.fn();
  const props = buildProps({
    groupby: ['category'],
    labelMap: {
      Electronics: ['Electronics'],
      Clothing: ['Clothing'],
    },
    selectedValues: {},
    setDataMask,
  });

  const handlers = allEventHandlers(props);
  // "Other" is the aggregated slice rendered by thresholdForOther; it is never
  // a labelMap key, so clicking it must not emit any cross-filter.
  handlers.click({ name: 'Other' });

  expect(setDataMask).not.toHaveBeenCalled();
});

test('cross-filter ignores a click on a name absent from labelMap (#42340)', () => {
  // The pie's Total graphic text and its aggregated "Other" slice are not
  // categories, so they have no labelMap entry. Building a mask from one left
  // every groupby column as `IS NULL`, because `[].every(...)` is true.
  const setDataMask = jest.fn();
  const props = buildProps({
    groupby: ['topics'],
    labelMap: { cancellations: ['cancellations'] },
    selectedValues: {},
    setDataMask,
  });

  const handlers = allEventHandlers(props);
  handlers.click({ name: 'Total: 1234' });
  handlers.click({ name: 'Other' });

  expect(setDataMask).not.toHaveBeenCalled();
});

test('cross-filter still deselects a previously selected value that is missing from labelMap', () => {
  const setDataMask = jest.fn();
  const props = buildProps({
    groupby: ['topics'],
    labelMap: {
      cancellations: ['cancellations'],
    },
    // "Other" was selected before it dropped out of labelMap (e.g. a stale
    // cross-filter from an earlier render or dashboard state).
    selectedValues: { 0: 'Other' },
    setDataMask,
  });

  const handlers = allEventHandlers(props);
  handlers.click({ name: 'Other' });

  expect(setDataMask).toHaveBeenCalledWith(
    expect.objectContaining({
      extraFormData: {
        filters: [],
      },
    }),
  );
});

test('cross-filter emits aggregated rows when pie Other slice is clicked with isOther flag', () => {
  const setDataMask = jest.fn();
  const props = buildProps({
    groupby: ['category'],
    labelMap: {
      Electronics: ['Electronics'],
      Clothing: ['Clothing'],
      // The aggregated "Other" slice is stored under the __other__ prefix
      // to avoid colliding with any real data row named "Other".
      __other__Other: [['SmallA'], ['SmallB']],
    },
    selectedValues: {},
    setDataMask,
  });

  const handlers = allEventHandlers(props);
  // Simulate ECharts click event on the aggregated Other slice.
  // The pie chart attaches the slice's labelMap key as data.selectionKey.
  handlers.click({
    name: 'Other',
    data: { isOther: true, selectionKey: '__other__Other' },
  });

  expect(setDataMask).toHaveBeenCalledWith(
    expect.objectContaining({
      extraFormData: {
        filters: [
          {
            col: 'category',
            op: 'IN',
            val: ['SmallA', 'SmallB'],
          },
        ],
      },
    }),
  );
});

test('cross-filter emits correct filter for real data row named "Other" (no selectionKey)', () => {
  const setDataMask = jest.fn();
  const props = buildProps({
    groupby: ['category'],
    labelMap: {
      // A real data row whose category value is literally "Other"
      Other: ['Other'],
      // The aggregated slice is stored separately under the __other__ prefix
      __other__Other: [['SmallA'], ['SmallB']],
    },
    selectedValues: {},
    setDataMask,
  });

  const handlers = allEventHandlers(props);
  // Clicking a real "Other" row — no selectionKey, so it uses the plain name.
  handlers.click({ name: 'Other' });

  expect(setDataMask).toHaveBeenCalledWith(
    expect.objectContaining({
      extraFormData: {
        filters: [
          {
            col: 'category',
            op: 'IN',
            val: ['Other'],
          },
        ],
      },
    }),
  );
});

test('cross-filter does not emit when isOther slice has no labelMap entry', () => {
  const setDataMask = jest.fn();
  const props = buildProps({
    groupby: ['category'],
    labelMap: {
      Electronics: ['Electronics'],
      // __other__Other is NOT in labelMap — no rows were aggregated
    },
    selectedValues: {},
    setDataMask,
  });

  const handlers = allEventHandlers(props);
  handlers.click({
    name: 'Other',
    data: { isOther: true, selectionKey: '__other__Other' },
  });

  expect(setDataMask).not.toHaveBeenCalled();
});

test('cross-filter does not emit for an aggregated slice with multiple groupby columns', () => {
  // Independent per-column IN filters would also match (US, B) and (CA, A),
  // which can be visible slices of their own.
  const setDataMask = jest.fn();
  const onContextMenu = jest.fn();
  const props = buildProps({
    groupby: ['country', 'category'],
    labelMap: {
      'US, B': ['US', 'B'],
      __other__Other: [
        ['US', 'A'],
        ['CA', 'B'],
      ],
    },
    selectedValues: {},
    setDataMask,
    onContextMenu,
  });
  const data = { isOther: true, selectionKey: '__other__Other' };

  const handlers = allEventHandlers(props);
  handlers.click({ name: 'Other', data });
  handlers.contextmenu({
    name: 'Other',
    data,
    event: {
      stop: jest.fn(),
      event: { clientX: 1, clientY: 2 } as unknown as PointerEvent,
    },
  });

  expect(setDataMask).not.toHaveBeenCalled();
  expect(onContextMenu).toHaveBeenCalledWith(1, 2, {
    drillToDetail: [],
    crossFilter: undefined,
    drillBy: undefined,
  });
});

test.each([[['category']], [['country', 'category']]])(
  'cross-filter deselects an aggregated slice grouped by %j',
  groupby => {
    const setDataMask = jest.fn();
    const props = buildProps({
      groupby,
      labelMap: { __other__Other: [groupby.map(() => 'SmallA')] },
      selectedValues: { 0: '__other__Other' },
      setDataMask,
    });

    allEventHandlers(props).click({
      name: 'Other',
      data: { isOther: true, selectionKey: '__other__Other' },
    });

    expect(setDataMask).toHaveBeenCalledWith({
      extraFormData: { filters: [] },
      filterState: { value: null, selectedValues: null },
    });
  },
);

test('context menu on an aggregated slice offers no Drill By', () => {
  const onContextMenu = jest.fn();
  const props = buildProps({
    groupby: ['category'],
    labelMap: {
      Electronics: ['Electronics'],
      __other__Other: [['SmallA'], ['SmallB']],
    },
    selectedValues: {},
    onContextMenu,
  });

  allEventHandlers(props).contextmenu({
    name: 'Other',
    data: { isOther: true, selectionKey: '__other__Other' },
    event: {
      stop: jest.fn(),
      event: { clientX: 1, clientY: 2 } as unknown as PointerEvent,
    },
  });

  expect(onContextMenu).toHaveBeenCalledWith(
    1,
    2,
    expect.objectContaining({ drillToDetail: [], drillBy: undefined }),
  );
});

test('cross-filter ignores a click with an empty name (#42340)', () => {
  const setDataMask = jest.fn();
  const props = buildProps({
    groupby: ['topics'],
    labelMap: { cancellations: ['cancellations'] },
    selectedValues: {},
    setDataMask,
  });

  const handlers = allEventHandlers(props);
  handlers.click({ name: '' });

  expect(setDataMask).not.toHaveBeenCalled();
});

test('context menu offers no cross-filter for an unresolvable name (#42340)', () => {
  const onContextMenu = jest.fn();
  const props = buildProps({
    groupby: ['topics'],
    labelMap: { cancellations: ['cancellations'] },
    selectedValues: {},
    onContextMenu,
  });

  const handlers = allEventHandlers(props);
  handlers.contextmenu({
    name: 'Total: 1234',
    event: {
      stop: jest.fn(),
      event: { clientX: 1, clientY: 2 } as unknown as PointerEvent,
    },
  });

  // contextMenuEventHandler already bails out before opening the menu
  expect(onContextMenu).not.toHaveBeenCalled();
});

test('context menu passes drillToDetail and drillBy filters for a resolved groupby value', () => {
  const onContextMenu = jest.fn();
  const props = buildProps({
    groupby: ['topics'],
    labelMap: { cancellations: ['cancellations'] },
    selectedValues: {},
    onContextMenu,
  });

  const handlers = allEventHandlers(props);
  handlers.contextmenu({
    name: 'cancellations',
    event: {
      stop: jest.fn(),
      event: { clientX: 10, clientY: 20 } as unknown as PointerEvent,
    },
  });

  expect(onContextMenu).toHaveBeenCalledWith(
    10,
    20,
    expect.objectContaining({
      drillToDetail: [
        {
          col: 'topics',
          op: '==',
          val: 'cancellations',
          formattedVal: 'cancellations',
        },
      ],
      drillBy: {
        filters: [
          {
            col: 'topics',
            op: '==',
            val: 'cancellations',
            formattedVal: 'cancellations',
          },
        ],
        groupbyFieldName: 'groupby',
      },
    }),
  );
});

test('context menu passes empty drill filters when the chart has no groupby', () => {
  const onContextMenu = jest.fn();
  const props = buildProps({
    groupby: [],
    labelMap: {},
    selectedValues: {},
    onContextMenu,
  });

  const handlers = allEventHandlers(props);
  handlers.contextmenu({
    name: 'total',
    event: {
      stop: jest.fn(),
      event: { clientX: 3, clientY: 4 } as unknown as PointerEvent,
    },
  });

  expect(onContextMenu).toHaveBeenCalledWith(
    3,
    4,
    expect.objectContaining({
      drillToDetail: [],
      drillBy: { filters: [], groupbyFieldName: 'groupby' },
      crossFilter: undefined,
    }),
  );
});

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

import reducer, { getInitialDataMask } from './reducer';
import {
  SET_DATA_MASK_FOR_FILTER_CHANGES_COMPLETE,
  type SetDataMaskForFilterChangesComplete,
} from './actions';
import {
  type ChartCustomization,
  type DataMaskStateWithId,
  type Filter,
  type FilterConfiguration,
  type NativeFilterTarget,
  NativeFilterType,
  ChartCustomizationType,
  DatasourceType,
} from '@superset-ui/core';
import { getSelectExtraFormData } from 'src/filters/utils';
import { HYDRATE_DASHBOARD } from 'src/dashboard/actions/hydrate';

// Helper to create minimal filter for testing
const createFilter = (
  id: string,
  columnName = 'col',
  controlValues = {},
): Filter =>
  ({
    id,
    name: id,
    type: NativeFilterType.NativeFilter,
    scope: { rootPath: [], excluded: [] },
    chartsInScope: [],
    tabsInScope: [],
    controlValues,
    filterType: 'filter_select',
    targets: [{ column: { name: columnName } } as NativeFilterTarget],
    defaultDataMask: { filterState: { value: undefined } },
    cascadeParentIds: [],
    description: '',
  }) satisfies Partial<Filter> as Filter;

// Helper to create action for filter modification
const createModifyAction = (
  modifiedFilter: Filter,
  oldFilters = {},
): SetDataMaskForFilterChangesComplete => ({
  type: SET_DATA_MASK_FOR_FILTER_CHANGES_COMPLETE,
  filterChanges: {
    deleted: [],
    reordered: [],
    modified: [modifiedFilter],
  },
  filters: oldFilters,
});

test('when user edits a filter and changes targets, other filters maintain their selected values', () => {
  const initialState: DataMaskStateWithId = {
    'NATIVE_FILTER-1': {
      id: 'NATIVE_FILTER-1',
      ...getInitialDataMask('NATIVE_FILTER-1'),
      filterState: { value: ['foo'] },
    },
    'NATIVE_FILTER-2': {
      id: 'NATIVE_FILTER-2',
      ...getInitialDataMask('NATIVE_FILTER-2'),
      filterState: { value: ['bar'] },
    },
  };

  const action = createModifyAction(
    createFilter('NATIVE_FILTER-1', 'col_changed'),
  );

  const result = reducer(initialState, action);

  expect(result['NATIVE_FILTER-2']?.filterState?.value).toEqual(['bar']);
  expect(result['NATIVE_FILTER-1']?.filterState?.value).toBeUndefined();
});

test('when user edits a filter without changing targets, their selection is preserved', () => {
  const initialState: DataMaskStateWithId = {
    'NATIVE_FILTER-1': {
      id: 'NATIVE_FILTER-1',
      ...getInitialDataMask('NATIVE_FILTER-1'),
      extraFormData: { time_range: '1 year ago' },
      filterState: { value: ['foo'] },
    },
  };

  const oldFilters = {
    'NATIVE_FILTER-1': createFilter('NATIVE_FILTER-1', 'col_a', {
      enableEmptyFilter: true,
    }),
  };

  const action = createModifyAction(
    createFilter('NATIVE_FILTER-1', 'col_a', { enableEmptyFilter: true }),
    oldFilters,
  );

  const result = reducer(initialState, action);

  expect(result['NATIVE_FILTER-1']?.filterState?.value).toEqual(['foo']);
  expect(result['NATIVE_FILTER-1']?.extraFormData?.time_range).toEqual(
    '1 year ago',
  );
});

test('when a required range filter was cleared to [null, null], modifying it applies the new default instead of the cleared state', () => {
  // Regression for the PR #40470 review: [null, null] is a range filter's
  // canonical "cleared" value. It must count as "no value" so the empty state
  // does not wipe a newly-defined default — consistent with `loadedHasValue`
  // in fillNativeFilters.
  const initialState: DataMaskStateWithId = {
    'NATIVE_FILTER-1': {
      id: 'NATIVE_FILTER-1',
      ...getInitialDataMask('NATIVE_FILTER-1'),
      filterState: { value: [null, null] },
    },
  };

  const oldFilters = {
    'NATIVE_FILTER-1': {
      ...createFilter('NATIVE_FILTER-1', 'col_a', { enableEmptyFilter: true }),
      filterType: 'filter_range',
    } as Filter,
  };

  const modifiedFilter: Filter = {
    ...createFilter('NATIVE_FILTER-1', 'col_a', { enableEmptyFilter: true }),
    filterType: 'filter_range',
    defaultDataMask: { filterState: { value: [10, 20] } },
  };

  const action = createModifyAction(modifiedFilter, oldFilters);

  const result = reducer(initialState, action);

  // The cleared [null, null] state must not be preserved; the new default wins.
  expect(result['NATIVE_FILTER-1']?.filterState?.value).toEqual([10, 20]);
});

test('when a required select holds the NULL option, modifying it keeps that selection', () => {
  // <NULL> is an option a select offers, so editing the filter's config must
  // not read it as "cleared" and swap in the default.
  const initialState: DataMaskStateWithId = {
    'NATIVE_FILTER-1': {
      id: 'NATIVE_FILTER-1',
      ...getInitialDataMask('NATIVE_FILTER-1'),
      filterState: { value: [null] },
    },
  };

  const oldFilters = {
    'NATIVE_FILTER-1': createFilter('NATIVE_FILTER-1', 'col_a', {
      enableEmptyFilter: true,
    }),
  };

  const modifiedFilter: Filter = {
    ...createFilter('NATIVE_FILTER-1', 'col_a', { enableEmptyFilter: true }),
    defaultDataMask: { filterState: { value: ['foo'] } },
  };

  const action = createModifyAction(modifiedFilter, oldFilters);

  const result = reducer(initialState, action);

  expect(result['NATIVE_FILTER-1']?.filterState?.value).toEqual([null]);
});

test('when a range filter is changed to a select, its cleared [null, null] does not survive as a selection', () => {
  // A stored value only means something to the filter type that wrote it:
  // read as a select, a range's cleared [null, null] is two <NULL> picks.
  const initialState: DataMaskStateWithId = {
    'NATIVE_FILTER-1': {
      id: 'NATIVE_FILTER-1',
      ...getInitialDataMask('NATIVE_FILTER-1'),
      filterState: { value: [null, null] },
    },
  };

  const oldFilters = {
    'NATIVE_FILTER-1': {
      ...createFilter('NATIVE_FILTER-1', 'col_a', { enableEmptyFilter: true }),
      filterType: 'filter_range',
    } as Filter,
  };

  const modifiedFilter: Filter = {
    ...createFilter('NATIVE_FILTER-1', 'col_a', { enableEmptyFilter: true }),
    defaultDataMask: { filterState: { value: ['foo'] } },
  };

  const action = createModifyAction(modifiedFilter, oldFilters);

  const result = reducer(initialState, action);

  expect(result['NATIVE_FILTER-1']?.filterState?.value).toEqual(['foo']);
});

// Runtime data from the server can contain null entries in
// chart_customization_config even though the TS type does not include | null
// yet. These helpers build HYDRATE_DASHBOARD actions that mirror that reality.
function hydrateAction(
  chartCustomizationConfig: unknown[],
  nativeFilterConfig: FilterConfiguration = [],
) {
  return {
    type: HYDRATE_DASHBOARD as typeof HYDRATE_DASHBOARD,
    data: {
      dashboardInfo: {
        metadata: {
          native_filter_configuration: nativeFilterConfig,
          chart_customization_config:
            chartCustomizationConfig as ChartCustomization[],
        },
      },
      dataMask: {},
    },
  };
}

test('HYDRATE_DASHBOARD keeps a required select whose saved value is NULL', () => {
  // <NULL> is one of the options a select offers, so a saved selection of it
  // must survive a reload rather than being replaced by the configured
  // default. Only a range spells its cleared state with nulls.
  const filterId = 'NATIVE_FILTER-null-select';
  const filter = {
    ...createFilter(filterId, 'channel', { enableEmptyFilter: true }),
    defaultDataMask: {
      filterState: { value: ['Paid Search'] },
      extraFormData: {
        filters: [{ col: 'channel', op: 'IN' as const, val: ['Paid Search'] }],
      },
    },
  } as Filter;
  const action = hydrateAction([], [filter]);
  action.data.dataMask = {
    [filterId]: {
      id: filterId,
      filterState: { value: [null] },
      extraFormData: {
        filters: [{ col: 'channel', op: 'IN' as const, val: [null] }],
      },
    },
  } as never;

  const state = reducer({}, action);

  expect(state[filterId].filterState?.value).toEqual([null]);
});

test('HYDRATE_DASHBOARD restores the default for a required range saved empty', () => {
  // The all-null pair is how a range spells cleared, so it is not a selection
  // and the default still takes over.
  const filterId = 'NATIVE_FILTER-empty-range';
  const filter = {
    ...createFilter(filterId, 'age', { enableEmptyFilter: true }),
    filterType: 'filter_range',
    defaultDataMask: {
      filterState: { value: [10, 70] },
      extraFormData: { filters: [{ col: 'age', op: '>=' as const, val: 10 }] },
    },
  } as Filter;
  const action = hydrateAction([], [filter]);
  action.data.dataMask = {
    [filterId]: {
      id: filterId,
      filterState: { value: [null, null] },
      extraFormData: {},
    },
  } as never;

  const state = reducer({}, action);

  expect(state[filterId].filterState?.value).toEqual([10, 70]);
});

test('HYDRATE_DASHBOARD filters null entries from chart_customization_config', () => {
  const customizationId = 'CHART_CUSTOMIZATION-group-1';
  const action = hydrateAction([
    null,
    {
      id: customizationId,
      type: ChartCustomizationType.ChartCustomization,
      name: 'Dynamic Group By',
      filterType: 'chart_customization_dynamic_groupby',
      targets: [{ datasetId: 1, column: { name: 'status' } }],
      scope: { rootPath: ['ROOT_ID'], excluded: [] },
      chartsInScope: [10],
      defaultDataMask: {
        extraFormData: {},
        filterState: { value: ['status'] },
      },
      controlValues: {},
      cascadeParentIds: [],
      description: '',
    },
    null,
  ]);

  const result = reducer({}, action);

  expect(result[customizationId]).toBeDefined();
  expect(result[customizationId].filterState?.value).toEqual(['status']);
});

test('HYDRATE_DASHBOARD handles chart_customization_config that is entirely null', () => {
  const action = hydrateAction([null, null]);

  const result = reducer({}, action);

  // Should not crash; no customization keys should appear
  const customizationKeys = Object.keys(result).filter(k =>
    k.startsWith('CHART_CUSTOMIZATION'),
  );
  expect(customizationKeys).toHaveLength(0);
});

test('restored native and customization values cannot inherit a versioned default marker', () => {
  const target = {
    datasetId: 7,
    datasourceType: DatasourceType.SemanticView,
    column: { name: 'Orders.status' },
    semantic_selection_version: 'cube-member-id-v1',
  };
  const defaultDataMask = {
    filterState: { value: ['current'] },
    extraFormData: {
      semantic_selection_sources: [
        { datasource: '7__semantic_view', version: 'cube-member-id-v1' },
      ],
    },
  };
  const filter: Filter = {
    ...createFilter('NATIVE_FILTER-identity'),
    targets: [target],
    defaultDataMask,
  };
  const customization: ChartCustomization = {
    id: 'CHART_CUSTOMIZATION-identity',
    type: ChartCustomizationType.ChartCustomization,
    name: 'Group',
    filterType: 'chart_customization_dynamic_groupby',
    targets: [target],
    defaultDataMask,
    controlValues: {},
    scope: { rootPath: [], excluded: [] },
  };
  const loaded: DataMaskStateWithId = {
    [filter.id]: { id: filter.id, filterState: { value: ['old title'] } },
    [customization.id]: {
      id: customization.id,
      filterState: { value: ['old title'] },
    },
  };
  const result = reducer({}, {
    type: HYDRATE_DASHBOARD,
    data: {
      dataMask: loaded,
      dashboardInfo: {
        metadata: {
          native_filter_configuration: [filter],
          chart_customization_config: [customization],
        },
      },
    },
  } as Parameters<typeof reducer>[1]);
  for (const id of [filter.id, customization.id]) {
    expect(result[id].filterState?.value).toEqual(['old title']);
    expect(
      result[id].extraFormData?.semantic_selection_sources,
    ).toBeUndefined();
  }
});

test.each<[null | [], boolean]>([
  [null, false],
  [[], false],
  [null, true],
  [[], true],
])(
  'HYDRATE_DASHBOARD preserves an explicit required select clear (value: %j, UI mask: %j) from a permalink',
  (value, useUiMask) => {
    const id = 'NATIVE_FILTER-region';
    const filter: Filter = {
      ...createFilter(id, 'region', { enableEmptyFilter: true }),
      defaultDataMask: {
        filterState: { value: ['APAC'] },
        extraFormData: {
          filters: [{ col: 'region', op: 'IN', val: ['APAC'] }],
        },
      },
    };
    // The mask produced by apply_dashboard_filters for values: [].
    const dataMask: DataMaskStateWithId = {
      [id]: {
        id,
        ownState: {},
        filterState: { value },
        extraFormData: {
          adhoc_filters: [
            {
              expressionType: 'SQL',
              clause: 'WHERE',
              sqlExpression: '1 = 0',
            },
          ],
        },
      },
    };
    if (useUiMask) {
      dataMask[id].extraFormData = getSelectExtraFormData('region', [], true);
    }
    const action = hydrateAction([], [filter]);
    action.data.dataMask = dataMask;

    expect(reducer({}, action)[id]).toEqual(dataMask[id]);
  },
);

test('HYDRATE_DASHBOARD still restores a required select default for an incomplete permalink', () => {
  const id = 'NATIVE_FILTER-region';
  const filter: Filter = {
    ...createFilter(id, 'region', { enableEmptyFilter: true }),
    defaultDataMask: {
      filterState: { value: ['APAC'] },
      extraFormData: {
        filters: [{ col: 'region', op: 'IN', val: ['APAC'] }],
      },
    },
  };
  const action = hydrateAction([], [filter]);
  action.data.dataMask = {
    [id]: { id, filterState: { value: null }, extraFormData: {} },
  };
  const result = reducer({}, action)[id];

  expect(result.filterState).toEqual(filter.defaultDataMask.filterState);
  expect(result.extraFormData).toEqual(filter.defaultDataMask.extraFormData);
});

test.each([null, 'invalid', {}, 1, [null], [undefined], [1], [{}]])(
  'HYDRATE_DASHBOARD restores a required select default for malformed adhoc filters (%j)',
  adhocFilters => {
    const id = 'NATIVE_FILTER-region';
    const filter: Filter = {
      ...createFilter(id, 'region', { enableEmptyFilter: true }),
      defaultDataMask: {
        filterState: { value: ['APAC'] },
        extraFormData: {
          filters: [{ col: 'region', op: 'IN', val: ['APAC'] }],
        },
      },
    };
    const action = hydrateAction([], [filter]);
    action.data.dataMask = {
      [id]: {
        id,
        filterState: { value: null },
        // Permalinks are runtime input and may violate the TypeScript schema.
        extraFormData: {
          adhoc_filters: adhocFilters,
        } as unknown as DataMaskStateWithId[string]['extraFormData'],
      },
    };

    const result = reducer({}, action)[id];
    expect(result.filterState).toEqual(filter.defaultDataMask.filterState);
    expect(result.extraFormData).toEqual(filter.defaultDataMask.extraFormData);
  },
);

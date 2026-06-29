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
  ChartCustomizationType,
  DatasourceType,
  type ChartCustomization,
  type DataMaskStateWithId,
  type Filter,
  type FilterConfiguration,
} from '@superset-ui/core';
import { getSelectExtraFormData } from 'src/filters/utils';
import {
  useDataMaskStore,
  getInitialDataMask,
  buildHydratedDataMask,
} from './useDataMaskStore';

const store = useDataMaskStore;

beforeEach(() => {
  store.setState({ dataMask: {} });
});

test('has empty initial state', () => {
  expect(store.getState().dataMask).toEqual({});
});

test('getInitialDataMask returns the empty mask shape', () => {
  expect(getInitialDataMask('NATIVE_FILTER-1')).toEqual({
    id: 'NATIVE_FILTER-1',
    extraFormData: {},
    filterState: {},
    ownState: {},
  });
});

test('updateDataMask merges into the initial mask shape', () => {
  store.getState().updateDataMask('NATIVE_FILTER-1', {
    filterState: { value: ['a'] },
  });
  expect(store.getState().dataMask['NATIVE_FILTER-1']).toEqual({
    id: 'NATIVE_FILTER-1',
    extraFormData: {},
    filterState: { value: ['a'] },
    ownState: {},
  });
});

test('updateDataMask preserves prior fields on a second update', () => {
  store.getState().updateDataMask('f1', { filterState: { value: ['a'] } });
  store
    .getState()
    .updateDataMask('f1', { extraFormData: { time_range: 'Last week' } });
  expect(store.getState().dataMask.f1.filterState).toEqual({ value: ['a'] });
  expect(store.getState().dataMask.f1.extraFormData).toEqual({
    time_range: 'Last week',
  });
});

test('removeDataMask deletes a single filter entry', () => {
  store.getState().updateDataMask('f1', {});
  store.getState().updateDataMask('f2', {});
  store.getState().removeDataMask('f1');
  expect(store.getState().dataMask.f1).toBeUndefined();
  expect(store.getState().dataMask.f2).toBeDefined();
});

test('clearDataMask empties the whole map', () => {
  store.getState().updateDataMask('f1', {});
  store.getState().clearDataMask();
  expect(store.getState().dataMask).toEqual({});
});

test('hydrateDataMask seeds native filters from the dashboard metadata', () => {
  const metadata = {
    native_filter_configuration: [
      { id: 'NATIVE_FILTER-1', defaultDataMask: { filterState: { value: 1 } } },
    ] as unknown as FilterConfiguration,
  };
  store.getState().hydrateDataMask(metadata);
  expect(store.getState().dataMask['NATIVE_FILTER-1']).toMatchObject({
    id: 'NATIVE_FILTER-1',
    filterState: { value: 1 },
  });
});

test('hydrateDataMask applies the loaded dataMask over the defaults', () => {
  const metadata = {
    native_filter_configuration: [
      { id: 'NATIVE_FILTER-1', defaultDataMask: {} },
    ] as unknown as FilterConfiguration,
  };
  store.getState().hydrateDataMask(metadata, {
    'NATIVE_FILTER-1': {
      id: 'NATIVE_FILTER-1',
      extraFormData: {},
      filterState: { value: ['loaded'] },
      ownState: {},
    },
  });
  expect(store.getState().dataMask['NATIVE_FILTER-1'].filterState).toEqual({
    value: ['loaded'],
  });
});

test('hydrateExploreDataMask merges loaded masks into existing state', () => {
  store.getState().updateDataMask('keep', { filterState: { value: 1 } });
  store.getState().hydrateExploreDataMask({
    incoming: {
      id: 'incoming',
      extraFormData: {},
      filterState: { value: 2 },
      ownState: {},
    },
  });
  expect(store.getState().dataMask.keep).toBeDefined();
  expect(store.getState().dataMask.incoming.filterState).toEqual({ value: 2 });
});

test('setDataMaskForFilterChanges drops deleted filters', () => {
  store.getState().updateDataMask('NATIVE_FILTER-1', {});
  store.getState().updateDataMask('NATIVE_FILTER-2', {});
  store.getState().setDataMaskForFilterChanges({
    modified: [],
    deleted: ['NATIVE_FILTER-1'],
    reordered: [],
  });
  expect(store.getState().dataMask['NATIVE_FILTER-1']).toBeUndefined();
  expect(store.getState().dataMask['NATIVE_FILTER-2']).toBeDefined();
});

test('buildHydratedDataMask seeds cross-filter chart_configuration ids', () => {
  const result = buildHydratedDataMask({ chart_configuration: { 42: {} } }, {});
  expect(result['42']).toEqual(getInitialDataMask('42'));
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
  const filterId = 'NATIVE_FILTER-identity';
  const customizationId = 'CHART_CUSTOMIZATION-identity';
  const metadata = {
    native_filter_configuration: [
      { id: filterId, targets: [target], defaultDataMask },
    ] as unknown as FilterConfiguration,
    chart_customization_config: [
      {
        id: customizationId,
        type: ChartCustomizationType.ChartCustomization,
        name: 'Group',
        filterType: 'chart_customization_dynamic_groupby',
        targets: [target],
        defaultDataMask,
        controlValues: {},
        scope: { rootPath: [], excluded: [] },
      },
    ] as unknown as ChartCustomization[],
  };
  const loaded = {
    [filterId]: { id: filterId, filterState: { value: ['old title'] } },
    [customizationId]: {
      id: customizationId,
      filterState: { value: ['old title'] },
    },
  } as unknown as DataMaskStateWithId;
  const result = buildHydratedDataMask(metadata, {}, loaded);
  for (const id of [filterId, customizationId]) {
    expect(result[id].filterState?.value).toEqual(['old title']);
    expect(
      result[id].extraFormData?.semantic_selection_sources,
    ).toBeUndefined();
  }
});

test('buildHydratedDataMask keeps live cross-filters by default, drops them when preserveLiveExtras=false', () => {
  const liveCrossFilter = {
    '99': {
      id: '99',
      extraFormData: {},
      filterState: { value: [1] },
      ownState: {},
    },
  };
  // Initial hydration carries the live cross-filter over.
  expect(buildHydratedDataMask({}, liveCrossFilter)['99']).toBeDefined();
  // In-place discard passes false, clearing it.
  expect(
    buildHydratedDataMask({}, liveCrossFilter, undefined, false)['99'],
  ).toBeUndefined();
});

test('subscribeWithSelector fires when dataMask changes', () => {
  const listener = jest.fn();
  const unsub = store.subscribe(s => s.dataMask, listener);
  store.getState().updateDataMask('f1', {});
  expect(listener).toHaveBeenCalled();
  unsub();
});

// Ported from the retired dataMask reducer tests: the required-filter default
// restore and its explicit-clear exception now live in fillNativeFilters here.
const REQUIRED_SELECT_ID = 'NATIVE_FILTER-region';

const requiredSelectMetadata = () => ({
  native_filter_configuration: [
    {
      id: REQUIRED_SELECT_ID,
      name: 'region',
      filterType: 'filter_select',
      controlValues: { enableEmptyFilter: true },
      targets: [],
      defaultDataMask: {
        filterState: { value: ['APAC'] },
        extraFormData: {
          filters: [{ col: 'region', op: 'IN', val: ['APAC'] }],
        },
      },
    },
  ] as unknown as FilterConfiguration,
});

test.each<[null | [], boolean]>([
  [null, false],
  [[], false],
  [null, true],
  [[], true],
])(
  'preserves an explicit required select clear (value: %j, UI mask: %j) from a permalink',
  (value, useUiMask) => {
    // The mask apply_dashboard_filters produces for values: [].
    const loaded: DataMaskStateWithId = {
      [REQUIRED_SELECT_ID]: {
        id: REQUIRED_SELECT_ID,
        ownState: {},
        filterState: { value },
        extraFormData: {
          adhoc_filters: [
            { expressionType: 'SQL', clause: 'WHERE', sqlExpression: '1 = 0' },
          ],
        },
      },
    };
    if (useUiMask) {
      loaded[REQUIRED_SELECT_ID].extraFormData = getSelectExtraFormData(
        'region',
        [],
        true,
      );
    }

    const result = buildHydratedDataMask(requiredSelectMetadata(), {}, loaded);

    expect(result[REQUIRED_SELECT_ID].filterState).toEqual({ value });
    expect(result[REQUIRED_SELECT_ID].extraFormData).toEqual(
      loaded[REQUIRED_SELECT_ID].extraFormData,
    );
  },
);

test('still restores a required select default for an incomplete permalink', () => {
  const loaded = {
    [REQUIRED_SELECT_ID]: {
      id: REQUIRED_SELECT_ID,
      filterState: { value: null },
      extraFormData: {},
    },
  } as unknown as DataMaskStateWithId;

  const result = buildHydratedDataMask(requiredSelectMetadata(), {}, loaded);

  expect(result[REQUIRED_SELECT_ID].filterState).toEqual({ value: ['APAC'] });
  expect(result[REQUIRED_SELECT_ID].extraFormData).toEqual({
    filters: [{ col: 'region', op: 'IN', val: ['APAC'] }],
  });
});

test.each([null, 'invalid', {}, 1, [null], [undefined], [1], [{}]])(
  'restores a required select default for malformed adhoc filters (%j)',
  adhocFilters => {
    const loaded = {
      [REQUIRED_SELECT_ID]: {
        id: REQUIRED_SELECT_ID,
        filterState: { value: null },
        // Permalinks are runtime input and may violate the TypeScript schema.
        extraFormData: { adhoc_filters: adhocFilters },
      },
    } as unknown as DataMaskStateWithId;

    const result = buildHydratedDataMask(requiredSelectMetadata(), {}, loaded);

    expect(result[REQUIRED_SELECT_ID].filterState).toEqual({ value: ['APAC'] });
    expect(result[REQUIRED_SELECT_ID].extraFormData).toEqual({
      filters: [{ col: 'region', op: 'IN', val: ['APAC'] }],
    });
  },
);

const filterDef = (filterType: string, defaultValue?: unknown): Filter =>
  ({
    id: REQUIRED_SELECT_ID,
    filterType,
    controlValues: { enableEmptyFilter: true },
    targets: [{ column: { name: 'region' } }],
    defaultDataMask: { filterState: { value: defaultValue } },
  }) as unknown as Filter;

const modifyFilter = (saved: unknown[], before: Filter, after: Filter) => {
  store.getState().updateDataMask(REQUIRED_SELECT_ID, {
    filterState: { value: saved },
  });
  store
    .getState()
    .setDataMaskForFilterChanges(
      { modified: [after], deleted: [], reordered: [] },
      { [REQUIRED_SELECT_ID]: before },
    );
  return store.getState().dataMask[REQUIRED_SELECT_ID].filterState?.value;
};

test('when a required select holds the NULL option, modifying it keeps that selection', () => {
  // <NULL> is an option a select offers, so editing the filter's config must
  // not read it as "cleared" and swap in the default.
  expect(
    modifyFilter(
      [null],
      filterDef('filter_select'),
      filterDef('filter_select', ['foo']),
    ),
  ).toEqual([null]);
});

test('when a required range filter was cleared to [null, null], modifying it applies the new default instead of the cleared state', () => {
  // [null, null] is a range filter's canonical cleared value, so it counts
  // as no value and must not wipe a newly defined default.
  expect(
    modifyFilter(
      [null, null],
      filterDef('filter_range'),
      filterDef('filter_range', [10, 20]),
    ),
  ).toEqual([10, 20]);
});

test('when a range filter is changed to a select, its cleared [null, null] does not survive as a selection', () => {
  // A stored value only means something to the filter type that wrote it:
  // read as a select, a range's cleared [null, null] is two <NULL> picks.
  expect(
    modifyFilter(
      [null, null],
      filterDef('filter_range'),
      filterDef('filter_select', ['foo']),
    ),
  ).toEqual(['foo']);
});

test('hydration keeps a required select whose saved value is NULL', () => {
  const loaded = {
    [REQUIRED_SELECT_ID]: {
      id: REQUIRED_SELECT_ID,
      filterState: { value: [null] },
      extraFormData: {
        filters: [{ col: 'region', op: 'IN', val: [null] }],
      },
    },
  } as unknown as DataMaskStateWithId;

  const result = buildHydratedDataMask(requiredSelectMetadata(), {}, loaded);

  expect(result[REQUIRED_SELECT_ID].filterState?.value).toEqual([null]);
});

test('hydration restores the default for a required range saved empty', () => {
  // The all-null pair is how a range spells cleared, so it is not a selection.
  const metadata = {
    native_filter_configuration: [
      filterDef('filter_range', [10, 70]),
    ] as FilterConfiguration,
  };
  const loaded = {
    [REQUIRED_SELECT_ID]: {
      id: REQUIRED_SELECT_ID,
      filterState: { value: [null, null] },
      extraFormData: {},
    },
  } as unknown as DataMaskStateWithId;

  const result = buildHydratedDataMask(metadata, {}, loaded);

  expect(result[REQUIRED_SELECT_ID].filterState?.value).toEqual([10, 70]);
});

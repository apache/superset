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
import { createMemoryHistory } from 'history';
import { JsonObject } from '@superset-ui/core';
import { GetState, FilterBarOrientation } from '../types';
import { HYDRATE_DASHBOARD, hydrateDashboard } from './hydrate';
import {
  CHART_TYPE,
  COLUMN_TYPE,
  DASHBOARD_GRID_TYPE,
  DASHBOARD_ROOT_TYPE,
  ROW_TYPE,
  TABS_TYPE,
  TAB_TYPE,
} from '../util/componentTypes';
import { DASHBOARD_GRID_ID, DASHBOARD_ROOT_ID } from '../util/constants';

/**
 * Regression guard for the follow-up to PR #39417 / PR #41832: the default
 * active-tab path must be seeded into `dashboardState.activeTabs` at hydration
 * time, so every first-render consumer (filter bar, share menus, permalink
 * utilities, screenshot download) reads the dashboard's real default tab path
 * instead of an empty array.
 *
 * Before this change, hydrate seeded `activeTabs: activeTabs ||
 * dashboardState?.activeTabs || []` (hydrate.ts). With no permalink, no stored
 * state and no directPathToChild, that resolved to `[]`, and the live `Tabs`
 * component only populated the value from a post-mount effect. These tests
 * assert the seeded default path and fail without the hydration-time seeding.
 */

const layoutItem = (
  id: string,
  type: string,
  children: string[],
  parents: string[],
) => ({ id, type, children, parents, meta: {} });

const buildDashboard = (
  positionData: Record<string, unknown>,
  title = 'Test dashboard',
  metadata: Record<string, unknown> = {},
) => ({
  id: 1,
  dashboard_title: title,
  css: '',
  published: true,
  changed_on: '2024-01-01T00:00:00.000Z',
  owners: [],
  metadata,
  position_data: positionData,
});

/** A user with dashboard-editor privileges, for editMode/permission tests. */
const editorUser = {
  userId: 1,
  username: 'editor',
  permissions: {},
  roles: { Admin: [['can_write', 'Dashboard']] },
};

const hydrate = (
  positionData: Record<string, unknown>,
  overrides: {
    activeTabs?: string[] | null;
    dashboardState?: Record<string, unknown>;
    dashboardInfo?: Record<string, unknown>;
    versionPreview?: 'snapshot' | 'exit';
    user?: Record<string, unknown>;
    metadata?: Record<string, unknown>;
    charts?: unknown[];
    linkTimeFilters?: Record<string, string>;
    dispatch?: jest.Mock;
  } = {},
) => {
  const dispatch = overrides.dispatch ?? jest.fn((action: unknown) => action);
  const getState = () =>
    ({
      user: overrides.user ?? { roles: {}, userId: 1 },
      common: { conf: {} },
      dashboardState: overrides.dashboardState ?? {},
      dashboardInfo: overrides.dashboardInfo,
    }) as any;
  const action = (
    hydrateDashboard({
      history: { replace: jest.fn() },
      dashboard: buildDashboard(positionData, undefined, overrides.metadata),
      charts: overrides.charts ?? [],
      dataMask: {},
      activeTabs: overrides.activeTabs ?? null,
      versionPreview: overrides.versionPreview,
      chartStates: null,
      linkTimeFilters: overrides.linkTimeFilters,
    } as any) as any
  )(dispatch, getState);
  return action;
};

test('the action carries the Time Range filters a link set', () => {
  const positionData = {
    [DASHBOARD_ROOT_ID]: layoutItem(
      DASHBOARD_ROOT_ID,
      DASHBOARD_ROOT_TYPE,
      ['TABS-1'],
      [],
    ),
    'TABS-1': layoutItem('TABS-1', TABS_TYPE, ['TAB-1'], [DASHBOARD_ROOT_ID]),
    'TAB-1': layoutItem('TAB-1', TAB_TYPE, [], [DASHBOARD_ROOT_ID, 'TABS-1']),
  };

  const linkTimeFilters = { 'NATIVE_FILTER-time': 'Last week' };
  expect(hydrate(positionData).data.linkTimeFilters).toEqual({});
  expect(
    hydrate(positionData, { linkTimeFilters }).data.linkTimeFilters,
  ).toEqual(linkTimeFilters);
});

test('seeds the default (first) tab path for a flat ROOT → TABS → TAB layout', () => {
  const positionData = {
    [DASHBOARD_ROOT_ID]: layoutItem(
      DASHBOARD_ROOT_ID,
      DASHBOARD_ROOT_TYPE,
      ['TABS-1'],
      [],
    ),
    'TABS-1': layoutItem(
      'TABS-1',
      TABS_TYPE,
      ['TAB-1', 'TAB-2'],
      [DASHBOARD_ROOT_ID],
    ),
    'TAB-1': layoutItem('TAB-1', TAB_TYPE, [], [DASHBOARD_ROOT_ID, 'TABS-1']),
    'TAB-2': layoutItem('TAB-2', TAB_TYPE, [], [DASHBOARD_ROOT_ID, 'TABS-1']),
  };

  const action = hydrate(positionData);

  expect(action.type).toBe(HYDRATE_DASHBOARD);
  expect(action.data.dashboardState.activeTabs).toEqual(['TAB-1']);
});

test('seeds the recursive default path for nested TABS containers', () => {
  const positionData = {
    [DASHBOARD_ROOT_ID]: layoutItem(
      DASHBOARD_ROOT_ID,
      DASHBOARD_ROOT_TYPE,
      ['TABS-1'],
      [],
    ),
    'TABS-1': layoutItem(
      'TABS-1',
      TABS_TYPE,
      ['TAB-1', 'TAB-2'],
      [DASHBOARD_ROOT_ID],
    ),
    'TAB-1': layoutItem(
      'TAB-1',
      TAB_TYPE,
      ['TABS-2'],
      [DASHBOARD_ROOT_ID, 'TABS-1'],
    ),
    'TAB-2': layoutItem('TAB-2', TAB_TYPE, [], [DASHBOARD_ROOT_ID, 'TABS-1']),
    'TABS-2': layoutItem(
      'TABS-2',
      TABS_TYPE,
      ['TAB-1-1', 'TAB-1-2'],
      [DASHBOARD_ROOT_ID, 'TABS-1', 'TAB-1'],
    ),
    'TAB-1-1': layoutItem(
      'TAB-1-1',
      TAB_TYPE,
      [],
      [DASHBOARD_ROOT_ID, 'TABS-1', 'TAB-1', 'TABS-2'],
    ),
    'TAB-1-2': layoutItem(
      'TAB-1-2',
      TAB_TYPE,
      [],
      [DASHBOARD_ROOT_ID, 'TABS-1', 'TAB-1', 'TABS-2'],
    ),
  };

  const action = hydrate(positionData);

  expect(action.type).toBe(HYDRATE_DASHBOARD);
  expect(action.data.dashboardState.activeTabs).toEqual(['TAB-1', 'TAB-1-1']);
});

test('seeds the default tab path for an embedded top-level-TABS layout (hideTab scenario)', () => {
  // hideTab is a `uiConfig` property (read at DashboardBuilder.tsx, outside
  // hydrated state), not a layout/position_data property, so it cannot and
  // need not appear in this fixture. The seed derives purely from layout
  // shape and is correct whether or not the top-level tab bar renders — this
  // is an ordinary top-level-TABS layout mirroring state.test.ts's
  // `embeddedLayout`, re-anchoring the #39417 embedded-filter-bar regression
  // guard at the layer (hydration) that now owns the seeded value.
  const positionData = {
    [DASHBOARD_ROOT_ID]: layoutItem(
      DASHBOARD_ROOT_ID,
      DASHBOARD_ROOT_TYPE,
      ['TABS-1'],
      [],
    ),
    'TABS-1': layoutItem(
      'TABS-1',
      TABS_TYPE,
      ['TAB-Company', 'TAB-Desktop'],
      [DASHBOARD_ROOT_ID],
    ),
    'TAB-Company': layoutItem(
      'TAB-Company',
      TAB_TYPE,
      [],
      [DASHBOARD_ROOT_ID, 'TABS-1'],
    ),
    'TAB-Desktop': layoutItem(
      'TAB-Desktop',
      TAB_TYPE,
      [],
      [DASHBOARD_ROOT_ID, 'TABS-1'],
    ),
  };

  const action = hydrate(positionData);

  expect(action.type).toBe(HYDRATE_DASHBOARD);
  expect(action.data.dashboardState.activeTabs).toEqual(['TAB-Company']);
});

// Precedence: the layout default only applies
// to a genuinely fresh load. A permalink `activeTabs`, a non-empty stored
// redux value, or a non-empty `directPathToChild` (deep link) must each
// suppress it.
const flatTabsPositionData = {
  [DASHBOARD_ROOT_ID]: layoutItem(
    DASHBOARD_ROOT_ID,
    DASHBOARD_ROOT_TYPE,
    ['TABS-1'],
    [],
  ),
  'TABS-1': layoutItem(
    'TABS-1',
    TABS_TYPE,
    ['TAB-1', 'TAB-2'],
    [DASHBOARD_ROOT_ID],
  ),
  'TAB-1': layoutItem('TAB-1', TAB_TYPE, [], [DASHBOARD_ROOT_ID, 'TABS-1']),
  'TAB-2': layoutItem('TAB-2', TAB_TYPE, [], [DASHBOARD_ROOT_ID, 'TABS-1']),
};

test('a permalink activeTabs param suppresses the layout default', () => {
  const action = hydrate(flatTabsPositionData, { activeTabs: ['TAB-2'] });

  expect(action.data.dashboardState.activeTabs).toEqual(['TAB-2']);
});

test('a permalink activeTabs param drops tabs missing from the layout', () => {
  const action = hydrate(flatTabsPositionData, {
    activeTabs: ['TAB-2', 'TAB-deleted'],
  });

  expect(action.data.dashboardState.activeTabs).toEqual(['TAB-2']);
});

const namedTabsPositionData = () => ({
  ...flatTabsPositionData,
  'TAB-1': {
    ...flatTabsPositionData['TAB-1'],
    meta: { text: 'Sales Overview' },
  },
  'TAB-2': {
    ...flatTabsPositionData['TAB-2'],
    meta: { text: 'Regions', urlName: 'regions', previousUrlNames: ['geo'] },
  },
});

test('an activeTabs param resolves tab URL names and previous names', () => {
  expect(
    hydrate(namedTabsPositionData(), { activeTabs: ['regions'] }).data
      .dashboardState.activeTabs,
  ).toEqual(['TAB-2']);
  expect(
    hydrate(namedTabsPositionData(), { activeTabs: ['geo'] }).data
      .dashboardState.activeTabs,
  ).toEqual(['TAB-2']);
});

test('stores the URL name of tabs that have none so a rename keeps it', () => {
  const action = hydrate(namedTabsPositionData());

  expect(action.data.dashboardLayout.present['TAB-1'].meta.urlName).toBe(
    'sales-overview',
  );
  expect(action.data.dashboardLayout.present['TAB-1'].meta.text).toBe(
    'Sales Overview',
  );
});

test('a link to a missing tab opens the first tab and explains why', () => {
  const dispatch = jest.fn((action: unknown) => action);
  const action = hydrate(namedTabsPositionData(), {
    activeTabs: ['deleted-tab'],
    dispatch,
  });

  expect(action.data.dashboardState.activeTabs).toEqual([]);
  expect(dispatch).toHaveBeenCalledWith(
    expect.objectContaining({
      payload: expect.objectContaining({
        text: 'The tab in this link no longer exists, so the dashboard opened on its first tab.',
      }),
    }),
  );
});

test('a non-empty stored redux activeTabs value suppresses the layout default', () => {
  const action = hydrate(flatTabsPositionData, {
    dashboardState: { activeTabs: ['TAB-2'] },
  });

  expect(action.data.dashboardState.activeTabs).toEqual(['TAB-2']);
});

test('a non-empty directPathToChild (deep link) suppresses the layout default', () => {
  const action = hydrate(flatTabsPositionData, {
    dashboardState: { directPathToChild: ['TAB-2'] },
  });

  expect(action.data.dashboardState.activeTabs).toEqual([]);
});

test('an empty stored redux activeTabs value still falls through to the layout default', () => {
  // Pins the `.length` guard: a stored `activeTabs: []` is truthy but must
  // not be treated as "already populated" — otherwise it would win over the
  // layout default and regress to the pre-fix `[]`.
  const action = hydrate(flatTabsPositionData, {
    dashboardState: { activeTabs: [] },
  });

  expect(action.data.dashboardState.activeTabs).toEqual(['TAB-1']);
});

test('a non-empty stored redux value wins over a non-empty directPathToChild', () => {
  // Pins the `||` operand order: stored value is checked before the
  // directPathToChild-gated default branch.
  const action = hydrate(flatTabsPositionData, {
    dashboardState: { activeTabs: ['TAB-2'], directPathToChild: ['TAB-1'] },
  });

  expect(action.data.dashboardState.activeTabs).toEqual(['TAB-2']);
});

test('a permalink activeTabs: [] (empty but present) wins and seeds []', () => {
  // INTENTIONAL legacy-link behavior: unlike the stored-redux operand, the
  // permalink param is not `?.length`-normalized, so a permalink that
  // deliberately encoded "no active tabs" still wins over the layout
  // default. This degrades to the pre-fix one-paint-late correction (the
  // live Tabs component resolves the default after mount) rather than
  // seeding the layout default — no regression, since that was already
  // today's behavior for such links.
  const action = hydrate(flatTabsPositionData, { activeTabs: [] });

  expect(action.data.dashboardState.activeTabs).toEqual([]);
});

test('keeps a trapped chart missing from the charts payload in the layout', () => {
  // e.g. an archived chart with SOFT_DELETE: the charts endpoint omits it, so
  // hydration cannot re-add it and only its layout entry keeps its membership
  const positionData = {
    [DASHBOARD_ROOT_ID]: layoutItem(
      DASHBOARD_ROOT_ID,
      DASHBOARD_ROOT_TYPE,
      [DASHBOARD_GRID_ID],
      [],
    ),
    [DASHBOARD_GRID_ID]: layoutItem(
      DASHBOARD_GRID_ID,
      DASHBOARD_GRID_TYPE,
      [],
      [DASHBOARD_ROOT_ID],
    ),
    'COLUMN-orphan': layoutItem(
      'COLUMN-orphan',
      COLUMN_TYPE,
      ['CHART-archived', 'ROW-orphan'],
      [DASHBOARD_ROOT_ID, DASHBOARD_GRID_ID],
    ),
    'ROW-orphan': layoutItem(
      'ROW-orphan',
      ROW_TYPE,
      ['COLUMN-orphan'],
      [DASHBOARD_ROOT_ID, DASHBOARD_GRID_ID, 'COLUMN-orphan'],
    ),
    'CHART-archived': {
      ...layoutItem('CHART-archived', CHART_TYPE, [], []),
      meta: { chartId: 42, width: 4, height: 50 },
    },
  };

  const layout = hydrate(positionData).data.dashboardLayout.present;

  expect(layout['COLUMN-orphan']).toBeUndefined();
  expect(layout['ROW-orphan']).toBeUndefined();
  const [rowId] = layout[DASHBOARD_GRID_ID].children;
  expect(layout[rowId].children).toEqual(['CHART-archived']);
  expect(layout['CHART-archived'].meta.chartId).toBe(42);
});

test('rebuilds stale parents from the layout children', () => {
  const positionData = {
    [DASHBOARD_ROOT_ID]: layoutItem(
      DASHBOARD_ROOT_ID,
      DASHBOARD_ROOT_TYPE,
      [DASHBOARD_GRID_ID],
      [],
    ),
    [DASHBOARD_GRID_ID]: layoutItem(
      DASHBOARD_GRID_ID,
      DASHBOARD_GRID_TYPE,
      ['ROW-a'],
      [DASHBOARD_ROOT_ID],
    ),
    'ROW-a': layoutItem('ROW-a', ROW_TYPE, ['COLUMN-a'], [DASHBOARD_ROOT_ID]),
    'COLUMN-a': layoutItem(
      'COLUMN-a',
      COLUMN_TYPE,
      [],
      [DASHBOARD_ROOT_ID, DASHBOARD_GRID_ID, 'ROW-stale'],
    ),
  };

  const layout = hydrate(positionData).data.dashboardLayout.present;

  expect(layout['ROW-a'].parents).toEqual([
    DASHBOARD_ROOT_ID,
    DASHBOARD_GRID_ID,
  ]);
  expect(layout['COLUMN-a'].parents).toEqual([
    DASHBOARD_ROOT_ID,
    DASHBOARD_GRID_ID,
    'ROW-a',
  ]);
});

// The following tests read the `edit`/regular query params off
// window.location via extractUrlParams, so each restores the original URL.
const originalLocationHref = window.location.href;

afterEach(() => {
  window.history.replaceState(null, '', originalLocationHref);
});

const buildChart = (urlParams: Record<string, unknown> = {}) => ({
  slice_id: 7,
  slice_url: '/explore/?slice_id=7',
  slice_name: 'Test chart',
  form_data: {
    slice_id: 7,
    viz_type: 'table',
    datasource: '1__table',
    url_params: urlParams,
  },
  description: '',
  description_markeddown: '',
  editors: [],
  modified: '',
  changed_on: '2024-01-01T00:00:00.000Z',
});

// hydrate.ts derives editMode from the reserved `edit` URL param
// (extractUrlParams('reserved')), gated on whether the viewer may edit the
// dashboard at all.
test('?edit=true hydrates editMode true for a user who can edit', () => {
  window.history.replaceState(null, '', '/superset/dashboard/1/?edit=true');

  const action = hydrate(flatTabsPositionData, { user: editorUser });

  expect(action.data.dashboardState.editMode).toBe(true);
});

test('editMode is false with no edit param, even for a user who can edit', () => {
  window.history.replaceState(null, '', '/superset/dashboard/1/');

  const action = hydrate(flatTabsPositionData, { user: editorUser });

  expect(action.data.dashboardState.editMode).toBe(false);
});

test('?edit=true does not hydrate editMode for a user without edit permission', () => {
  window.history.replaceState(null, '', '/superset/dashboard/1/?edit=true');

  const action = hydrate(flatTabsPositionData, {
    user: { roles: {}, userId: 1 },
  });

  expect(action.data.dashboardState.editMode).toBe(false);
});

// The charts endpoint withholds `form_data` for a chart whose datasource the
// viewer cannot access, serving only its identifying fields. Hydration must
// keep the dashboard usable (it used to throw reading `slice_id` of
// undefined, blanking the whole page) and leave that chart to be denied by the
// server when it requests its data.
const buildInaccessibleChart = (id: number) => ({
  id,
  slice_url: `/explore/?slice_id=${id}`,
  slice_name: 'Restricted chart',
  description: '',
  description_markeddown: '',
  changed_on: '2024-01-01T00:00:00.000Z',
});

test('hydrates a chart served without form_data, keyed by its id', () => {
  const action = hydrate(flatTabsPositionData, {
    charts: [buildChart(), buildInaccessibleChart(9)],
  });

  expect(Object.keys(action.data.charts).sort()).toEqual(['7', '9']);
  expect(action.data.sliceEntities.slices[9]).toMatchObject({
    slice_id: 9,
    slice_name: 'Restricted chart',
  });
});

test('an inaccessible chart keeps only its slice_id as form_data, leaving others untouched', () => {
  window.history.replaceState(null, '', '/superset/dashboard/1/?foo=bar');

  const action = hydrate(flatTabsPositionData, {
    charts: [buildChart(), buildInaccessibleChart(9)],
  });

  expect(action.data.charts[9].form_data).toEqual({
    slice_id: 9,
    url_params: { foo: 'bar' },
  });
  expect(action.data.charts[7].form_data).toMatchObject({
    slice_id: 7,
    viz_type: 'table',
  });
});

// hydrate.ts merges the non-reserved ("regular") URL query params into every
// chart's form_data.url_params so drill-through/native-filter query params
// carried on the dashboard URL reach each chart's query.
test('a regular url param is merged into the chart form_data url_params', () => {
  window.history.replaceState(null, '', '/superset/dashboard/1/?foo=bar');

  const action = hydrate(flatTabsPositionData, {
    charts: [buildChart()],
  });

  expect(action.data.charts[7].form_data.url_params).toEqual({
    foo: 'bar',
  });
});

test('a regular url param overrides a same-key param already on the chart', () => {
  window.history.replaceState(null, '', '/superset/dashboard/1/?foo=fromUrl');

  const action = hydrate(flatTabsPositionData, {
    charts: [buildChart({ foo: 'fromChart', keep: 'chartOnly' })],
  });

  expect(action.data.charts[7].form_data.url_params).toEqual({
    foo: 'fromUrl',
    keep: 'chartOnly',
  });
});

test('reserved edit and standalone params are not merged into chart form_data url_params', () => {
  window.history.replaceState(
    null,
    '',
    '/superset/dashboard/1/?foo=bar&edit=true&standalone=1',
  );

  const action = hydrate(flatTabsPositionData, {
    charts: [buildChart()],
  });

  expect(action.data.charts[7].form_data.url_params).toEqual({ foo: 'bar' });
});

// hydrate.ts reads filterBarOrientation back from dashboard.metadata
// (metadata.filter_bar_orientation), falling back to Vertical when absent.
test('reads filter_bar_orientation from dashboard metadata', () => {
  const action = hydrate(flatTabsPositionData, {
    metadata: { filter_bar_orientation: FilterBarOrientation.Horizontal },
  });

  expect(action.data.dashboardInfo.filterBarOrientation).toBe(
    FilterBarOrientation.Horizontal,
  );
});

test('falls back to vertical when metadata has no filter_bar_orientation', () => {
  const action = hydrate(flatTabsPositionData, { metadata: {} });

  expect(action.data.dashboardInfo.filterBarOrientation).toBe(
    FilterBarOrientation.Vertical,
  );
});

const hydratedRefreshFrequency = (
  metadata: JsonObject,
  intervals: unknown[] = [
    [0, "Don't refresh"],
    [60, '1 minute'],
    [300, '5 minutes'],
  ],
  enabled = true,
  refreshLimit?: number,
) => {
  window.featureFlags = { AUTO_REFRESH_POLICY: enabled };
  const dispatch = jest.fn(action => action);
  const getState = (() => ({
    user: { userId: 1, roles: {} },
    common: {
      conf: {
        DASHBOARD_AUTO_REFRESH_INTERVALS: intervals,
        SUPERSET_DASHBOARD_PERIODICAL_REFRESH_LIMIT: refreshLimit,
      },
    },
    dashboardState: {},
  })) as unknown as GetState;

  hydrateDashboard({
    history: createMemoryHistory(),
    dashboard: {
      id: 1,
      dashboard_title: 'Dashboard',
      metadata,
      position_data: null,
      published: false,
      owners: [],
    } as unknown as Parameters<typeof hydrateDashboard>[0]['dashboard'],
    charts: [],
    dataMask: {},
    activeTabs: null,
    chartStates: null,
  })(dispatch, getState);

  return dispatch.mock.calls[0][0].data.dashboardState.refreshFrequency;
};

test('a prohibited policy starts without auto-refresh', () => {
  expect(
    hydratedRefreshFrequency({
      refresh_frequency: 60,
      auto_refresh_policy: { auto_refresh_allowed: false },
    }),
  ).toBe(0);
});

test('a saved frequency the policy does not allow falls back to 0', () => {
  expect(
    hydratedRefreshFrequency({
      refresh_frequency: 60,
      auto_refresh_policy: {
        auto_refresh_allowed: true,
        minimum_refresh_interval: 300,
      },
    }),
  ).toBe(0);
});

test('a saved frequency the policy allows is kept', () => {
  expect(
    hydratedRefreshFrequency({
      refresh_frequency: 300,
      auto_refresh_policy: {
        auto_refresh_allowed: true,
        minimum_refresh_interval: 300,
      },
    }),
  ).toBe(300);
});

test('an old-shape bound turns auto-refresh off when hydrating', () => {
  expect(
    hydratedRefreshFrequency({
      refresh_frequency: 60,
      auto_refresh_policy: {
        minimum_refresh_interval: { value: 5, unit: 'minutes' },
      },
    }),
  ).toBe(0);
});

test('a saved frequency below the administrator minimum falls back to 0 under a policy', () => {
  const metadata = {
    refresh_frequency: 60,
    auto_refresh_policy: { auto_refresh_allowed: true },
  };
  expect(hydratedRefreshFrequency(metadata, undefined, true, 300)).toBe(0);
  expect(
    hydratedRefreshFrequency(
      { ...metadata, refresh_frequency: 300 },
      undefined,
      true,
      300,
    ),
  ).toBe(300);
  expect(hydratedRefreshFrequency(metadata, undefined, false, 300)).toBe(60);
  expect(
    hydratedRefreshFrequency({ refresh_frequency: 60 }, undefined, true, 300),
  ).toBe(60);
});

test('without a policy the saved frequency is kept, Custom values included', () => {
  expect(hydratedRefreshFrequency({ refresh_frequency: 45 })).toBe(45);
});

test('a no-bounds policy drops a saved frequency the admin list no longer has', () => {
  expect(
    hydratedRefreshFrequency(
      {
        refresh_frequency: 300,
        auto_refresh_policy: { auto_refresh_allowed: true },
      },
      [
        [0, "Don't refresh"],
        [60, '1 minute'],
        [3600, '1 hour'],
      ],
    ),
  ).toBe(0);
});

test('flag off hydrates the saved frequency despite a prohibited policy', () => {
  expect(
    hydratedRefreshFrequency(
      {
        refresh_frequency: 45,
        auto_refresh_policy: { auto_refresh_allowed: false },
      },
      [],
      false,
    ),
  ).toBe(45);
});

const hydratedDashboardInfo = (
  metadata: Record<string, unknown>,
  enabled: boolean,
) => {
  const originalFeatureFlags = window.featureFlags;
  window.featureFlags = { AUTO_REFRESH_POLICY: enabled };
  try {
    return hydrate(flatTabsPositionData, { metadata }).data.dashboardInfo;
  } finally {
    window.featureFlags = originalFeatureFlags;
  }
};

test('hydrate stores the loaded policy and frequency as the save baseline', () => {
  const policy = {
    auto_refresh_allowed: true,
    minimum_refresh_interval: 300,
    maximum_refresh_interval: 3600,
  };
  expect(
    hydratedDashboardInfo(
      { refresh_frequency: 1800, auto_refresh_policy: policy },
      true,
    ).refreshSettingsBaseline,
  ).toEqual({ auto_refresh_policy: policy, refresh_frequency: 1800 });
});

test('hydrate stores an empty baseline for a dashboard without policy and frequency', () => {
  const dashboardInfo = hydratedDashboardInfo({}, true);
  expect(dashboardInfo).toHaveProperty('refreshSettingsBaseline');
  expect(dashboardInfo.refreshSettingsBaseline).toEqual({
    auto_refresh_policy: undefined,
    refresh_frequency: 0,
  });
});

test('flag off keeps a baseline for omitting untouched policy data', () => {
  expect(
    hydratedDashboardInfo(
      {
        refresh_frequency: 1800,
        auto_refresh_policy: { auto_refresh_allowed: true },
      },
      false,
    ),
  ).toHaveProperty('refreshSettingsBaseline', {
    refresh_frequency: 1800,
    auto_refresh_policy: { auto_refresh_allowed: true },
  });
});

test.each([
  { enabled: false, expandAllSlices: true },
  { enabled: true, expandAllSlices: true },
  { enabled: false, expandAllSlices: false },
  { enabled: true, expandAllSlices: false },
  { enabled: false, expandAllSlices: undefined },
  { enabled: true, expandAllSlices: undefined },
])(
  'hydrates chart description expansion with policy flag $enabled and saved value $expandAllSlices',
  ({ enabled, expandAllSlices }) => {
    const originalFeatureFlags = window.featureFlags;
    window.featureFlags = { AUTO_REFRESH_POLICY: enabled };
    try {
      const action = hydrate(flatTabsPositionData, {
        metadata: {
          ...(expandAllSlices === undefined
            ? {}
            : { expand_all_slices: expandAllSlices }),
          expanded_slices: { 7: true },
          auto_refresh_policy: { auto_refresh_allowed: false },
        },
      });

      expect(action.data.dashboardState.expandAllSlices).toBe(
        expandAllSlices ?? false,
      );
      expect(action.data.dashboardState.expandedSlices).toEqual({ 7: true });
    } finally {
      window.featureFlags = originalFeatureFlags;
    }
  },
);

test('legacy null permalink entries do not crash nested-tab hydration', () => {
  const layout = namedTabsPositionData();
  const nestedLayout = {
    ...layout,
    'TAB-2': { ...layout['TAB-2'], children: ['TABS-nested'] },
    'TABS-nested': layoutItem('TABS-nested', TABS_TYPE, ['TAB-2-2'], []),
    'TAB-2-2': layoutItem('TAB-2-2', TAB_TYPE, [], []),
  };
  expect(
    hydrate(nestedLayout, {
      activeTabs: [null, 'TAB-2', 'TAB-2-2'] as unknown as string[],
    }).data.dashboardState.activeTabs,
  ).toEqual(['TAB-2', 'TAB-2-2']);
});

test('a partially missing tab link explains the closest available tab', () => {
  window.history.replaceState({}, '', '/?active_tabs=regions/deleted');
  const dispatch = jest.fn((action: unknown) => action);
  const action = hydrate(namedTabsPositionData(), {
    activeTabs: ['regions/deleted'],
    dispatch,
  });
  expect(action.data.dashboardState.activeTabs).toEqual(['TAB-2']);
  expect(dispatch).toHaveBeenCalledWith(
    expect.objectContaining({
      payload: expect.objectContaining({
        text: 'The tab in this link no longer exists, so the dashboard opened on the closest available tab.',
      }),
    }),
  );
});

test('permalink stale IDs do not warn when the intended tab resolves', () => {
  window.history.replaceState({}, '', '/');
  const dispatch = jest.fn((action: unknown) => action);
  const action = hydrate(namedTabsPositionData(), {
    activeTabs: ['TAB-2', 'TAB-other-dashboard'],
    dispatch,
  });
  expect(action.data.dashboardState.activeTabs).toEqual(['TAB-2']);
  expect(dispatch).not.toHaveBeenCalledWith(
    expect.objectContaining({
      payload: expect.objectContaining({
        text: expect.stringContaining('no longer exists'),
      }),
    }),
  );
});

test.each([2024, false, {}])('hydrates a non-string tab title: %p', title => {
  const layout = namedTabsPositionData();
  const action = hydrate({
    ...layout,
    'TAB-2': { ...layout['TAB-2'], meta: { text: title } },
  });
  expect(action.data.dashboardLayout.present['TAB-2'].meta.urlName).toBe('tab');
});

test('same-ID snapshots preserve pending live colors only for preview exit', () => {
  const live = {
    map_label_colors: { Live: '#123456' },
    shared_label_colors: ['Live'],
    color_scheme_domain: ['#123456'],
  };
  const history = { map_label_colors: { History: '#112244' } };
  const first = hydrate(
    {},
    {
      dashboardInfo: { id: 1, metadata: live },
      dashboardState: { sharedLabelsColorsMustSync: true },
      versionPreview: 'snapshot',
      metadata: history,
    },
  ).data;
  expect(first.dashboardInfo.metadata).toEqual(history);
  const second = hydrate(
    {},
    {
      dashboardInfo: first.dashboardInfo,
      dashboardState: first.dashboardState,
      versionPreview: 'snapshot',
      metadata: {},
    },
  ).data;
  const cached = {
    map_label_colors: { Cached: '#222222' },
    color_scheme: 'cached',
  };
  const exit = hydrate(
    {},
    {
      dashboardInfo: second.dashboardInfo,
      dashboardState: second.dashboardState,
      versionPreview: 'exit',
      metadata: cached,
    },
  ).data;
  expect(exit.dashboardInfo.metadata).toEqual({ ...cached, ...live });
  expect(exit.dashboardState.versionPreview).toBeUndefined();
  const restored = hydrate(
    {},
    {
      dashboardInfo: second.dashboardInfo,
      dashboardState: second.dashboardState,
      metadata: cached,
    },
  ).data;
  expect(restored.dashboardInfo.metadata).toEqual(cached);
  expect(restored.dashboardState).toMatchObject({
    labelsColorMapMustSync: false,
    sharedLabelsColorsMustSync: false,
  });
});

// SIP-161: native filter names are resolved server-side and delivered as a
// localized_native_filter_names map keyed by filter id. Hydrate passes the map
// straight through onto read-only dashboardInfo; the display overlay happens at
// the render seam (useFilters), so the canonical `name` the nativeFilters slice
// carries -- what edits, saves and cross-filter identity keys use -- is never
// touched here.
const nativeFilter = (id: string, name: string) => ({
  id,
  name,
  filterType: 'filter_select',
  type: 'NATIVE_FILTER',
  targets: [],
  scope: { rootPath: ['ROOT_ID'], excluded: [] },
  controlValues: {},
  defaultDataMask: {},
  cascadeParentIds: [],
  description: '',
});

const nativeFilterMetadata = {
  native_filter_configuration: [
    nativeFilter('NATIVE_FILTER-1', 'Region'),
    nativeFilter('NATIVE_FILTER-2', 'Sales'),
  ],
};

const hydrateDashboardObject = (dashboard: Record<string, unknown>) => {
  const dispatch = jest.fn((action: unknown) => action);
  const getState = () =>
    ({
      user: { roles: {}, userId: 1 },
      common: { conf: {} },
      dashboardState: {},
    }) as any;
  return (
    hydrateDashboard({
      history: { replace: jest.fn() },
      dashboard,
      charts: [],
      dataMask: {},
      activeTabs: null,
      chartStates: null,
    } as any) as any
  )(dispatch, getState);
};

test('passes the localized native filter names map through to dashboardInfo', () => {
  const localizedMap = { 'NATIVE_FILTER-1': 'Région' };
  const action = hydrateDashboardObject({
    ...buildDashboard(flatTabsPositionData, undefined, nativeFilterMetadata),
    localized_native_filter_names: localizedMap,
  });

  // The read-only map rides on dashboardInfo for the render seam to consume.
  expect(action.data.dashboardInfo.localized_native_filter_names).toEqual(
    localizedMap,
  );
  // The nativeFilters slice keeps only canonical names -- the display overlay
  // is not applied here, so saves and identity keys stay canonical.
  const { filters } = action.data.nativeFilters;
  expect(filters['NATIVE_FILTER-1'].name).toBe('Region');
  expect(filters['NATIVE_FILTER-1'].localizedName).toBeUndefined();
  expect(filters['NATIVE_FILTER-2'].name).toBe('Sales');
});

test('leaves native filters canonical when no localized map is delivered', () => {
  const action = hydrateDashboardObject(
    buildDashboard(flatTabsPositionData, undefined, nativeFilterMetadata),
  );

  const { filters } = action.data.nativeFilters;
  expect(filters['NATIVE_FILTER-1'].localizedName).toBeUndefined();
  expect(filters['NATIVE_FILTER-1'].name).toBe('Region');
});

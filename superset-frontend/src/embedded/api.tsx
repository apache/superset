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
import { DataMaskStateWithId, JsonObject } from '@superset-ui/core';
import { logging } from '@apache-superset/core/utils';
import getBootstrapData from 'src/utils/getBootstrapData';
import {
  useDashboardStateStore,
  useDashboardSlicesStore,
  useDashboardInfoStore,
  useDashboardLayoutStore,
  useNativeFiltersStore,
} from 'src/dashboard/stores';
import { useDataMaskStore } from 'src/dataMask/useDataMaskStore';
import { store } from '../views/store';
import {
  DASHBOARD_GRID_CLASS,
  FILTER_BAR_BOUNDED_CLASS,
  FILTER_BAR_SCROLL_CLASS,
} from 'src/dashboard/util/embeddedLayout';
import {
  getDashboardPermalink as getDashboardPermalinkUtil,
  getUrlParam,
} from '../utils/urlUtils';
import { DashboardChartStates } from '../dashboard/types/chartState';
import { hasStatefulCharts } from '../dashboard/util/chartStateConverter';
import { getChartDataPayloads as getChartDataPayloadsUtil } from './utils';
import {
  DashboardLoadState,
  LoadTrackerInput,
  summarizeLoadState,
} from './loadTracker';
import { releaseFilterKeyPublish } from '../dashboard/util/sharedFilterStateHold';
import { getNativeFilterLoadErrors } from '../dashboard/util/nativeFilterLoadErrors';
import { URL_PARAMS } from '../constants';

const bootstrapData = getBootstrapData();

type Size = {
  width: number;
  height: number;
};

type EmbeddedSupersetApi = {
  getScrollSize: () => Size;
  getDashboardPermalink: ({ anchor }: { anchor: string }) => Promise<string>;
  getActiveTabs: () => string[];
  getDataMask: () => DataMaskStateWithId;
  getChartStates: () => DashboardChartStates;
  getDashboardLoadState: () => DashboardLoadState;
  getChartDataPayloads: (params?: {
    chartId?: number;
  }) => Promise<Record<string, JsonObject>>;
  setDataMask: ({ dataMask }: { dataMask: DataMaskStateWithId }) => void;
};

const isDashboardHydrated = () =>
  Boolean(useDashboardInfoStore.getState().dashboardInfo?.id);

// Hosts size the iframe from this value, so it has to describe the content and
// not the frame the host already set. Lift the fill-the-frame constraints, read,
// restore, all in one synchronous task. The styles are set inline so they win
// the cascade outright: a rule that silently loses it turns this back into a
// measurement of the frame.
const getScrollSize = (): Size => {
  const root = document.documentElement;
  const { body } = document;
  const app = document.getElementById('app');

  // Before the grid is mounted only the chrome has height. Reporting that
  // would let the host shrink the frame so far that charts never render.
  const grid = document.querySelector(`#app .${DASHBOARD_GRID_CLASS}`);
  if (!isDashboardHydrated() || !grid) {
    return { width: body.scrollWidth, height: root.clientHeight };
  }

  // The bounded filter bar is capped to the frame as well, so the cap comes off
  // too or a tall filter list reports as frame-high.
  const bar = document.querySelector<HTMLElement>(
    `.${FILTER_BAR_BOUNDED_CLASS}`,
  );
  const scroller = bar?.querySelector<HTMLElement>(
    `.${FILTER_BAR_SCROLL_CLASS}`,
  );
  const filled = [root, body, ...(app ? [app] : [])];
  const previous = {
    heights: filled.map(el => [el.style.height, el.style.minHeight]),
    barMaxHeight: bar?.style.maxHeight,
    // Without the cap the list stops overflowing and the browser clamps this.
    scrollTop: scroller?.scrollTop,
  };

  filled.forEach(el => {
    el.style.height = 'auto';
    el.style.minHeight = '0';
  });
  if (bar) bar.style.maxHeight = 'none';
  try {
    return { width: body.scrollWidth, height: body.scrollHeight };
  } finally {
    filled.forEach((el, i) => {
      [el.style.height, el.style.minHeight] = previous.heights[i];
    });
    if (bar && previous.barMaxHeight !== undefined) {
      bar.style.maxHeight = previous.barMaxHeight;
    }
    if (scroller && previous.scrollTop !== undefined) {
      scroller.scrollTop = previous.scrollTop;
    }
  }
};

const getDashboardPermalink = async ({
  anchor,
}: {
  anchor: string;
}): Promise<string> => {
  const dashboardStateStore = useDashboardStateStore.getState();
  const dashboardId =
    useDashboardInfoStore.getState().dashboardInfo?.id ||
    bootstrapData?.embedded!.dashboard_id;
  const { dataMask } = useDataMaskStore.getState();
  const { activeTabs, chartStates } = dashboardStateStore;
  const sliceEntities = useDashboardSlicesStore.getState().slices;

  const includeChartState =
    hasStatefulCharts(sliceEntities) &&
    chartStates &&
    Object.keys(chartStates).length > 0;

  const { url } = await getDashboardPermalinkUtil({
    dashboardId,
    dataMask,
    activeTabs,
    anchor,
    chartStates: includeChartState ? chartStates : undefined,
    includeChartState,
  });

  return url;
};

const getActiveTabs = () => useDashboardStateStore.getState().activeTabs || [];

const getDataMask = () => useDataMaskStore.getState().dataMask || {};

const applyDataMask = (dataMask: DataMaskStateWithId) => {
  // The dashboard's own data mask holds an entry for every native filter and
  // every cross-filter-capable chart, so it doubles as the set of filter ids
  // this dashboard can accept. Anything else — a filter id from a different
  // dashboard, or the change-trigger flags that `observeDataMask` emits
  // alongside the mask — would otherwise be inserted as a bogus filter and
  // treated as a globally scoped filter by the active-filter derivation.
  const knownFilterIds = new Set(Object.keys(getDataMask()));
  const entries = Object.entries(dataMask);
  const applicable = entries.filter(([id]) => knownFilterIds.has(id));
  const ignored = entries.filter(([id]) => !knownFilterIds.has(id));

  if (ignored.length) {
    logging.warn(
      '[superset] setDataMask ignored unknown filter ids:',
      ignored.map(([id]) => id).join(', '),
    );
  }

  releaseFilterKeyPublish();
  applicable.forEach(([filterId, mask]) => {
    useDataMaskStore.getState().updateDataMask(filterId, mask);
  });
};

// A mask requested before the dashboard hydrates cannot be applied yet: the
// store holds no filter entries to validate the ids against, and hydration
// would replace anything dispatched in the meantime. Hold the request and
// replay it once hydration lands.
let queuedDataMask: DataMaskStateWithId | undefined;
let unsubscribeFromHydration: (() => void) | undefined;

const setDataMask = ({ dataMask }: { dataMask: DataMaskStateWithId }) => {
  if (isDashboardHydrated()) {
    applyDataMask(dataMask);
    return;
  }

  queuedDataMask = { ...queuedDataMask, ...dataMask };
  unsubscribeFromHydration ??= useDashboardInfoStore.subscribe(() => {
    if (!isDashboardHydrated()) return;
    unsubscribeFromHydration?.();
    unsubscribeFromHydration = undefined;
    const pending = queuedDataMask;
    queuedDataMask = undefined;
    if (pending) applyDataMask(pending);
  });
};

const getChartStates = () =>
  useDashboardStateStore.getState().chartStates || {};

// The dashboard failing to load (e.g. a 403 for the guest token) is kept
// out of the store, so it is remembered here for the load tracker. Setting
// it dispatches nothing, so listeners are told directly.
let dashboardLoadFailed = false;
const loadFailedListeners = new Set<() => void>();

/**
 * Records that the dashboard failed to load and tells
 * `subscribeDashboardLoadFailed` listeners. Only the first call notifies.
 */
export const markDashboardLoadFailed = () => {
  if (dashboardLoadFailed) return;
  dashboardLoadFailed = true;
  loadFailedListeners.forEach(listener => listener());
};

/**
 * Clears the failure, for a load that is retried (e.g. a new guest token
 * after authentication failed) and tells the listeners.
 */
export const clearDashboardLoadFailed = () => {
  if (!dashboardLoadFailed) return;
  dashboardLoadFailed = false;
  loadFailedListeners.forEach(listener => listener());
};

/** Calls `listener` when the dashboard fails to load. Returns unsubscribe. */
export const subscribeDashboardLoadFailed = (listener: () => void) => {
  loadFailedListeners.add(listener);
  return () => {
    loadFailedListeners.delete(listener);
  };
};

/**
 * What the load tracker reads from the stores, plus what it needs from outside them:
 * the dashboard failure flag, whether the filter bar is turned off (the same
 * `show_filters` check that decides whether the dashboard mounts it) and the
 * native filters whose query failed.
 */
export const getLoadTrackerInput = (): LoadTrackerInput => {
  const { activeTabs, directPathToChild } = useDashboardStateStore.getState();
  return {
    charts: store.getState().charts,
    layout: useDashboardLayoutStore.getState().layout,
    activeTabs,
    directPathToChild,
    dashboardId: useDashboardInfoStore.getState().dashboardInfo?.id,
    slices: useDashboardSlicesStore.getState().slices,
    filters: useNativeFiltersStore.getState().filters,
    dataMask: useDataMaskStore.getState().dataMask,
    dashboardLoadFailed,
    filterBarHidden: getUrlParam(URL_PARAMS.showFilters) === false,
    failedNativeFilterIds: getNativeFilterLoadErrors(),
  };
};

// Works whether or not the emitLoadEvents setting is on, so hosts can also
// call it to check that this Superset version supports load events.
const getDashboardLoadState = (): DashboardLoadState =>
  summarizeLoadState(getLoadTrackerInput());

const getChartDataPayloads = async (params?: {
  chartId?: number;
}): Promise<Record<string, JsonObject>> => {
  const state = store?.getState();
  if (!state) return {};

  return getChartDataPayloadsUtil(state, params);
};

export const embeddedApi: EmbeddedSupersetApi = {
  getScrollSize,
  getDashboardPermalink,
  getActiveTabs,
  getDataMask,
  getChartStates,
  getDashboardLoadState,
  getChartDataPayloads,
  setDataMask,
};

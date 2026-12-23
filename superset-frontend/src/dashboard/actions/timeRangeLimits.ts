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
  ErrorTypeEnum,
  FeatureFlag,
  getClientErrorObject,
  isFeatureEnabled,
  NO_TIME_RANGE,
  SupersetClient,
  type JsonObject,
  type LatestQueryFormData,
  type QueryFormData,
} from '@superset-ui/core';
import type { AnyAction } from 'redux';
import type { ThunkDispatch } from 'redux-thunk';
import {
  chartUpdateFailed,
  chartUpdateStopped,
} from 'src/components/Chart/chartAction';
import { buildV1ChartDataPayload } from 'src/explore/exploreUtils';
import {
  dashboardLimitLevels,
  fetchChartRanges,
  hasLimits,
  chartRangesJudgements,
  mergeChartRangesJudgements,
  RULE_NAMES,
  tableDatasetId,
  type ChartRangeFailure,
  type ChartRangesCall,
  type ChartRangesEntry,
  type ChartRangesLevels,
  type DashboardLimitsPayload,
  LIMIT_REQUEST_OPTIONS,
} from 'src/utils/timeRangeLimits';
import {
  isSecondaryDatasetRequested,
  splitFormDataForQueryContexts,
} from 'src/components/Chart/multiDatasetChartRequest';
import { getAllActiveFilters } from 'src/dashboard/util/activeAllDashboardFilters';
import type { RootState } from 'src/dashboard/types';
import type {
  ChartHold,
  ChartHoldAttribution,
  TimeRangeLimitsState,
} from '../reducers/timeRangeLimits';

export const TIME_RANGE_LIMITS_LOADING = 'TIME_RANGE_LIMITS_LOADING';
export const TIME_RANGE_LIMITS_LOADED = 'TIME_RANGE_LIMITS_LOADED';
export const TIME_RANGE_LIMITS_FAILED = 'TIME_RANGE_LIMITS_FAILED';
export const CHART_RANGES_HOLD = 'CHART_RANGES_HOLD';
export const TIME_RANGE_USER_APPLY = 'TIME_RANGE_USER_APPLY';

export type TimeRangeLimitsAction =
  | {
      type: typeof TIME_RANGE_LIMITS_LOADING;
      dashboardId: number;
      request: number;
    }
  | {
      type: typeof TIME_RANGE_LIMITS_LOADED;
      request: number;
      payload: DashboardLimitsPayload;
    }
  | { type: typeof TIME_RANGE_LIMITS_FAILED; request: number }
  | {
      type: typeof CHART_RANGES_HOLD;
      dashboardId: number | null;
      chartId: number;
      hold: ChartHold;
    }
  | {
      type: typeof TIME_RANGE_USER_APPLY;
      filters: Record<string, string> | null;
    };

type LimitsState = Pick<
  RootState,
  'charts' | 'dataMask' | 'nativeFilters' | 'dashboardInfo' | 'dashboardState'
> & { timeRangeLimits: TimeRangeLimitsState };

type LimitsDispatch = ThunkDispatch<LimitsState, undefined, AnyAction>;

type ChartFormData = QueryFormData | LatestQueryFormData;

let lastRequest = 0;

/**
 * The Time Range filter values the user just applied (Apply filters or
 * "Use last …"), keyed by filter id; `null` forgets them.
 */
export function setTimeRangeUserApply(
  filters: Record<string, string> | null,
): TimeRangeLimitsAction {
  return { type: TIME_RANGE_USER_APPLY, filters };
}

/**
 * Load the dashboard's time range limits (flag on only): the full answer of
 * `GET /api/v1/dashboard/{id}/time_range_limits/`. Any error or no answer
 * in 10 s gives `failed`; there is no automatic retry, so a Retry is one more
 * dispatch, i.e. one more GET.
 */
export function fetchTimeRangeLimits(dashboardId: number) {
  return (dispatch: LimitsDispatch): Promise<void> => {
    if (!isFeatureEnabled(FeatureFlag.TimeRangeLimits)) {
      return Promise.resolve();
    }
    lastRequest += 1;
    const request = lastRequest;
    dispatch({ type: TIME_RANGE_LIMITS_LOADING, dashboardId, request });
    return SupersetClient.get({
      endpoint: `/api/v1/dashboard/${dashboardId}/time_range_limits/`,
      ...LIMIT_REQUEST_OPTIONS,
    })
      .then(({ json }) => {
        dispatch({
          type: TIME_RANGE_LIMITS_LOADED,
          request,
          payload: (json as { result: DashboardLimitsPayload }).result,
        });
      })
      .catch(() => {
        dispatch({ type: TIME_RANGE_LIMITS_FAILED, request });
      });
  };
}

/**
 * Acknowledge the editor notice (flag on only): `PUT
 * /api/v1/time_range_limits/notice/` stores the current global time range
 * limits as the user's. Never rejects: a failed call leaves the notice for
 * the next load.
 */
export function acknowledgeEditorNotice(): Promise<void> {
  if (!isFeatureEnabled(FeatureFlag.TimeRangeLimits)) {
    return Promise.resolve();
  }
  return SupersetClient.put({
    endpoint: '/api/v1/time_range_limits/notice/',
  })
    .then(() => undefined)
    .catch(() => undefined);
}

const ruleValues = (policy: JsonObject | null | undefined) =>
  RULE_NAMES.map(rule => policy?.[rule] ?? null);

/**
 * After a dashboard save or a policy PUT: load the limits again unless they are
 * off or for another dashboard, or already loaded with the saved rules.
 */
export function refetchTimeRangeLimitsAfterSave(
  dashboardId: number,
  savedLimits: JsonObject | null | undefined,
) {
  return (
    dispatch: LimitsDispatch,
    getState: () => LimitsState,
  ): Promise<void> => {
    const limits = getState().timeRangeLimits;
    if (!limits) {
      return Promise.resolve();
    }
    const { status, payload, dashboardId: loadedId } = limits;
    if (
      status === 'off' ||
      loadedId !== dashboardId ||
      (status === 'loaded' &&
        JSON.stringify(ruleValues(payload?.dashboard)) ===
          JSON.stringify(ruleValues(savedLimits)))
    ) {
      return Promise.resolve();
    }
    return dispatch(fetchTimeRangeLimits(dashboardId));
  };
}

export type ChartHoldMode = 'off' | 'loading' | 'failed' | 'on';

/**
 * Whether the dashboard's charts wait for their time ranges: `off` with the
 * flag off or when no level sets a rule, `loading` / `failed` while the
 * limits aren't known, `on` when every query is checked first.
 */
export function chartHoldMode(
  limits: TimeRangeLimitsState | undefined,
): ChartHoldMode {
  if (
    !limits ||
    limits.status === 'off' ||
    !isFeatureEnabled(FeatureFlag.TimeRangeLimits)
  ) {
    return 'off';
  }
  if (limits.status !== 'loaded') {
    return limits.status;
  }
  return limits.payload &&
    ((limits.payload.datasets ?? []).some(dataset => dataset.error) ||
      hasLimits(dashboardLimitLevels(limits.payload)))
    ? 'on'
    : 'off';
}

export const chartSignature = (formData: ChartFormData) =>
  JSON.stringify(formData);

const holdChart = (
  dispatch: LimitsDispatch,
  dashboardId: number | null,
  chartId: number,
  hold: ChartHold,
) => dispatch({ type: CHART_RANGES_HOLD, dashboardId, chartId, hold });

/*
 * Every chart that asks for its ranges in the same tick, with the same
 * levels, goes into one call; `fetchChartRanges` splits it by
 * `CHART_RANGES_MAX_CHARTS`.
 */
type QueuedEntry = {
  entry: Promise<ChartRangesEntry[] | null>;
  levels: ChartRangesLevels;
  resolve: (calls: ChartRangesCall[]) => void;
};

let queued: QueuedEntry[] = [];
let lastKey = 0;

function flushQueue() {
  const groups = new Map<string, QueuedEntry[]>();
  queued.forEach(item => {
    const levelsKey = JSON.stringify(item.levels);
    groups.set(levelsKey, [...(groups.get(levelsKey) ?? []), item]);
  });
  queued = [];
  groups.forEach(batch => {
    Promise.all(batch.map(item => item.entry))
      .then(entries =>
        fetchChartRanges(
          entries.flatMap(entry => entry ?? []),
          batch[0].levels,
        ),
      )
      .then(calls => batch.forEach(item => item.resolve(calls)));
  });
}

function queueChartRanges(
  entry: Promise<ChartRangesEntry[] | null>,
  levels: ChartRangesLevels,
): Promise<ChartRangesCall[]> {
  return new Promise(resolve => {
    if (!queued.length) {
      setTimeout(flushQueue, 0);
    }
    queued.push({ entry, levels, resolve });
  });
}

/**
 * The body the chart-data request sends, as the endpoint takes it. It is built
 * with a cache of its own, so a stateful `buildQuery` (the table's page reset)
 * is left as it was for that request.
 */
async function chartRangesEntries(
  key: string,
  formData: ChartFormData,
  ownState: JsonObject,
  openTimeFilter: boolean,
): Promise<ChartRangesEntry[]> {
  const halves = splitFormDataForQueryContexts(formData as QueryFormData);
  return Promise.all(
    halves.map(async (half, index) => {
      const queryContext = await buildV1ChartDataPayload({
        formData: half,
        force: false,
        resultFormat: 'json',
        resultType: 'full',
        setDataMask: () => {},
        ownState,
        cachedChanges: {},
      });
      return {
        key: halves.length === 1 ? key : `${key}:${index === 0 ? 'A' : 'B'}`,
        query_context: queryContext,
        ...(openTimeFilter && { open_time_filter: true }),
      };
    }),
  );
}

/**
 * Whether no level that judges the chart (the global policy, the chart's
 * dataset and the dashboard) sets a rule, so its ranges can't fail.
 */
function chartDatasetIds(formData: ChartFormData): number[] {
  const ids: number[] = [];
  const primary = tableDatasetId(formData.datasource);
  if (primary !== null) {
    ids.push(primary);
  }
  if (isSecondaryDatasetRequested(formData)) {
    const secondary = tableDatasetId(
      (formData as { datasource_b?: unknown }).datasource_b,
    );
    if (secondary !== null) {
      ids.push(secondary);
    }
  }
  return ids;
}

function hasNoRule(
  payload: DashboardLimitsPayload,
  formData: ChartFormData,
): boolean {
  // Only a table datasource has a dataset policy. A non-table primary
  // (a semantic view, say) must not skip the check: Dataset B would
  // otherwise be first in the id list and a missing Dataset B policy
  // would be treated as "the chart's own dataset has no rule".
  if (tableDatasetId(formData.datasource) === null) {
    return false;
  }
  const datasetIds = chartDatasetIds(formData);
  if (!datasetIds.length) {
    return false;
  }
  const secondaryId = isSecondaryDatasetRequested(formData)
    ? tableDatasetId((formData as { datasource_b?: unknown }).datasource_b)
    : null;
  // A two-dataset chart whose Dataset B is missing cannot skip the check.
  if (isSecondaryDatasetRequested(formData) && secondaryId === null) {
    return false;
  }
  const datasets = payload.datasets ?? [];
  if (
    datasetIds.some(datasetId =>
      datasets.some(dataset => dataset.id === datasetId && dataset.error),
    )
  ) {
    return false;
  }
  // Dataset B may not be used by a chart of this dashboard, so its policy might
  // be absent from the payload. For the chart's own dataset, absent means no rule.
  if (
    secondaryId !== null &&
    !datasets.some(dataset => dataset.id === secondaryId)
  ) {
    return false;
  }
  return datasetIds.every(
    datasetId =>
      !hasLimits(
        dashboardLimitLevels({
          ...payload,
          datasets: datasets.filter(dataset => dataset.id === datasetId),
        }),
      ),
  );
}

const levelsOf = (
  payload: DashboardLimitsPayload | null,
): ChartRangesLevels => ({
  global: payload?.global ?? null,
  dashboard: payload?.dashboard ?? null,
  datasets: payload?.datasets ?? [],
});

const activeFiltersOf = (state: LimitsState) =>
  getAllActiveFilters({
    chartConfiguration: state.dashboardInfo?.metadata?.chart_configuration,
    nativeFilters: state.nativeFilters?.filters ?? {},
    dataMask: state.dataMask,
    allSliceIds: state.dashboardState?.sliceIds ?? [],
  });

/**
 * The last empty Time Range filter in scope, if no filter contributes a
 * range. An empty mask does not replace a range from another filter.
 */
export function openTimeRangeFilterOfChart(
  chartId: number,
  state: LimitsState,
): string | null {
  let openFilterId: string | null = null;
  for (const [id, filter] of Object.entries(activeFiltersOf(state)).reverse()) {
    if (
      filter.filterType !== 'filter_time' ||
      !filter.scope.includes(chartId)
    ) {
      continue;
    }
    const mask = state.dataMask[id];
    const applied = mask?.extraFormData?.time_range || mask?.filterState?.value;
    if (typeof applied === 'string' && applied) {
      if (applied !== NO_TIME_RANGE) {
        return null;
      }
      openFilterId ??= id;
      continue;
    }
    const nativeFilter = state.nativeFilters.filters[id];
    const saved =
      nativeFilter && 'defaultDataMask' in nativeFilter
        ? nativeFilter.defaultDataMask
        : undefined;
    const defaultRange =
      saved?.extraFormData?.time_range || saved?.filterState?.value;
    if (!defaultRange || defaultRange === NO_TIME_RANGE) {
      openFilterId ??= id;
    }
  }
  return openFilterId;
}

/**
 * The Time Range filter whose value reached the query, by the dashboard's
 * merge: the last filter in scope that sets `time_range`.
 */
export function timeRangeFilterOfChart(
  chartId: number,
  formData: ChartFormData,
  state: LimitsState,
): { filterId: string; value: string } | null {
  const nativeFilters = state.nativeFilters?.filters ?? {};
  const activeFilters = activeFiltersOf(state);
  const lastSetter = Object.entries(activeFilters)
    .filter(([, filter]) => filter.scope.includes(chartId))
    .map(([filterId]) => filterId)
    .filter(
      filterId =>
        state.dataMask[filterId]?.extraFormData?.time_range !== undefined,
    )
    .pop();
  if (
    !lastSetter ||
    (nativeFilters[lastSetter] as { filterType?: string } | undefined)
      ?.filterType !== 'filter_time'
  ) {
    return null;
  }
  const value = state.dataMask[lastSetter]?.extraFormData?.time_range;
  const reached = (formData.extra_form_data as JsonObject | undefined)
    ?.time_range;
  return typeof value === 'string' && value === reached
    ? { filterId: lastSetter, value }
    : null;
}

/**
 * Where each failing range came from. A `time_range` range is the filter's
 * only when a filter's value reached the chart; so is a `granularity` range,
 * which the server builds from the query's `time_range`, i.e. that same value.
 * Every other origin, or none, is the chart's own range.
 */
export function attributeChartFailures(
  failures: ChartRangeFailure[],
  filter: { filterId: string; value: string } | null,
): ChartHoldAttribution {
  let filterSourced = false;
  let chartOwn = false;
  failures.forEach(({ range }) => {
    if (!range.source?.length) {
      chartOwn = true;
      return;
    }
    range.source.forEach(({ kind }) => {
      if (filter && (kind === 'time_range' || kind === 'granularity')) {
        filterSourced = true;
      } else {
        chartOwn = true;
      }
    });
  });
  return {
    filterId: filterSourced && filter ? filter.filterId : null,
    filterValue: filterSourced && filter ? filter.value : null,
    chart: chartOwn,
  };
}

/** Per store, the checks still waiting for their answer, by dashboard, chart and request. */
const runningChecks = new WeakMap<
  () => LimitsState,
  Map<string, Promise<boolean>>
>();

/** Per store, the own state of each chart's latest check, as a JSON string. */
const latestOwnState = new WeakMap<() => LimitsState, Map<number, string>>();

function runChartRangesCheck(
  chartId: number,
  formData: ChartFormData,
  ownState: JsonObject,
  keepHold: boolean,
) {
  return async (
    dispatch: LimitsDispatch,
    getState: () => LimitsState,
  ): Promise<boolean> => {
    const signature = chartSignature(formData);
    const ownStateKey = JSON.stringify(ownState);
    const latest = latestOwnState.get(getState) ?? new Map<number, string>();
    latestOwnState.set(getState, latest);
    latest.set(chartId, ownStateKey);
    const initialState = getState();
    const { dashboardId, payload } = initialState.timeRangeLimits;
    const openFilterId = openTimeRangeFilterOfChart(chartId, initialState);
    const holdRequest = { signature, ...(openFilterId && { openFilterId }) };
    if (
      chartHoldMode(getState().timeRangeLimits) === 'on' &&
      payload &&
      hasNoRule(payload, formData)
    ) {
      holdChart(dispatch, dashboardId, chartId, {
        ...holdRequest,
        status: 'valid',
      });
      return true;
    }
    const rejected = (hold?: ChartHold) =>
      hold?.signature === signature &&
      (hold.openFilterId ?? null) === openFilterId &&
      hold.status === 'rejected';
    if (!keepHold && !rejected(getState().timeRangeLimits.charts[chartId])) {
      holdChart(dispatch, dashboardId, chartId, {
        ...holdRequest,
        status: 'checking',
      });
    }
    lastKey += 1;
    const key = String(lastKey);
    const entry = chartRangesEntries(
      key,
      formData,
      ownState,
      openFilterId !== null,
    ).catch(() => null);
    const sentLevels = levelsOf(getState().timeRangeLimits.payload);
    const calls = await queueChartRanges(entry, sentLevels);
    const built = await entry;

    const state = getState();
    const current = state.timeRangeLimits.charts[chartId];
    if (
      state.timeRangeLimits.dashboardId !== dashboardId ||
      current?.signature !== signature ||
      latest.get(chartId) !== ownStateKey ||
      openTimeRangeFilterOfChart(chartId, state) !== openFilterId ||
      chartHoldMode(state.timeRangeLimits) === 'off'
    ) {
      return false;
    }
    if (!built && chartHoldMode(state.timeRangeLimits) === 'on') {
      // No request can be built either: let the chart run it and show its error.
      holdChart(dispatch, dashboardId, chartId, {
        ...holdRequest,
        status: 'valid',
      });
      return true;
    }
    if (
      chartHoldMode(state.timeRangeLimits) === 'on' &&
      JSON.stringify(levelsOf(state.timeRangeLimits.payload)) !==
        JSON.stringify(sentLevels)
    ) {
      // The limits changed while the call ran: check against the new ones.
      return runChartRangesCheck(
        chartId,
        formData,
        ownState,
        keepHold,
      )(dispatch, getState);
    }
    const keys = (built ?? []).map(item => item.key);
    const judgement = mergeChartRangesJudgements(
      chartRangesJudgements(
        calls.filter(call => keys.some(item => call.keys.includes(item))),
      ),
      keys.length ? keys : [key],
    );

    if (
      chartHoldMode(state.timeRangeLimits) !== 'on' &&
      !(judgement.status === 'valid' && judgement.nonTemporal)
    ) {
      if (keepHold) {
        return false;
      }
      holdChart(dispatch, dashboardId, chartId, {
        ...holdRequest,
        status:
          chartHoldMode(state.timeRangeLimits) === 'loading'
            ? 'checking'
            : 'unavailable',
      });
      return false;
    }

    if (judgement.status === 'valid') {
      holdChart(dispatch, dashboardId, chartId, {
        ...holdRequest,
        status: 'valid',
        nonTemporal: judgement.nonTemporal,
        ...(judgement.nonTemporal && { ownStateKey }),
      });
      return true;
    }
    if (judgement.status === 'invalid' || judgement.status === 'unbounded') {
      // A rejected chart stays rejected; its failures only name the source.
      holdChart(dispatch, dashboardId, chartId, {
        ...holdRequest,
        status: rejected(current) ? 'rejected' : judgement.status,
        failures: judgement.failures,
        attribution: attributeChartFailures(
          judgement.failures,
          openFilterId === null
            ? timeRangeFilterOfChart(chartId, formData, state)
            : { filterId: openFilterId, value: NO_TIME_RANGE },
        ),
      });
      return false;
    }
    if (judgement.status === 'error') {
      holdChart(dispatch, dashboardId, chartId, {
        ...holdRequest,
        status: 'error',
        error: judgement.error,
      });
      const parsed = await getClientErrorObject(
        new Response(JSON.stringify(judgement.error.body), {
          status: judgement.error.status,
          headers: { 'Content-Type': 'application/json' },
        }),
      );
      dispatch(chartUpdateFailed([parsed as unknown as JsonObject], chartId));
      return false;
    }
    holdChart(dispatch, dashboardId, chartId, {
      ...holdRequest,
      status: 'unavailable',
    });
    dispatch(chartUpdateStopped(chartId));
    return false;
  };
}

/**
 * Check one chart's request before it runs: its ranges from the chart ranges
 * endpoint (one call per tick for every chart that asks), judged with the
 * chart's own levels. Resolves `true` only when the request may be sent. A
 * chart the server rejected keeps its rejection while its ranges still fail.
 * The same check asked again while it runs gets the running one. With
 * `keepHold`, while the limits are loading or failed, the chart's hold changes
 * only when the server verifies the request as non-temporal, so a chart on
 * screen keeps its display on any other answer.
 */
export function checkChartRanges(
  chartId: number,
  formData: ChartFormData,
  ownState: JsonObject = {},
  keepHold = false,
) {
  return (
    dispatch: LimitsDispatch,
    getState: () => LimitsState,
  ): Promise<boolean> => {
    const key = JSON.stringify([
      getState().timeRangeLimits.dashboardId,
      chartId,
      chartSignature(formData),
      openTimeRangeFilterOfChart(chartId, getState()),
      ownState,
      keepHold,
    ]);
    const running = runningChecks.get(getState) ?? new Map();
    runningChecks.set(getState, running);
    const pending = running.get(key);
    if (pending) {
      return pending;
    }
    const check = runChartRangesCheck(
      chartId,
      formData,
      ownState,
      keepHold,
    )(dispatch, getState).finally(() => running.delete(key));
    running.set(key, check);
    return check;
  };
}

/**
 * A chart the server answered with a date-range error (400, or 503
 * `POLICY_UNAVAILABLE`): it keeps the chart's display of the server's message and
 * isn't posted again while its ranges fail, and the limits are loaded again
 * once.
 */
export function noteChartRejection(chartId: number) {
  return (dispatch: LimitsDispatch, getState: () => LimitsState): void => {
    const state = getState();
    const limits = state.timeRangeLimits;
    const chart = state.charts[chartId];
    const error = (chart?.queriesResponse?.[0] as JsonObject | undefined)
      ?.errors?.[0];
    if (
      limits?.status === 'off' ||
      limits?.dashboardId === null ||
      !isFeatureEnabled(FeatureFlag.TimeRangeLimits) ||
      chart?.chartStatus !== 'failed' ||
      error?.error_type !== ErrorTypeEnum.TIME_RANGE_LIMIT_ERROR ||
      !chart.latestQueryFormData ||
      Object.keys(chart.latestQueryFormData).length === 0
    ) {
      return;
    }
    const signature = chartSignature(chart.latestQueryFormData);
    const openFilterId = openTimeRangeFilterOfChart(chartId, state);
    const hold = limits.charts[chartId];
    if (
      hold?.status === 'error' ||
      (hold?.signature === signature && hold.status === 'rejected')
    ) {
      return;
    }
    holdChart(dispatch, limits.dashboardId, chartId, {
      signature,
      ...(openFilterId && { openFilterId }),
      status: 'rejected',
    });
    if (limits.status !== 'loading') {
      dispatch(fetchTimeRangeLimits(limits.dashboardId));
    }
  };
}

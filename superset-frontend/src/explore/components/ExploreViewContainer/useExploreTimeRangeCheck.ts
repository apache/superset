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
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useDispatch, useSelector } from 'react-redux';
import type { AnyAction } from 'redux';
import type { ThunkDispatch } from 'redux-thunk';
import { ControlStateMapping } from '@superset-ui/chart-controls';
import { JsonObject, QueryFormData } from '@superset-ui/core';
import { buildV1ChartDataPayload } from 'src/explore/exploreUtils';
import {
  ChartRangesCall,
  ChartRangesEntry,
  ChartRangesJudgement,
  ChartRangesLevels,
  chartRangesEarliestStartForKeys,
  chartRangesJudgements,
  describeFailure,
  fetchChartRanges,
  isNonTemporalAnswer,
  mergeChartRangesJudgements,
} from 'src/utils/timeRangeLimits';
import {
  chartRangesKeysForFormData,
  splitFormDataForQueryContexts,
} from 'src/components/Chart/multiDatasetChartRequest';
import {
  ExploreTimeRangeCheck,
  ExploreTimeRangeLimits,
  exploreDashboardId,
  fetchExploreDashboardLimits,
  LimitsRootState,
  refreshExploreTimeRangeLimits,
  setTimeRangeCheck,
  setExploreTimeRangeLimits,
  timeRangeCheckErrors,
} from 'src/explore/actions/timeRangeLimitsActions';

export const CHECK_DEBOUNCE_MS = 300;

const ENTRY_KEY = 'explore';

/**
 * The body the chart-data request sends for this form data: its query context.
 * It is built with a cache of its own, so a stateful `buildQuery` (the table's
 * page reset) is left as it was for that request.
 */
export async function chartRangesEntry(
  formData: QueryFormData,
  ownState: JsonObject | undefined,
  force: boolean,
  key: string = ENTRY_KEY,
): Promise<ChartRangesEntry[]> {
  const halves = splitFormDataForQueryContexts(formData);
  return Promise.all(
    halves.map(async (half, index) => {
      const queryContext = await buildV1ChartDataPayload({
        formData: half,
        force,
        resultFormat: 'json',
        resultType: 'full',
        setDataMask: () => {},
        ownState: ownState ?? {},
        cachedChanges: {},
      });
      return {
        key: halves.length === 1 ? key : `${key}:${index === 0 ? 'A' : 'B'}`,
        query_context: queryContext,
        wording: 'explore' as const,
      };
    }),
  );
}

const OFFSET_CONTROLS = ['time_compare', 'time_compare_b'];
const OPTION_PREFIX = 'opt:';

/**
 * One entry per fixed choice of each time comparison control: the form data
 * with that offset as the control's only value and the sibling control empty.
 */
async function optionEntries(
  formData: QueryFormData,
  controls: ControlStateMapping,
  ownState: JsonObject | undefined,
  force: boolean,
): Promise<ChartRangesEntry[]> {
  const entries: Promise<ChartRangesEntry[]>[] = [];
  OFFSET_CONTROLS.forEach(name => {
    const control = controls[name];
    if (control?.type !== 'SelectControl' || !Array.isArray(control.choices)) {
      return;
    }
    const sibling = OFFSET_CONTROLS.find(other => other !== name) as string;
    (control.choices as [string, string][]).forEach(([value]) => {
      if (value === 'custom') {
        return;
      }
      entries.push(
        chartRangesEntry(
          {
            ...formData,
            [name]: control.multi ? [value] : value,
            ...(sibling in controls && { [sibling]: [] }),
          },
          ownState,
          force,
          `${OPTION_PREFIX}${name}:${value}`,
        ),
      );
    });
  });
  return (await Promise.all(entries)).flat();
}

function optionBaseKey(key: string): string {
  return key.replace(/:[AB]$/, '');
}

function mergedOptionJudgements(
  judgements: Record<string, ChartRangesJudgement>,
): Record<string, ChartRangesJudgement> {
  const grouped: Record<string, string[]> = {};
  Object.keys(judgements).forEach(key => {
    if (!key.startsWith(OPTION_PREFIX)) {
      return;
    }
    const base = optionBaseKey(key);
    grouped[base] = [...(grouped[base] ?? []), key];
  });
  return Object.fromEntries(
    Object.entries(grouped).map(([base, keys]) => [
      base,
      mergeChartRangesJudgements(judgements, keys),
    ]),
  );
}

/** The first reason each option breaks a limit, by control and option. */
function optionReasonsOf(
  judgements: Record<string, ChartRangesJudgement>,
): ExploreTimeRangeCheck['optionReasons'] {
  const reasons: ExploreTimeRangeCheck['optionReasons'] = {};
  Object.entries(judgements).forEach(([key, judgement]) => {
    if (!key.startsWith(OPTION_PREFIX) || judgement.status !== 'invalid') {
      return;
    }
    const failure = judgement.failures.find(
      ({ range, reason }) =>
        range.time_offset !== null && reason !== 'UNBOUNDED_RANGE',
    );
    if (!failure) {
      return;
    }
    const [, control, ...rest] = key.split(':');
    reasons[control] = {
      ...reasons[control],
      [rest.join(':')]: describeFailure(failure),
    };
  });
  return reasons;
}

type Answer =
  | { key: string; run: number; calls: ChartRangesCall[]; levelsKey: string }
  | { key: string; run: number };

/**
 * Check the ranges of the request Explore would send now with the chart
 * ranges endpoint, which judges them with the global, dataset and (when it
 * applies it) dashboard limits sent with the request. With a dashboard in the
 * page, the check waits for that dashboard's limits. The status is `pending` as soon as the
 * key changes; only the request waits for the edits to settle. Returns a
 * callback that sends the check again.
 */
export default function useExploreTimeRangeCheck({
  enabled,
  checkKey,
  formData,
  ownState,
  force,
  controls,
  limits,
  datasetName,
}: {
  enabled: boolean;
  checkKey: string;
  formData: QueryFormData;
  ownState: JsonObject | undefined;
  force: boolean;
  controls: ControlStateMapping;
  limits: ExploreTimeRangeLimits | undefined;
  datasetName: string;
}) {
  const dispatch =
    useDispatch<ThunkDispatch<LimitsRootState, undefined, AnyAction>>();
  const [answer, setAnswer] = useState<Answer | null>(null);
  const checkRun = useRef(0);
  const [attempt, setAttempt] = useState(0);
  const latest = useRef({ checkKey, formData, ownState, force, controls });
  latest.current = { checkKey, formData, ownState, force, controls };
  const refreshedFor = useRef<string | null>(null);
  const storedReasons = useSelector(
    (state: LimitsRootState) => state.explore.timeRangeCheck?.optionReasons,
  );
  const lastReasons = useRef(storedReasons);
  lastReasons.current = storedReasons;
  const storedCheck = useSelector(
    (state: LimitsRootState) => state.explore.timeRangeCheck,
  );
  const lastCheck = useRef(storedCheck);
  lastCheck.current = storedCheck;

  const policy =
    limits?.status === 'loaded' && !limits.refreshing ? limits : null;
  const levels = policy?.levels;
  const datasetId = policy?.datasetId;
  const dashboard = limits?.dashboard;
  const dashboardId = exploreDashboardId(formData);
  const waitingForDashboard =
    !!levels &&
    dashboardId !== undefined &&
    (dashboard?.id !== dashboardId ||
      (dashboard.status !== 'loaded' && dashboard.status !== 'absent'));
  const dashboardPolicy =
    dashboard?.status === 'loaded' ? dashboard.policy : null;
  const chartLevels = useMemo(
    (): ChartRangesLevels | null =>
      policy && {
        global: policy.levels[0]?.policy ?? null,
        datasets:
          policy.datasetId === null
            ? []
            : [
                {
                  id: policy.datasetId,
                  name: datasetName,
                  policy: policy.levels[1]?.policy ?? {
                    max_span: null,
                    max_look_back: null,
                    max_look_forward: null,
                  },
                },
              ],
        dashboard: dashboardPolicy,
      },
    [policy, datasetName, dashboardPolicy],
  );
  const levelsKey = JSON.stringify(chartLevels);
  const latestLevels = useRef(chartLevels);
  latestLevels.current = chartLevels;

  useEffect(() => {
    if (!enabled) {
      const last = lastCheck.current;
      if (
        last &&
        (Object.keys(last.controlErrors).length || last.earliestStart)
      ) {
        dispatch(setTimeRangeCheck({ key: last.key, status: 'valid' }));
      }
      return undefined;
    }
    setAnswer(null);
    checkRun.current += 1;
    const run = checkRun.current;
    dispatch(
      setTimeRangeCheck({
        key: checkKey,
        status: 'pending',
        optionReasons: levels ? lastReasons.current : {},
        earliestStart: levels ? lastCheck.current?.earliestStart : null,
      }),
    );
    if (waitingForDashboard && dashboardId !== undefined) {
      if (dashboard?.id !== dashboardId) {
        dispatch(fetchExploreDashboardLimits(dashboardId));
      }
    }
    let current = true;
    const timer = setTimeout(async () => {
      const { formData: body, ownState: state, force: forced } = latest.current;
      let entry: ChartRangesEntry[];
      try {
        entry = await chartRangesEntry(body, state, forced);
      } catch {
        // The chart can't build its request; its own run shows the usual error.
        if (current) {
          setAnswer({ key: checkKey, run });
        }
        return;
      }
      let options: ChartRangesEntry[] = [];
      try {
        options = await optionEntries(
          body,
          latest.current.controls,
          state,
          forced,
        );
      } catch {
        // Without option entries the options stay enabled.
      }
      const sentLevels = latestLevels.current;
      const calls = await fetchChartRanges([...entry, ...options], sentLevels);
      if (current && latest.current.checkKey === checkKey) {
        setAnswer({
          key: checkKey,
          run,
          calls,
          levelsKey: JSON.stringify(sentLevels),
        });
      }
    }, CHECK_DEBOUNCE_MS);
    return () => {
      current = false;
      clearTimeout(timer);
    };
  }, [
    enabled,
    checkKey,
    levels,
    datasetId,
    attempt,
    dispatch,
    waitingForDashboard,
    dashboardId,
    levelsKey,
  ]);

  useEffect(() => {
    // An answer from an earlier run is stale even under the same key: the
    // limits may have been read again before this component rendered them.
    if (
      !enabled ||
      !answer ||
      answer.key !== checkKey ||
      answer.run !== checkRun.current
    ) {
      return;
    }
    if (!('calls' in answer)) {
      dispatch(
        setTimeRangeCheck({
          key: checkKey,
          status: policy ? 'error' : 'unavailable',
        }),
      );
      return;
    }
    const mainKeys = chartRangesKeysForFormData(
      ENTRY_KEY,
      latest.current.formData,
    );
    const answers = answer.calls.flatMap(call =>
      'result' in call ? call.result.charts : [],
    );
    const chart = answers.find(item => item.key === mainKeys[0]);
    const mainAnswers = mainKeys
      .map(key => answers.find(item => item.key === key))
      .filter((item): item is NonNullable<typeof item> => item !== undefined);
    if (
      mainAnswers.length === mainKeys.length &&
      mainAnswers.every(item => isNonTemporalAnswer(item))
    ) {
      dispatch(
        setTimeRangeCheck({
          key: checkKey,
          status: 'valid',
          nonTemporal: true,
        }),
      );
      return;
    }
    if (!policy) {
      if (limits?.refreshing) {
        return;
      }
      dispatch(setTimeRangeCheck({ key: checkKey, status: 'unavailable' }));
      return;
    }
    if (waitingForDashboard) {
      if (dashboard?.id === dashboardId && dashboard.status === 'failed') {
        dispatch(
          setTimeRangeCheck({
            key: checkKey,
            status: 'pending',
            optionReasons: {},
          }),
        );
      }
      return;
    }
    if (chart?.status === 'ok') {
      if (chart.dataset_id !== null && chart.dataset_id !== policy.datasetId) {
        // Right after a dataset switch: wait for its limits, read once.
        if (refreshedFor.current !== checkKey) {
          refreshedFor.current = checkKey;
          dispatch(refreshExploreTimeRangeLimits());
        } else {
          dispatch(setTimeRangeCheck({ key: checkKey, status: 'unavailable' }));
        }
        return;
      }
      if (
        chart.dashboard_id === null &&
        dashboardId !== undefined &&
        (dashboard?.id !== dashboardId || dashboard.status !== 'absent')
      ) {
        dispatch(
          setExploreTimeRangeLimits({
            ...policy,
            dashboard: { id: dashboardId, status: 'absent' },
          }),
        );
        return;
      }
      if (chart.dashboard_id !== null) {
        if (dashboard?.id !== chart.dashboard_id) {
          dispatch(fetchExploreDashboardLimits(chart.dashboard_id));
          return;
        }
        if (dashboard.status === 'loading' || dashboard.status === 'failed') {
          dispatch(
            setTimeRangeCheck({
              key: checkKey,
              status: 'pending',
              optionReasons: {},
            }),
          );
          return;
        }
      }
    }
    if (answer.levelsKey !== levelsKey) {
      // Judged with other limits; the check for these is on its way.
      return;
    }
    const judgements = chartRangesJudgements(answer.calls);
    const earliestStart = chartRangesEarliestStartForKeys(
      answer.calls,
      mainKeys,
    );
    const judgement = mergeChartRangesJudgements(judgements, mainKeys);
    const optionReasons =
      judgement.status === 'valid' ||
      (judgement.status === 'invalid' &&
        judgement.failures.every(({ range }) => range.time_offset !== null))
        ? optionReasonsOf(mergedOptionJudgements(judgements))
        : {};
    if (judgement.status === 'invalid' || judgement.status === 'unbounded') {
      const { controls: controlsNow, formData: body } = latest.current;
      dispatch(
        setTimeRangeCheck({
          key: checkKey,
          status: judgement.status,
          optionReasons,
          earliestStart,
          failures: judgement.failures,
          ...timeRangeCheckErrors(judgement.failures, {
            controls: controlsNow,
            formData: body,
          }),
        }),
      );
      return;
    }
    dispatch(
      setTimeRangeCheck({
        key: checkKey,
        status: judgement.status,
        ...(judgement.status === 'valid' && { optionReasons, earliestStart }),
      }),
    );
  }, [
    enabled,
    answer,
    checkKey,
    policy,
    limits?.refreshing,
    dashboard,
    dashboardId,
    levelsKey,
    waitingForDashboard,
    dispatch,
  ]);

  return useCallback(() => {
    refreshedFor.current = null;
    setAttempt(previous => previous + 1);
  }, []);
}

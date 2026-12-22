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
  SupersetClient,
  type Policy,
  type QueryContext,
} from '@superset-ui/core';
import type { CheckBound, DatasetLimits, LimitFailure } from './rules';
import {
  asLimitFailure,
  type CheckFailurePayload,
  LIMIT_REQUEST_OPTIONS,
} from './requests';

/*
 * The date ranges each chart's data request will be checked against, from
 * `POST /api/v1/time_range_limits/chart_ranges/`, judged on the server with
 * the levels the browser sends.
 */

export const CHART_RANGES_MAX_CHARTS = 50;

export type ChartRangeSource = {
  kind:
    | 'time_range'
    | 'adhoc_filter'
    | 'granularity'
    | 'time_comparison'
    | 'time_shift'
    | 'series_limit';
  query_index: number;
  index: number | null;
};

export type ChartRange = {
  since: string | null;
  until: string | null;
  time_offset: string | null;
  source: ChartRangeSource[] | null;
};

/** The status and JSON body the chart's own data route answers with. */
export type ChartRangesError = {
  status: number;
  body: Record<string, unknown>;
};

/**
 * The body the chart sends to `/api/v1/chart/data`. `open_time_filter` adds an
 * open range for a Time Range filter with no value; `wording: 'explore'` words
 * an open range as Explore does.
 */
export type ChartRangesEntry = {
  key: string;
  query_context: QueryContext;
  open_time_filter?: boolean;
  wording?: 'explore';
};

type JudgementPayload =
  | { status: 'valid' }
  | { status: 'unavailable' }
  | {
      status: 'invalid' | 'unbounded';
      failures: (CheckFailurePayload & { range: ChartRange })[];
    };

export type ChartRangesAnswer =
  | {
      key: string;
      status: 'ok';
      ranges: ChartRange[];
      dataset_id: number | null;
      dashboard_id: number | null;
      non_temporal?: boolean;
      judgement?: JudgementPayload;
      limits?: { earliest_start: CheckBound | null };
    }
  | { key: string; status: 'error'; error: ChartRangesError };

export type ChartRangesResult = {
  now: string;
  today: string;
  timezone: string;
  charts: ChartRangesAnswer[];
};

/** One call of `fetchChartRanges`: the keys it sent and its result. */
export type ChartRangesCall = { keys: string[] } & (
  | { result: ChartRangesResult }
  | { failed: true }
);

/** The policies a chart is judged with: the dashboard or Explore payload. */
export type ChartRangesLevels = {
  global: Policy | null;
  dashboard?: Policy | null;
  datasets?: DatasetLimits[];
};

const levelsPayload = (levels: ChartRangesLevels) => ({
  global: levels.global,
  dashboard: levels.dashboard ?? null,
  datasets: (levels.datasets ?? []).map(dataset => ({
    id: dataset.id,
    policy: dataset.policy,
    ...(dataset.error && { error: dataset.error }),
  })),
});

/**
 * Ask the server for the ranges of every entry, in calls of at most
 * `CHART_RANGES_MAX_CHARTS`, judged with `levels` when given. Never throws: a
 * call that fails is `failed`.
 */
export async function fetchChartRanges(
  entries: ChartRangesEntry[],
  levels?: ChartRangesLevels | null,
): Promise<ChartRangesCall[]> {
  const batches: ChartRangesEntry[][] = [];
  for (
    let start = 0;
    start < entries.length;
    start += CHART_RANGES_MAX_CHARTS
  ) {
    batches.push(entries.slice(start, start + CHART_RANGES_MAX_CHARTS));
  }
  return Promise.all(
    batches.map(async (batch): Promise<ChartRangesCall> => {
      const keys = batch.map(entry => entry.key);
      try {
        const { json } = await SupersetClient.post({
          endpoint: '/api/v1/time_range_limits/chart_ranges/',
          jsonPayload: {
            charts: batch,
            ...(levels && { levels: levelsPayload(levels) }),
          },
          ...LIMIT_REQUEST_OPTIONS,
        });
        const result = json?.result as ChartRangesResult | undefined;
        if (!result || !Array.isArray(result.charts)) {
          return { keys, failed: true };
        }
        return { keys, result };
      } catch {
        return { keys, failed: true };
      }
    }),
  );
}

export type ChartRangeFailure = LimitFailure & { range: ChartRange };

export type ChartRangesJudgement =
  | { status: 'valid'; nonTemporal?: boolean }
  | { status: 'invalid'; failures: ChartRangeFailure[] }
  | { status: 'unbounded'; failures: ChartRangeFailure[] }
  | { status: 'error'; error: ChartRangesError }
  | { status: 'unavailable' };

/** Whether the server verified a request without temporal columns or ranges. */
export const isNonTemporalAnswer = (answer: ChartRangesAnswer | undefined) =>
  answer?.status === 'ok' &&
  answer.non_temporal === true &&
  Array.isArray(answer.ranges) &&
  answer.ranges.length === 0;

function judgementOf(
  answer: Extract<ChartRangesAnswer, { status: 'ok' }>,
): ChartRangesJudgement {
  if (isNonTemporalAnswer(answer)) {
    return { status: 'valid', nonTemporal: true };
  }
  const { judgement } = answer;
  if (!judgement || judgement.status === 'unavailable') {
    return { status: 'unavailable' };
  }
  if (judgement.status === 'valid') {
    return { status: 'valid' };
  }
  return {
    status: judgement.status,
    failures: judgement.failures.map(({ range, ...failure }) => ({
      ...asLimitFailure(failure),
      range,
    })),
  };
}

/**
 * Each chart of `fetchChartRanges`' calls with the server's judgement. Every
 * chart of a failed call is `unavailable`; a chart the server couldn't read
 * gets its route's `error`.
 */
export function chartRangesJudgements(
  calls: ChartRangesCall[],
): Record<string, ChartRangesJudgement> {
  const judgements: Record<string, ChartRangesJudgement> = {};
  calls.forEach(call => {
    call.keys.forEach(key => {
      judgements[key] = { status: 'unavailable' };
    });
    if (!('result' in call)) {
      return;
    }
    call.result.charts.forEach(answer => {
      judgements[answer.key] =
        answer.status === 'error'
          ? { status: 'error', error: answer.error }
          : judgementOf(answer);
    });
  });
  return judgements;
}

/** The earliest start the server holds the chart `key` of `calls` to. */
export function chartRangesEarliestStart(
  calls: ChartRangesCall[],
  key: string,
): CheckBound | null {
  for (const call of calls) {
    if ('result' in call) {
      const answer = call.result.charts.find(item => item.key === key);
      if (answer?.status === 'ok') {
        return answer.limits?.earliest_start ?? null;
      }
    }
  }
  return null;
}

/**
 * Combine judgements of several keys that belong to one chart. A two-dataset
 * chart is valid only when every half is valid; the first failure wins.
 */
export function mergeChartRangesJudgements(
  judgements: Record<string, ChartRangesJudgement>,
  keys: string[],
): ChartRangesJudgement {
  const parts = keys.map(key => judgements[key] ?? { status: 'unavailable' });
  const blocking = parts.find(
    part => part.status === 'invalid' || part.status === 'unbounded',
  );
  if (
    blocking &&
    (blocking.status === 'invalid' || blocking.status === 'unbounded')
  ) {
    return {
      status: blocking.status,
      failures: parts.flatMap(part =>
        part.status === 'invalid' || part.status === 'unbounded'
          ? part.failures
          : [],
      ),
    };
  }
  const errored = parts.find(part => part.status === 'error');
  if (errored) {
    return errored;
  }
  if (parts.some(part => part.status !== 'valid')) {
    return { status: 'unavailable' };
  }
  const allNonTemporal = parts.every(
    part => part.status === 'valid' && part.nonTemporal,
  );
  return allNonTemporal
    ? { status: 'valid', nonTemporal: true }
    : { status: 'valid' };
}

/**
 * The stricter earliest start among `keys`: the latest bound, so a chart
 * cannot start before either dataset allows.
 */
export function chartRangesEarliestStartForKeys(
  calls: ChartRangesCall[],
  keys: string[],
): CheckBound | null {
  const starts = keys
    .map(key => chartRangesEarliestStart(calls, key))
    .filter((start): start is CheckBound => start !== null);
  if (!starts.length) {
    return null;
  }
  return starts.reduce((latest, start) =>
    start.value > latest.value ? start : latest,
  );
}

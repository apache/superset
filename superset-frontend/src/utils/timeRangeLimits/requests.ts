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
  getClientErrorObject,
  SupersetClient,
  type Level,
  type ResolvedTimeRange,
  type TimeRangeDatasource,
  type TimeRangeRequestOptions,
} from '@superset-ui/core';
import {
  type CheckedLimits,
  type CheckLimit,
  hasLimits,
  type LimitFailure,
  type LimitField,
  type LimitReason,
} from './rules';

export type LimitCheck = { timeRange: string; seeded?: boolean } & (
  | { status: 'error'; message: string }
  | { status: 'unavailable' }
  | {
      status: 'checked';
      range: ResolvedTimeRange;
      limits: CheckedLimits;
      line: string;
      failures: LimitFailure[];
    }
);

/** A limits check fails fast instead of holding the picker or the chart. */
export const LIMIT_REQUEST_OPTIONS: TimeRangeRequestOptions = {
  timeout: 10000,
  fetchRetryOptions: { retries: 0 },
};

export const CHECK_ENDPOINT = '/api/v1/time_range_limits/check/';

export type CheckFailurePayload = {
  reason: LimitReason;
  rule: LimitFailure['rule'];
  field: LimitField;
  limit: CheckLimit | null;
  bound: string | null;
  length_text: string | null;
  message: string;
};

type CheckRangePayload =
  | {
      key: string;
      status: 'ok';
      since: string | null;
      until: string | null;
      since_offset?: string;
      until_offset?: string;
      line: string;
      failures: CheckFailurePayload[];
    }
  | {
      key: string;
      status: 'error';
      reason: 'UNEXPECTED_TIME_RANGE' | 'START_AFTER_END';
      message: string;
    };

type CheckResult = { limits: CheckedLimits; ranges: CheckRangePayload[] };

export const asLimitFailure = (failure: CheckFailurePayload): LimitFailure => ({
  reason: failure.reason,
  rule: failure.rule,
  field: failure.field,
  limit: failure.limit,
  lengthText: failure.length_text,
  message: failure.message,
});

function rangeCheck(
  timeRange: string,
  limits: CheckedLimits,
  answer: CheckRangePayload | undefined,
): LimitCheck {
  if (!answer || limits.status === 'unavailable') {
    return { timeRange, status: 'unavailable' };
  }
  if (answer.status === 'error') {
    return answer.reason === 'UNEXPECTED_TIME_RANGE'
      ? { timeRange, status: 'error', message: answer.message }
      : { timeRange, status: 'unavailable' };
  }
  return {
    timeRange,
    status: 'checked',
    range: {
      since: answer.since,
      until: answer.until,
      sinceOffset: answer.since_offset,
      untilOffset: answer.until_offset,
    },
    limits,
    line: answer.line,
    failures: answer.failures.map(asLimitFailure),
  };
}

/**
 * Check each time range against `levels` on the server, in one request.
 * A request that gets no HTTP answer (a timeout or a network failure) or fails
 * with a server error makes every check `unavailable`; any other failure is
 * every check's `error`.
 */
export async function checkTimeRanges(
  timeRanges: string[],
  levels: Level[],
  {
    onDashboard = false,
    datasource,
  }: { onDashboard?: boolean; datasource?: TimeRangeDatasource } = {},
): Promise<LimitCheck[]> {
  try {
    const { json } = await SupersetClient.post({
      endpoint: CHECK_ENDPOINT,
      jsonPayload: {
        levels,
        ranges: timeRanges.map((timeRange, index) => ({
          key: String(index),
          time_range: timeRange,
        })),
        on_dashboard: onDashboard,
        ...(datasource ? { datasource } : {}),
      },
      ...(hasLimits(levels) ? LIMIT_REQUEST_OPTIONS : {}),
    });
    const result = json?.result as CheckResult | undefined;
    return timeRanges.map((timeRange, index) =>
      result?.limits
        ? rangeCheck(
            timeRange,
            result.limits,
            result.ranges?.find(answer => answer.key === String(index)),
          )
        : { timeRange, status: 'unavailable' },
    );
  } catch (response) {
    const status = (response as { status?: unknown } | null)?.status;
    if (typeof status !== 'number' || status >= 500) {
      return timeRanges.map(timeRange => ({
        timeRange,
        status: 'unavailable',
      }));
    }
    const clientError = await getClientErrorObject(response);
    const message =
      clientError.message || clientError.error || response.statusText;
    return timeRanges.map(timeRange => ({
      timeRange,
      status: 'error',
      message,
    }));
  }
}

export async function checkTimeRange(
  timeRange: string,
  levels: Level[],
  options?: { onDashboard?: boolean; datasource?: TimeRangeDatasource },
): Promise<LimitCheck> {
  const [check] = await checkTimeRanges([timeRange], levels, options);
  return check;
}

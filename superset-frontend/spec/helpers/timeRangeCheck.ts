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
import fetchMock from 'fetch-mock';
import type { Level } from '@superset-ui/core';
import type {
  ChartRange,
  CheckBound,
  CheckedLimits,
  CheckLimit,
  LimitField,
  LimitReason,
  Policy,
  Rule,
} from 'src/utils/timeRangeLimits';

/*
 * Canned answers of `POST /api/v1/time_range_limits/check/` for tests: each
 * time range gets the answer the test gives it, word for word. Nothing here
 * works out a limit; the server's own tests cover that.
 */

export const rule = (quantity: number, timeGrain: string): Rule => ({
  quantity,
  time_grain: timeGrain,
});

/** A policy with only the rules given. */
export const policy = (rules: Partial<Policy> = {}): Policy => ({
  max_span: null,
  max_look_back: null,
  max_look_forward: null,
  ...rules,
});

export const CHECK_ROUTE = 'glob:*/api/v1/time_range_limits/check/';

export type CheckRequest = {
  levels: Level[];
  ranges: { key: string; time_range: string }[];
  on_dashboard: boolean;
  datasource?: { id: number; type: string };
};

export type CheckFailure = {
  reason: LimitReason;
  rule: 'max_span' | 'max_look_back' | 'max_look_forward' | null;
  field: LimitField;
  limit: CheckLimit | null;
  bound: string | null;
  length_text: string | null;
  message: string;
};

/** One time range's answer: resolved ends and failures, or why not. */
export type CheckRange =
  | {
      since: string | null;
      until: string | null;
      since_offset?: string;
      until_offset?: string;
      line?: string;
      failures?: CheckFailure[];
    }
  | { error: string }
  | { startAfterEnd: true };

export type CheckAnswer = {
  limits?: Partial<CheckedLimits>;
  ranges: Record<string, CheckRange>;
};

type Canned = CheckAnswer | { status: number; body?: unknown };

export const NO_CHECK_LIMITS: CheckedLimits = {
  status: 'none',
  earliest_start: null,
  latest_end: null,
  today_span: null,
  use_last: null,
  line_parts: '',
  line: '',
};

/** `value`, a date at midnight when only its day is given. */
export const atMidnight = <T extends string | null>(value: T): T =>
  (value !== null && /^\d{4}-\d{2}-\d{2}$/.test(value)
    ? `${value}T00:00:00`
    : value) as T;

export const checkLimit = (
  source: CheckLimit['source'],
  quantity: number,
  timeGrain: string,
  text: string,
  subDay = false,
): CheckLimit => ({
  source,
  quantity,
  time_grain: timeGrain,
  sub_day: subDay,
  text,
});

export const checkBound = (
  value: string,
  text: string,
  dayReason: string,
  { subDay = false, zero = false } = {},
): CheckBound => ({
  value: atMidnight(value),
  sub_day: subDay,
  zero,
  text,
  day_reason: dayReason,
});

/** A rule's failure: `value` is the span's length, or the start or end date. */
const ruleFailure =
  (
    failure: Pick<CheckFailure, 'reason' | 'rule' | 'field'>,
    message: (value: string, limit: CheckLimit) => string,
  ) =>
  (
    limit: CheckLimit,
    value: string,
    bound: string | null = null,
  ): CheckFailure => ({
    ...failure,
    limit,
    bound: atMidnight(bound),
    length_text: failure.rule === 'max_span' ? value : null,
    message: message(value, limit),
  });

export const spanFailure = ruleFailure(
  { reason: 'MAX_SPAN_EXCEEDED', rule: 'max_span', field: 'range' },
  (length, { text }) =>
    `Range can't be longer than ${text}. This one is ${length}.`,
);

export const lookBackFailure = ruleFailure(
  { reason: 'MAX_LOOK_BACK_EXCEEDED', rule: 'max_look_back', field: 'start' },
  date => `Start can't be earlier than ${date}.`,
);

export const lookForwardFailure = ruleFailure(
  {
    reason: 'MAX_LOOK_FORWARD_EXCEEDED',
    rule: 'max_look_forward',
    field: 'end',
  },
  date => `End can't be later than ${date}.`,
);

export const unboundedFailure = (
  message: string,
  field: LimitField = 'range',
): CheckFailure => ({
  reason: 'UNBOUNDED_RANGE',
  rule: null,
  field,
  limit: null,
  bound: null,
  length_text: null,
  message,
});

export const noValidRangeFailure = (message: string): CheckFailure => ({
  reason: 'NO_VALID_RANGE',
  rule: null,
  field: 'range',
  limit: null,
  bound: null,
  length_text: null,
  message,
});

/** A failure with its message prefixed as a time comparison's. */
export const offsetFailure = (
  offset: string,
  failure: CheckFailure,
): CheckFailure => ({
  ...failure,
  message: `Time comparison "${offset}": ${failure.message}`,
});

/** A time range the server resolved to `since` and `until`, and its failures. */
export const checkedRange = (
  since: string | null,
  until: string | null,
  failures?: CheckFailure[],
): CheckRange => ({
  since: atMidnight(since),
  until: atMidnight(until),
  ...(failures && { failures }),
});

/** The ranges of `resolved` named in `failures`, each with its failures. */
export const withFailures = (
  resolved: CheckAnswer['ranges'],
  failures: Record<string, CheckFailure[]>,
): CheckAnswer['ranges'] =>
  Object.fromEntries(
    Object.entries(failures).map(([timeRange, list]) => [
      timeRange,
      { ...resolved[timeRange], failures: list },
    ]),
  );

/** The limit line, from its level prefix and its rules in words. */
export const limitText = (prefix: string, parts: string) => ({
  line_parts: parts,
  line: `${prefix}: ${parts}.`,
});

const USE_LAST_UNITS: Record<string, string> = {
  P1D: 'day',
  P1W: 'week',
  P1M: 'month',
  P3M: 'quarter',
  P1Y: 'year',
};

/** The span of today and its "Use last" range, from a span rule. */
export const spanLimits = (span: CheckLimit) => ({
  today_span: span,
  use_last: {
    value: `DATEADD(DATETIME("today"), -${span.quantity}, ${USE_LAST_UNITS[span.time_grain]}) : today`,
    label: span.text,
  },
});

/** The body `/check/` answers `request` with, from `answer`. */
export function checkResult(request: CheckRequest, answer: CheckAnswer) {
  const limits = { ...NO_CHECK_LIMITS, status: 'ok', ...answer.limits };
  return {
    result: {
      now: '2025-05-31T14:30:00',
      today: '2025-05-31T00:00:00',
      timezone: 'UTC',
      limits,
      ranges: request.ranges.map(({ key, time_range: timeRange }) => {
        const range = answer.ranges[timeRange];
        if (!range) {
          return {
            key,
            status: 'error',
            reason: 'UNEXPECTED_TIME_RANGE',
            message: `No canned answer for "${timeRange}"`,
          };
        }
        if ('error' in range) {
          return {
            key,
            status: 'error',
            reason: 'UNEXPECTED_TIME_RANGE',
            message: range.error,
          };
        }
        if ('startAfterEnd' in range) {
          return {
            key,
            status: 'error',
            reason: 'START_AFTER_END',
            message: 'From date cannot be larger than to date',
          };
        }
        return {
          key,
          status: 'ok',
          since: range.since,
          until: range.until,
          since_offset: range.since_offset,
          until_offset: range.until_offset,
          line: range.line ?? limits.line,
          failures: range.failures ?? [],
        };
      }),
    },
  };
}

export const checkRequestOf = (options: { body?: unknown }): CheckRequest =>
  JSON.parse(String(options.body));

type CannedCheck =
  | Canned
  | ((request: CheckRequest) => Canned | Promise<Canned>);

const answerWith =
  (canned: CannedCheck) =>
  async ({ options }: { options: { body?: unknown } }) => {
    const request = checkRequestOf(options);
    const answer =
      typeof canned === 'function' ? await canned(request) : canned;
    return 'ranges' in answer ? checkResult(request, answer) : answer;
  };

/**
 * Answer `/check/` with `canned`, or with what `canned(request)` gives: a
 * `CheckAnswer`, or a `{ status, body }` response as is.
 */
export function mockTimeRangeCheck(canned: CannedCheck) {
  fetchMock.post(CHECK_ROUTE, answerWith(canned));
}

/**
 * `mockTimeRangeCheck` as a route named `name`, for tests that remove the
 * route or count its calls by name.
 */
export function mockNamedTimeRangeCheck(name: string, canned: CannedCheck) {
  fetchMock.post(CHECK_ROUTE, answerWith(canned), { name });
}

/** Every `/check/` request sent so far, oldest first. */
export const checkRequests = (): CheckRequest[] =>
  fetchMock.callHistory
    .calls()
    .filter(call => call.url.includes('/api/v1/time_range_limits/check/'))
    .map(call => checkRequestOf(call.options as { body?: unknown }));

/** The time ranges of every `/check/` request sent so far. */
export const checkedTimeRanges = (): string[][] =>
  checkRequests().map(request => request.ranges.map(range => range.time_range));

/*
 * `POST /api/v1/time_range_limits/chart_ranges/` judgements, written out the
 * same way: each chart gets the judgement the test gives it.
 */

export type ChartRangePayload = {
  since: string | null;
  until: string | null;
  time_offset: string | null;
  source: { kind: string; query_index: number; index: number | null }[] | null;
};

export type ChartJudgement =
  | { status: 'valid' }
  | { status: 'unavailable' }
  | {
      status: 'invalid' | 'unbounded';
      failures: (CheckFailure & { range: ChartRangePayload })[];
    };

/** A failure of the chart range `range`, as a judgement lists it. */
export const rangeFailure = (
  failure: CheckFailure,
  range: ChartRangePayload,
) => ({ ...failure, range });

/** An `ok` chart ranges answer with the server's judgement and earliest start. */
export const judged = <T extends object>(
  answer: T,
  judgement: ChartJudgement,
  earliestStart: CheckBound | null = null,
) => ({ ...answer, judgement, limits: { earliest_start: earliestStart } });

/** The ranges `cannedJudgement` knows, at 2026-10-30T12:00:00. */
export const LAST_YEAR: ChartRange = {
  since: '2025-10-30T00:00:00',
  until: '2026-10-30T00:00:00',
  time_offset: null,
  source: [{ kind: 'granularity', query_index: 0, index: null }],
};
export const LAST_WEEK: ChartRange = {
  ...LAST_YEAR,
  since: '2026-10-23T00:00:00',
};
export const OPEN_FILTER_RANGE: ChartRange = {
  since: null,
  until: null,
  time_offset: null,
  source: [{ kind: 'time_range', query_index: 0, index: null }],
};
export const DASHBOARD_UNBOUNDED =
  'This chart requires a bounded time range. Ask a dashboard editor to add or scope a time range filter.';

/*
 * The server's judgement at 2026-10-30T12:00:00 of each range above, for a
 * chart on a dashboard with a 90 day span.
 */
export const cannedJudgement = (
  ranges: ChartRangePayload[],
  openTimeFilter: boolean,
): ChartJudgement => {
  if (openTimeFilter) {
    return {
      status: 'unbounded',
      failures: [
        rangeFailure(unboundedFailure(DASHBOARD_UNBOUNDED), OPEN_FILTER_RANGE),
      ],
    };
  }
  const [first] = ranges;
  if (first?.since === null) {
    return {
      status: 'unbounded',
      failures: [rangeFailure(unboundedFailure(DASHBOARD_UNBOUNDED), first)],
    };
  }
  if (first?.since === LAST_YEAR.since) {
    return {
      status: 'invalid',
      failures: [
        rangeFailure(
          spanFailure(
            checkLimit('dashboard', 90, 'P1D', '90 days'),
            '365 days',
            '2026-08-01T00:00:00',
          ),
          first,
        ),
      ],
    };
  }
  return { status: 'valid' };
};

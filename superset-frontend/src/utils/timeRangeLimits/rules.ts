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
import { t } from '@apache-superset/core/translation';
import type {
  Level,
  Policy,
  Rule,
  Source,
  TimeRangeLimits,
} from '@superset-ui/core';
import { Dayjs, extendedDayjs } from '@superset-ui/core/utils/dates';

export type { Level, Policy, Rule, Source };

export type Limit = { source: Source; quantity: number; time_grain: string };

/** A limit as the server answers it, with its length in words. */
export type CheckLimit = Limit & { sub_day: boolean; text: string };

/** A look-back or look-forward bound as the server answers it. */
export type CheckBound = {
  value: string;
  sub_day: boolean;
  zero: boolean;
  text: string;
  day_reason: string;
};

/** The resolved limits of `POST /api/v1/time_range_limits/check/`. */
export type CheckedLimits = {
  status: 'ok' | 'none' | 'unavailable';
  earliest_start: CheckBound | null;
  latest_end: CheckBound | null;
  today_span: CheckLimit | null;
  use_last: { value: string; label: string } | null;
  line_parts: string;
  line: string;
};

export type LimitReason =
  | 'NO_VALID_RANGE'
  | 'UNBOUNDED_RANGE'
  | 'MAX_SPAN_EXCEEDED'
  | 'MAX_LOOK_BACK_EXCEEDED'
  | 'MAX_LOOK_FORWARD_EXCEEDED';

export type LimitField = 'range' | 'start' | 'end';

export type LimitFailure = {
  reason: LimitReason;
  rule: keyof Policy | null;
  field: LimitField;
  limit: CheckLimit | null;
  // A span failure's range length in the limit's unit, e.g. "93 days".
  lengthText?: string | null;
  message: string;
};

export const RULE_NAMES: (keyof Policy)[] = [
  'max_span',
  'max_look_back',
  'max_look_forward',
];

const isUnset = (policy: Policy | null) =>
  !policy || RULE_NAMES.every(rule => !policy[rule]);

/** Whether any level sets a rule. */
export function hasLimits(levels: Level[]): boolean {
  return levels.some(level => !isUnset(level.policy));
}

/**
 * A failure's message as the picker shows it. On a dashboard, a missing end
 * reads as a field error; the server text stays in `message`.
 */
export function describeFailure(
  failure: LimitFailure,
  onDashboard = false,
): string {
  if (
    onDashboard &&
    failure.reason === 'UNBOUNDED_RANGE' &&
    failure.field === 'end'
  ) {
    return t('End is required on this dashboard');
  }
  return failure.message;
}

/**
 * The one reason a range breaks the limits: its first failure. On a dashboard
 * a span failure reads as the dashboard's span text, with the range's length
 * when `withLength` is set.
 */
export function describeFirstFailure(
  failures: LimitFailure[],
  onDashboard = false,
  withLength = false,
): string | undefined {
  const [failure] = failures;
  if (!failure) {
    return undefined;
  }
  if (
    !onDashboard ||
    failure.reason !== 'MAX_SPAN_EXCEEDED' ||
    !failure.limit
  ) {
    return describeFailure(failure, onDashboard);
  }
  const limit = failure.limit.text;
  if (!withLength || !failure.lengthText) {
    return t('Longer than this dashboard allows (%(limit)s)', { limit });
  }
  return t('%(length)s, longer than this dashboard allows (%(limit)s)', {
    length: failure.lengthText,
    limit,
  });
}

// A calendar cell is a browser-local day; compare its date as a naive
// server-local midnight, as the limits are.
const cellDay = (current: Dayjs) =>
  extendedDayjs.utc(current.format('YYYY-MM-DD'));

const wholeDayBefore = (day: Dayjs, bound: Dayjs) =>
  !day.add(1, 'day').isAfter(bound);

/** The two calendar bounds of a check: the earliest start and latest end. */
export type DayBounds = Pick<CheckedLimits, 'earliest_start' | 'latest_end'>;

/**
 * Why a Start or End calendar day is outside the server's bounds, with the
 * server's words; `null` when it can be chosen. Accounts for partial days.
 */
export function calendarDayReason(
  current: Dayjs,
  bounds: DayBounds,
  calendar: 'start' | 'end',
): string | null {
  const day = cellDay(current);
  const { earliest_start: start, latest_end: end } = bounds;
  if (start && wholeDayBefore(day, extendedDayjs.utc(start.value))) {
    return start.day_reason;
  }
  if (end) {
    const value = extendedDayjs.utc(end.value);
    if (calendar === 'start' ? !day.isBefore(value) : day.isAfter(value)) {
      return end.day_reason;
    }
  }
  return null;
}

export type DatasetLimits = {
  id: number;
  name: string;
  policy: Policy | null;
  error?: {
    message: string;
    error_type: string;
    extra?: Record<string, unknown>;
  };
};

/**
 * The levels of `GET /api/v1/dashboard/{id}/time_range_limits/`: the
 * global policy, one level per chart dataset that sets its own, then the
 * dashboard policy. The server's order, so a tie keeps the dataset.
 */
export function dashboardLimitLevels(payload: {
  global: Policy | null;
  dashboard: Policy | null;
  datasets?: DatasetLimits[];
  timezone?: string;
}): Level[] {
  return [
    { source: 'global', policy: payload.global },
    ...(payload.datasets ?? []).map((dataset): Level => ({
      source: 'dataset',
      policy: dataset.policy,
    })),
    { source: 'dashboard', policy: payload.dashboard },
  ];
}

/**
 * The dataset id of a `<id>__table` datasource key, `null` for any other
 * datasource: only a table has a dataset policy.
 */
export function tableDatasetId(datasource: unknown): number | null {
  const match =
    typeof datasource === 'string' ? /^(\d+)__table$/.exec(datasource) : null;
  return match ? Number(match[1]) : null;
}

/**
 * The limits a dashboard Time Range filter's picker checks against: the
 * levels of `GET /api/v1/dashboard/{id}/time_range_limits/` with only the
 * datasets in `datasetIds`, or every dataset when it is `null`.
 */
export function dashboardFilterLimits(
  payload: Parameters<typeof dashboardLimitLevels>[0],
  dashboardId: number | undefined,
  datasetIds: Set<number | null> | null,
): TimeRangeLimits {
  return {
    levels: dashboardLimitLevels({
      ...payload,
      datasets: (payload.datasets ?? []).filter(
        dataset => !datasetIds || datasetIds.has(dataset.id),
      ),
    }),
    dashboardId,
    timezone: payload.timezone,
  };
}

/**
 * The levels of the Explore payload's `time_range_limits`: the global
 * policy, then the policy of the dataset Explore opened. The server's order.
 */
export function exploreLimitLevels(payload: {
  global?: Policy | null;
  dataset?: Policy | null;
}): Level[] {
  return [
    { source: 'global', policy: payload.global ?? null },
    { source: 'dataset', policy: payload.dataset ?? null },
  ];
}

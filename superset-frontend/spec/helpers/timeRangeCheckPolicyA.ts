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
  checkBound,
  checkLimit,
  lookBackFailure,
  lookForwardFailure,
  spanFailure,
  unboundedFailure,
  type CheckAnswer,
} from './timeRangeCheck';

/*
 * The server's answer at 2025-05-31 14:30 for a dashboard policy of up to
 * 3 months, within the last 13 months and no future dates: its limits and
 * every preset with its failures, word for word. Each test adds its own
 * limit line and ranges.
 */

export const POLICY_A_SPAN = checkLimit('dashboard', 3, 'P1M', '3 months');
export const POLICY_A_LOOK_BACK = checkLimit(
  'dashboard',
  13,
  'P1M',
  '13 months',
);
export const POLICY_A_LOOK_FORWARD = checkLimit(
  'dashboard',
  0,
  'P1D',
  '0 days',
);

export const POLICY_A_LINE =
  'Limit on this dashboard: up to 3 months, within the last 13 months, no future dates.';
export const POLICY_A_DASHBOARD_LINE = POLICY_A_LINE.slice(0, -1);

export const POLICY_A_LIMITS = {
  earliest_start: checkBound(
    '2024-04-30T00:00:00',
    'Apr 30, 2024 (13 months ago)',
    'Before the earliest start allowed (Apr 30, 2024)',
  ),
  latest_end: checkBound('2025-06-01T00:00:00', 'today', 'After today', {
    zero: true,
  }),
  today_span: POLICY_A_SPAN,
  use_last: {
    value: 'DATEADD(DATETIME("today"), -3, month) : today',
    label: '3 months',
  },
  line_parts: 'up to 3 months, within the last 13 months, no future dates',
};

export const POLICY_A_RANGES: CheckAnswer['ranges'] = {
  'No filter': {
    since: null,
    until: null,
    failures: [
      unboundedFailure(
        'Choose a start and an end date. Time range limits are on.',
      ),
    ],
  },
  'Last day': { since: '2025-05-30T00:00:00', until: '2025-05-31T00:00:00' },
  'Last week': { since: '2025-05-24T00:00:00', until: '2025-05-31T00:00:00' },
  'Last month': { since: '2025-04-30T00:00:00', until: '2025-05-31T00:00:00' },
  'Last quarter': {
    since: '2025-02-28T00:00:00',
    until: '2025-05-31T00:00:00',
  },
  'Last year': {
    since: '2024-05-31T00:00:00',
    until: '2025-05-31T00:00:00',
    failures: [spanFailure(POLICY_A_SPAN, '12 months', '2025-02-28T00:00:00')],
  },
  'previous calendar week': {
    since: '2025-05-19T00:00:00',
    until: '2025-05-26T00:00:00',
  },
  'previous calendar month': {
    since: '2025-04-01T00:00:00',
    until: '2025-05-01T00:00:00',
  },
  'previous calendar quarter': {
    since: '2025-01-01T00:00:00',
    until: '2025-04-01T00:00:00',
  },
  'previous calendar year': {
    since: '2024-01-01T00:00:00',
    until: '2025-01-01T00:00:00',
    failures: [
      spanFailure(POLICY_A_SPAN, '12 months', '2024-10-01T00:00:00'),
      lookBackFailure(
        POLICY_A_LOOK_BACK,
        'Apr 30, 2024 (13 months ago)',
        '2024-04-30T00:00:00',
      ),
    ],
  },
  'Current day': { since: '2025-05-31T00:00:00', until: '2025-06-01T00:00:00' },
  'Current week': {
    since: '2025-05-26T00:00:00',
    until: '2025-06-02T00:00:00',
    failures: [
      lookForwardFailure(POLICY_A_LOOK_FORWARD, 'today', '2025-06-01T00:00:00'),
    ],
  },
  'week to date': {
    since: '2025-05-26T00:00:00',
    until: '2025-06-01T00:00:00',
  },
  'Current month': {
    since: '2025-05-01T00:00:00',
    until: '2025-06-01T00:00:00',
  },
  'month to date': {
    since: '2025-05-01T00:00:00',
    until: '2025-06-01T00:00:00',
  },
  'Current quarter': {
    since: '2025-04-01T00:00:00',
    until: '2025-07-01T00:00:00',
    failures: [
      lookForwardFailure(POLICY_A_LOOK_FORWARD, 'today', '2025-06-01T00:00:00'),
    ],
  },
  'quarter to date': {
    since: '2025-04-01T00:00:00',
    until: '2025-06-01T00:00:00',
  },
  'Current year': {
    since: '2025-01-01T00:00:00',
    until: '2026-01-01T00:00:00',
    failures: [
      spanFailure(POLICY_A_SPAN, '12 months', '2025-10-01T00:00:00'),
      lookForwardFailure(POLICY_A_LOOK_FORWARD, 'today', '2025-06-01T00:00:00'),
    ],
  },
  'year to date': {
    since: '2025-01-01T00:00:00',
    until: '2025-06-01T00:00:00',
    failures: [spanFailure(POLICY_A_SPAN, '5 months', '2025-03-01T00:00:00')],
  },
};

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
  checkedRange,
  checkLimit,
  lookBackFailure,
  lookForwardFailure,
  spanFailure,
  spanLimits,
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
    '2024-04-30',
    'Apr 30, 2024 (13 months ago)',
    'Before the earliest start allowed (Apr 30, 2024)',
  ),
  latest_end: checkBound('2025-06-01', 'today', 'After today', {
    zero: true,
  }),
  ...spanLimits(POLICY_A_SPAN),
  line_parts: 'up to 3 months, within the last 13 months, no future dates',
};

export const POLICY_A_RANGES: CheckAnswer['ranges'] = {
  'No filter': checkedRange(null, null, [
    unboundedFailure(
      'Choose a start and an end date. Time range limits are on.',
    ),
  ]),
  'Last day': checkedRange('2025-05-30', '2025-05-31'),
  'Last week': checkedRange('2025-05-24', '2025-05-31'),
  'Last month': checkedRange('2025-04-30', '2025-05-31'),
  'Last quarter': checkedRange('2025-02-28', '2025-05-31'),
  'Last year': checkedRange('2024-05-31', '2025-05-31', [
    spanFailure(POLICY_A_SPAN, '12 months', '2025-02-28'),
  ]),
  'previous calendar week': checkedRange('2025-05-19', '2025-05-26'),
  'previous calendar month': checkedRange('2025-04-01', '2025-05-01'),
  'previous calendar quarter': checkedRange('2025-01-01', '2025-04-01'),
  'previous calendar year': checkedRange('2024-01-01', '2025-01-01', [
    spanFailure(POLICY_A_SPAN, '12 months', '2024-10-01'),
    lookBackFailure(
      POLICY_A_LOOK_BACK,
      'Apr 30, 2024 (13 months ago)',
      '2024-04-30',
    ),
  ]),
  'Current day': checkedRange('2025-05-31', '2025-06-01'),
  'Current week': checkedRange('2025-05-26', '2025-06-02', [
    lookForwardFailure(POLICY_A_LOOK_FORWARD, 'today', '2025-06-01'),
  ]),
  'week to date': checkedRange('2025-05-26', '2025-06-01'),
  'Current month': checkedRange('2025-05-01', '2025-06-01'),
  'month to date': checkedRange('2025-05-01', '2025-06-01'),
  'Current quarter': checkedRange('2025-04-01', '2025-07-01', [
    lookForwardFailure(POLICY_A_LOOK_FORWARD, 'today', '2025-06-01'),
  ]),
  'quarter to date': checkedRange('2025-04-01', '2025-06-01'),
  'Current year': checkedRange('2025-01-01', '2026-01-01', [
    spanFailure(POLICY_A_SPAN, '12 months', '2025-10-01'),
    lookForwardFailure(POLICY_A_LOOK_FORWARD, 'today', '2025-06-01'),
  ]),
  'year to date': checkedRange('2025-01-01', '2025-06-01', [
    spanFailure(POLICY_A_SPAN, '5 months', '2025-03-01'),
  ]),
};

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

import { SMART_DATE_ID, TimeGranularity } from '@superset-ui/core';
import { getDateFormatter } from '../../src/BigNumber/utils';

test('explicit Big Number time formats cover only the five-second bucket', () => {
  const formatter = getDateFormatter('%H:%M:%S', TimeGranularity.FIVE_SECONDS);
  expect(formatter(new Date(Date.UTC(2020, 4, 10, 8, 35, 5)))).toBe(
    '08:35:05 — 08:35:09',
  );
});

test.each([
  [TimeGranularity.FIVE_SECONDS, '08:35:09'],
  [TimeGranularity.THIRTY_SECONDS, '08:35:34'],
] as const)(
  'adaptive Big Number %s labels omit the repeated date',
  (grain, end) => {
    expect(
      getDateFormatter(
        SMART_DATE_ID,
        grain,
      )(new Date(Date.UTC(2026, 11, 7, 8, 35, 5))),
    ).toBe(`2026-12-07 08:35:05 — ${end}`);
  },
);

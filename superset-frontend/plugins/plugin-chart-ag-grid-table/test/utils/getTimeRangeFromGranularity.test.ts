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
import { TimeGranularity } from '@superset-ui/core';
import getTimeRangeFromGranularity from '../../src/utils/getTimeRangeFromGranularity';

test.each([
  [
    TimeGranularity.FIVE_SECONDS,
    '2020-05-10T08:35:05.000Z',
    '2020-05-10T08:35:10.000Z',
  ],
  [
    TimeGranularity.THIRTY_SECONDS,
    '2020-05-10T08:35:30.000Z',
    '2020-05-10T08:36:00.000Z',
  ],
  [
    TimeGranularity.HALF_HOUR,
    '2020-05-10T08:30:00.000Z',
    '2020-05-10T09:00:00.000Z',
  ],
  [
    TimeGranularity.SIX_HOURS,
    '2020-05-10T06:00:00.000Z',
    '2020-05-10T12:00:00.000Z',
  ],
  [
    TimeGranularity.QUARTER_YEAR,
    '2020-10-01T00:00:00.000Z',
    '2021-01-01T00:00:00.000Z',
  ],
] as const)('creates an exclusive drill range for %s', (grain, start, end) => {
  expect(getTimeRangeFromGranularity(new Date(start), grain)).toEqual([
    new Date(start),
    new Date(end),
  ]);
});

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
import { DateWithFormatter } from '@superset-ui/core';
import {
  buildSelectionCrossFilterDataMask,
  getCrossFilterDataMask,
  getCrossFilterValue,
} from '../../src/utils/getCrossFilterDataMask';

const EPOCH = 1585932584140;

test('getCrossFilterValue sends epoch strings in temporal columns as numbers', () => {
  expect(getCrossFilterValue(String(EPOCH), true)).toBe(EPOCH);
  expect(getCrossFilterValue(new DateWithFormatter(String(EPOCH)), true)).toBe(
    EPOCH,
  );
});

test('getCrossFilterValue leaves strings in other columns alone', () => {
  expect(getCrossFilterValue(String(EPOCH), false)).toBe(String(EPOCH));
  expect(getCrossFilterValue('2020-01-01', true)).toBe('2020-01-01');
  expect(getCrossFilterValue('', true)).toBe('');
});

test('getCrossFilterValue sends dates as epoch milliseconds', () => {
  expect(getCrossFilterValue(new Date(EPOCH), true)).toBe(EPOCH);
  expect(getCrossFilterValue(new Date(EPOCH))).toBe(EPOCH);
});

test('buildSelectionCrossFilterDataMask coerces epoch strings of a temporal column', () => {
  const { dataMask } = buildSelectionCrossFilterDataMask({
    key: 'event_ts',
    values: [String(EPOCH)],
    timestampFormatter: String,
    isTemporalColumn: key => key === 'event_ts',
  });
  expect(dataMask.extraFormData.filters[0].val).toEqual([EPOCH]);
});

test('getCrossFilterDataMask coerces epoch strings of a temporal column', () => {
  const { dataMask } = getCrossFilterDataMask({
    key: 'event_ts',
    value: String(EPOCH),
    filters: {},
    isActiveFilterValue: () => false,
    timestampFormatter: String,
    isTemporalColumn: key => key === 'event_ts',
  });
  expect(dataMask.extraFormData.filters[0]).toMatchObject({
    col: 'event_ts',
    op: 'IN',
    val: [EPOCH],
  });
});

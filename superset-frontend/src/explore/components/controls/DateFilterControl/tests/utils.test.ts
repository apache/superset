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
  customTimeRangeEncode,
  guessFrame,
  splitIncludeToday,
} from 'src/explore/components/controls/DateFilterControl/utils';

test('guessFrame recognizes a common range with the "include today" marker', () => {
  expect(guessFrame('Last week')).toBe('Common');
  expect(guessFrame('Last week (include today)')).toBe('Common');
  expect(guessFrame('Last year (include today)')).toBe('Common');
});

test('guessFrame does not treat the marker as a common range elsewhere', () => {
  expect(guessFrame('No filter')).toBe('No filter');
  expect(guessFrame('previous calendar week')).toBe('Calendar');
  expect(guessFrame('Last 3 days (include today)')).not.toBe('Common');
});

test('guessFrame ignores the marker on a range that is not a common range', () => {
  const presets = ['Last 5 minutes'];
  expect(guessFrame('Last 5 minutes', presets)).toBe('Common');
  expect(guessFrame('Last 5 minutes (include today)', presets)).not.toBe(
    'Common',
  );
  expect(guessFrame('Last (include today) week')).not.toBe('Common');
});

test('splitIncludeToday splits only a trailing marker on a common range', () => {
  expect(splitIncludeToday('Last week (include today)')).toEqual({
    range: 'Last week',
    includeToday: true,
  });
  expect(splitIncludeToday('Last week')).toEqual({
    range: 'Last week',
    includeToday: false,
  });
  expect(splitIncludeToday('Last 3 days (include today)')).toEqual({
    range: 'Last 3 days (include today)',
    includeToday: false,
  });
});

test('1) specific : specific', () => {
  expect(
    customTimeRangeEncode({
      sinceDatetime: '2021-01-20T00:00:00',
      sinceMode: 'specific',
      sinceGrain: 'day',
      sinceGrainValue: -7,
      untilDatetime: '2021-01-27T00:00:00',
      untilMode: 'specific',
      untilGrain: 'day',
      untilGrainValue: 7,
      anchorMode: 'now',
      anchorValue: 'now',
    }),
  ).toEqual('2021-01-20T00:00:00 : 2021-01-27T00:00:00');
});

test('2) specific : relative', () => {
  expect(
    customTimeRangeEncode({
      sinceDatetime: '2021-01-20T00:00:00',
      sinceMode: 'specific',
      sinceGrain: 'day',
      sinceGrainValue: -7,
      untilDatetime: '2021-01-20T00:00:00',
      untilMode: 'relative',
      untilGrain: 'day',
      untilGrainValue: 7,
      anchorMode: 'now',
      anchorValue: 'now',
    }),
  ).toEqual(
    '2021-01-20T00:00:00 : DATEADD(DATETIME("2021-01-20T00:00:00"), 7, day)',
  );
});

test('3) now : relative', () => {
  expect(
    customTimeRangeEncode({
      sinceDatetime: 'now',
      sinceMode: 'now',
      sinceGrain: 'day',
      sinceGrainValue: -7,
      untilDatetime: 'now',
      untilMode: 'relative',
      untilGrain: 'day',
      untilGrainValue: 7,
      anchorMode: 'now',
      anchorValue: 'now',
    }),
  ).toEqual('now : DATEADD(DATETIME("now"), 7, day)');
});

test('4) today : relative', () => {
  expect(
    customTimeRangeEncode({
      sinceDatetime: 'today',
      sinceMode: 'today',
      sinceGrain: 'day',
      sinceGrainValue: -7,
      untilDatetime: 'today',
      untilMode: 'relative',
      untilGrain: 'day',
      untilGrainValue: 7,
      anchorMode: 'now',
      anchorValue: 'now',
    }),
  ).toEqual('today : DATEADD(DATETIME("today"), 7, day)');
});

test('5) relative : specific', () => {
  expect(
    customTimeRangeEncode({
      sinceDatetime: '2021-01-27T00:00:00',
      sinceMode: 'relative',
      sinceGrain: 'day',
      sinceGrainValue: -7,
      untilDatetime: '2021-01-27T00:00:00',
      untilMode: 'specific',
      untilGrain: 'day',
      untilGrainValue: 7,
      anchorMode: 'now',
      anchorValue: 'now',
    }),
  ).toEqual(
    'DATEADD(DATETIME("2021-01-27T00:00:00"), -7, day) : 2021-01-27T00:00:00',
  );
});

test('6) relative : now', () => {
  expect(
    customTimeRangeEncode({
      sinceDatetime: 'now',
      sinceMode: 'relative',
      sinceGrain: 'day',
      sinceGrainValue: -7,
      untilDatetime: 'now',
      untilMode: 'now',
      untilGrain: 'day',
      untilGrainValue: 7,
      anchorMode: 'now',
      anchorValue: 'now',
    }),
  ).toEqual('DATEADD(DATETIME("now"), -7, day) : now');
});

test('7) relative : today', () => {
  expect(
    customTimeRangeEncode({
      sinceDatetime: 'today',
      sinceMode: 'relative',
      sinceGrain: 'day',
      sinceGrainValue: -7,
      untilDatetime: 'today',
      untilMode: 'today',
      untilGrain: 'day',
      untilGrainValue: 7,
      anchorMode: 'now',
      anchorValue: 'now',
    }),
  ).toEqual('DATEADD(DATETIME("today"), -7, day) : today');
});

test('8) relative : relative (now)', () => {
  expect(
    customTimeRangeEncode({
      sinceDatetime: 'now',
      sinceMode: 'relative',
      sinceGrain: 'day',
      sinceGrainValue: -7,
      untilDatetime: 'now',
      untilMode: 'relative',
      untilGrain: 'day',
      untilGrainValue: 7,
      anchorMode: 'now',
      anchorValue: 'now',
    }),
  ).toEqual(
    'DATEADD(DATETIME("now"), -7, day) : DATEADD(DATETIME("now"), 7, day)',
  );
});

test('9) relative : relative (date/time)', () => {
  expect(
    customTimeRangeEncode({
      sinceDatetime: '2021-01-27T00:00:00',
      sinceMode: 'relative',
      sinceGrain: 'day',
      sinceGrainValue: -7,
      untilDatetime: '2021-01-27T00:00:00',
      untilMode: 'relative',
      untilGrain: 'day',
      untilGrainValue: 7,
      anchorMode: 'specific',
      anchorValue: '2021-01-27T00:00:00',
    }),
  ).toEqual(
    'DATEADD(DATETIME("2021-01-27T00:00:00"), -7, day) : DATEADD(DATETIME("2021-01-27T00:00:00"), 7, day)',
  );
});

test('guessFrame treats a configured custom preset as a Common frame', () => {
  const presets = ['Last 5 minutes', 'Last 2 hours'];

  expect(guessFrame('Last 5 minutes', presets)).toEqual('Common');
  // Without the presets the same value is not a common range
  expect(guessFrame('Last 5 minutes')).not.toEqual('Common');
  // A preset that is not configured on this dashboard is not Common either
  expect(guessFrame('Last 7 minutes', presets)).not.toEqual('Common');
  // Built-in common ranges are unaffected by the presets
  expect(guessFrame('Last week', presets)).toEqual('Common');
});
test.each(['week to date', 'month to date', 'quarter to date', 'year to date'])(
  'guessFrame returns Current for "%s"',
  timeRange => {
    expect(guessFrame(timeRange)).toEqual('Current');
  },
);

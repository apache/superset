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
  getFormattedUTCTime,
  convertUTCTimestampToLocal,
  escapeHtml,
} from '../src/utils';
import withTimeZone from './withTimeZone';

test('getFormattedUTCTime formats local timestamp for display as UTC date', () => {
  const utcTimestamp = 1420070400000; // 2015-01-01 00:00:00 UTC
  const localTimestamp = convertUTCTimestampToLocal(utcTimestamp);
  // Cal-Heatmap's afterLoadData adjusts timestamps similarly, so
  // getFormattedUTCTime receives already-adjusted timestamps and
  // formats them directly. The date component should be correct.
  const formattedTime = getFormattedUTCTime(localTimestamp, '%Y-%m-%d');

  expect(formattedTime).toEqual('2015-01-01');
});

test('convertUTCTimestampToLocal adjusts timestamp so local Date shows UTC date', () => {
  const utcTimestamp = 1704067200000;
  const adjustedTimestamp = convertUTCTimestampToLocal(utcTimestamp);
  const adjustedDate = new Date(adjustedTimestamp);

  expect(adjustedDate.getFullYear()).toEqual(2024);
  expect(adjustedDate.getMonth()).toEqual(0);
  expect(adjustedDate.getDate()).toEqual(1);
});

test('convertUTCTimestampToLocal handles month boundaries', () => {
  const utcTimestamp = 1706745600000;
  const adjustedDate = new Date(convertUTCTimestampToLocal(utcTimestamp));

  expect(adjustedDate.getFullYear()).toEqual(2024);
  expect(adjustedDate.getMonth()).toEqual(1);
  expect(adjustedDate.getDate()).toEqual(1);
});

test('convertUTCTimestampToLocal handles year boundaries', () => {
  const utcTimestamp = 1735689600000;
  const adjustedDate = new Date(convertUTCTimestampToLocal(utcTimestamp));

  expect(adjustedDate.getFullYear()).toEqual(2025);
  expect(adjustedDate.getMonth()).toEqual(0);
  expect(adjustedDate.getDate()).toEqual(1);
});

test('convertUTCTimestampToLocal adds timezone offset to timestamp', () => {
  const utcTimestamp = 1704067200000;
  const adjustedTimestamp = convertUTCTimestampToLocal(utcTimestamp);
  const expectedOffset = new Date(utcTimestamp).getTimezoneOffset() * 60 * 1000;

  expect(adjustedTimestamp - utcTimestamp).toEqual(expectedOffset);
});

test('convertUTCTimestampToLocal fixes timezone bug for CalHeatMap', () => {
  const febFirst2024UTC = 1706745600000;
  const adjustedDate = new Date(convertUTCTimestampToLocal(febFirst2024UTC));

  expect(adjustedDate.getMonth()).toEqual(1);
  expect(adjustedDate.getDate()).toEqual(1);
});

test('convertUTCTimestampToLocal and getFormattedUTCTime work together to display dates correctly', () => {
  const utcTimestamp = 1704067200000;

  // convertUTCTimestampToLocal adjusts UTC for Cal-Heatmap (which interprets as local)
  const localTimestamp = convertUTCTimestampToLocal(utcTimestamp);
  const calHeatmapDate = new Date(localTimestamp);
  expect(calHeatmapDate.getMonth()).toEqual(0);
  expect(calHeatmapDate.getDate()).toEqual(1);

  // getFormattedUTCTime receives LOCAL timestamp (from Cal-Heatmap) and formats it
  const formattedTime = getFormattedUTCTime(localTimestamp, '%Y-%m-%d');
  expect(formattedTime).toContain('2024-01-01');
});

test('escapeHtml neutralizes markup smuggled through a time format string', () => {
  // Regression test: d3-time-format passes non-% characters through
  // verbatim, so escaping must happen before the innerHTML sink.
  const formatted = getFormattedUTCTime(
    1704067200000,
    '%Y <img src=x onerror=alert(1)>',
  );
  const escaped = escapeHtml(formatted);

  expect(formatted).toContain('<img');
  expect(escaped).not.toContain('<img');
  expect(escaped).toContain('&lt;img');
});

test('escapeHtml stringifies non-string formatter output safely', () => {
  expect(escapeHtml(1234)).toEqual('1234');
  expect(escapeHtml('a & b < c')).toEqual('a &amp; b &lt; c');
});

const DAY_MS = 24 * 60 * 60 * 1000;

test.each([
  ['Australia/Sydney'],
  ['Pacific/Auckland'],
  ['Australia/Lord_Howe'],
  ['Pacific/Apia'],
  ['America/Santiago'],
  ['America/Asuncion'],
  ['America/Havana'],
  ['Atlantic/Azores'],
  ['Africa/Cairo'],
  ['Asia/Tehran'],
  ['America/New_York'],
  ['Europe/Berlin'],
  ['Asia/Tokyo'],
])(
  'convertUTCTimestampToLocal keeps every UTC midnight on the same local date in %s',
  timeZone => {
    const failures = withTimeZone(timeZone, () => {
      const bad: string[] = [];
      for (
        let utc = Date.UTC(2020, 0, 1);
        utc <= Date.UTC(2026, 11, 31);
        utc += DAY_MS
      ) {
        const utcDate = new Date(utc);
        const year = utcDate.getUTCFullYear();
        const month = utcDate.getUTCMonth();
        const day = utcDate.getUTCDate();
        const local = new Date(convertUTCTimestampToLocal(utc));
        let ok =
          local.getFullYear() === year &&
          local.getMonth() === month &&
          local.getDate() === day;
        // Where local midnight exists the anchor must be exactly it; a DST
        // transition that skips midnight resolves forward into the same day.
        const midnight = new Date(year, month, day);
        if (midnight.getDate() === day && midnight.getHours() === 0) {
          ok = ok && local.getHours() === 0 && local.getMinutes() === 0;
        }
        if (!ok) {
          bad.push(`${utcDate.toISOString()} -> ${local.toString()}`);
        }
      }
      return bad;
    });
    expect(failures).toEqual([]);
  },
);

test('convertUTCTimestampToLocal anchors a DST-start day to local midnight', () => {
  withTimeZone('Australia/Sydney', () => {
    // 2023-10-01 is the local DST-start day in Sydney.
    const oct1 = new Date(convertUTCTimestampToLocal(Date.UTC(2023, 9, 1)));
    expect([oct1.getFullYear(), oct1.getMonth(), oct1.getDate()]).toEqual([
      2023, 9, 1,
    ]);
    expect([oct1.getHours(), oct1.getMinutes()]).toEqual([0, 0]);

    // 2020-04-05 is the local DST-end day: the unshifted offset used to leave
    // the anchor at 01:00.
    const apr5 = new Date(convertUTCTimestampToLocal(Date.UTC(2020, 3, 5)));
    expect([apr5.getFullYear(), apr5.getMonth(), apr5.getDate()]).toEqual([
      2020, 3, 5,
    ]);
    expect([apr5.getHours(), apr5.getMinutes()]).toEqual([0, 0]);
  });
});

test('withTimeZone throws for an unknown zone and restores the previous one', () => {
  const before = new Intl.DateTimeFormat().resolvedOptions().timeZone;
  expect(() => withTimeZone('Australia/Sydny', () => 1)).toThrow(
    'did not take effect',
  );
  expect(new Intl.DateTimeFormat().resolvedOptions().timeZone).toBe(before);
  expect(withTimeZone('Asia/Tokyo', () => new Date(0).getHours())).toBe(9);
});

test('convertUTCTimestampToLocal resolves a skipped local midnight forward within the same day', () => {
  withTimeZone('America/Santiago', () => {
    // Clocks jump from 23:59 on Sep 7 to 01:00 on Sep 8, so 00:00 does not exist.
    const sep8 = new Date(convertUTCTimestampToLocal(Date.UTC(2024, 8, 8)));
    expect([sep8.getFullYear(), sep8.getMonth(), sep8.getDate()]).toEqual([
      2024, 8, 8,
    ]);
  });
});

test('convertUTCTimestampToLocal keeps the UTC time of day', () => {
  withTimeZone('Australia/Sydney', () => {
    const local = new Date(
      convertUTCTimestampToLocal(Date.UTC(2024, 0, 15, 13, 45)),
    );
    expect([local.getDate(), local.getHours(), local.getMinutes()]).toEqual([
      15, 13, 45,
    ]);
  });
});

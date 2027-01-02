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
  formatUtcOffset,
  getTimeZoneOffset,
  getWallTimeOffsets,
} from '@superset-ui/core';

const HOUR = 60 * 60 * 1000;
const NEW_YORK = 'America/New_York';

test.each([
  ['2026-11-01T05:59:59Z', NEW_YORK, '-04:00'],
  ['2026-11-01T06:00:00Z', NEW_YORK, '-05:00'],
  ['2026-07-04T00:00:00.250Z', 'Asia/Kolkata', '+05:30'],
  ['2026-07-04T00:00:00Z', 'UTC', '+00:00'],
])('at %s the offset of %s is %s', (instant, timezone, expected) => {
  expect(
    formatUtcOffset(getTimeZoneOffset(Date.parse(instant), timezone)),
  ).toBe(expected);
});

test.each([
  ['2026-11-01T00:30:00Z', [-4]],
  // The earlier instant comes first.
  ['2026-11-01T01:30:00Z', [-4, -5]],
  ['2026-11-01T02:00:00Z', [-5]],
  // Clocks skip this time.
  ['2026-03-08T02:30:00Z', [-5]],
])('the wall clock time %s has the offsets %j', (wall, hours) => {
  expect(getWallTimeOffsets(Date.parse(wall), NEW_YORK)).toEqual(
    hours.map(value => value * HOUR),
  );
});

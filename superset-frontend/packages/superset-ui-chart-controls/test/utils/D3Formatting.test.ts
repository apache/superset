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
import { getTimeFormatter, LOCAL_PREFIX } from '@superset-ui/core';
import { D3_TIME_FORMAT_OPTIONS, DEFAULT_TIME_FORMAT } from '../../src';

const formats = D3_TIME_FORMAT_OPTIONS.map(([format]) => format);
const localFormats = formats.filter(format => format.startsWith(LOCAL_PREFIX));

test('keeps adaptive formatting as the default time format', () => {
  expect(DEFAULT_TIME_FORMAT).toBe('smart_date');
  expect(formats[0]).toBe('smart_date');
});

test('offers a local version of every format with a time of day, and of no other', () => {
  const withTimeOfDay = formats.filter(
    format => format.includes('%H') && !format.startsWith(LOCAL_PREFIX),
  );
  expect(localFormats).toEqual(
    withTimeOfDay.map(format => `${LOCAL_PREFIX}${format}`),
  );
});

// Jest runs in New York time.
test.each([
  ['local!%Y-%m-%d %H:%M:%S', '2019-01-13 20:32:10'],
  ['local!%d-%m-%Y %H:%M:%S', '13-01-2019 20:32:10'],
  ['local!%H:%M:%S', '20:32:10'],
])('offers %s, which shows local time', (format, expected) => {
  const label = D3_TIME_FORMAT_OPTIONS.find(([value]) => value === format)?.[1];
  expect(label).toBe(`${format.replace(LOCAL_PREFIX, '')} (local time)`);
  expect(getTimeFormatter(format)(new Date('2019-01-14T01:32:10Z'))).toBe(
    expected,
  );
});

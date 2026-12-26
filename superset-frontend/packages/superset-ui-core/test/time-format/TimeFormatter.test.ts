/*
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

import { TimeFormatter, PREVIEW_TIME } from '@superset-ui/core';

test('TimeFormatter new TimeFormatter(config) requires config.id', () => {
  expect(
    () =>
      // @ts-expect-error -- intentionally pass invalid input
      new TimeFormatter({
        formatFunc: () => 'test',
      }),
  ).toThrow();
});
test('TimeFormatter new TimeFormatter(config) requires config.formatFunc', () => {
  expect(
    () =>
      // @ts-expect-error -- intentionally pass invalid input
      new TimeFormatter({
        id: 'my_format',
      }),
  ).toThrow();
});

const formatter = new TimeFormatter({
  id: 'year_only',
  formatFunc: (value: Date) => `${value.getFullYear()}`,
});
test('TimeFormatter formatter is also a format function itself returns formatted value', () => {
  expect(formatter(PREVIEW_TIME)).toEqual('2017');
});
test('TimeFormatter formatter is also a format function itself formatter(value) is the same with formatter.format(value)', () => {
  const value = PREVIEW_TIME;
  expect(formatter(value)).toEqual(formatter.format(value));
});

const yearFormatter = new TimeFormatter({
  id: 'year_only',
  formatFunc: value => `${value.getFullYear()}`,
});
test('TimeFormatter .format(value) handles null', () => {
  expect(yearFormatter.format(null)).toEqual('null');
});
test('TimeFormatter .format(value) handles undefined', () => {
  expect(yearFormatter.format(undefined)).toEqual('undefined');
});
test('TimeFormatter .format(value) handles number, treating it as a timestamp', () => {
  expect(yearFormatter.format(PREVIEW_TIME.getTime())).toEqual('2017');
});
test('TimeFormatter .format(value) handles numeric string, treating it as a timestamp', () => {
  // PivotData.processRecord coerces values with String(), turning numeric
  // timestamps into strings.
  const timestamp = PREVIEW_TIME.getTime().toString();
  expect(yearFormatter.format(timestamp as unknown as number | Date)).toEqual(
    '2017',
  );
});
test('TimeFormatter .format(value) handles ISO-8601 string without misinterpreting it as a number', () => {
  expect(
    yearFormatter.format(
      '2017-02-14T11:22:33.000Z' as unknown as number | Date,
    ),
  ).toEqual('2017');
});
test('TimeFormatter .format(value) otherwise returns formatted value', () => {
  expect(yearFormatter.format(PREVIEW_TIME)).toEqual('2017');
});

const previewFormatter = new TimeFormatter({
  id: 'year_only',
  formatFunc: value => `${value.getFullYear()}`,
});
test('TimeFormatter .preview(value) returns string comparing value before and after formatting', () => {
  const time = new Date(Date.UTC(2018, 10, 21, 22, 11, 44));
  expect(previewFormatter.preview(time)).toEqual(
    'Wed, 21 Nov 2018 22:11:44 GMT => 2018',
  );
});
test('TimeFormatter .preview(value) uses the default preview value if not specified', () => {
  expect(previewFormatter.preview()).toEqual(
    'Tue, 14 Feb 2017 11:22:33 GMT => 2017',
  );
});

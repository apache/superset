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

import { NumberFormatter } from '@superset-ui/core';

test('NumberFormatter new NumberFormatter(config) requires config.id', () => {
  expect(
    () =>
      // @ts-expect-error
      new NumberFormatter({
        formatFunc: () => '',
      }),
  ).toThrow();
});
test('NumberFormatter new NumberFormatter(config) requires config.formatFunc', () => {
  expect(
    () =>
      // @ts-expect-error
      new NumberFormatter({
        id: 'my_format',
      }),
  ).toThrow();
});

const formatter = new NumberFormatter({
  id: 'fixed_3',
  formatFunc: value => value.toFixed(3),
});
test('NumberFormatter formatter is also a format function itself returns formatted value', () => {
  expect(formatter(12345.67)).toEqual('12345.670');
});
test('NumberFormatter formatter is also a format function itself formatter(value) is the same with formatter.format(value)', () => {
  const value = 12345.67;
  expect(formatter(value)).toEqual(formatter.format(value));
});

const fixed3Formatter = new NumberFormatter({
  id: 'fixed_3',
  formatFunc: value => value.toFixed(3),
});
test('NumberFormatter .format(value) handles null', () => {
  expect(fixed3Formatter.format(null)).toEqual('null');
});
test('NumberFormatter .format(value) handles undefined', () => {
  expect(fixed3Formatter.format(undefined)).toEqual('undefined');
});
test('NumberFormatter .format(value) handles NaN', () => {
  expect(fixed3Formatter.format(NaN)).toEqual('NaN');
});
test('NumberFormatter .format(value) handles positive and negative infinity', () => {
  expect(fixed3Formatter.format(Number.POSITIVE_INFINITY)).toEqual('∞');
  expect(fixed3Formatter.format(Number.NEGATIVE_INFINITY)).toEqual('-∞');
});
test('NumberFormatter .format(value) otherwise returns formatted value', () => {
  expect(fixed3Formatter.format(12345.67)).toEqual('12345.670');
});

const previewFormatter = new NumberFormatter({
  id: 'fixed_2',
  formatFunc: value => value.toFixed(2),
});
test('NumberFormatter .preview(value) returns string comparing value before and after formatting', () => {
  expect(previewFormatter.preview(100)).toEqual('100 => 100.00');
});
test('NumberFormatter .preview(value) uses the default preview value if not specified', () => {
  expect(previewFormatter.preview()).toEqual('12345.432 => 12345.43');
});

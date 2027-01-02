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
import { getDisplayColumn } from './displayColumn';
import { SelectFilterOperatorType } from './types';

test('returns the display column of an exact match filter', () => {
  expect(getDisplayColumn({ groupby: ['id'], displayColumn: 'name' })).toEqual(
    'name',
  );
  expect(
    getDisplayColumn({
      groupby: 'id',
      displayColumn: 'name',
      operatorType: SelectFilterOperatorType.Exact,
    }),
  ).toEqual('name');
  // A filter saved before the match type existed has none.
  expect(
    getDisplayColumn({
      groupby: ['id'],
      displayColumn: 'name',
      operatorType: null,
    }),
  ).toEqual('name');
});

test.each([undefined, null, '', ['name'], 5])(
  'returns nothing when the setting is %p',
  displayColumn => {
    expect(
      getDisplayColumn({ groupby: ['id'], displayColumn }),
    ).toBeUndefined();
  },
);

test.each([
  SelectFilterOperatorType.Contains,
  SelectFilterOperatorType.StartsWith,
  SelectFilterOperatorType.EndsWith,
])('returns nothing for the text match %s', operatorType => {
  expect(
    getDisplayColumn({ groupby: ['id'], displayColumn: 'name', operatorType }),
  ).toBeUndefined();
});

test('returns nothing when it names the filter column, or there is none', () => {
  expect(
    getDisplayColumn({ groupby: ['name'], displayColumn: 'name' }),
  ).toBeUndefined();
  expect(getDisplayColumn({ displayColumn: 'name' })).toBeUndefined();
  expect(
    getDisplayColumn({ groupby: [], displayColumn: 'name' }),
  ).toBeUndefined();
});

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
  getStaleDefaultMessage,
  getStaleDefaultValues,
} from './hiddenFilterUtils';

const data = [{ city: 'Paris' }, { city: 'Rome' }];
const base = {
  filterType: 'filter_select',
  data,
  column: 'city',
  rowLimit: 1000,
};

test('reports default values that are not among the options', () => {
  expect(
    getStaleDefaultValues({ ...base, defaultValue: ['Paris', 'Oslo'] }),
  ).toEqual(['Oslo']);
  expect(
    getStaleDefaultValues({ ...base, defaultValue: ['Oslo', 'Rome', 'Bern'] }),
  ).toEqual(['Oslo', 'Bern']);
});

test('reports nothing when every default is an option or there is no default', () => {
  expect(getStaleDefaultValues({ ...base, defaultValue: ['Rome'] })).toEqual(
    [],
  );
  expect(getStaleDefaultValues({ ...base, defaultValue: [] })).toEqual([]);
  expect(getStaleDefaultValues({ ...base, defaultValue: undefined })).toEqual(
    [],
  );
  expect(getStaleDefaultValues({ ...base, defaultValue: null })).toEqual([]);
});

test('treats a default with no options at all as stale', () => {
  expect(
    getStaleDefaultValues({ ...base, data: [], defaultValue: ['Paris'] }),
  ).toEqual(['Paris']);
});

test('formats a missing NULL default', () => {
  expect(getStaleDefaultValues({ ...base, defaultValue: [null] })).toEqual([
    'NULL',
  ]);
});

test('skips filters where absence proves nothing', () => {
  const defaultValue = ['Oslo'];
  expect(
    getStaleDefaultValues({
      ...base,
      filterType: 'filter_range',
      defaultValue,
    }),
  ).toEqual([]);
  expect(
    getStaleDefaultValues({ ...base, filterType: 'filter_time', defaultValue }),
  ).toEqual([]);
  expect(getStaleDefaultValues({ ...base, rowLimit: 2, defaultValue })).toEqual(
    [],
  );
  expect(
    getStaleDefaultValues({
      ...base,
      operatorType: 'ilike_contains',
      defaultValue,
    }),
  ).toEqual([]);
  expect(
    getStaleDefaultValues({ ...base, hasParentFilters: true, defaultValue }),
  ).toEqual([]);
  expect(
    getStaleDefaultValues({ ...base, defaultToFirstItem: true, defaultValue }),
  ).toEqual([]);
  expect(
    getStaleDefaultValues({ ...base, data: undefined, defaultValue }),
  ).toEqual([]);
});

test('the message names the missing values and the consequence', () => {
  expect(getStaleDefaultMessage(['Oslo', 'Bern'])).toBe(
    'The default value ‘Oslo, Bern’ is no longer in the data. Viewers see no results on charts this filter applies to. Update the default value or show the filter.',
  );
});

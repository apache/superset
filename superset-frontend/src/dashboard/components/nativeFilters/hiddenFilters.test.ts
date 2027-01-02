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
import { NativeFilterType } from '@superset-ui/core';
import { getHiddenFilterHelpText, isFilterHidden } from './hiddenFilters';
import { hasHiddenStatusChange } from './hiddenFilterUtils';

afterEach(() => {
  window.featureFlags = {};
});

test('a hidden filter is hidden only while the flag is on', () => {
  const filter = { type: NativeFilterType.NativeFilter, hidden: true };
  window.featureFlags = { HIDDEN_NATIVE_FILTERS: true };
  expect(isFilterHidden(filter)).toBe(true);
  window.featureFlags = { HIDDEN_NATIVE_FILTERS: false };
  expect(isFilterHidden(filter)).toBe(false);
});

test('dividers and filters without the setting are never hidden', () => {
  window.featureFlags = { HIDDEN_NATIVE_FILTERS: true };
  expect(isFilterHidden({ type: NativeFilterType.Divider, hidden: true })).toBe(
    false,
  );
  expect(isFilterHidden({ type: NativeFilterType.NativeFilter })).toBe(false);
});

test('the help text says hiding is not a security control', () => {
  expect(getHiddenFilterHelpText()).toBe(
    "Viewers won't see this filter in the filter bar or be able to change it. It still applies to charts, and it appears in a chart's query (View query, SQL Lab). This isn't a security control; use row-level security to restrict data.",
  );
});

test('a save that hides or shows a filter is a hidden status change', () => {
  window.featureFlags = { HIDDEN_NATIVE_FILTERS: true };
  const type = NativeFilterType.NativeFilter;
  const stored = { a: { id: 'a', type, hidden: true }, b: { id: 'b', type } };
  expect(hasHiddenStatusChange([{ id: 'b', type, hidden: true }], stored)).toBe(
    true,
  );
  expect(hasHiddenStatusChange([{ id: 'a', type }], stored)).toBe(true);
  expect(hasHiddenStatusChange([{ id: 'a', type, hidden: true }], stored)).toBe(
    false,
  );
  expect(hasHiddenStatusChange([{ id: 'c', type, hidden: true }], stored)).toBe(
    true,
  );
  window.featureFlags = { HIDDEN_NATIVE_FILTERS: false };
  expect(hasHiddenStatusChange([{ id: 'b', type, hidden: true }], stored)).toBe(
    false,
  );
});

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
import rison from 'rison';
import { setViewerLockedFilterIds } from 'src/dashboard/components/nativeFilters/hiddenFilterUtils';
import extractUrlParams from './extractUrlParams';

const maskFor = (id: string, value: string) => ({
  id,
  filterState: { value: [value] },
  extraFormData: { filters: [{ col: 'country', op: 'IN', val: [value] }] },
});

const openWithLink = (masks: Record<string, unknown>) =>
  window.history.replaceState(
    {},
    '',
    `/superset/dashboard/1/?native_filters=${encodeURIComponent(
      rison.encode(masks),
    )}&other=keep`,
  );

afterEach(() => {
  setViewerLockedFilterIds(new Set());
  window.history.replaceState({}, '', '/');
});

test('a viewer-locked filter is removed from the forwarded native_filters value', () => {
  openWithLink({
    hidden: maskFor('hidden', 'Canada'),
    shown: maskFor('shown', 'Peru'),
  });
  setViewerLockedFilterIds(new Set(['hidden']));
  const params = extractUrlParams('regular');
  expect(Object.keys(rison.decode(params.native_filters as string))).toEqual([
    'shown',
  ]);
  expect(params.native_filters).not.toContain('Canada');
  expect(params.other).toBe('keep');
});

test('the parameter is dropped when only locked filters were in it', () => {
  openWithLink({ hidden: maskFor('hidden', 'Canada') });
  setViewerLockedFilterIds(new Set(['hidden']));
  expect(extractUrlParams('regular')).toEqual({ other: 'keep' });
});

test('nothing changes when no filter is locked', () => {
  openWithLink({ hidden: maskFor('hidden', 'Canada') });
  expect(extractUrlParams('regular').native_filters).toContain('Canada');
});

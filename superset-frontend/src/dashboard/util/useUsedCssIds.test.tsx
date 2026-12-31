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
import { renderHook } from '@testing-library/react';
import { createWrapper } from 'spec/helpers/testing-library';
import { useGetUsedCssIds, type EditedFilterHooks } from './useUsedCssIds';

const getUsedCssIds = (ownId: string, editedFilters?: EditedFilterHooks) => {
  const { result } = renderHook(() => useGetUsedCssIds(ownId), {
    wrapper: createWrapper({
      useRedux: true,
      initialState: {
        dashboardLayout: {
          past: [],
          present: { 'TAB-1': { id: 'TAB-1', meta: { cssId: 'sales extra' } } },
          future: [],
        },
        dashboardInfo: {
          metadata: {
            native_filter_configuration: [
              { id: 'NATIVE_FILTER-1', cssId: 'country' },
              { id: 'NATIVE_FILTER-2', cssId: 'brand' },
            ],
          },
        },
      },
    }),
  });
  return result.current(editedFilters);
};

test('lists the IDs as rendered, without those of the item itself', () => {
  expect(getUsedCssIds('NATIVE_FILTER-1')).toEqual(['TAB-1', 'sales', 'brand']);
});

test('uses unsaved filter edits instead of the saved configuration', () => {
  expect(
    getUsedCssIds('NATIVE_FILTER-1', {
      'NATIVE_FILTER-1': { cssId: 'own' },
      'NATIVE_FILTER-2': null,
      'NATIVE_FILTER-new': { cssId: 'region' },
    }),
  ).toEqual(['TAB-1', 'sales', 'region']);
});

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
import { TAB_TYPE, ROW_TYPE } from 'src/dashboard/util/componentTypes';
import type { DashboardLayout } from 'src/dashboard/types';
import resolveRequestedActiveTabs from './resolveRequestedActiveTabs';

const layout = {
  TAB_A: { id: 'TAB_A', type: TAB_TYPE },
  TAB_B: { id: 'TAB_B', type: TAB_TYPE },
  ROW_1: { id: 'ROW_1', type: ROW_TYPE },
} as unknown as DashboardLayout;

test('keeps the requested tabs that exist in the layout', () => {
  expect(resolveRequestedActiveTabs(layout, 'TAB_A,TAB_B')).toEqual([
    'TAB_A',
    'TAB_B',
  ]);
});

test('drops unknown IDs and components that are not tabs', () => {
  expect(resolveRequestedActiveTabs(layout, 'TAB_A,GONE,ROW_1')).toEqual([
    'TAB_A',
  ]);
});

test('returns an empty list for a missing or blank param', () => {
  expect(resolveRequestedActiveTabs(layout, null)).toEqual([]);
  expect(resolveRequestedActiveTabs(layout, ' , ')).toEqual([]);
});

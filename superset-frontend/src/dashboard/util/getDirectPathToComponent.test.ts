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
import getDirectPathToComponent from './getDirectPathToComponent';
import type { DashboardLayout } from '../types';

const layout = {
  ROOT_ID: { id: 'ROOT_ID', parents: [] },
  'TAB-1': { id: 'TAB-1', parents: ['ROOT_ID', 'TABS-1'] },
} as unknown as DashboardLayout;

test('returns the parents followed by the component id', () => {
  expect(getDirectPathToComponent(layout, 'TAB-1')).toEqual([
    'ROOT_ID',
    'TABS-1',
    'TAB-1',
  ]);
});

test('returns just the id for a component without parents', () => {
  expect(getDirectPathToComponent(layout, 'ROOT_ID')).toEqual(['ROOT_ID']);
});

test('returns null for an empty or unknown id', () => {
  expect(getDirectPathToComponent(layout, '')).toBeNull();
  expect(getDirectPathToComponent(layout, 'missing')).toBeNull();
});

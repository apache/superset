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
import getFilterScopeNodesTree from './getFilterScopeNodesTree';
import { DASHBOARD_ROOT_ID } from './constants';
import {
  CHART_TYPE,
  DASHBOARD_ROOT_TYPE,
  ROW_TYPE,
  TAB_TYPE,
} from './componentTypes';
import type { DashboardComponentMap } from '../types';

const buildComponents = (rowChildren: string[]): DashboardComponentMap =>
  ({
    [DASHBOARD_ROOT_ID]: {
      id: DASHBOARD_ROOT_ID,
      type: DASHBOARD_ROOT_TYPE,
      children: ['TAB-1'],
      meta: {},
    },
    'TAB-1': {
      id: 'TAB-1',
      type: TAB_TYPE,
      children: ['ROW-1'],
      meta: { text: 'Tab 1' },
    },
    'ROW-1': { id: 'ROW-1', type: ROW_TYPE, children: rowChildren, meta: {} },
    'CHART-1': {
      id: 'CHART-1',
      type: CHART_TYPE,
      children: [],
      meta: { chartId: 101, sliceName: 'Chart 1' },
    },
  }) as unknown as DashboardComponentMap;

const chartIdsUnderTab = (components: DashboardComponentMap) => {
  const [root] = getFilterScopeNodesTree({ components });
  const [tab] = root.children;
  return tab.children.map(node => node.value);
};

test('builds the scope tree from nested children', () => {
  expect(chartIdsUnderTab(buildComponents(['CHART-1']))).toEqual([101]);
});

test('stops at a child that points back to an ancestor', () => {
  expect(chartIdsUnderTab(buildComponents(['CHART-1', 'TAB-1']))).toEqual([
    101,
  ]);
});

test('skips a child id missing from the layout', () => {
  expect(chartIdsUnderTab(buildComponents(['CHART-1', 'MISSING']))).toEqual([
    101,
  ]);
});

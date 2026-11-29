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
import getChartIdsFromComponent from './getChartIdsFromComponent';
import { CHART_TYPE, ROW_TYPE, TAB_TYPE } from './componentTypes';
import type { DashboardLayout } from '../types';

const buildLayout = (rowChildren: string[]): DashboardLayout =>
  ({
    'TAB-1': { id: 'TAB-1', type: TAB_TYPE, children: ['ROW-1'], meta: {} },
    'ROW-1': { id: 'ROW-1', type: ROW_TYPE, children: rowChildren, meta: {} },
    'CHART-1': {
      id: 'CHART-1',
      type: CHART_TYPE,
      children: [],
      meta: { chartId: 101 },
    },
    'CHART-2': {
      id: 'CHART-2',
      type: CHART_TYPE,
      children: [],
      meta: { chartId: 102 },
    },
  }) as unknown as DashboardLayout;

test('collects chart ids from nested children', () => {
  expect(
    getChartIdsFromComponent('TAB-1', buildLayout(['CHART-1', 'CHART-2'])),
  ).toEqual([101, 102]);
});

test('stops at a child that points back to an ancestor', () => {
  expect(
    getChartIdsFromComponent('TAB-1', buildLayout(['CHART-1', 'TAB-1'])),
  ).toEqual([101]);
});

test('counts a chart listed twice only once', () => {
  expect(
    getChartIdsFromComponent('TAB-1', buildLayout(['CHART-1', 'CHART-1'])),
  ).toEqual([101]);
});

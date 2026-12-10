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
  CHILD_GRID_MIN_HEIGHT,
  CHILD_GRID_RESERVE,
  childGridHeightCap,
  ESTIMATED_LINE_HEIGHT,
  estimateAreaHeight,
  estimateExpandedHeight,
} from './TreeTableContext';
import { ChildrenEntry, TreeLevel } from './types';

const level = (key: string, parent?: string): TreeLevel => ({
  key,
  name: key,
  id_column: `${key}_id`,
  ...(parent && { parent_column: `${parent}_id` }),
  columns: [],
  detail_fields: [],
});

const levels = [level('session'), level('step', 'session')];

const loaded = (count: number): ChildrenEntry => ({
  status: 'loaded',
  rows: Array.from({ length: count }, (_, index) => ({
    step_id: `S1-${index}`,
  })),
  total: count,
  colnames: ['step_id'],
  coltypes: [],
});

test('deeper child tables get a lower cap, never below the minimum', () => {
  expect(childGridHeightCap(undefined, 1)).toBeUndefined();
  expect(childGridHeightCap(1000, 1)).toBe(1000);
  expect(childGridHeightCap(1000, 2)).toBe(1000 - CHILD_GRID_RESERVE);
  expect(childGridHeightCap(100, 1)).toBe(CHILD_GRID_MIN_HEIGHT);
});

test('an open area estimate grows with its rows up to the child table cap', () => {
  expect(estimateExpandedHeight(0, true, loaded(5))).toBe(
    ESTIMATED_LINE_HEIGHT * 7,
  );
  expect(estimateExpandedHeight(0, true, loaded(5), 1000)).toBe(
    ESTIMATED_LINE_HEIGHT * 7,
  );
  expect(estimateExpandedHeight(0, true, loaded(800))).toBe(
    ESTIMATED_LINE_HEIGHT * 802,
  );
  expect(estimateExpandedHeight(0, true, loaded(800), 300)).toBe(
    300 + ESTIMATED_LINE_HEIGHT,
  );
});

test('a capped child table holds its open rows inside its own scroll area', () => {
  const entries = new Map([
    ['["S1"]', loaded(800)],
    ['["S1","S1-0"]', loaded(3)],
  ]);
  const deep = [...levels, level('event', 'step')];
  const childExpanded = new Set(['["S1","S1-0"]']);
  expect(
    estimateAreaHeight(['S1'], {
      levels: deep,
      entries,
      childExpanded,
      childGridMaxHeight: 300,
    }),
  ).toBe(300 + ESTIMATED_LINE_HEIGHT);
  expect(
    estimateAreaHeight(['S1'], { levels: deep, entries, childExpanded }),
  ).toBe(ESTIMATED_LINE_HEIGHT * (802 + 5));
});

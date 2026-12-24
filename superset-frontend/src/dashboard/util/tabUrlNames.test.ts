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
import fs from 'fs';
import path from 'path';
import {
  buildActiveTabsParam,
  fillTabUrlNames,
  getActiveLeafTabs,
  getTabUrlNameError,
  getTabUrlNames,
  getTabUrlPath,
  preserveTabUrlNamesOnMove,
  resolveActiveTabs,
  setReadableSearchParam,
  slugifyTabTitle,
  slugifyTitle,
  type TabLayout,
  withTabUrlName,
} from './tabUrlNames';

const tab = (text: string, children: string[] = [], meta = {}) => ({
  type: 'TAB',
  children,
  meta: { text, ...meta },
});

// ROOT
// └─ TABS-top: Regions | Sales Overview | Sales overview
//    Regions └─ TABS-nested: EMEA | Americas
//    Sales Overview └─ TABS-sales: EMEA
const makeLayout = (): TabLayout => ({
  ROOT_ID: { type: 'ROOT', children: ['TABS-top'] },
  'TABS-top': {
    type: 'TABS',
    children: ['TAB-regions', 'TAB-sales', 'TAB-sales-dup'],
  },
  'TAB-regions': tab('Regions', ['TABS-nested']),
  'TABS-nested': { type: 'TABS', children: ['TAB-emea', 'TAB-americas'] },
  'TAB-emea': tab('EMEA'),
  'TAB-americas': tab('Amériques'),
  'TAB-sales': tab('Sales Overview', ['TABS-sales']),
  'TABS-sales': { type: 'TABS', children: ['TAB-sales-emea'] },
  'TAB-sales-emea': tab('EMEA'),
  'TAB-sales-dup': tab('Sales overview'),
});

test('slugifies titles to lowercase ASCII words joined by hyphens', () => {
  expect(slugifyTitle('  Sales Overview (Q3) ')).toBe('sales-overview-q3');
  expect(slugifyTitle('Amériques')).toBe('ameriques');
  expect(slugifyTitle('📈')).toBe('');
  expect(slugifyTabTitle('📈')).toBe('tab');
  expect(slugifyTabTitle(undefined)).toBe('tab');
  expect(slugifyTitle(`${'a'.repeat(63)} b`)).toBe('a'.repeat(63));
});

test('derives unique URL names per enclosing tab', () => {
  const names = getTabUrlNames(makeLayout());
  expect(names).toEqual({
    'TAB-regions': 'regions',
    'TAB-emea': 'emea',
    'TAB-americas': 'ameriques',
    'TAB-sales': 'sales-overview',
    'TAB-sales-emea': 'emea',
    'TAB-sales-dup': 'sales-overview-2',
  });
});

test('stored URL names win over derived ones and survive a rename', () => {
  const layout = makeLayout();
  layout['TAB-sales-dup']!.meta = {
    text: 'Renamed',
    urlName: 'sales-overview',
  };
  const names = getTabUrlNames(layout);
  expect(names['TAB-sales-dup']).toBe('sales-overview');
  expect(names['TAB-sales']).toBe('sales-overview-2');
});

test('builds nested paths for the tabs on screen only', () => {
  const layout = makeLayout();
  expect(getTabUrlPath(layout, 'TAB-sales-emea')).toBe('sales-overview/emea');
  // TAB-sales-emea is active but its parent is not, so it is off screen
  const activeTabs = ['TAB-regions', 'TAB-americas', 'TAB-sales-emea'];
  expect(getActiveLeafTabs(layout, activeTabs)).toEqual(['TAB-americas']);
  expect(buildActiveTabsParam(layout, activeTabs)).toBe('regions/ameriques');
  expect(buildActiveTabsParam(layout, [])).toBeNull();
});

test('resolves URL name paths, tab IDs and previous names', () => {
  const layout = makeLayout();
  layout['TAB-emea']!.meta = {
    text: 'EMEA',
    urlName: 'europe',
    previousUrlNames: ['emea'],
  };
  expect(
    resolveActiveTabs(layout, ['regions/europe', 'TAB-sales-dup']),
  ).toEqual({
    tabIds: ['TAB-regions', 'TAB-emea', 'TAB-sales-dup'],
    unresolved: [],
  });
  expect(resolveActiveTabs(layout, ['Regions/EMEA']).tabIds).toEqual([
    'TAB-regions',
    'TAB-emea',
  ]);
});

test('keeps the resolved part of a path whose tab no longer exists', () => {
  expect(
    resolveActiveTabs(makeLayout(), ['regions/apac', 'TAB-gone', 'emea']),
  ).toEqual({
    tabIds: ['TAB-regions'],
    unresolved: ['regions/apac', 'TAB-gone', 'emea'],
  });
});

test('validates a URL name an editor types', () => {
  const layout = makeLayout();
  expect(getTabUrlNameError(layout, 'TAB-emea', 'Not valid')).toBe('format');
  expect(getTabUrlNameError(layout, 'TAB-emea', 'ameriques')).toBe('taken');
  // the same name under another enclosing tab is allowed
  expect(getTabUrlNameError(layout, 'TAB-emea', 'sales-overview')).toBeNull();
});

test('keeps the replaced URL name so old links keep working', () => {
  expect(
    withTabUrlName(
      { text: 'EMEA', previousUrlNames: ['europe'] },
      'emea',
      'europe',
    ),
  ).toEqual({ text: 'EMEA', urlName: 'europe', previousUrlNames: ['emea'] });
});

test('stores derived URL names in the layout', () => {
  const layout = makeLayout();
  fillTabUrlNames(layout);
  expect(layout['TAB-sales-dup']!.meta?.urlName).toBe('sales-overview-2');
  expect(layout['TAB-emea']!.meta?.text).toBe('EMEA');
});

test('writes active_tabs with readable separators', () => {
  expect(
    setReadableSearchParam(
      '?a=1&active_tabs=old',
      'active_tabs',
      'regions/emea,b',
    ),
  ).toBe('a=1&active_tabs=regions/emea,b');
  expect(
    setReadableSearchParam('?a=1&active_tabs=x', 'active_tabs', null),
  ).toBe('a=1');
});

test('reserves previous URL names against edits and new derived names', () => {
  const layout = makeLayout();
  layout['TAB-emea']!.meta = {
    text: 'EMEA',
    urlName: 'europe',
    previousUrlNames: ['emea'],
  };
  layout['TAB-americas']!.meta = { text: 'EMEA' };
  expect(getTabUrlNames(layout)['TAB-americas']).toBe('emea-2');
  expect(getTabUrlNameError(layout, 'TAB-americas', 'emea')).toBe('taken');
  expect(resolveActiveTabs(layout, ['regions/emea']).tabIds).toEqual([
    'TAB-regions',
    'TAB-emea',
  ]);
});

test('retains previous URL names after more than ten edits', () => {
  const previousUrlNames = Array.from({ length: 12 }, (_, i) => `old-${i}`);
  expect(
    withTabUrlName({ previousUrlNames }, 'before', 'after').previousUrlNames,
  ).toEqual(['before', ...previousUrlNames]);
});

test('keeps suffixed URL names within the length limit', () => {
  const layout = makeLayout();
  layout['TAB-sales']!.meta = { text: 'a'.repeat(64) };
  layout['TAB-sales-dup']!.meta = { text: 'a'.repeat(64) };
  const name = getTabUrlNames(layout)['TAB-sales-dup'];
  expect(name).toBe(`${'a'.repeat(62)}-2`);
  expect(getTabUrlNameError(layout, 'TAB-sales-dup', name)).toBeNull();
});

test('ignores non-string and empty legacy active-tab entries', () => {
  expect(
    resolveActiveTabs(makeLayout(), [
      null,
      undefined,
      42,
      {},
      [],
      '',
      '  ',
      'regions/emea',
    ] as unknown as string[]),
  ).toEqual({
    tabIds: ['TAB-regions', 'TAB-emea'],
    unresolved: [],
  });
});

test('a nested tab ID activates every enclosing tab', () => {
  const layout = makeLayout();
  const resolved = resolveActiveTabs(layout, ['TAB-emea']);
  expect(resolved.tabIds).toEqual(['TAB-regions', 'TAB-emea']);
  expect(getActiveLeafTabs(layout, resolved.tabIds)).toEqual(['TAB-emea']);
});

test('filling clashing stored names does not claim the owner history', () => {
  const layout = makeLayout();
  layout['TAB-sales']!.meta = { text: 'Sales', urlName: 'sales' };
  layout['TAB-sales-dup']!.meta = { text: 'Other', urlName: 'sales' };
  fillTabUrlNames(layout);
  expect(layout['TAB-sales']!.meta?.urlName).toBe('sales');
  expect(layout['TAB-sales-dup']!.meta?.urlName).toBe('sales-2');
  expect(layout['TAB-sales-dup']!.meta?.previousUrlNames ?? []).toEqual([]);
  const renamed = {
    ...layout,
    'TAB-sales': {
      ...layout['TAB-sales'],
      meta: {
        text: 'Sales',
        urlName: 'income',
        previousUrlNames: ['sales'],
      },
    },
    'TABS-top': {
      ...layout['TABS-top'],
      children: ['TAB-sales-dup', 'TAB-sales'],
    },
  };
  expect(resolveActiveTabs(renamed, ['sales']).tabIds).toEqual(['TAB-sales']);
});

test.each([
  ['TAB-sales', 'TAB-emea'],
  ['TAB-emea', 'TAB-sales'],
  ['sales-overview', 'TAB-emea'],
])('explicit selections beat stale nested ID ancestors: %j', (...entries) => {
  const layout = makeLayout();
  const resolved = resolveActiveTabs(layout, entries);
  expect(resolved.tabIds).not.toContain('TAB-regions');
  expect(resolved.tabIds).toContain('TAB-emea');
  expect(getActiveLeafTabs(layout, resolved.tabIds)).toEqual(['TAB-sales']);
});

test.each([2024, false, {}, []])(
  'non-string tab titles fall back to unique URL names: %p',
  title => {
    expect(slugifyTitle(title)).toBe('');
    expect(slugifyTabTitle(title)).toBe('tab');
    const layout = makeLayout();
    layout['TAB-regions']!.meta = { text: title };
    layout['TAB-sales']!.meta = { text: title };
    fillTabUrlNames(layout);
    expect(layout['TAB-regions']!.meta?.urlName).toBe('tab');
    expect(layout['TAB-sales']!.meta?.urlName).toBe('tab-2');
    expect(getTabUrlPath(layout, 'TAB-emea')).toBe('tab/emea');
  },
);

test('tabs inside a moved tab stay reserved against incoming tabs', () => {
  // TAB-A moves under TAB-B while TAB-in moves into TAB-A, ahead of its
  // resident child TAB-sales.
  const previous: TabLayout = {
    ROOT_ID: { type: 'ROOT', children: ['TABS-root'] },
    'TABS-root': { type: 'TABS', children: ['TAB-A', 'TAB-B'] },
    'TAB-A': tab('A', ['TABS-a']),
    'TABS-a': { type: 'TABS', children: ['TAB-sales'] },
    'TAB-sales': tab('Sales', [], { urlName: 'sales' }),
    'TAB-B': tab('B', ['TABS-b']),
    'TABS-b': { type: 'TABS', children: ['TAB-in'] },
    'TAB-in': tab('Revenue', [], { urlName: 'sales' }),
  };
  const next: TabLayout = {
    ...previous,
    'TABS-root': { type: 'TABS', children: ['TAB-B'] },
    'TABS-b': { type: 'TABS', children: ['TAB-A'] },
    'TABS-a': { type: 'TABS', children: ['TAB-in', 'TAB-sales'] },
  };
  preserveTabUrlNamesOnMove(next, previous);
  expect(getTabUrlNames(next)['TAB-sales']).toBe('sales');
  expect(getTabUrlNames(next)['TAB-in']).toBe('sales-2');
});

interface SharedLayoutCase {
  name: string;
  layout: TabLayout;
  urlNames: Record<string, string>;
  urlPaths: Record<string, string>;
  activeTabsCases: { activeTabs: string[]; param: string | null }[];
  resolveCases: { entries: string[]; tabIds: string[]; unresolved: string[] }[];
}

// The cases `tests/unit_tests/dashboards/test_tab_url_names.py` runs as well,
// so the server's copy of these rules cannot drift from this one. Read rather
// than imported: `tsconfig.json`'s `include` does not take `.json` files in.
const { slugCases, layoutCases } = JSON.parse(
  fs.readFileSync(path.join(__dirname, 'tabUrlNamesCases.json'), 'utf8'),
) as {
  slugCases: { title: unknown; urlName: string }[];
  layoutCases: SharedLayoutCase[];
};

test.each(slugCases)('shared case: slugifies $title', ({ title, urlName }) => {
  expect(slugifyTabTitle(title)).toBe(urlName);
});

test.each(layoutCases)('shared case: $name', testCase => {
  const { layout } = testCase;
  expect(getTabUrlNames(layout)).toEqual(testCase.urlNames);
  expect(
    Object.fromEntries(
      Object.keys(testCase.urlNames).map(id => [id, getTabUrlPath(layout, id)]),
    ),
  ).toEqual(testCase.urlPaths);
  testCase.activeTabsCases.forEach(({ activeTabs, param }) => {
    expect(buildActiveTabsParam(layout, activeTabs)).toBe(param);
  });
  testCase.resolveCases.forEach(({ entries, tabIds, unresolved }) => {
    expect(resolveActiveTabs(layout, entries)).toEqual({ tabIds, unresolved });
  });
});

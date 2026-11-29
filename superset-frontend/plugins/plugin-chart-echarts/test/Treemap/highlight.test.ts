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
import { ChartProps } from '@superset-ui/core';
import { Comparator } from '@superset-ui/chart-controls';
import { supersetTheme } from '@apache-superset/core/theme';
import { EchartsTreemapChartProps } from '../../src/Treemap/types';
import transformProps, {
  matchesHighlightCondition,
  parseHighlightThreshold,
} from '../../src/Treemap/transformProps';
import {
  HIGHLIGHT_BORDER_COLOR,
  HIGHLIGHT_BORDER_WIDTH,
} from '../../src/Treemap/colorUtils';
import { BORDER_WIDTH } from '../../src/Treemap/constants';

const data = [
  { sector: 'Tech', ticker: 'AAA', market_cap: 100, change_pct: 5 },
  { sector: 'Tech', ticker: 'BBB', market_cap: 50, change_pct: 3 },
  { sector: 'Bank', ticker: 'CCC', market_cap: 30, change_pct: 2.9 },
  { sector: 'Bank', ticker: 'DDD', market_cap: 20, change_pct: -4 },
];

const getProps = (
  formData: Record<string, unknown>,
  extra: Record<string, unknown> = {},
) =>
  new ChartProps({
    formData: {
      datasource: '3__table',
      metric: 'market_cap',
      groupby: ['sector', 'ticker'],
      secondary_metric: 'change_pct',
      ...formData,
    },
    width: 800,
    height: 600,
    queriesData: [{ data }],
    theme: supersetTheme,
    ...extra,
  }) as unknown as EchartsTreemapChartProps;

const getNodes = (result: ReturnType<typeof transformProps>) => {
  const [root] = (result.echartOptions.series as any[])[0].data;
  const leaves: Record<string, any> = {};
  const groups: Record<string, any> = {};
  root.children.forEach((group: any) => {
    groups[group.name] = group;
    group.children.forEach((leaf: any) => {
      leaves[leaf.name] = leaf;
    });
  });
  return { leaves, groups };
};

const highlightedNames = (result: ReturnType<typeof transformProps>) =>
  Object.values(getNodes(result).leaves)
    .filter(
      (leaf: any) =>
        leaf.itemStyle.borderColor === HIGHLIGHT_BORDER_COLOR &&
        leaf.itemStyle.borderWidth === HIGHLIGHT_BORDER_WIDTH,
    )
    .map((leaf: any) => leaf.name)
    .sort();

describe('Treemap highlight condition (highlight_condition)', () => {
  test('compares values with each operator, including equal values', () => {
    expect(matchesHighlightCondition(3, Comparator.GreaterOrEqual, 3)).toBe(
      true,
    );
    expect(matchesHighlightCondition(3, Comparator.GreaterThan, 3)).toBe(false);
    expect(matchesHighlightCondition(3, Comparator.LessOrEqual, 3)).toBe(true);
    expect(matchesHighlightCondition(3, Comparator.LessThan, 3)).toBe(false);
    expect(matchesHighlightCondition(3, Comparator.Equal, 3)).toBe(true);
    expect(matchesHighlightCondition(2.9, Comparator.GreaterOrEqual, 3)).toBe(
      false,
    );
    expect(
      matchesHighlightCondition(undefined, Comparator.GreaterOrEqual, 3),
    ).toBe(false);
    expect(matchesHighlightCondition(NaN, Comparator.GreaterOrEqual, 3)).toBe(
      false,
    );
  });

  test('parses the threshold', () => {
    expect(parseHighlightThreshold('3')).toBe(3);
    expect(parseHighlightThreshold(-1.5)).toBe(-1.5);
    expect(parseHighlightThreshold('')).toBeUndefined();
    expect(parseHighlightThreshold(null)).toBeUndefined();
    expect(parseHighlightThreshold('abc')).toBeUndefined();
  });

  test('draws a border only on leaves matching "color metric ≥ 3"', () => {
    const result = transformProps(
      getProps({
        highlight_condition: 'color',
        highlight_operator: '≥',
        highlight_threshold: '3',
      }),
    );
    // BBB is exactly 3 (included), CCC is 2.9 (not included)
    expect(highlightedNames(result)).toEqual(['AAA', 'BBB']);
    const { leaves, groups } = getNodes(result);
    expect(leaves.CCC.itemStyle.borderWidth).toBe(BORDER_WIDTH);
    expect(leaves.CCC.itemStyle.borderColor).toBe(supersetTheme.colorBgBase);
    // group cells are never highlighted
    expect(groups.Tech.itemStyle.borderColor).toBe(supersetTheme.colorBgBase);
  });

  test('uses the strict operator at the boundary', () => {
    const result = transformProps(
      getProps({
        highlight_condition: 'color',
        highlight_operator: '>',
        highlight_threshold: 3,
      }),
    );
    expect(highlightedNames(result)).toEqual(['AAA']);
  });

  test('can check the size metric', () => {
    const result = transformProps(
      getProps({
        highlight_condition: 'size',
        highlight_operator: '≥',
        highlight_threshold: 50,
      }),
    );
    expect(highlightedNames(result)).toEqual(['AAA', 'BBB']);
  });

  test('keeps every cell as before without a condition', () => {
    const before = getNodes(transformProps(getProps({})));
    const cases = [
      { highlight_condition: null, highlight_threshold: 3 },
      { highlight_condition: 'color', highlight_threshold: '' },
    ];
    cases.forEach(formData => {
      const after = getNodes(transformProps(getProps(formData)));
      expect(after).toEqual(before);
    });
  });

  test('does nothing without a color metric', () => {
    const formData = { secondary_metric: null };
    const before = getNodes(transformProps(getProps(formData)));
    const after = getNodes(
      transformProps(
        getProps({
          ...formData,
          highlight_condition: 'size',
          highlight_operator: '≥',
          highlight_threshold: 0,
        }),
      ),
    );
    expect(after).toEqual(before);
  });

  test('keeps the cross-filter style of cells that are not selected', () => {
    const result = transformProps(
      getProps(
        {
          highlight_condition: 'color',
          highlight_operator: '≥',
          highlight_threshold: 3,
        },
        { filterState: { selectedValues: ['Tech,AAA'] } },
      ),
    );
    const { leaves } = getNodes(result);
    // selected and matching: highlighted
    expect(leaves.AAA.itemStyle.borderColor).toBe(HIGHLIGHT_BORDER_COLOR);
    // not selected: the usual dimmed style wins
    expect(leaves.BBB.itemStyle.borderColor).toBe(supersetTheme.colorBgBase);
    expect(leaves.BBB.itemStyle.colorAlpha).toBeDefined();
  });
});

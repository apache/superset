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
  buildQueryContext,
  ChartProps,
  QueryFormData,
  QueryFormOrderBy,
} from '@superset-ui/core';
import { supersetTheme } from '@apache-superset/core/theme';
import buildQuery from '../../src/Treemap/buildQuery';
import transformProps, {
  getPercentChange,
} from '../../src/Treemap/transformProps';
import {
  EchartsTreemapChartProps,
  EchartsTreemapColorConvention,
} from '../../src/Treemap/types';
import { NEUTRAL_COLOR, getDivergingColor } from '../../src/Treemap/colorUtils';
import { applyOrderBy, buildColumnsOrderBy } from '../../src/utils/orderby';

/** buildQuery of the treemap before the time comparison was added. */
const previousBuildQuery = (formData: QueryFormData) => {
  const { metric, groupby = [] } = formData;
  const orderby: QueryFormOrderBy[] = [];
  if (formData.sort_by_metric && metric) {
    orderby.push([metric, false]);
  }
  orderby.push(...buildColumnsOrderBy(groupby));
  return buildQueryContext(formData, baseQueryObject => [
    { ...baseQueryObject, ...applyOrderBy(orderby, formData.row_limit) },
  ]);
};

describe('Treemap buildQuery with time comparison (time_compare)', () => {
  const formData = {
    datasource: '5__table',
    viz_type: 'treemap_v2',
    metric: 'market_cap',
    secondary_metric: 'close',
    groupby: ['sector', 'ticker'],
    sort_by_metric: true,
    row_limit: 100,
    adhoc_filters: [
      {
        expressionType: 'SIMPLE',
        clause: 'WHERE',
        subject: 'trade_date',
        operator: 'TEMPORAL_RANGE',
        comparator: '2026-11-27 : 2026-11-28',
      },
    ],
  } as unknown as QueryFormData;

  test('builds exactly the same query without time_compare', () => {
    expect(buildQuery(formData)).toEqual(previousBuildQuery(formData));
    const nullCompare = { ...formData, time_compare: null };
    expect(buildQuery(nullCompare)).toEqual(previousBuildQuery(nullCompare));
    const [query] = buildQuery(formData).queries;
    expect(query).not.toHaveProperty('time_offsets');
  });

  test('builds the same query when there is no color metric', () => {
    const noColor = {
      ...formData,
      secondary_metric: null,
      time_compare: '1 day ago',
    };
    expect(buildQuery(noColor)).toEqual(previousBuildQuery(noColor));
  });

  test('adds time_offsets for the color metric', () => {
    const withCompare = { ...formData, time_compare: '1 day ago' };
    const [query] = buildQuery(withCompare).queries;
    expect(query.time_offsets).toEqual(['1 day ago']);
    // nothing else changes
    const [previous] = previousBuildQuery(withCompare).queries;
    const { time_offsets: timeOffsets, ...rest } = query as any;
    expect(timeOffsets).toBeDefined();
    expect(rest).toEqual(previous);
  });
});

describe('Treemap transformProps with time comparison', () => {
  test('computes the % change from the previous value', () => {
    expect(getPercentChange(71400, 70000)).toBeCloseTo(2, 10);
    expect(getPercentChange(71400, 68000)).toBeCloseTo(5, 10);
    expect(getPercentChange(95, 100)).toBeCloseTo(-5, 10);
  });

  test('gives NaN when the previous value is missing or 0', () => {
    expect(getPercentChange(71400, null)).toBeNaN();
    expect(getPercentChange(71400, undefined)).toBeNaN();
    expect(getPercentChange(71400, 0)).toBeNaN();
    expect(getPercentChange(null, 70000)).toBeNaN();
  });

  const shifted = 'close__1 day ago';
  const data = [
    {
      sector: 'Semi',
      ticker: 'Samsung',
      market_cap: 400,
      close: 71400,
      [shifted]: 70000,
    },
    {
      sector: 'Semi',
      ticker: 'Hynix',
      market_cap: 150,
      close: 95,
      [shifted]: 100,
    },
    {
      sector: 'Semi',
      ticker: 'New',
      market_cap: 10,
      close: 50,
      [shifted]: null,
    },
    { sector: 'Semi', ticker: 'Zero', market_cap: 10, close: 50, [shifted]: 0 },
  ];
  const getResult = (formData: Record<string, unknown>) =>
    transformProps(
      new ChartProps({
        formData: {
          datasource: '3__table',
          metric: 'market_cap',
          groupby: ['sector', 'ticker'],
          secondary_metric: 'close',
          time_compare: '1 day ago',
          label_type: 'template',
          label_template: '{name} {color}',
          ...formData,
        },
        width: 800,
        height: 600,
        queriesData: [{ data }],
        theme: supersetTheme,
      }) as unknown as EchartsTreemapChartProps,
    );
  const getLeaves = (result: ReturnType<typeof transformProps>) => {
    const series = (result.echartOptions.series as any[])[0];
    const leaves: Record<string, any> = {};
    series.data[0].children[0].children.forEach((leaf: any) => {
      leaves[leaf.name] = leaf;
    });
    return { series, leaves };
  };
  const label = (series: any, leaf: any) =>
    series.label.formatter({ name: leaf.name, value: leaf.value, data: leaf });
  const tooltip = (result: ReturnType<typeof transformProps>, leaf: any) =>
    (result.echartOptions.tooltip as any).formatter({
      name: leaf.name,
      value: leaf.value,
      data: leaf,
      treePathInfo: [
        { name: 'market_cap', value: 570 },
        { name: 'Semi', value: 570 },
        { name: leaf.name, value: leaf.value },
      ],
    });

  test('colors cells by the % change', () => {
    const result = getResult({});
    const { series, leaves } = getLeaves(result);
    const kr = EchartsTreemapColorConvention.Kr;
    expect(leaves.Samsung.secondaryValue).toBeCloseTo(2, 10);
    expect(leaves.Samsung.itemStyle.color).toBe(getDivergingColor(2, 5, kr));
    expect(leaves.Hynix.itemStyle.color).toBe(getDivergingColor(-5, 5, kr));
    expect(label(series, leaves.Samsung)).toBe('Samsung +2');
    expect(tooltip(result, leaves.Samsung)).toContain(
      'close (% change vs 1 day ago)',
    );
  });

  test('uses the neutral color and no value without a previous value', () => {
    const result = getResult({});
    const { series, leaves } = getLeaves(result);
    ['New', 'Zero'].forEach(name => {
      expect(leaves[name].itemStyle.color).toBe(NEUTRAL_COLOR);
      expect(leaves[name].secondaryValue).toBeUndefined();
      expect(label(series, leaves[name])).toBe(`${name} `);
      expect(tooltip(result, leaves[name])).not.toContain('% change');
    });
  });

  test('leaves cells without a previous value out of the group average', () => {
    const result = getResult({ show_group_average: true });
    const [series] = result.echartOptions.series as any[];
    const group = series.data[0].children[0];
    // (400 * 2 + 150 * -5) / 550
    expect(group.groupAverage).toBeCloseTo(50 / 550, 10);
  });

  test('uses the raw color metric without time_compare', () => {
    const { leaves } = getLeaves(getResult({ time_compare: null }));
    expect(leaves.Samsung.secondaryValue).toBe(71400);
  });
});

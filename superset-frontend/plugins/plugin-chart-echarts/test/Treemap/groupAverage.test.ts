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
import { supersetTheme } from '@apache-superset/core/theme';
import { EchartsTreemapChartProps } from '../../src/Treemap/types';
import transformProps, {
  formatGroupAverage,
  formatGroupHeader,
  getWeightedAverage,
} from '../../src/Treemap/transformProps';

const semiconductor = [
  { sector: 'Semi', ticker: 'Samsung', market_cap: 400, change_pct: 2 },
  { sector: 'Semi', ticker: 'Hynix', market_cap: 150, change_pct: 4 },
  { sector: 'Semi', ticker: 'Hanmi', market_cap: 10, change_pct: -3 },
];
const bank = [
  { sector: 'Bank', ticker: 'KB', market_cap: 30, change_pct: 1 },
  { sector: 'Bank', ticker: 'Shinhan', market_cap: 10, change_pct: -1 },
];

const getProps = (
  formData: Record<string, unknown>,
  data: Record<string, unknown>[] = [...semiconductor, ...bank],
) =>
  new ChartProps({
    formData: {
      datasource: '3__table',
      metric: 'market_cap',
      groupby: ['sector', 'ticker'],
      secondary_metric: 'change_pct',
      label_type: 'key',
      ...formData,
    },
    width: 800,
    height: 600,
    queriesData: [{ data }],
    theme: supersetTheme,
  }) as unknown as EchartsTreemapChartProps;

const getSeries = (result: ReturnType<typeof transformProps>) =>
  (result.echartOptions.series as any[])[0];
const getGroups = (result: ReturnType<typeof transformProps>) => {
  const groups: Record<string, any> = {};
  getSeries(result).data[0].children.forEach((group: any) => {
    groups[group.name] = group;
  });
  return groups;
};
const upperLabel = (result: ReturnType<typeof transformProps>, node: any) =>
  getSeries(result).upperLabel.formatter({
    name: node.name,
    value: node.value,
    data: node,
  });

describe('Treemap group average header (show_group_average)', () => {
  test('weights the color metric by the size metric', () => {
    // (400*2 + 150*4 + 10*-3) / 560 = 2.446..., not the simple mean 1.0
    const average = getWeightedAverage({
      name: 'Semi',
      value: 560,
      secondaryValue: 3,
      groupBy: 'sector',
      children: semiconductor.map(row => ({
        name: row.ticker,
        value: row.market_cap,
        secondaryValue: row.change_pct,
        groupBy: 'ticker',
      })),
    });
    expect(average).toBeCloseTo(1370 / 560, 10);
    expect(formatGroupHeader('Semi', average!)).toBe('Semi  +2.45');
  });

  test('formats the average with a sign and two decimals', () => {
    expect(formatGroupAverage(0.60178)).toBe('+0.60');
    expect(formatGroupAverage(2.5263)).toBe('+2.53');
    expect(formatGroupAverage(-2.3912)).toBe('-2.39');
    expect(formatGroupAverage(0)).toBe('0.00');
    expect(formatGroupAverage(1234.5)).toBe('+1234.50');
  });

  test('keeps the number format of the cell labels', () => {
    // a cell label of a leaf still uses number_format (SMART_NUMBER)
    const result = transformProps(
      getProps({
        show_group_average: true,
        label_type: 'template',
        label_template: '{name} {color}',
      }),
    );
    const semi = getGroups(result).Semi;
    const hynix = semi.children.find((leaf: any) => leaf.name === 'Hynix');
    const label = getSeries(result).label.formatter({
      name: hynix.name,
      value: hynix.value,
      data: hynix,
    });
    expect(label).toBe('Hynix +4');
  });

  test('shows the weighted average next to the group name', () => {
    const result = transformProps(getProps({ show_group_average: true }));
    const groups = getGroups(result);
    expect(groups.Semi.groupAverage).toBeCloseTo(1370 / 560, 10);
    expect(groups.Bank.groupAverage).toBeCloseTo(0.5, 10);
    expect(upperLabel(result, groups.Semi)).toBe('Semi  +2.45');
    expect(upperLabel(result, groups.Bank)).toBe('Bank  +0.50');
    // the group cell value (size) is still the plain sum
    expect(groups.Semi.value).toBe(560);
  });

  test('keeps the header as before when the option is off', () => {
    const result = transformProps(getProps({}));
    const groups = getGroups(result);
    const series = getSeries(result);
    expect(groups.Semi.groupAverage).toBeUndefined();
    expect(series.upperLabel.formatter).toBe(series.label.formatter);
    expect(upperLabel(result, groups.Semi)).toBe('Semi');
  });

  test('keeps the template header as before when the option is off', () => {
    const formData = {
      label_type: 'template',
      label_template: '{name}\n{color}%',
    };
    const off = transformProps(getProps(formData));
    expect(upperLabel(off, getGroups(off).Semi)).toBe('Semi\n%');
    const on = transformProps(
      getProps({ ...formData, show_group_average: true }),
    );
    expect(upperLabel(on, getGroups(on).Semi)).toBe('Semi  +2.45');
  });

  test('does nothing without a color metric', () => {
    const result = transformProps(
      getProps({ secondary_metric: null, show_group_average: true }),
    );
    const groups = getGroups(result);
    expect(groups.Semi.groupAverage).toBeUndefined();
    expect(upperLabel(result, groups.Semi)).toBe('Semi');
  });

  test('shows no average when the size sum is 0', () => {
    const result = transformProps(
      getProps({ show_group_average: true }, [
        { sector: 'Zero', ticker: 'A', market_cap: 0, change_pct: 3 },
        { sector: 'Zero', ticker: 'B', market_cap: 0, change_pct: -1 },
      ]),
    );
    const groups = getGroups(result);
    expect(groups.Zero.groupAverage).toBeUndefined();
    expect(upperLabel(result, groups.Zero)).toBe('Zero');
  });

  test('averages over all leaves below each level of a multi-level groupby', () => {
    const data = [
      { market: 'KOSPI', ...semiconductor[0] },
      { market: 'KOSPI', ...semiconductor[1] },
      { market: 'KOSDAQ', ...semiconductor[2] },
      { market: 'KOSPI', ...bank[0] },
      { market: 'KOSPI', ...bank[1] },
    ];
    const result = transformProps(
      getProps(
        { show_group_average: true, groupby: ['market', 'sector', 'ticker'] },
        data,
      ),
    );
    const markets = getGroups(result);
    // KOSPI: (800 + 600 + 30 - 10) / 590
    expect(markets.KOSPI.groupAverage).toBeCloseTo(1420 / 590, 10);
    expect(markets.KOSDAQ.groupAverage).toBeCloseTo(-3, 10);
    const kospiSemi = markets.KOSPI.children.find(
      (child: any) => child.name === 'Semi',
    );
    // (800 + 600) / 550
    expect(kospiSemi.groupAverage).toBeCloseTo(1400 / 550, 10);
  });

  test('shows the weighted average in the group tooltip', () => {
    const result = transformProps(getProps({ show_group_average: true }));
    const groups = getGroups(result);
    const html = (result.echartOptions.tooltip as any).formatter({
      name: 'Semi',
      value: 560,
      data: groups.Semi,
      treePathInfo: [
        { name: 'market_cap', value: 600 },
        { name: 'Semi', value: 560 },
      ],
    });
    expect(html).toContain('weighted average');
    expect(html).toContain('+2.45');
  });
});

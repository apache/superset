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

import * as echarts from 'echarts';
import { supersetTheme } from '@apache-superset/core/theme';
import { themedOption } from './themedOption';
import { applyStructuredSeries } from './structuredSeries';
import { withTemporalValues } from './chartData';
import { GenericDataType } from '@apache-superset/core/common';
import { withMonthlyFormats } from './temporalFormat';
import { applyStructuredChrome, type EchartsChromeValue } from './chrome';
import { resolveOption } from './resolveBindings';
import { withNumberFormats } from './numberFormat';

// Deterministic measurements exercise formatter wiring, not browser font metrics.
echarts.setPlatformAPI({ measureText: text => ({ width: text.length * 7 }) });

const rows = withTemporalValues(
  Array.from({ length: 30 }, (_, index) => ({
    month: Date.UTC(2002, 11 + index, 1),
    Amount: 1000 + index * 100,
  })),
  { month: GenericDataType.Temporal },
  { column: 'month', grain: 'P1M' },
);

/** Exercise the real ECharts option model and tooltip rendering. */
function draw(
  width: number,
  height: number,
  overrides: Record<string, unknown> = {},
  chrome?: EchartsChromeValue,
  trigger?: 'axis' | 'item',
) {
  const container = document.createElement('div');
  document.body.appendChild(container);
  const chart = echarts.init(container, undefined, {
    renderer: 'svg',
    width,
    height,
  });
  const structured = applyStructuredSeries(
    {
      animation: false,
      tooltip: { trigger, transitionDuration: 0 },
      xAxis: {
        type: 'category',
        data: { $bind: { source: 'dimension', alias: 'month' } },
        ...overrides,
      },
      yAxis: { type: 'value' },
    },
    {
      chartType: 'line',
      dataBinding: { dimensions: ['month'], metrics: ['Amount'] },
    },
  );
  const resolved = resolveOption(structured, { rows, theme: {} });
  const option = withNumberFormats(
    themedOption(
      withMonthlyFormats(applyStructuredChrome(resolved, chrome), structured, {
        month: '%b %Y',
      }),
      supersetTheme,
      [],
    ),
  );
  chart.setOption(option);
  return {
    chart,
    container,
    dispose: () => {
      chart.dispose();
      container.remove();
    },
  };
}

const labels = (container: HTMLElement) =>
  [...container.querySelectorAll('text')].map(node => node.textContent);

test.each([
  [480, 280],
  [900, 360],
])(
  'monthly formatter wiring survives the production theme pipeline at %s × %s',
  (width, height) => {
    const { chart, container, dispose } = draw(
      width,
      height,
      {},
      undefined,
      'axis',
    );
    try {
      const text = labels(container);
      expect(text).toContain('Dec 2002');
      // Bounds are for stubbed measurements, not a browser typography guarantee.
      const monthLabels = chart
        .getZr()
        .storage.getDisplayList()
        .filter(item =>
          /^[A-Z][a-z]{2} 20\d{2}$/.test(
            String((item.style as { text?: string }).text ?? ''),
          ),
        );
      expect(monthLabels.length).toBeGreaterThan(1);
      monthLabels.forEach(item => {
        const bounds = item.getBoundingRect().clone();
        if (item.transform) bounds.applyTransform(item.transform);
        expect(bounds.x).toBeGreaterThanOrEqual(0);
        expect(bounds.y).toBeGreaterThanOrEqual(0);
        expect(bounds.x + bounds.width).toBeLessThanOrEqual(width);
        expect(bounds.y + bounds.height).toBeLessThanOrEqual(height);
      });
      expect(text.some(value => /^[A-Z][a-z]{2} 2003$/.test(value ?? ''))).toBe(
        true,
      );
      expect(text.some(value => /^200[234]-\d{2}$/.test(value ?? ''))).toBe(
        false,
      );
      expect((chart.getOption().xAxis as { data: string[] }[])[0].data).toEqual(
        rows.map(row => row.month),
      );

      chart.dispatchAction({ type: 'showTip', seriesIndex: 0, dataIndex: 1 });
      chart.getZr().flush();
      // The rich-text default tooltip header must match the tick's display, not
      // expose the canonical bucket or a locale-dependent previous month.
      expect(labels(container)).toContain('Jan 2003');
      expect(labels(container)).toContain('Amount');
      expect(labels(container)).not.toContain('2003-01');
      chart.dispatchAction({ type: 'hideTip' });
    } finally {
      dispose();
    }
  },
);

test.each([
  [{ axisLabel: { formatter: 'Period {value}' } }, undefined, 'Period 2002-12'],
  // The v3-to-v4 migrator (`_upgrade_display_formats`) writes this pin for an
  // unformatted monthly axis.
  [{ axisLabel: { formatter: '{value}' } }, undefined, '2002-12'],
  [{ axisLabel: { formatter: '' } }, undefined, ''],
  [{ axisLabel: { formatter: null } }, undefined, '2002-12'],
  [
    { axisLabel: { formatter: { $template: '{{formatDate value "%Y/%m"}}' } } },
    undefined,
    '2002/12',
  ],
  [{}, { xAxisFormat: 'Month {value}' }, 'Month 2002-12'],
] as const)(
  'real ECharts preserves explicit axis formatting: %p',
  (axis, chrome, expected) => {
    const { chart, container, dispose } = draw(900, 360, axis, chrome, 'axis');
    try {
      if (expected) expect(labels(container)).toContain(expected);
      expect(labels(container)).not.toContain('Dec 2002');
      chart.dispatchAction({ type: 'showTip', seriesIndex: 0, dataIndex: 1 });
      chart.getZr().flush();
      expect(labels(container)).toContain('2003-01');
    } finally {
      dispose();
    }
  },
);

test('real ECharts uses explicit axis-pointer labels for the default tooltip header', () => {
  const { chart, container, dispose } = draw(
    900,
    360,
    {
      axisPointer: { label: { formatter: { $template: 'Bucket {{value}}' } } },
    },
    undefined,
    'axis',
  );
  try {
    chart.dispatchAction({ type: 'showTip', seriesIndex: 0, dataIndex: 1 });
    chart.getZr().flush();
    expect(labels(container)).toContain('Bucket 2003-01');
    expect(labels(container)).toContain('Dec 2002');
  } finally {
    dispose();
  }
});

test('real ECharts preserves an authored tooltip template and its canonical inputs', () => {
  const { chart, container, dispose } = draw(
    900,
    360,
    {},
    {
      tooltipTemplate: '{{axisValueLabel}} ({{axisValue}})',
    },
    'axis',
  );
  try {
    chart.dispatchAction({ type: 'showTip', seriesIndex: 0, dataIndex: 1 });
    chart.getZr().flush();
    expect(labels(container)).toContain('Jan 2003 (2003-01)');
    expect(labels(container)).toContain('Dec 2002');
  } finally {
    dispose();
  }
});

test.each([undefined, 'item'] as const)(
  'item-trigger tooltips keep canonical monthly values (%s)',
  trigger => {
    const { chart, container, dispose } = draw(
      900,
      360,
      {},
      undefined,
      trigger,
    );
    try {
      expect(labels(container)).toContain('Dec 2002');
      chart.dispatchAction({ type: 'showTip', seriesIndex: 0, dataIndex: 1 });
      chart.getZr().flush();
      expect(labels(container)).toContain('2003-01');
    } finally {
      dispose();
    }
  },
);

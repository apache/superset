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
import { withNumberFormats } from './numberFormat';
import { seriesFieldFormats } from './fieldFormats';
import { applyStructuredSeries } from './structuredSeries';
import { resolveOption } from './resolveBindings';

// This exercises ECharts itself rather than a mocked setOption callback.
test.each([true, false])(
  'real ECharts SVG respects saved-format inheritance %s without changing data',
  inheritMetricFormats => {
    const structured = applyStructuredSeries(
      { tooltip: { trigger: 'axis' } },
      {
        chartType: 'bar',
        dataBinding: { metrics: ['revenue'], dimensions: ['month'] },
      },
    );
    const fields = seriesFieldFormats(structured, {
      revenue: {
        role: 'metric',
        d3format: ',.0f',
        currency: { symbol: 'USD', symbolPosition: 'prefix' },
      },
    });
    const resolved = resolveOption(structured, {
      rows: [{ month: 'Jan', revenue: 1200000 }],
      theme: {},
    });
    const series = resolved.series as Record<string, unknown>[];
    series[0].label = { show: true };
    const option = withNumberFormats(
      resolved,
      inheritMetricFormats ? fields : [],
    );
    const chart = echarts.init(null, undefined, {
      renderer: 'svg',
      ssr: true,
      width: 600,
      height: 400,
    });
    try {
      chart.setOption({ ...option, animation: false });
      const svg = chart.renderToSVGString();
      expect(svg).toContain(inheritMetricFormats ? '$ 1,200,000' : '1.2M');
      expect(svg).toContain(inheritMetricFormats ? '$ 200,000' : '200k');
      expect(series[0].data).toEqual([1200000]);
    } finally {
      chart.dispose();
    }
  },
);

test('real ECharts item tooltips apply saved currency without changing a custom label', () => {
  const container = document.createElement('div');
  document.body.appendChild(container);
  const chart = echarts.init(container, undefined, {
    renderer: 'svg',
    width: 600,
    height: 400,
  });
  try {
    chart.setOption({
      ...withNumberFormats(
        {
          tooltip: { trigger: 'item', renderMode: 'richText' },
          xAxis: { type: 'category', data: ['Jan'] },
          yAxis: { type: 'value', axisLabel: { formatter: '{value}' } },
          series: [{ type: 'bar', data: [1200000], label: { show: false } }],
        },
        [
          {
            role: 'metric',
            currency: { symbol: 'EUR', symbolPosition: 'suffix' },
            d3format: ',.0f',
          },
        ],
      ),
      animation: false,
    });
    chart.dispatchAction({ type: 'showTip', seriesIndex: 0, dataIndex: 0 });
    chart.getZr().flush();
    expect(container.innerHTML).toContain('1,200,000 €');
  } finally {
    chart.dispose();
    container.remove();
  }
});

test.each(['ids', 'mixed', 'index-precedence'])(
  'real ECharts dual axes inherit through %s selectors and an opposite axis ID',
  selection => {
    const options = {
      xAxis: [
        { type: 'value', id: 'unused', show: false },
        { type: 'category', id: 'months', data: ['Jan'] },
      ],
      yAxis: [
        { type: 'value', id: 'dollars' },
        { type: 'value', id: 'euros' },
      ],
      series: [
        { type: 'bar', xAxisId: 'months', yAxisId: 'dollars', data: [1200000] },
        {
          type: 'bar',
          xAxisId: 'months',
          data: [1200000],
          ...(selection === 'ids'
            ? { yAxisId: 'euros' }
            : selection === 'mixed'
              ? { yAxisIndex: 1 }
              : { yAxisIndex: 1, yAxisId: 'dollars' }),
        },
      ],
    };
    const option = withNumberFormats(options, [
      {
        role: 'metric',
        d3format: ',.0f',
        currency: { symbol: 'USD', symbolPosition: 'prefix' },
      },
      {
        role: 'metric',
        d3format: ',.0f',
        currency: { symbol: 'EUR', symbolPosition: 'suffix' },
      },
    ]);
    const chart = echarts.init(null, undefined, {
      renderer: 'svg',
      ssr: true,
      width: 600,
      height: 400,
    });
    try {
      chart.setOption({ ...option, animation: false });
      const svg = chart.renderToSVGString();
      expect(svg).toContain('$ 200,000');
      expect(svg).toContain('200,000 €');
    } finally {
      chart.dispose();
    }
  },
);

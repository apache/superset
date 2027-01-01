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
import { init, use } from 'echarts/core';
import { SVGRenderer } from 'echarts/renderers';
// Importing the component registers the ECharts charts and components that
// every plugin in this package renders with.
import '../../src/components/Echart';

// Server-side SVG rendering needs no canvas, so the real echarts runs in jsdom.
// eslint-disable-next-line react-hooks/rules-of-hooks -- This is ECharts' use function, not a React hook
use([SVGRenderer]);

function renderOption(option: Record<string, unknown>) {
  const chart = init(null, null, {
    renderer: 'svg',
    ssr: true,
    width: 400,
    height: 400,
  });
  try {
    chart.setOption(option);
    return chart.renderToSVGString();
  } finally {
    chart.dispose();
  }
}

test('renders a bar series on polar coordinates, as the Rose chart does', () => {
  const svg = renderOption({
    polar: { radius: ['0%', '72%'] },
    angleAxis: { type: 'category', data: ['2021', '2022', '2023'] },
    radiusAxis: { type: 'value' },
    series: [
      {
        type: 'bar',
        coordinateSystem: 'polar',
        stack: 'rose',
        data: [10, 20, 30],
      },
    ],
  });
  expect(svg).toContain('<path');
});

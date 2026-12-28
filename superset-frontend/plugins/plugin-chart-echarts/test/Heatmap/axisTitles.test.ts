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
import type {
  GridComponentOption,
  XAXisComponentOption,
  YAXisComponentOption,
} from 'echarts';
import { ChartProps } from '@superset-ui/core';
import { supersetTheme } from '@apache-superset/core/theme';
import type {
  ControlPanelSectionConfig,
  ControlSetItem,
} from '@superset-ui/chart-controls';
import { HeatmapChartProps, HeatmapFormData } from '../../src/Heatmap/types';
import transformProps from '../../src/Heatmap/transformProps';
import controlPanel from '../../src/Heatmap/controlPanel';

const baseFormData: HeatmapFormData = {
  datasource: '5__table',
  viz_type: 'heatmap',
  xAxis: 'day_of_week',
  groupby: ['hour'],
  metric: 'count',
  linearColorScheme: 'blue_white_yellow',
  normalized: false,
  normalizeAcross: 'heatmap',
  borderColor: { r: 255, g: 255, b: 255, a: 1 },
  borderWidth: 1,
  showLegend: true,
  showValues: false,
  showPercentage: false,
  legendType: 'continuous',
  bottomMargin: 'auto',
  leftMargin: 'auto',
  xscaleInterval: 1,
  yscaleInterval: 1,
  xAxisLabelRotation: 0,
  valueBounds: [null, null],
};

const getOptions = (formDataOverrides: Partial<HeatmapFormData> = {}) => {
  const chartProps = new ChartProps({
    formData: { ...baseFormData, ...formDataOverrides },
    width: 800,
    height: 600,
    queriesData: [
      {
        data: [
          { day_of_week: 'Monday', hour: 9, count: 10 },
          { day_of_week: 'Tuesday', hour: 10, count: 12 },
        ],
        colnames: ['day_of_week', 'hour', 'count'],
        coltypes: [0, 0, 0],
      },
    ],
    theme: supersetTheme,
  });
  const { echartOptions } = transformProps(chartProps as HeatmapChartProps);
  return {
    grid: echartOptions.grid as GridComponentOption,
    xAxis: echartOptions.xAxis as XAXisComponentOption,
    yAxis: echartOptions.yAxis as YAXisComponentOption,
  };
};

const getControlNames = (): string[] =>
  (controlPanel.controlPanelSections as ControlPanelSectionConfig[])
    .flatMap(section => section.controlSetRows)
    .flat()
    .map((item: ControlSetItem) =>
      item && typeof item === 'object' && 'name' in item ? item.name : item,
    )
    .filter((name): name is string => typeof name === 'string');

test('Heatmap control panel offers X and Y axis title controls', () => {
  const names = getControlNames();
  expect(names).toEqual(
    expect.arrayContaining([
      'x_axis_title',
      'x_axis_title_margin',
      'y_axis_title',
      'y_axis_title_margin',
      'y_axis_title_position',
    ]),
  );
});

test('Heatmap keeps the default layout when no axis titles are set', () => {
  const { grid, xAxis, yAxis } = getOptions();
  expect(xAxis.name).toBeFalsy();
  expect(yAxis.name).toBeFalsy();
  expect(grid.containLabel).toBe(true);
});

test('Heatmap renders the X axis title centered below the axis', () => {
  const { xAxis } = getOptions({
    xAxisTitle: 'Day of week',
    xAxisTitleMargin: 30,
  });
  expect(xAxis.name).toBe('Day of week');
  expect(xAxis.nameLocation).toBe('middle');
  expect(xAxis.nameGap).toBe(30);
});

test('Heatmap renders the Y axis title on the left when positioned Left', () => {
  const { yAxis } = getOptions({
    yAxisTitle: 'Hour',
    yAxisTitleMargin: '50',
    yAxisTitlePosition: 'Left',
  });
  expect(yAxis.name).toBe('Hour');
  expect(yAxis.nameLocation).toBe('middle');
  expect(yAxis.nameGap).toBe(50);
});

test('Heatmap renders the Y axis title at the top when positioned Top', () => {
  const { yAxis } = getOptions({
    yAxisTitle: 'Hour',
    yAxisTitlePosition: 'Top',
  });
  expect(yAxis.name).toBe('Hour');
  expect(yAxis.nameLocation).toBe('end');
});

test('Heatmap reserves room for axis titles inside the grid', () => {
  const { grid } = getOptions({ xAxisTitle: 'Day of week' });
  // Legacy containLabel only fits the tick labels, so the title would be
  // clipped; the outer bounds have to contain the axis names as well.
  expect(grid.containLabel).toBeFalsy();
  expect(grid.outerBoundsMode).toBe('same');
  expect(grid.outerBoundsContain).toBe('all');
});

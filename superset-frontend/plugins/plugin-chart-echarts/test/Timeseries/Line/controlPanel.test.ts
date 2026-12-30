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
import { GenericDataType } from '@apache-superset/core/common';
import {
  isCustomControlItem,
  type ControlPanelState,
} from '@superset-ui/chart-controls';
import { VizType } from '@superset-ui/core';
import bubbleControlPanel from '../../../src/Bubble/controlPanel';
import controlPanel from '../../../src/Timeseries/Regular/Line/controlPanel';
import scatterControlPanel from '../../../src/Timeseries/Regular/Scatter/controlPanel';
import { getControl, mockControls } from '../helpers';

const config = controlPanel;

const timeFormatControl = getControl(config, 'x_axis_time_format')!;
const numberFormatControl = getControl(config, 'x_axis_number_format')!;

test.each([
  [VizType.Line, controlPanel],
  [VizType.Scatter, scatterControlPanel],
  [VizType.Bubble, bubbleControlPanel],
])(
  '%s uses legend names while retaining saved highlight choices',
  (vizType, panel) => {
    const picker = panel.controlPanelSections
      .flatMap(section => section?.controlSetRows.flat() ?? [])
      .filter(isCustomControlItem)
      .find(control => control.name === 'highlight_deselected_series');
    if (!picker?.config.mapStateToProps) {
      throw new Error('Expected a legend-backed Deselected series picker');
    }
    const exploreState: ControlPanelState = {
      slice: { slice_id: 1 },
      form_data: { datasource: '1__table', viz_type: vizType },
      datasource: null,
      controls: {},
      common: {},
    };
    const saved = { ...picker.config, value: ['West'] };

    expect(picker.config.mapStateToProps(exploreState, saved).choices).toEqual([
      ['West', 'West'],
    ]);
    expect(
      picker.config.mapStateToProps(exploreState, saved, {
        legendNames: ['East'],
      }).choices,
    ).toEqual([
      ['East', 'East'],
      ['West', 'West (missing)'],
    ]);
  },
);

test.each(['dashed_series', 'dotted_series'])(
  'Line offers the legend names for %s and keeps saved choices',
  name => {
    const picker = config.controlPanelSections
      .flatMap(section => section?.controlSetRows.flat() ?? [])
      .filter(isCustomControlItem)
      .find(control => control.name === name);
    if (!picker?.config.mapStateToProps) {
      throw new Error(`Expected a legend-backed ${name} picker`);
    }
    const exploreState: ControlPanelState = {
      slice: { slice_id: 1 },
      form_data: { datasource: '1__table', viz_type: VizType.Line },
      datasource: null,
      controls: {},
      common: {},
    };
    const saved = { ...picker.config, value: ['Budget'] };

    expect(picker.config.default).toEqual([]);
    expect(picker.config.renderTrigger).toBe(true);
    expect(
      picker.config.mapStateToProps(exploreState, saved, {
        legendNames: ['Actual'],
      }).choices,
    ).toEqual([
      ['Actual', 'Actual'],
      ['Budget', 'Budget (missing)'],
    ]);
  },
);

test('should include x_axis_time_format control', () => {
  expect(timeFormatControl).toBeDefined();
  expect(timeFormatControl.config.default).toBe('smart_date');
});

test('should include x_axis_number_format control', () => {
  expect(numberFormatControl).toBeDefined();
  expect(numberFormatControl.config.default).toBe('~g');
});

test('x_axis_time_format should be visible for temporal columns', () => {
  const visibilityFn = timeFormatControl?.config?.visibility;
  expect(visibilityFn(mockControls('date', GenericDataType.Temporal))).toBe(
    true,
  );
});

test('x_axis_time_format should be hidden for numeric columns', () => {
  const visibilityFn = timeFormatControl?.config?.visibility;
  expect(visibilityFn(mockControls('year', GenericDataType.Numeric))).toBe(
    false,
  );
});

test('x_axis_number_format should be visible for numeric columns', () => {
  const visibilityFn = numberFormatControl?.config?.visibility;
  expect(visibilityFn(mockControls('year', GenericDataType.Numeric))).toBe(
    true,
  );
});

test('x_axis_number_format should be hidden for temporal columns', () => {
  const visibilityFn = numberFormatControl?.config?.visibility;
  expect(visibilityFn(mockControls('date', GenericDataType.Temporal))).toBe(
    false,
  );
});

test('x_axis_number_format should be hidden for string columns', () => {
  const visibilityFn = numberFormatControl?.config?.visibility;
  expect(visibilityFn(mockControls('name', GenericDataType.String))).toBe(
    false,
  );
});

test('should include the minimum interval controls for both axes', () => {
  const xMinIntervalControl = getControl(config, 'x_axis_min_interval')!;
  const yMinIntervalControl = getControl(config, 'y_axis_min_interval')!;

  expect(xMinIntervalControl).toBeDefined();
  expect(yMinIntervalControl).toBeDefined();
  expect(xMinIntervalControl.config.default).toBeNull();
  expect(yMinIntervalControl.config.default).toBeNull();
  expect(xMinIntervalControl.config.renderTrigger).toBe(true);
  expect(yMinIntervalControl.config.renderTrigger).toBe(true);
});

test('x_axis_min_interval should be visible for temporal columns', () => {
  const visibilityFn = getControl(config, 'x_axis_min_interval')!.config
    .visibility;
  expect(visibilityFn(mockControls('date', GenericDataType.Temporal))).toBe(
    true,
  );
});

test('x_axis_min_interval should be visible for numeric columns', () => {
  const visibilityFn = getControl(config, 'x_axis_min_interval')!.config
    .visibility;
  expect(visibilityFn(mockControls('year', GenericDataType.Numeric))).toBe(
    true,
  );
});

test('x_axis_min_interval should be hidden for string columns', () => {
  const visibilityFn = getControl(config, 'x_axis_min_interval')!.config
    .visibility;
  expect(visibilityFn(mockControls('name', GenericDataType.String))).toBe(
    false,
  );
});

test('x_axis_min_interval should be hidden without an x-axis column', () => {
  const visibilityFn = getControl(config, 'x_axis_min_interval')!.config
    .visibility;
  expect(visibilityFn(mockControls(null, null))).toBe(false);
});

test.each([
  { stack: null, forecastEnabled: false, expected: true },
  { stack: 'Stack', forecastEnabled: false, expected: false },
  { stack: 'Stack', forecastEnabled: true, expected: true },
])(
  'connectNulls visibility is $expected for stack $stack and forecast $forecastEnabled',
  ({ stack, forecastEnabled, expected }) => {
    const { visibility } = getControl(config, 'connectNulls')!.config;
    const props = mockControls('date', GenericDataType.Temporal);

    expect(
      visibility({
        ...props,
        controls: {
          ...props.controls,
          stack: { ...props.controls.x_axis, value: stack },
          forecastEnabled: { ...props.controls.x_axis, value: forecastEnabled },
        },
      }),
    ).toBe(expected);
  },
);

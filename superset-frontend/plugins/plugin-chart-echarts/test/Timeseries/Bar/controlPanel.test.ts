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
  ControlPanelsContainerProps,
  ControlPanelState,
  isCustomControlItem,
} from '@superset-ui/chart-controls/types';
import { GenericDataType } from '@apache-superset/core/common';
import controlPanel from '../../../src/Timeseries/Regular/Bar/controlPanel';
import {
  StackControlOptionsWithoutStream,
  StackControlsValue,
} from '../../../src/constants';
import {
  BarValueLabelPosition,
  OrientationType,
} from '../../../src/Timeseries/types';

const config = controlPanel;

const getControl = (controlName: string) => {
  for (const section of config.controlPanelSections) {
    if (section && section.controlSetRows) {
      for (const row of section.controlSetRows) {
        for (const control of row) {
          if (
            typeof control === 'object' &&
            control !== null &&
            'name' in control &&
            control.name === controlName
          ) {
            return control;
          }
        }
      }
    }
  }

  return null;
};

// Mock getStandardizedControls
jest.mock('@superset-ui/chart-controls', () => {
  const actual = jest.requireActual('@superset-ui/chart-controls');
  return {
    ...actual,
    getStandardizedControls: jest.fn(() => ({
      popAllMetrics: jest.fn(() => []),
      popAllColumns: jest.fn(() => []),
    })),
  };
});

test('should include x_axis_time_format control in the panel', () => {
  const timeFormatControl = getControl('x_axis_time_format');
  expect(timeFormatControl).toBeDefined();
});

test('should have correct default value for x_axis_time_format', () => {
  const timeFormatControl: any = getControl('x_axis_time_format');
  expect(timeFormatControl).toBeDefined();
  expect(timeFormatControl.config).toBeDefined();
  expect(timeFormatControl.config.default).toBe('smart_date');
});

test('should have visibility function for x_axis_time_format', () => {
  const timeFormatControl: any = getControl('x_axis_time_format');
  expect(timeFormatControl).toBeDefined();
  expect(timeFormatControl.config.visibility).toBeDefined();
  expect(typeof timeFormatControl.config.visibility).toBe('function');
});

test('should have proper control configuration for x_axis_time_format', () => {
  const timeFormatControl: any = getControl('x_axis_time_format');
  expect(timeFormatControl).toBeDefined();
  expect(timeFormatControl.config).toMatchObject({
    default: 'smart_date',
    disableStash: true,
    resetOnHide: false,
  });
  expect(timeFormatControl.config.description).toContain('D3');
});

test('should have Chart Orientation section', () => {
  const orientationSection = config.controlPanelSections.find(
    section => section && section.label === 'Chart Orientation',
  );
  expect(orientationSection).toBeDefined();
  expect(orientationSection!.expanded).toBe(true);
});

test('should have Chart Options section with X Axis controls', () => {
  const chartOptionsSection = config.controlPanelSections.find(
    section => section && section.label === 'Chart Options',
  );
  expect(chartOptionsSection).toBeDefined();
  expect(chartOptionsSection!.expanded).toBe(true);
  expect(chartOptionsSection!.controlSetRows).toBeDefined();
  expect(chartOptionsSection!.controlSetRows!.length).toBeGreaterThan(0);
});

test('should have proper form data overrides', () => {
  expect(config.formDataOverrides).toBeDefined();
  expect(typeof config.formDataOverrides).toBe('function');

  const mockFormData = {
    datasource: '1__table',
    viz_type: 'echarts_timeseries_bar',
    metrics: ['test_metric'],
    groupby: ['test_column'],
    other_field: 'test',
  };

  const result = config.formDataOverrides!(mockFormData);

  expect(result).toHaveProperty('metrics');
  expect(result).toHaveProperty('groupby');
  expect(result).toHaveProperty('other_field', 'test');
});

test('should include stack control in the panel', () => {
  const stackControl = getControl('stack');
  expect(stackControl).toBeDefined();
});

test('should expose Auto and manual value label positions for Bar charts', () => {
  const valueLabelPositionControl = getControl(
    'value_label_position',
  ) as unknown as {
    config: {
      choices: [BarValueLabelPosition, string][];
      default: BarValueLabelPosition;
      visibility: (props: ControlPanelsContainerProps) => boolean;
    };
  };

  expect(valueLabelPositionControl.config.default).toBe(
    BarValueLabelPosition.OutsideEnd,
  );
  expect(
    valueLabelPositionControl.config.choices.map(([value]) => value),
  ).toEqual([
    BarValueLabelPosition.Auto,
    BarValueLabelPosition.InsideEnd,
    BarValueLabelPosition.OutsideEnd,
    BarValueLabelPosition.InsideCenter,
    BarValueLabelPosition.InsideBase,
  ]);
  expect(
    valueLabelPositionControl.config.visibility({
      controls: { show_value: { value: true } },
    } as unknown as ControlPanelsContainerProps),
  ).toBe(true);
  expect(
    valueLabelPositionControl.config.visibility({
      controls: { show_value: { value: false } },
    } as unknown as ControlPanelsContainerProps),
  ).toBe(false);
});

test('should use StackControlOptionsWithoutStream for stack control', () => {
  const stackControl: any = getControl('stack');
  expect(stackControl).toBeDefined();
  expect(stackControl.config).toBeDefined();
  expect(stackControl.config.choices).toBe(StackControlOptionsWithoutStream);
});

test('should not include Stream option in stack control choices', () => {
  const stackControl: any = getControl('stack');
  expect(stackControl).toBeDefined();
  const { choices } = stackControl.config;
  const streamOption = choices.find(
    (choice: any[]) => choice[0] === StackControlsValue.Stream,
  );
  expect(streamOption).toBeUndefined();
});

test('should include None and Stack options in stack control choices', () => {
  const stackControl: any = getControl('stack');
  expect(stackControl).toBeDefined();
  const { choices } = stackControl.config;
  const noneOption = choices.find((choice: any[]) => choice[0] === null);
  const stackOption = choices.find(
    (choice: any[]) => choice[0] === StackControlsValue.Stack,
  );
  expect(noneOption).toBeDefined();
  expect(stackOption).toBeDefined();
});

test('should have correct default value for stack control', () => {
  const stackControl: any = getControl('stack');
  expect(stackControl).toBeDefined();
  expect(stackControl.config.default).toBe(null);
});

test('should reset stack to null when formData has Stream value', () => {
  const mockFormData = {
    datasource: '1__table',
    viz_type: 'echarts_timeseries_bar',
    metrics: ['test_metric'],
    groupby: ['test_column'],
    stack: StackControlsValue.Stream,
  };

  const result = config.formDataOverrides!(mockFormData);

  expect(result.stack).toBe(null);
});

test('should preserve stack value when formData has Stack value', () => {
  const mockFormData = {
    datasource: '1__table',
    viz_type: 'echarts_timeseries_bar',
    metrics: ['test_metric'],
    groupby: ['test_column'],
    stack: StackControlsValue.Stack,
  };

  const result = config.formDataOverrides!(mockFormData);

  expect(result.stack).toBe(StackControlsValue.Stack);
});

test('should preserve stack value when formData has null value', () => {
  const mockFormData = {
    datasource: '1__table',
    viz_type: 'echarts_timeseries_bar',
    metrics: ['test_metric'],
    groupby: ['test_column'],
    stack: null,
  };

  const result = config.formDataOverrides!(mockFormData);

  expect(result.stack).toBe(null);
});

test('should preserve stack value when formData does not have stack property', () => {
  const mockFormData = {
    datasource: '1__table',
    viz_type: 'echarts_timeseries_bar',
    metrics: ['test_metric'],
    groupby: ['test_column'],
  };

  const result = config.formDataOverrides!(mockFormData);

  expect(result).not.toHaveProperty('stack');
});

// x_axis_number_format visibility tests

const mockBarControls = (
  xAxisColumn: string | null,
  typeGeneric: GenericDataType | null,
  orientation: string = OrientationType.Vertical,
): ControlPanelsContainerProps => {
  const columns =
    xAxisColumn && typeGeneric !== null
      ? [{ column_name: xAxisColumn, type_generic: typeGeneric }]
      : [];

  return {
    controls: {
      // @ts-expect-error
      x_axis: {
        value: xAxisColumn,
      },
      // @ts-expect-error
      orientation: {
        value: orientation,
      },
      // @ts-expect-error
      datasource: {
        datasource: { columns },
      },
    },
  };
};

const numberFormatControl: any = getControl('x_axis_number_format');
const timeFormatControl: any = getControl('x_axis_time_format');

test('should include x_axis_number_format control in the panel', () => {
  expect(numberFormatControl).toBeDefined();
});

test('x_axis_number_format should be visible for numeric columns in vertical orientation', () => {
  const visibilityFn = numberFormatControl?.config?.visibility;
  expect(visibilityFn(mockBarControls('year', GenericDataType.Numeric))).toBe(
    true,
  );
  expect(visibilityFn(mockBarControls('price', GenericDataType.Numeric))).toBe(
    true,
  );
});

test('x_axis_number_format should be hidden for time columns', () => {
  const visibilityFn = numberFormatControl?.config?.visibility;
  expect(visibilityFn(mockBarControls('date', GenericDataType.Temporal))).toBe(
    false,
  );
});

test('x_axis_number_format should be hidden for non-numeric columns', () => {
  const visibilityFn = numberFormatControl?.config?.visibility;
  expect(visibilityFn(mockBarControls('name', GenericDataType.String))).toBe(
    false,
  );
  expect(visibilityFn(mockBarControls('flag', GenericDataType.Boolean))).toBe(
    false,
  );
});

test('x_axis_time_format should be hidden for numeric columns', () => {
  const visibilityFn = timeFormatControl?.config?.visibility;
  expect(visibilityFn(mockBarControls('year', GenericDataType.Numeric))).toBe(
    false,
  );
});

test('xAxisForceCategorical keeps a false default so temporal bars stay on a Time axis', () => {
  const control = getControl('xAxisForceCategorical');
  const defaultValue = isCustomControlItem(control)
    ? control.config.default
    : undefined;

  // The control is also offered for temporal x-axes, where `true` would move
  // a regular time-series bar chart onto a Category axis.
  expect(defaultValue).toBe(false);
});

test('numeric x-axis opt-out is offered only for numeric, non-forced axes', () => {
  const control = getControl('xAxisContinuousNumeric');
  const visibility = isCustomControlItem(control)
    ? control.config.visibility
    : undefined;
  const defaultValue = isCustomControlItem(control)
    ? control.config.default
    : undefined;
  expect(visibility).toBeDefined();
  expect(defaultValue).toBe(false);

  const numeric = mockBarControls('year', GenericDataType.Numeric);
  expect(visibility!(numeric, {})).toBe(true);
  expect(
    visibility!(mockBarControls('date', GenericDataType.Temporal), {}),
  ).toBe(false);
  expect(visibility!(mockBarControls('name', GenericDataType.String), {})).toBe(
    false,
  );
  expect(
    visibility!(
      {
        ...numeric,
        controls: {
          ...numeric.controls,
          xAxisForceCategorical: { value: true },
        },
      } as unknown as ControlPanelsContainerProps,
      {},
    ),
  ).toBe(false);
  // Stacked bars always use a Category axis, so the box would do nothing.
  expect(
    visibility!(
      {
        ...numeric,
        controls: {
          ...numeric.controls,
          stack: { value: 'Stack' },
        },
      } as unknown as ControlPanelsContainerProps,
      {},
    ),
  ).toBe(false);
});

const logControls = config.controlPanelSections
  .flatMap(section => (section && section.controlSetRows) || [])
  .flat()
  .filter(isCustomControlItem)
  .filter(control => control.name === 'logAxis');

test.each([OrientationType.Vertical, OrientationType.Horizontal])(
  'prevents logarithmic selection while %s bars are stacked, and restores it when cleared',
  orientation => {
    expect(logControls).toHaveLength(2);
    const state = {
      controls: {
        orientation: { value: orientation },
        stack: { value: StackControlsValue.Stack },
        logAxis: { value: false },
      },
    } as unknown as ControlPanelsContainerProps;
    expect(
      logControls.map(control => control.config.visibility!(state, {})),
    ).toEqual([false, false]);
    state.controls.stack.value = null;
    expect(
      logControls.filter(control => control.config.visibility!(state, {})),
    ).toHaveLength(1);
    state.controls.stack.value = StackControlsValue.Stack;
    state.controls.logAxis.value = true;
    // A saved chart with both settings must retain a route to turn log mode off.
    expect(
      logControls.filter(control => control.config.visibility!(state, {})),
    ).toHaveLength(1);
  },
);

test.each<[boolean, StackControlsValue | null, boolean]>([
  [true, null, true],
  [false, null, false],
  [true, StackControlsValue.Stack, false],
  [false, StackControlsValue.Stack, false],
])(
  'stack control with log=%s and stack=%s is disabled=%s',
  (logAxis, stack, disabled) => {
    const state = {
      controls: { logAxis: { value: logAxis }, stack: { value: stack } },
    } as unknown as ControlPanelState;
    expect(
      config.controlOverrides!.stack!.mapStateToProps!(state, {
        type: 'SelectControl',
        value: stack,
      }),
    ).toMatchObject({
      disabled,
      warning: logAxis ? expect.any(String) : null,
    });
  },
);

const xMinIntervalControl: any = getControl('x_axis_min_interval');
const yMinIntervalControl: any = getControl('y_axis_min_interval');

test('should include the minimum interval controls for both axes', () => {
  expect(xMinIntervalControl).toBeDefined();
  expect(yMinIntervalControl).toBeDefined();
  expect(xMinIntervalControl.config.default).toBeNull();
  expect(yMinIntervalControl.config.default).toBeNull();
  expect(xMinIntervalControl.config.renderTrigger).toBe(true);
  expect(yMinIntervalControl.config.renderTrigger).toBe(true);
});

test('minimum interval controls follow the bar orientation', () => {
  const xVisibility = xMinIntervalControl?.config?.visibility;
  const yVisibility = yMinIntervalControl?.config?.visibility;
  const vertical = mockBarControls('date', GenericDataType.Temporal);
  const horizontal = mockBarControls(
    'date',
    GenericDataType.Temporal,
    OrientationType.Horizontal,
  );

  expect(xVisibility(vertical)).toBe(true);
  expect(xVisibility(horizontal)).toBe(false);
  expect(yVisibility(vertical)).toBe(false);
  expect(yVisibility(horizontal)).toBe(true);
});

test('average line is opt-in', () => {
  const control: any = getControl('show_average_line');
  expect(control.config.type).toBe('CheckboxControl');
  expect(control.config.default).toBe(false);
  expect(control.config.renderTrigger).toBe(true);
});

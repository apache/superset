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
import { isCustomControlItem } from '@superset-ui/chart-controls';
import { ControlPanelsContainerProps } from '@superset-ui/chart-controls/types';
import controlPanel from '../../src/MixedTimeseries/controlPanel';
import { EchartsTimeseriesSeriesType } from '../../src/Timeseries/types';

// Narrow shape of the controls under test: enough to exercise `visibility`
// without reaching for `any`.
type VisibilityControl = {
  name: string;
  config: { visibility: (props: ControlPanelsContainerProps) => boolean };
};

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

test('should have correct visibility for label_position', () => {
  const labelPositionCtrl = getControl(
    'label_position',
  ) as unknown as VisibilityControl;
  expect(labelPositionCtrl).toBeDefined();
  expect(labelPositionCtrl.config.visibility).toBeDefined();

  expect(
    labelPositionCtrl.config.visibility({
      controls: {
        show_value: { value: true },
      },
    } as unknown as ControlPanelsContainerProps),
  ).toBe(true);

  expect(
    labelPositionCtrl.config.visibility({
      controls: {
        show_value: { value: false },
      },
    } as unknown as ControlPanelsContainerProps),
  ).toBe(false);
});

test('should have correct visibility for label_positionB', () => {
  const labelPositionBCtrl = getControl(
    'label_positionB',
  ) as unknown as VisibilityControl;
  expect(labelPositionBCtrl).toBeDefined();
  expect(labelPositionBCtrl.config.visibility).toBeDefined();

  expect(
    labelPositionBCtrl.config.visibility({
      controls: {
        show_valueB: { value: true },
      },
    } as unknown as ControlPanelsContainerProps),
  ).toBe(true);

  expect(
    labelPositionBCtrl.config.visibility({
      controls: {
        show_valueB: { value: false },
      },
    } as unknown as ControlPanelsContainerProps),
  ).toBe(false);
});

const mixedXAxisState = (
  typeGeneric: GenericDataType,
  seriesType: EchartsTimeseriesSeriesType,
  seriesTypeB: EchartsTimeseriesSeriesType,
  extraControls: Record<string, { value: unknown }> = {},
) =>
  ({
    controls: {
      ...extraControls,
      x_axis: { value: 'year' },
      datasource: {
        datasource: {
          columns: [{ column_name: 'year', type_generic: typeGeneric }],
        },
      },
      seriesType: { value: seriesType },
      seriesTypeB: { value: seriesTypeB },
    },
  }) as unknown as ControlPanelsContainerProps;

test('numeric x-axis opt-out follows a series type change between Line and Bar', () => {
  const control = getControl('xAxisContinuousNumeric');
  const visibility = isCustomControlItem(control)
    ? control.config.visibility
    : undefined;
  expect(visibility).toBeDefined();

  const { Bar, Line } = EchartsTimeseriesSeriesType;
  // A new mixed chart starts as Line/Line: nothing to opt out of.
  expect(
    visibility!(mixedXAxisState(GenericDataType.Numeric, Line, Line), {}),
  ).toBe(false);
  // Switching either query to Bar puts the numeric axis on categories by
  // default, so the opt-out appears without any stored default to refresh.
  expect(
    visibility!(mixedXAxisState(GenericDataType.Numeric, Line, Bar), {}),
  ).toBe(true);
  expect(
    visibility!(mixedXAxisState(GenericDataType.Numeric, Bar, Line), {}),
  ).toBe(true);
  // Temporal axes keep their Time scale, so there is nothing to opt out of.
  expect(
    visibility!(mixedXAxisState(GenericDataType.Temporal, Bar, Bar), {}),
  ).toBe(false);
});

test('numeric x-axis opt-out hides while Query A is stacked', () => {
  const control = getControl('xAxisContinuousNumeric');
  const visibility = isCustomControlItem(control)
    ? control.config.visibility
    : undefined;
  expect(visibility).toBeDefined();

  const { Bar } = EchartsTimeseriesSeriesType;
  // Query A's `stack` decides the x-axis type, and a stacked axis is always
  // categorical, so the box could not switch it.
  expect(
    visibility!(
      mixedXAxisState(GenericDataType.Numeric, Bar, Bar, {
        stack: { value: true },
      }),
      {},
    ),
  ).toBe(false);
  // Stacking only Query B leaves the axis type to the opt-out.
  expect(
    visibility!(
      mixedXAxisState(GenericDataType.Numeric, Bar, Bar, {
        stackB: { value: true },
      }),
      {},
    ),
  ).toBe(true);
});

test('mixed chart does not expose x-axis sort controls it cannot apply', () => {
  // Neither MixedTimeseries buildQuery nor transformProps read x_axis_sort /
  // x_axis_sort_asc, so offering them would be a no-op for users.
  expect(getControl('x_axis_sort')).toBeNull();
  expect(getControl('x_axis_sort_asc')).toBeNull();
});

test('should show only_totalB based on the Query B value and stack controls', () => {
  const onlyTotalBCtrl = getControl(
    'only_totalB',
  ) as unknown as VisibilityControl;
  expect(onlyTotalBCtrl).toBeDefined();

  expect(
    onlyTotalBCtrl.config.visibility({
      controls: {
        show_value: { value: false },
        stack: { value: false },
        show_valueB: { value: true },
        stackB: { value: true },
      },
    } as unknown as ControlPanelsContainerProps),
  ).toBe(true);

  expect(
    onlyTotalBCtrl.config.visibility({
      controls: {
        show_value: { value: true },
        stack: { value: true },
        show_valueB: { value: false },
        stackB: { value: false },
      },
    } as unknown as ControlPanelsContainerProps),
  ).toBe(false);
});

test('each trend line follows the stacking of its own query', () => {
  const isDisabled = (name: string, controls: object) => {
    const control = getControl(name) as unknown as {
      config: { mapStateToProps: (state: object) => { disabled: boolean } };
    };
    return control.config.mapStateToProps({ controls }).disabled;
  };
  const stackedA = { stack: { value: true }, stackB: { value: false } };
  const stackedB = { stack: { value: false }, stackB: { value: true } };

  expect(isDisabled('show_linear_trend', stackedA)).toBe(true);
  expect(isDisabled('show_linear_trend', stackedB)).toBe(false);
  expect(isDisabled('show_linear_trend_b', stackedA)).toBe(false);
  expect(isDisabled('show_linear_trend_b', stackedB)).toBe(true);
});

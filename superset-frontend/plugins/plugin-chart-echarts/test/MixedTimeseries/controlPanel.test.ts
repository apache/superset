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
import { ComponentType } from 'react';
import { GenericDataType } from '@apache-superset/core/common';
import { QueryFormData } from '@superset-ui/core';
import { Dataset, isCustomControlItem } from '@superset-ui/chart-controls';
import { ControlPanelsContainerProps } from '@superset-ui/chart-controls/types';
import controlPanel from '../../src/MixedTimeseries/controlPanel';
import { datasetMetadataCache } from '../../src/MixedTimeseries/multiDataset/datasetMetadata';
import { EchartsTimeseriesSeriesType } from '../../src/Timeseries/types';

// Narrow shape of the controls under test: enough to exercise `visibility`
// without reaching for `any`.
type VisibilityControl = {
  name: string;
  config: {
    disableStash?: boolean;
    visibility: (props: ControlPanelsContainerProps) => boolean;
  };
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

const mockStandardizedControls = {
  columns: ['gender', 'country'] as string[],
  metrics: ['count', 'sum__spend'] as (string | object)[],
};

// Mock getStandardizedControls
jest.mock('@superset-ui/chart-controls', () => {
  const actual = jest.requireActual('@superset-ui/chart-controls');
  return {
    ...actual,
    getStandardizedControls: jest.fn(() => ({
      popAllMetrics: jest.fn(() => []),
      popAllColumns: jest.fn(() => []),
      controls: mockStandardizedControls,
    })),
  };
});

beforeEach(() => {
  datasetMetadataCache.clear();
  mockStandardizedControls.columns = ['gender', 'country'];
  mockStandardizedControls.metrics = ['count', 'sum__spend'];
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

test('hides Query B data controls while Dataset B metadata is loading', () => {
  const metricsBCtrl = getControl('metrics_b') as unknown as VisibilityControl;
  const loadingCtrl = getControl(
    'secondary_dataset_loading',
  ) as unknown as VisibilityControl;
  const props = {
    controls: {
      use_secondary_dataset: { value: true },
      datasource_b: { value: '42__table' },
    },
    form_data: {},
  } as unknown as ControlPanelsContainerProps;

  expect(metricsBCtrl.config.visibility(props)).toBe(false);
  expect(metricsBCtrl.config.disableStash).toBe(true);
  expect(loadingCtrl.config.visibility(props)).toBe(true);
});

test('keeps Query B data controls visible when Dataset B is disabled', () => {
  const metricsBCtrl = getControl('metrics_b') as unknown as VisibilityControl;
  const props = {
    controls: {
      use_secondary_dataset: { value: false },
    },
    form_data: {},
  } as unknown as ControlPanelsContainerProps;

  expect(metricsBCtrl.config.visibility(props)).toBe(true);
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

/* --------------------------------------------------------------------------
 * Shared X-axis and time grain with a secondary dataset
 * ------------------------------------------------------------------------ */

type MappedControl = {
  name: string;
  config: {
    validationDependencies?: string[];
    shouldMapStateToProps?: () => boolean;
    mapStateToProps: (
      state: unknown,
      controlState?: { value?: unknown },
    ) => {
      choices?: [string, string][];
      externalValidationErrors?: string[];
    };
  };
};

const datasetA = {
  type: 'table',
  columns: [
    { column_name: 'ds', is_dttm: true, groupby: true, type_generic: 2 },
    { column_name: 'gender', groupby: true, type_generic: 1 },
  ],
  metrics: [],
  time_grain_sqla: [
    ['P1D', 'Day'],
    ['P1W', 'Week'],
    ['P1M', 'Month'],
  ],
};

test('time grain lists Dataset A grains when the secondary dataset is off', () => {
  const timeGrainCtrl = getControl(
    'time_grain_sqla',
  ) as unknown as MappedControl;
  const props = timeGrainCtrl.config.mapStateToProps(
    {
      datasource: datasetA,
      controls: {},
      form_data: { use_secondary_dataset: false },
    },
    { value: 'P1W' },
  );
  expect(props.choices).toEqual(datasetA.time_grain_sqla);
  expect(props.externalValidationErrors).toEqual([]);
  expect(timeGrainCtrl.config.validationDependencies).toEqual([
    'datasource_b',
    'use_secondary_dataset',
  ]);
});

test('x_axis_b re-validates when Query A X-axis or Dataset B changes', () => {
  const xAxisBCtrl = getControl('x_axis_b') as unknown as MappedControl;
  expect(xAxisBCtrl.config.validationDependencies).toEqual([
    'x_axis',
    'datasource_b',
    'use_secondary_dataset',
  ]);
});

test('x_axis_b keeps the saved value while Dataset B is loading', () => {
  const xAxisBCtrl = getControl('x_axis_b') as unknown as MappedControl;
  const props = xAxisBCtrl.config.mapStateToProps(
    {
      datasource: datasetA,
      controls: {},
      form_data: {
        use_secondary_dataset: true,
        datasource_b: '999__table',
        x_axis: 'ds',
      },
    },
    { value: 'order_date' },
  );
  expect(props.choices).toEqual([['order_date', 'order_date']]);
  expect(props.externalValidationErrors).toEqual([]);
});

/* --------------------------------------------------------------------------
 * Formula controls and the two-way lock with stacking
 * ------------------------------------------------------------------------ */

type LockedControl = {
  name: string;
  config: {
    disableStash?: boolean;
    visibility?: (props: ControlPanelsContainerProps) => boolean;
    validationDependencies?: string[];
    shouldMapStateToProps?: () => boolean;
    mapStateToProps?: (state: unknown) => {
      disabled?: boolean;
      disabledReason?: string;
      required?: boolean;
      validators?: Array<(value: unknown) => string | false>;
    };
  };
};

// `controls` takes the plain value of each control, e.g. `{ stack: true }`.
const formulaState = (values: Record<string, unknown>) =>
  ({
    controls: Object.fromEntries(
      Object.entries({ use_secondary_dataset: true, ...values }).map(
        ([name, value]) => [name, { value }],
      ),
    ),
    form_data: {},
  }) as unknown as ControlPanelsContainerProps;

test('formula controls are hidden without a second dataset', () => {
  const formulaCtrl = getControl('formula_enabled') as unknown as LockedControl;
  const props = {
    controls: { use_secondary_dataset: false },
    form_data: {},
  } as unknown as ControlPanelsContainerProps;
  expect(formulaCtrl.config.visibility?.(props)).toBe(false);
});

test('Formula section is hidden when Use a different dataset is off', () => {
  const formulaSection = config.controlPanelSections.find(
    section =>
      section &&
      typeof section === 'object' &&
      'label' in section &&
      section.label === 'Formula',
  ) as {
    visibility?: (props: ControlPanelsContainerProps) => boolean;
  };
  expect(formulaSection?.visibility).toBeDefined();
  expect(
    formulaSection.visibility?.({
      controls: { use_secondary_dataset: { value: false } },
      form_data: {},
    } as unknown as ControlPanelsContainerProps),
  ).toBe(false);
  expect(formulaSection.visibility?.(formulaState({}))).toBe(true);
});

test('formula text shows only when the formula is on with a second dataset', () => {
  const formulaCtrl = getControl('formula') as unknown as LockedControl;
  expect(
    formulaCtrl.config.visibility?.(formulaState({ formula_enabled: true })),
  ).toBe(true);
  expect(
    formulaCtrl.config.visibility?.(formulaState({ formula_enabled: false })),
  ).toBe(false);
});

test('formula text is required and non-empty when the formula is on', () => {
  const formulaCtrl = getControl('formula') as unknown as LockedControl;
  expect(formulaCtrl.config.validationDependencies).toEqual([
    'formula_enabled',
  ]);
  const whenOn = formulaCtrl.config.mapStateToProps?.(
    formulaState({ formula_enabled: true }),
  );
  expect(whenOn?.required).toBe(true);
  expect(whenOn?.validators).toHaveLength(1);
  expect(whenOn?.validators?.[0]('')).toBeTruthy();
  expect(whenOn?.validators?.[0]('A - B')).toBe(false);

  const whenOff = formulaCtrl.config.mapStateToProps?.(
    formulaState({ formula_enabled: false }),
  );
  expect(whenOff?.required).toBe(false);
  expect(whenOff?.validators).toEqual([]);
});

test('formula switch is blocked while Query A is stacked', () => {
  const formulaCtrl = getControl('formula_enabled') as unknown as LockedControl;
  const lock = formulaCtrl.config.mapStateToProps?.(
    formulaState({ stack: true, formula_enabled: false }),
  );
  expect(lock?.disabled).toBe(true);
  expect(lock?.disabledReason).toBe(
    'Turn off stacking on Query A and Query B to use a formula.',
  );
});

test('formula switch is blocked while Query B is stacked', () => {
  const formulaCtrl = getControl('formula_enabled') as unknown as LockedControl;
  const lock = formulaCtrl.config.mapStateToProps?.(
    formulaState({ stackB: true, formula_enabled: false }),
  );
  expect(lock?.disabled).toBe(true);
});

test('formula switch stays enabled when it is already on, so it can be turned off', () => {
  const formulaCtrl = getControl('formula_enabled') as unknown as LockedControl;
  const lock = formulaCtrl.config.mapStateToProps?.(
    formulaState({ stack: true, formula_enabled: true }),
  );
  expect(lock?.disabled).toBe(false);
});

test('formula switch is free when nothing is stacked', () => {
  const formulaCtrl = getControl('formula_enabled') as unknown as LockedControl;
  const lock = formulaCtrl.config.mapStateToProps?.(
    formulaState({ stack: false, stackB: false }),
  );
  expect(lock?.disabled).toBe(false);
  expect(lock?.disabledReason).toBeUndefined();
});

test('stack switches are blocked while the formula is on', () => {
  const stackCtrl = getControl('stack') as unknown as LockedControl;
  const stackBCtrl = getControl('stackB') as unknown as LockedControl;
  const state = formulaState({
    formula_enabled: true,
    stack: false,
    stackB: false,
  });
  expect(stackCtrl.config.mapStateToProps?.(state)).toEqual({
    disabled: true,
    disabledReason: 'Turn off the formula to stack series.',
  });
  expect(stackBCtrl.config.mapStateToProps?.(state)).toEqual({
    disabled: true,
    disabledReason: 'Turn off the formula to stack series.',
  });
});

test('a stack switch that is already on stays enabled while the formula is on', () => {
  const stackCtrl = getControl('stack') as unknown as LockedControl;
  const lock = stackCtrl.config.mapStateToProps?.(
    formulaState({ formula_enabled: true, stack: true }),
  );
  expect(lock?.disabled).toBe(false);
});

test('stack switches are free when the formula is off', () => {
  const stackCtrl = getControl('stack') as unknown as LockedControl;
  const lock = stackCtrl.config.mapStateToProps?.(
    formulaState({ formula_enabled: false, stack: false }),
  );
  expect(lock?.disabled).toBe(false);
});

test('stack switches are free when Dataset B is off, even with a stale formula flag', () => {
  const stackCtrl = getControl('stack') as unknown as LockedControl;
  const state = {
    controls: {
      use_secondary_dataset: false,
      formula_enabled: true,
      stack: false,
    },
    form_data: {},
  };
  expect(stackCtrl.config.mapStateToProps?.(state)).toMatchObject({
    disabled: false,
  });
});

/* --------------------------------------------------------------------------
 * Dataset B loaded: X-axis map, shared time grain, Query B datasource wrap
 * ------------------------------------------------------------------------ */

const datasetB = {
  type: 'table',
  table_name: 'orders',
  columns: [
    {
      column_name: 'order_date',
      is_dttm: true,
      groupby: true,
      type_generic: 2,
    },
    {
      column_name: 'region',
      is_dttm: false,
      groupby: true,
      type_generic: 1,
    },
  ],
  metrics: [{ metric_name: 'sum__spend', expression: 'SUM(spend)' }],
  time_grain_sqla: [
    ['P1D', 'Day'],
    ['P1W', 'Week'],
  ],
} as unknown as Dataset;

const secondaryState = (overrides: Record<string, unknown> = {}) =>
  ({
    datasource: datasetA,
    controls: {},
    form_data: {
      use_secondary_dataset: true,
      datasource_b: '42__table',
      x_axis: 'ds',
      x_axis_b: 'order_date',
      ...overrides,
    },
  }) as unknown as ControlPanelsContainerProps;

test('datasource_b is shown only when Use a different dataset is on', () => {
  const datasourceBCtrl = getControl('datasource_b') as unknown as {
    config: {
      visibility: (props: ControlPanelsContainerProps) => boolean;
      shouldMapStateToProps: () => boolean;
      mapStateToProps: (state: unknown) => {
        currentXAxisB?: unknown;
        sharedXAxis?: unknown;
        primaryDataset?: Dataset;
      };
    };
  };
  expect(
    datasourceBCtrl.config.visibility({
      controls: { use_secondary_dataset: { value: true } },
      form_data: {},
    } as unknown as ControlPanelsContainerProps),
  ).toBe(true);
  expect(
    datasourceBCtrl.config.visibility({
      controls: { use_secondary_dataset: { value: false } },
      form_data: {},
    } as unknown as ControlPanelsContainerProps),
  ).toBe(false);
  expect(datasourceBCtrl.config.shouldMapStateToProps()).toBe(true);
  expect(
    datasourceBCtrl.config.mapStateToProps(
      secondaryState({ x_axis_b: 'order_date', x_axis: 'ds' }),
    ),
  ).toMatchObject({
    currentXAxisB: 'order_date',
    sharedXAxis: 'ds',
  });
});

test('datasource_b is required while Use a different dataset is on', () => {
  const datasourceBCtrl = getControl('datasource_b') as unknown as {
    config: {
      validationDependencies?: string[];
      mapStateToProps: (state: unknown) => { validators?: unknown[] };
    };
  };
  expect(datasourceBCtrl.config.validationDependencies).toEqual([
    'use_secondary_dataset',
  ]);
  expect(
    datasourceBCtrl.config.mapStateToProps({
      controls: { use_secondary_dataset: { value: true } },
    }).validators,
  ).toHaveLength(1);
  expect(
    datasourceBCtrl.config.mapStateToProps({
      controls: { use_secondary_dataset: { value: false } },
    }).validators,
  ).toEqual([]);
});

test('x_axis_b lists Dataset B columns and validates the shared axis once loaded', () => {
  datasetMetadataCache.set('42__table', datasetB);
  const xAxisBCtrl = getControl('x_axis_b') as unknown as MappedControl;
  expect(xAxisBCtrl.config.shouldMapStateToProps?.()).toBe(true);

  const valid = xAxisBCtrl.config.mapStateToProps(secondaryState(), {
    value: 'order_date',
  });
  expect(valid.choices).toEqual([['order_date', 'order_date']]);
  expect(valid.externalValidationErrors).toEqual([]);

  const missing = xAxisBCtrl.config.mapStateToProps(
    secondaryState({ x_axis_b: '' }),
    { value: '' },
  );
  expect(missing.externalValidationErrors).toEqual([
    'Select the Dataset B column for the X-axis.',
  ]);

  const incompatible = xAxisBCtrl.config.mapStateToProps(
    secondaryState({ x_axis_b: 'region' }),
    { value: 'region' },
  );
  expect(incompatible.externalValidationErrors?.[0]).toMatch(/temporal/i);
});

test('x_axis_b becomes visible once Dataset B metadata is ready', () => {
  const xAxisBCtrl = getControl('x_axis_b') as unknown as VisibilityControl;
  expect(xAxisBCtrl.config.visibility(secondaryState())).toBe(false);
  datasetMetadataCache.set('42__table', datasetB);
  expect(xAxisBCtrl.config.visibility(secondaryState())).toBe(true);
});

test('time grain narrows to grains shared with Dataset B', () => {
  datasetMetadataCache.set('42__table', datasetB);
  const timeGrainCtrl = getControl(
    'time_grain_sqla',
  ) as unknown as MappedControl;
  expect(timeGrainCtrl.config.shouldMapStateToProps?.()).toBe(true);

  const props = timeGrainCtrl.config.mapStateToProps(secondaryState(), {
    value: 'P1W',
  });
  expect(props.choices).toEqual([
    ['P1D', 'Day'],
    ['P1W', 'Week'],
  ]);
  expect(props.externalValidationErrors).toEqual([]);

  const unsupported = timeGrainCtrl.config.mapStateToProps(secondaryState(), {
    value: 'P1M',
  });
  expect(unsupported.choices).toEqual(
    expect.arrayContaining([
      ['P1D', 'Day'],
      ['P1W', 'Week'],
      ['P1M', 'Month'],
    ]),
  );
  expect(unsupported.externalValidationErrors?.length).toBeGreaterThan(0);
});

test('Query B groupby maps columns from Dataset B once its metadata is cached', () => {
  datasetMetadataCache.set('42__table', datasetB);
  const groupbyBCtrl = getControl('groupby_b') as unknown as {
    config: {
      disableStash?: boolean;
      shouldMapStateToProps: () => boolean;
      mapStateToProps: (state: unknown) => {
        options?: unknown;
        columns?: unknown;
      };
      visibility: (props: ControlPanelsContainerProps) => boolean;
    };
  };
  expect(groupbyBCtrl.config.disableStash).toBe(true);
  expect(groupbyBCtrl.config.shouldMapStateToProps()).toBe(true);
  expect(groupbyBCtrl.config.visibility(secondaryState())).toBe(true);

  const mapped = groupbyBCtrl.config.mapStateToProps(secondaryState());
  expect(mapped).toEqual(
    expect.objectContaining({
      options: datasetB.columns,
      savedMetrics: datasetB.metrics,
    }),
  );
});

test('formula_label visibility follows the formula switch', () => {
  const labelCtrl = getControl('formula_label') as unknown as LockedControl;
  expect(labelCtrl.config.shouldMapStateToProps?.()).toBeUndefined();
  expect(
    labelCtrl.config.visibility?.(formulaState({ formula_enabled: true })),
  ).toBe(true);
  expect(
    labelCtrl.config.visibility?.(formulaState({ formula_enabled: false })),
  ).toBe(false);
});

test('formula and stack shouldMapStateToProps always recompute', () => {
  const formulaCtrl = getControl('formula_enabled') as unknown as LockedControl;
  const formulaText = getControl('formula') as unknown as LockedControl;
  const stackCtrl = getControl('stack') as unknown as LockedControl;
  expect(formulaCtrl.config.shouldMapStateToProps?.()).toBe(true);
  expect(formulaText.config.shouldMapStateToProps?.()).toBe(true);
  expect(stackCtrl.config.shouldMapStateToProps?.()).toBe(true);
});

test('formDataOverrides keeps Query B metrics and columns out of Query A', () => {
  const overrides = config.formDataOverrides!;
  const result = overrides({
    metrics_b: ['sum__spend'],
    groupby_b: ['country'],
  } as unknown as QueryFormData);

  expect(result.metrics).toEqual(['count']);
  expect(result.groupby).toEqual(['gender']);
  expect(mockStandardizedControls.metrics).toEqual(['sum__spend']);
  expect(mockStandardizedControls.columns).toEqual(['country']);
});

test('secondary dataset loading control is a React component', () => {
  const loadingCtrl = getControl('secondary_dataset_loading') as unknown as {
    config: { type: ComponentType };
  };
  expect(typeof loadingCtrl.config.type).toBe('function');
  // Invoke the component function with a stubbed Loading child path covered by
  // the secondary-dataset component suite; here we only assert wiring.
  expect(loadingCtrl.config.type.name).toMatch(/SecondaryDatasetLoading/i);
});

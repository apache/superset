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
import { DatasourceType, validateNonEmpty } from '@superset-ui/core';
import {
  ControlPanelsContainerProps,
  ControlPanelState,
  ControlSetItem,
  ControlState,
  Dataset,
  TestDataset,
  expandControlConfig,
  semanticSortMetricError,
  semanticSortMetricNote,
  sharedControls,
} from '@superset-ui/chart-controls';
import controlPanel, {
  MAX_DENSITY_BANDWIDTH,
  MIN_DENSITY_BANDWIDTH,
} from '../../src/BoxPlot/controlPanel';

type NamedControl = {
  name: string;
  config: {
    default?: unknown;
    label?: string;
    options?: [string, string][];
    renderTrigger?: boolean;
    validators?: ((
      value: unknown,
      state?: { hasDensity: boolean },
    ) => string | false)[];
    visibility?: (props: ControlPanelsContainerProps) => boolean;
  };
};

const controlName = (control: unknown) =>
  typeof control === 'object' && control !== null && 'name' in control
    ? (control as { name: string }).name
    : control;

const queryRowNames = () =>
  controlPanel.controlPanelSections[0]!.controlSetRows.flat().map(controlName);

const allControls = () =>
  controlPanel.controlPanelSections
    .flatMap(section => section?.controlSetRows ?? [])
    .flat();

const allControlNames = () => allControls().map(controlName);

const getControl = (name: string): NamedControl => {
  const found = allControls().find(control => controlName(control) === name);
  if (!found) {
    throw new Error(`control ${name} not found`);
  }
  return found as unknown as NamedControl;
};

const withStyle = (value?: string) =>
  ({
    controls: value === undefined ? {} : { distribution_style: { value } },
  }) as unknown as ControlPanelsContainerProps;

const validate = (value: unknown) =>
  getControl('density_bandwidth')
    .config.validators!.map(validator => validator(value, { hasDensity: true }))
    .find(Boolean) ?? false;

const getColumnsInitialValue = (datasource: Dataset) => {
  const initialValue = controlPanel.controlOverrides?.columns
    ?.initialValue as unknown as (
    control: ControlState,
    state: ControlPanelState | null,
  ) => unknown;

  return initialValue(
    { value: [] } as unknown as ControlState,
    {
      datasource,
    } as ControlPanelState,
  );
};

test('columns defaults to the default temporal column of the datasource', () => {
  expect(getColumnsInitialValue(TestDataset)).toEqual(['ds']);
});

test('columns stays empty when the datasource has no temporal column', () => {
  const value = getColumnsInitialValue({
    ...TestDataset,
    columns: [],
    main_dttm_col: undefined,
  } as unknown as Dataset);

  expect(value).toEqual([]);
  // an empty value must be flagged as required rather than silently accepted
  expect(validateNonEmpty(value)).toBeTruthy();
});

const semanticView = {
  id: 7,
  type: DatasourceType.SemanticView,
  columns: [{ column_name: 'customer' }],
  metrics: [
    { metric_name: 'orders', expression: 'orders' },
    { metric_name: 'revenue', expression: 'revenue' },
  ],
} as unknown as Dataset;

type SortConfig = Record<string, any>;

const findControlConfig = (name: string): SortConfig | undefined => {
  const control = controlPanel.controlPanelSections
    .flatMap(section => section?.controlSetRows ?? [])
    .flat()
    .map(item => expandControlConfig(item as ControlSetItem, sharedControls))
    .find(
      item =>
        !!item &&
        typeof item === 'object' &&
        'name' in item &&
        item.name === name,
    ) as { config?: SortConfig } | undefined;
  return control?.config;
};

// The chart queries `orders`; the series limit metric is set to `revenue`.
const mapSemanticViewState = (config: SortConfig) => {
  const state = {
    datasource: semanticView,
    form_data: { metrics: ['orders'] },
    controls: {},
  } as unknown as ControlPanelState;
  const controlState = { ...config, value: 'revenue' } as ControlState;
  return {
    props: config.mapStateToProps(state, controlState),
    description:
      typeof config.description === 'function'
        ? config.description(state, controlState)
        : config.description,
  };
};

const savedMetricNames = (props: { savedMetrics: { metric_name: string }[] }) =>
  props.savedMetrics.map(metric => metric.metric_name);

test('series limit metric offers every metric on a semantic view', () => {
  // It only ranks which series to keep, so it may use a metric off the chart.
  const config = findControlConfig('series_limit_metric')!;
  const { props, description } = mapSemanticViewState(config);

  expect(savedMetricNames(props)).toEqual(['orders', 'revenue']);
  expect(props.externalValidationErrors).toBeUndefined();
  expect(description).not.toContain(semanticSortMetricNote());
  // Removing a metric from the chart must not clear it either.
  expect(config.selectedMetricControls ?? null).toBeNull();
});

test('the shared series limit metric stays restricted for other charts', () => {
  const { props } = mapSemanticViewState(sharedControls.series_limit_metric);

  expect(savedMetricNames(props)).toEqual(['orders']);
  expect(props.externalValidationErrors).toEqual([semanticSortMetricError()]);
});

test('distribution style offers Box and Violin and defaults to Box', () => {
  const { config } = getControl('distribution_style');
  expect(config.default).toBe('box');
  expect(config.options?.map(([value]) => value)).toEqual([
    'box',
    'violin',
    'ridgeline',
  ]);
});

test('distribution style sits directly above the whisker options', () => {
  const names = queryRowNames();
  expect(names.indexOf('distribution_style')).toBe(
    names.indexOf('whiskerOptions') - 1,
  );
});

test('violin-only controls are hidden for box and for saved charts without a style', () => {
  ['density_bandwidth', 'show_inner_box'].forEach(name => {
    const { visibility } = getControl(name).config;
    expect(visibility!(withStyle('box'))).toBe(false);
    expect(visibility!(withStyle())).toBe(false);
  });
});

test('violin-only controls appear when violin is selected', () => {
  ['density_bandwidth', 'show_inner_box'].forEach(name => {
    expect(getControl(name).config.visibility!(withStyle('violin'))).toBe(true);
  });
});

test('ridgeline shows curve smoothness and overlap but not the inner box', () => {
  const visible = (name: string, style?: string) =>
    getControl(name).config.visibility!(withStyle(style));
  expect(visible('density_bandwidth', 'ridgeline')).toBe(true);
  expect(visible('ridgeline_overlap', 'ridgeline')).toBe(true);
  expect(visible('show_inner_box', 'ridgeline')).toBe(false);
  expect(visible('ridgeline_overlap', 'violin')).toBe(false);
  expect(visible('ridgeline_overlap')).toBe(false);
});

test('curve smoothness accepts its presets and typed decimals', () => {
  [0.5, 1, 1.5, 2, '0.75', MIN_DENSITY_BANDWIDTH].forEach(value => {
    expect(validate(value)).toBe(false);
  });
});

test('curve smoothness rejects values that are not numbers', () => {
  ['', 'abc', null].forEach(value => {
    expect(validate(value)).toEqual(
      expect.stringContaining('Curve smoothness'),
    );
  });
});

test('curve smoothness rejects zero, negatives and values below the minimum', () => {
  [0, -1, '0.05'].forEach(value => {
    expect(validate(value)).toEqual(
      expect.stringContaining(String(MIN_DENSITY_BANDWIDTH)),
    );
  });
});

test('show inner box defaults on and redraws without a new query', () => {
  const { config } = getControl('show_inner_box');
  expect(config.default).toBe(true);
  expect(config.renderTrigger).toBe(true);
  expect(config.label).toBe('Show inner box');
});

test('curve smoothness accepts the maximum and rejects values above it', () => {
  expect(validate(MAX_DENSITY_BANDWIDTH)).toBe(false);
  [5.1, '10', 100].forEach(value => {
    expect(validate(value)).toEqual(
      expect.stringContaining(`cannot exceed ${MAX_DENSITY_BANDWIDTH}`),
    );
  });
});

test('violin settings sit directly below the whisker options', () => {
  const names = queryRowNames();
  const whiskers = names.indexOf('whiskerOptions');
  expect(names.slice(whiskers + 1, whiskers + 3)).toEqual([
    'density_bandwidth',
    'show_inner_box',
  ]);
  expect(names[whiskers + 3]).toBe('ridgeline_overlap');
});

test('distribution style and curve smoothness trigger a new query', () => {
  ['distribution_style', 'density_bandwidth'].forEach(name => {
    expect(getControl(name).config.renderTrigger).toBeFalsy();
  });
});

test('curve smoothness defaults to 1 and there is no curve detail setting', () => {
  expect(getControl('density_bandwidth').config.default).toBe(1);
  expect(allControlNames()).not.toContain('density_points');
});

const props = (mode?: string, style?: string) =>
  ({
    controls: {
      stats_input: { value: mode },
      distribution_style: { value: style },
    },
  }) as unknown as ControlPanelsContainerProps;
const statControls = [
  'lower_whisker_column',
  'q1_column',
  'median_column',
  'q3_column',
  'upper_whisker_column',
  'mean_column',
  'count_column',
  'outliers_column',
];
const requiredStatControls = statControls.slice(0, 5);
const calculatedOnly = [
  'columns',
  'time_grain_sqla',
  'metrics',
  'series_limit',
  'series_limit_metric',
  'distribution_style',
  'whiskerOptions',
];
const configOf = (name: string): SortConfig => {
  const item = allControls().find(control => controlName(control) === name);
  return (
    expandControlConfig(
      item as ControlSetItem,
      controlPanel.controlOverrides,
    ) as { config: SortConfig }
  ).config;
};
const errors = (name: string, mode: string, value: unknown) =>
  (configOf(name).validators as ((...args: unknown[]) => unknown)[])
    .map(validator =>
      validator(value, {
        isPrecomputed: mode === 'precomputed',
      }),
    )
    .find(Boolean) ?? false;

test('statistics source defaults to the calculated mode', () => {
  expect(getControl('stats_input').config.default).toBe('calculated');
  expect(getControl('stats_input').config.options?.[0]).toEqual([
    'calculated',
    'Calculated',
  ]);
  expect(queryRowNames()[0]).toBe('stats_input');
});

test('statistics source shows the statistic columns only when precomputed', () => {
  statControls.forEach(name => {
    expect(configOf(name).visibility(props('precomputed'))).toBe(true);
    expect(configOf(name).visibility(props())).toBe(false);
  });
});

test('statistics source hides the calculation controls when precomputed', () => {
  calculatedOnly.forEach(name => {
    const config = configOf(name);
    expect(config.visibility(props('precomputed'))).toBe(false);
  });
  ['columns', 'metrics', 'series_limit', 'whiskerOptions'].forEach(name => {
    expect(configOf(name).visibility(props())).toBe(true);
  });
});

test.each(['violin', 'ridgeline'])(
  'precomputed mode ignores saved %s controls',
  style => {
    const state = props('precomputed', style);
    ['density_bandwidth', 'show_inner_box', 'ridgeline_overlap'].forEach(
      name => {
        expect(configOf(name).visibility(state)).toBe(false);
      },
    );
    const { hasDensity } = configOf('density_bandwidth').mapStateToProps({
      form_data: { stats_input: 'precomputed', distribution_style: style },
    });
    expect(hasDensity).toBe(false);
  },
);

test('statistics source hides the row limit when precomputed and resets it to its default', () => {
  const config = configOf('row_limit');
  expect(config.visibility(props('precomputed'))).toBe(false);
  expect(config.visibility(props())).toBe(true);
  expect(config.resetOnHide).not.toBe(false);
});

test('statistics source requires the metrics and columns only when calculating', () => {
  ['columns', 'metrics'].forEach(name => {
    expect(errors(name, 'calculated', [])).toBeTruthy();
    expect(errors(name, 'precomputed', [])).toBe(false);
  });
});

test('statistics source requires the dimensions only when precomputed', () => {
  expect(errors('groupby', 'precomputed', [])).toBeTruthy();
  expect(errors('groupby', 'precomputed', ['team'])).toBe(false);
  expect(errors('groupby', 'calculated', [])).toBe(false);
});

test('statistics source requires the five core statistics only when precomputed', () => {
  requiredStatControls.forEach(name => {
    expect(errors(name, 'precomputed', null)).toBeTruthy();
    expect(errors(name, 'precomputed', 'col')).toBe(false);
    expect(errors(name, 'calculated', null)).toBe(false);
  });
});

test('statistics source keeps the values of controls hidden by the other mode', () => {
  [
    ...calculatedOnly.filter(name => name !== 'distribution_style'),
    ...statControls,
  ].forEach(name => {
    expect(configOf(name).resetOnHide).toBe(false);
  });
});

const datasource = {
  columns: [{ column_name: 'Q1' }, { column_name: 'Median' }],
} as unknown as Dataset;
const stateOf = (
  statsInput: string | undefined,
  extra: Record<string, unknown> = {},
) =>
  ({
    datasource,
    form_data: { stats_input: statsInput },
    ...extra,
  }) as unknown as ControlPanelState;
const mapped = (
  name: string,
  state: ControlPanelState,
  value: unknown = undefined,
) => configOf(name).mapStateToProps(state, { value } as ControlState);

test('default column mapping maps a new precomputed chart from same-named columns, ignoring case', () => {
  expect(mapped('q1_column', stateOf('precomputed')).value).toBe('Q1');
  expect(mapped('median_column', stateOf('precomputed')).value).toBe('Median');
});

test('default column mapping maps when the mode changes to precomputed, not before', () => {
  statControls.forEach(name => {
    const { shouldMapStateToProps, validationDependencies } = configOf(name);
    expect(validationDependencies).toContain('stats_input');
    expect(
      shouldMapStateToProps(stateOf('calculated'), stateOf('precomputed')),
    ).toBe(true);
    expect(
      shouldMapStateToProps(stateOf('precomputed'), stateOf('precomputed')),
    ).toBe(false);
  });
  expect(mapped('q1_column', stateOf('calculated')).value).toBeUndefined();
  expect(mapped('q1_column', stateOf('precomputed')).value).toBe('Q1');
});

test('default column mapping leaves a saved chart, a set value and an unmatched column alone', () => {
  expect(
    mapped('q1_column', stateOf('precomputed', { slice: { slice_id: 3 } }))
      .value,
  ).toBeUndefined();
  expect(
    mapped(
      'q1_column',
      stateOf('precomputed', {
        form_data: { stats_input: 'precomputed', slice_id: 3 },
      }),
    ).value,
  ).toBeUndefined();
  expect(
    mapped('q1_column', stateOf('precomputed'), 'mine').value,
  ).toBeUndefined();
  expect(
    mapped('q1_column', stateOf('precomputed'), null).value,
  ).toBeUndefined();
  expect(mapped('q3_column', stateOf('precomputed')).value).toBeUndefined();
});

test('default column mapping does not refill a control that held a value before the update', () => {
  const cleared = stateOf('precomputed', {
    controls: { q1_column: { value: 'Q1' } },
  });
  expect(mapped('q1_column', cleared).value).toBeUndefined();
  // a mode switch or a first open has no previous value, so it maps
  const switched = stateOf('precomputed', {
    controls: { q1_column: { value: undefined } },
  });
  expect(mapped('q1_column', switched).value).toBe('Q1');
  expect(mapped('q1_column', stateOf('precomputed')).value).toBe('Q1');
});

test('default column mapping puts no statistic column into a calculated chart', () => {
  statControls.forEach(name => {
    expect(mapped(name, stateOf(undefined))).not.toHaveProperty('value');
    expect(mapped(name, stateOf('calculated'))).not.toHaveProperty('value');
  });
});

test('statistics source keeps the optional statistics optional', () => {
  ['mean_column', 'count_column', 'outliers_column'].forEach(name => {
    expect(configOf(name).validators).toBeUndefined();
  });
});

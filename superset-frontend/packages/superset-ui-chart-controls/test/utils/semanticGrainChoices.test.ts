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

import { semanticGrainProps } from '../../src/utils/semanticGrainChoices';

const support = {
  grains: ['P1M'],
  allows_default_grain: false,
  omitted_grain: 'P1M',
  ungrained_filter: 'P1M',
};
const choices: [string, string][] = [
  ['P1D', 'Day'],
  ['P1W', 'Week'],
  ['P1M', 'Month'],
];
const state = {
  datasource: { type: 'semantic_view', time_grain_sqla: choices },
  controls: { x_axis: { value: 'event_time' } },
  compatibility: {
    status: 'verified',
    dimensionSupport: { event_time: support },
  },
};

test('narrows selected-axis grains to metric context without replacing a saved value', () => {
  expect(semanticGrainProps(state)).toEqual({
    choices: [['P1M', 'Month']],
    clearable: false,
  });
  expect(state.controls.x_axis.value).toBe('event_time');
});

test.each(['idle', 'loading', 'failed'])(
  'unknown support (%s) retains the catalog so a stale selection can be repaired',
  status => {
    expect(semanticGrainProps({ ...state, compatibility: { status } })).toEqual(
      { choices, clearable: true },
    );
  },
);

test('missing support retains selectable catalog choices', () => {
  expect(semanticGrainProps({ ...state, controls: {} }).choices).toEqual(
    choices,
  );
  expect(
    semanticGrainProps({
      ...state,
      compatibility: { status: 'verified', dimensionSupport: {} },
    }).choices,
  ).toEqual(choices);
});

test('native-only support remains clearable', () => {
  expect(
    semanticGrainProps({
      ...state,
      compatibility: {
        status: 'verified',
        dimensionSupport: {
          event_time: {
            ...support,
            grains: [],
            allows_default_grain: true,
            omitted_grain: 'native',
            ungrained_filter: 'native',
          },
        },
      },
    }),
  ).toEqual({ choices: [], clearable: true });
});

// Clearing the control omits the grain, so the provider's omitted_grain
// decides the query: only 'native' makes an empty control mean the raw value.
test.each([
  ['reject', false],
  ['P1M', false],
  ['native', true],
])(
  'a dimension allowing native values with omitted_grain %s is clearable: %s',
  (omitted_grain, clearable) => {
    expect(
      semanticGrainProps({
        ...state,
        compatibility: {
          status: 'verified',
          dimensionSupport: {
            event_time: {
              ...support,
              allows_default_grain: true,
              omitted_grain,
            },
          },
        },
      }).clearable,
    ).toBe(clearable);
  },
);

test('dataset choices and order remain unchanged', () => {
  expect(
    semanticGrainProps({
      ...state,
      datasource: { type: 'table', time_grain_sqla: choices },
    }),
  ).toEqual({ choices });
});

test('SQL datasets without grains keep the empty-choice behavior', () => {
  expect(semanticGrainProps({ datasource: { type: 'table' } })).toEqual({
    choices: [],
  });
});

test('unknown member evidence retains independent dimension grain support', () => {
  expect(
    semanticGrainProps({
      ...state,
      compatibility: {
        ...state.compatibility,
        status: 'unknown',
      },
    }),
  ).toEqual({ choices: [['P1M', 'Month']], clearable: false });
});

test('catalog and contextual lists narrow the bound axis, including known empty support', () => {
  const month = {
    id: 'P1M',
    kind: 'standard',
    label: 'Month',
    duration: 'P1M',
  } as const;
  const datasource = {
    ...state.datasource,
    columns: [{ column_name: 'event_time', grain_options: [month] }],
  };
  expect(
    semanticGrainProps({ datasource, controls: state.controls }).choices,
  ).toEqual([choices[2]]);
  expect(
    semanticGrainProps({
      ...state,
      datasource: {
        ...datasource,
        columns: [{ column_name: 'event_time', grain_options: [] }],
      },
    }).choices,
  ).toEqual([]);
  expect(
    semanticGrainProps({
      ...state,
      datasource,
      compatibility: {
        status: 'unknown',
        dimensionSupport: { event_time: { ...support, grain_options: [] } },
      },
    }),
  ).toEqual({ choices: [], clearable: false });
  expect(
    semanticGrainProps({
      ...state,
      datasource,
      compatibility: {
        status: 'verified',
        dimensionSupport: { event_time: { ...support, grain_options: null } },
      },
    }).choices,
  ).toEqual([choices[2]]);
  expect(
    semanticGrainProps({
      ...state,
      datasource: {
        ...datasource,
        columns: [{ column_name: 'event_time', grain_options: [month, month] }],
      },
    }).choices,
  ).toBeNull();
});

test.each(['table', 'pivot_table_v2', 'sunburst_v2'])(
  '%s keeps legacy choices, not a single field catalog',
  viz_type => {
    expect(
      semanticGrainProps({
        datasource: {
          ...state.datasource,
          columns: [{ column_name: 'event_time', grain_options: [] }],
        },
        controls: state.controls,
        form_data: { viz_type },
      }).choices,
    ).toEqual(choices);
  },
);

test('an adhoc axis resolves support by its SQL expression', () => {
  expect(
    semanticGrainProps({
      ...state,
      controls: {
        x_axis: { value: { label: 'Event', sqlExpression: 'event_time' } },
      },
    }),
  ).toEqual({ choices: [['P1M', 'Month']], clearable: false });
});

test('an axis object without a SQL expression keeps the catalog', () => {
  expect(
    semanticGrainProps({
      ...state,
      controls: { x_axis: { value: { label: 'Event' } } },
    }),
  ).toEqual({ choices, clearable: true });
});

test('verified support without catalog grains reports no choices', () => {
  expect(
    semanticGrainProps({
      ...state,
      datasource: { type: 'semantic_view' },
    }),
  ).toEqual({ choices: null, clearable: false });
});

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
  ControlConfig,
  ControlPanelConfig,
  ControlPanelState,
  ControlState,
  expandControlConfig,
} from '@superset-ui/chart-controls';
import { DatasourceType } from '@superset-ui/core';
import { findControlItem } from './getControlConfig';
// Reached through the plugins' source, as in `exploreReducer.test.ts`.
import agGridControlPanel from '../../../plugins/plugin-chart-ag-grid-table/src/controlPanel';
import handlebarsControlPanel from '../../../plugins/plugin-chart-handlebars/src/plugin/controlPanel';
import bubbleControlPanel from '../../../plugins/plugin-chart-echarts/src/Bubble/controlPanel';
import butterflyControlPanel from '../../../plugins/plugin-chart-echarts/src/Butterfly/controlPanel';
import mixedControlPanel from '../../../plugins/plugin-chart-echarts/src/MixedTimeseries/controlPanel';
import parallelControlPanel from '../../../plugins/plugin-chart-parallel-coordinates/src/controlPanel';
import tableControlPanel from '../../../plugins/plugin-chart-table/src/controlPanel';

import linePanel from '../../../plugins/plugin-chart-echarts/src/Timeseries/Regular/Line/controlPanel';
import barPanel from '../../../plugins/plugin-chart-echarts/src/Timeseries/Regular/Bar/controlPanel';
import areaPanel from '../../../plugins/plugin-chart-echarts/src/Timeseries/Area/controlPanel';
import stepPanel from '../../../plugins/plugin-chart-echarts/src/Timeseries/Step/controlPanel';
import smoothPanel from '../../../plugins/plugin-chart-echarts/src/Timeseries/Regular/SmoothLine/controlPanel';
import scatterPanel from '../../../plugins/plugin-chart-echarts/src/Timeseries/Regular/Scatter/controlPanel';

const metrics = ['m1', 'm2', 'm3', 'm4'].map(metric_name => ({
  metric_name,
  expression: metric_name,
}));

const datasourceOf = (type: DatasourceType) => ({
  id: 7,
  type,
  columns: ['customer', 'region', 'country'].map(column_name => ({
    column_name,
  })),
  metrics,
});

function controlConfig(panel: ControlPanelConfig, name: string) {
  const item = expandControlConfig(
    findControlItem(panel.controlPanelSections, name),
    panel.controlOverrides ?? {},
  );
  const config = item && 'config' in item ? item.config : null;
  if (!config) throw new Error(`no ${name} control`);
  return config as ControlConfig;
}

function mapState(
  config: ControlConfig,
  type: DatasourceType,
  formData: Record<string, unknown>,
  controls: Record<string, unknown> = {},
  value: string | null = null,
) {
  const state = {
    datasource: datasourceOf(type),
    form_data: formData,
    controls,
  } as unknown as ControlPanelState;
  return config.mapStateToProps!(state, {
    ...config,
    value,
  } as unknown as ControlState);
}

const offered = (props: Record<string, unknown>) =>
  (props.savedMetrics as { metric_name: string }[]).map(m => m.metric_name);

test.each([
  {
    chart: 'Bubble',
    panel: bubbleControlPanel,
    control: 'orderby',
    formData: { x: 'm1', y: 'm2', size: 'm3', metrics: ['m4'] },
    expected: ['m1', 'm2', 'm3'],
  },
  {
    chart: 'Butterfly',
    panel: butterflyControlPanel,
    control: 'orderby',
    formData: { left_metric: 'm1', right_metric: 'm2', metric: 'm4' },
    expected: ['m1', 'm2'],
  },
  {
    chart: 'Parallel Coordinates',
    panel: parallelControlPanel,
    control: 'timeseries_limit_metric',
    formData: { metrics: ['m1'], secondary_metric: 'm3' },
    expected: ['m1', 'm3'],
  },
  {
    chart: 'Mixed Timeseries (query A)',
    panel: mixedControlPanel,
    control: 'timeseries_limit_metric',
    formData: { metrics: ['m1'], metrics_b: ['m2'] },
    expected: ['m1'],
  },
  {
    chart: 'Mixed Timeseries (query B)',
    panel: mixedControlPanel,
    control: 'timeseries_limit_metric_b',
    formData: { metrics: ['m1'], metrics_b: ['m2'] },
    expected: ['m2'],
  },
  {
    chart: 'Table',
    panel: tableControlPanel,
    control: 'timeseries_limit_metric',
    formData: { metrics: ['m1'], percent_metrics: ['m2'] },
    expected: ['m1', 'm2'],
  },
  {
    chart: 'Handlebars',
    panel: handlebarsControlPanel,
    control: 'timeseries_limit_metric',
    formData: { metrics: ['m1'], percent_metrics: ['m2'] },
    expected: ['m1'],
  },
  {
    chart: 'AG Grid Table',
    panel: agGridControlPanel,
    control: 'timeseries_limit_metric',
    formData: { metrics: ['m1'], percent_metrics: ['m2'] },
    expected: ['m1', 'm2'],
  },
])(
  '$chart Sort by offers only its own metrics on a semantic view',
  ({ panel, control, formData, expected }) => {
    const config = controlConfig(panel, control);

    expect(
      offered(mapState(config, DatasourceType.SemanticView, formData)),
    ).toEqual(expected);
    expect(offered(mapState(config, DatasourceType.Table, formData))).toEqual([
      'm1',
      'm2',
      'm3',
      'm4',
    ]);
  },
);

test.each([
  ['AG Grid Table', agGridControlPanel],
  ['Handlebars', handlebarsControlPanel],
])(
  '%s raw Ordering offers only the selected columns on a semantic view',
  (_, panel) => {
    const config = controlConfig(panel, 'order_by_cols');
    const controls = { all_columns: { value: ['customer', 'region'] } };

    expect(
      mapState(config, DatasourceType.SemanticView, {}, controls).choices,
    ).toEqual([
      ['["customer",true]', 'customer [asc]'],
      ['["customer",false]', 'customer [desc]'],
      ['["region",true]', 'region [asc]'],
      ['["region",false]', 'region [desc]'],
    ]);
  },
);

test('AG Grid raw Ordering on a dataset still offers every column', () => {
  const config = controlConfig(agGridControlPanel, 'order_by_cols');
  const controls = { all_columns: { value: ['customer'] } };

  expect(mapState(config, DatasourceType.Table, {}, controls).choices).toEqual(
    datasourceOf(DatasourceType.Table).columns,
  );
});

test.each([
  ['AG Grid Table', agGridControlPanel],
  ['Handlebars', handlebarsControlPanel],
])('%s columns refresh the raw Ordering choices', (_, panel) => {
  expect(controlConfig(panel, 'all_columns').rerender).toContain(
    'order_by_cols',
  );
});

test.each([
  ['Line', linePanel],
  ['Bar', barPanel],
  ['Area', areaPanel],
  ['Step', stepPanel],
  ['Smooth line', smoothPanel],
  ['Scatter', scatterPanel],
] as const)('%s Sort by accepts a queried tooltip-only metric', (_, panel) => {
  const config = controlConfig(panel, 'timeseries_limit_metric');
  const formData = { metrics: ['m1'], tooltip_metrics: ['m2'] };
  const props = mapState(
    config,
    DatasourceType.SemanticView,
    formData,
    {},
    'm2',
  );
  expect(offered(props)).toEqual(['m1', 'm2']);
  expect(props.externalValidationErrors).toEqual([]);
  expect(config.validationDependencies).toContain('tooltip_metrics');
  expect(
    mapState(config, DatasourceType.SemanticView, formData, {}, 'm3')
      .externalValidationErrors,
  ).toHaveLength(1);
});

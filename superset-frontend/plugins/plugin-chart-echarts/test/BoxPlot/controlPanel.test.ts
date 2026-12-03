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
import controlPanel from '../../src/BoxPlot/controlPanel';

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

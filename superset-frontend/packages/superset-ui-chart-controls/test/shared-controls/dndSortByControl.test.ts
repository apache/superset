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
import { DatasourceType } from '@superset-ui/core';
import { dndSortByControl } from '../../src/shared-controls/dndControls';
import {
  getSelectedMetricLabels,
  getSemanticSortMetricErrors,
  semanticSortMetricError,
  semanticSortMetricNote,
  sortBySelectedMetrics,
} from '../../src/utils/semanticViewSortMetrics';
import type { ControlPanelState, ControlState, Dataset } from '../../src/types';

const metrics = [
  { metric_name: 'orders', expression: 'orders' },
  { metric_name: 'large_orders', expression: 'large_orders' },
  { metric_name: 'revenue', expression: 'revenue' },
];

const semanticView = {
  id: 7,
  type: DatasourceType.SemanticView,
  columns: [{ column_name: 'customer' }],
  metrics,
} as unknown as Dataset;

const dataset = {
  ...semanticView,
  type: DatasourceType.Table,
} as unknown as Dataset;

function mapState(
  datasource: Dataset,
  formData: Record<string, unknown>,
  value: unknown = null,
  config: Record<string, unknown> = dndSortByControl,
) {
  const state = {
    datasource,
    form_data: formData,
    controls: {},
  } as unknown as ControlPanelState;
  const controlState = { ...config, value } as unknown as ControlState;
  return dndSortByControl.mapStateToProps!(state, controlState);
}

function savedMetricNames(props: Record<string, unknown>) {
  return (props.savedMetrics as { metric_name: string }[]).map(
    m => m.metric_name,
  );
}

function description(datasource: Dataset) {
  const { description: text } = dndSortByControl;
  return typeof text === 'function'
    ? text(
        { datasource, form_data: {} } as unknown as ControlPanelState,
        {} as ControlState,
      )
    : text;
}

test('a dataset offers every saved metric, whatever the chart shows', () => {
  const props = mapState(dataset, { metrics: ['large_orders'] }, 'revenue');

  expect(savedMetricNames(props)).toEqual([
    'orders',
    'large_orders',
    'revenue',
  ]);
  expect(props.externalValidationErrors).toBeUndefined();
});

test('a semantic view offers only the metrics already on the chart', () => {
  const props = mapState(semanticView, {
    metrics: ['large_orders'],
    percent_metrics: ['revenue'],
  });

  expect(savedMetricNames(props)).toEqual(['large_orders', 'revenue']);
});

test('a semantic view reads the single-metric control too', () => {
  const props = mapState(semanticView, { metric: 'orders' });

  expect(savedMetricNames(props)).toEqual(['orders']);
});

test('a semantic view with no metric on the chart offers nothing', () => {
  const props = mapState(semanticView, {});

  expect(savedMetricNames(props)).toEqual([]);
});

test('a chart can name the controls that hold its metrics', () => {
  const bubbleSort = {
    ...dndSortByControl,
    ...sortBySelectedMetrics(['x', 'y', 'size']),
  };
  const props = mapState(
    semanticView,
    { x: 'orders', size: 'revenue', metrics: ['large_orders'] },
    null,
    bubbleSort,
  );

  expect(savedMetricNames(props)).toEqual(['orders', 'revenue']);
  expect(bubbleSort.validationDependencies).toEqual([
    'x',
    'y',
    'size',
    'query_mode',
  ]);
});

test('the default sort control is rebuilt when the chart metrics change', () => {
  expect(dndSortByControl.validationDependencies).toEqual([
    'metrics',
    'metric',
    'percent_metrics',
    'query_mode',
  ]);
});

test('the semantic-view note shows only on semantic views', () => {
  expect(String(description(semanticView))).toContain(semanticSortMetricNote());
  expect(String(description(dataset))).not.toContain(semanticSortMetricNote());
  expect(semanticSortMetricNote()).toBe(
    'On semantic views you can sort only by metrics on the chart.',
  );
});

test('a saved sort by a metric not on the chart is flagged, not rewritten', () => {
  const props = mapState(semanticView, { metrics: ['large_orders'] }, 'orders');

  expect(props.externalValidationErrors).toEqual([semanticSortMetricError()]);
  expect(props).not.toHaveProperty('value');
  expect(semanticSortMetricError()).toBe(
    "Sort by must be one of the chart's metrics on this semantic view. Choose one or clear it.",
  );
});

test('a saved sort stored as a one-item list is checked the same way', () => {
  const props = mapState(semanticView, { metrics: ['large_orders'] }, [
    'orders',
  ]);

  expect(props.externalValidationErrors).toEqual([semanticSortMetricError()]);
});

test('a sort by a metric on the chart, or no sort, is valid', () => {
  expect(
    mapState(semanticView, { metrics: ['orders'] }, 'orders')
      .externalValidationErrors,
  ).toEqual([]);
  expect(
    mapState(semanticView, { metrics: ['orders'] }).externalValidationErrors,
  ).toEqual([]);
});

test('an adhoc metric on the chart is matched by its label', () => {
  const total = {
    expressionType: 'SQL',
    sqlExpression: 'SUM(x)',
    label: 'total',
  };
  // a SIMPLE metric with no column has no derivable label (getMetricLabel
  // throws), so it is skipped, not fatal
  const broken = { expressionType: 'SIMPLE', aggregate: 'SUM' };

  expect(
    mapState(semanticView, { metrics: [total, broken] }, total)
      .externalValidationErrors,
  ).toEqual([]);
  expect(
    mapState(semanticView, { metrics: [broken] }, total)
      .externalValidationErrors,
  ).toEqual([semanticSortMetricError()]);
});

test('a raw-records table ignores the hidden aggregate sort', () => {
  const props = mapState(
    semanticView,
    { query_mode: 'raw', metrics: ['large_orders'] },
    'orders',
  );

  expect(props.externalValidationErrors).toEqual([]);
});

test('a table with raw columns and no query mode counts as raw records', () => {
  const props = mapState(
    semanticView,
    { all_columns: ['customer'], metrics: ['large_orders'] },
    'orders',
  );

  expect(props.externalValidationErrors).toEqual([]);
});

test('without named controls, the default metric controls are read', () => {
  const formData = {
    metrics: ['orders'],
    metric: 'revenue',
    percent_metrics: ['large_orders'],
    groupby: ['customer'],
  };

  expect(getSelectedMetricLabels(formData)).toEqual([
    'orders',
    'revenue',
    'large_orders',
  ]);
  expect(getSemanticSortMetricErrors('revenue', formData)).toEqual([]);
  expect(getSemanticSortMetricErrors('profit', formData)).toEqual([
    semanticSortMetricError(),
  ]);
});

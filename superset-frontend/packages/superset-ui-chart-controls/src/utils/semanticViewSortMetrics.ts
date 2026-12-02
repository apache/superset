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
import { t } from '@apache-superset/core/translation';
import {
  DatasourceType,
  ensureIsArray,
  getMetricLabel,
  QueryFormMetric,
} from '@superset-ui/core';

/**
 * Sort by on semantic views.
 *
 * A semantic-layer provider can only sort by metrics that are in the query:
 * adding a metric just to sort by it can change which rows come back. So on a
 * semantic view, Sort by offers only the metrics already on the chart. This is
 * the default for every semantic view; a provider that could sort by other
 * metrics without changing the rows would need an opt-in feature first.
 * Datasets are unaffected.
 */

/** Controls that hold a chart's metrics, unless the chart names its own. */
export const DEFAULT_SELECTED_METRIC_CONTROLS = [
  'metrics',
  'metric',
  'percent_metrics',
];

// Translated when called, not at module load, so the user's language applies.
export const semanticSortMetricNote = () =>
  t('On semantic views you can sort only by metrics on the chart.');

export const semanticSortMetricError = () =>
  t(
    "Sort by must be one of the chart's metrics on this semantic view. Choose one or clear it.",
  );

type FormDataLike = Record<string, unknown> | null | undefined;

/**
 * Config for a Sort by control whose chart keeps its metrics in `controlNames`.
 * The same names rebuild the control when one of them changes.
 */
export const sortBySelectedMetrics = (controlNames: string[]) => ({
  selectedMetricControls: controlNames,
  validationDependencies: controlNames,
});

export const isSemanticViewDatasource = (
  datasource: { type?: string } | null | undefined,
) => datasource?.type === DatasourceType.SemanticView;

const metricLabels = (value: unknown) =>
  ensureIsArray(value as QueryFormMetric | QueryFormMetric[] | null)
    .filter(metric => metric != null && metric !== '')
    .map(metric => getMetricLabel(metric));

/** Labels of the metrics the chart queries, read from `controlNames`. */
export function getSelectedMetricLabels(
  formData: FormDataLike,
  controlNames: string[] = DEFAULT_SELECTED_METRIC_CONTROLS,
): string[] {
  return [
    ...new Set(controlNames.flatMap(name => metricLabels(formData?.[name]))),
  ];
}

/** The label a Sort by value names, if any (a one-item list counts). */
export const sortMetricLabel = (value: unknown): string | undefined =>
  metricLabels(value)[0];

/**
 * The validation error for a Sort by value that names a metric the chart does
 * not query. The value itself is kept, so a saved chart is not rewritten on
 * open. Charts with a query mode (Table, AG Grid) hide Sort by outside
 * aggregate mode, so a hidden value is not flagged there.
 */
export function getSemanticSortMetricErrors(
  value: unknown,
  formData: FormDataLike,
  controlNames: string[] = DEFAULT_SELECTED_METRIC_CONTROLS,
): string[] {
  const queryMode = formData?.query_mode;
  if (queryMode && queryMode !== 'aggregate') return [];
  const label = sortMetricLabel(value);
  return label === undefined ||
    getSelectedMetricLabels(formData, controlNames).includes(label)
    ? []
    : [semanticSortMetricError()];
}

type SortControlState = {
  value?: unknown;
  selectedMetricControls?: string[];
};

/**
 * Sort by controls to clear because `changedControl` just stopped selecting
 * the metric they sort by. Only a metric removed by this change clears a sort;
 * a value that was already stale keeps its validation error instead.
 */
export function getSortControlsToClear({
  datasource,
  controls,
  changedControl,
  previousFormData,
  nextFormData,
}: {
  datasource: { type?: string } | null | undefined;
  controls: Record<string, SortControlState | null | undefined>;
  changedControl: string;
  previousFormData: FormDataLike;
  nextFormData: FormDataLike;
}): string[] {
  if (!isSemanticViewDatasource(datasource)) return [];
  const stillSelected = new Set(metricLabels(nextFormData?.[changedControl]));
  const removed = metricLabels(previousFormData?.[changedControl]).filter(
    label => !stillSelected.has(label),
  );
  if (removed.length === 0) return [];

  return Object.entries(controls)
    .filter(([name, control]) => {
      const sources = control?.selectedMetricControls;
      if (name === changedControl || !sources?.includes(changedControl)) {
        return false;
      }
      const label = sortMetricLabel(control?.value);
      return (
        label !== undefined &&
        removed.includes(label) &&
        !getSelectedMetricLabels(nextFormData, sources).includes(label)
      );
    })
    .map(([name]) => name);
}

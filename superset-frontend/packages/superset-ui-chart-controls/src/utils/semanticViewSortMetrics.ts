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
  isPhysicalColumn,
  QueryFormColumn,
  QueryFormMetric,
  QueryFormOrderBy,
  QueryMode,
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
 * The same names, plus the Table charts' query mode (which decides whether the
 * sort is shown), rebuild the control when one of them changes.
 */
export const sortBySelectedMetrics = (controlNames: string[]) => ({
  selectedMetricControls: controlNames,
  validationDependencies: [...controlNames, 'query_mode'],
});

/**
 * Config for a metric control that only ranks which series to keep (a series
 * limit) and does not sort the rows, such as Box Plot's. The provider can rank
 * by any metric, so on a semantic view it keeps offering every metric.
 */
export const sortByAnyMetric = () => ({
  selectedMetricControls: null,
  validationDependencies: undefined,
});

export const isSemanticViewDatasource = (
  datasource: { type?: string } | null | undefined,
) => datasource?.type === DatasourceType.SemanticView;

/** Whether a Sort by control offers only the chart's metrics. */
export const isSortRestrictedToChartMetrics = (
  datasource: { type?: string } | null | undefined,
  controlState: { selectedMetricControls?: string[] | null } | undefined,
) =>
  isSemanticViewDatasource(datasource) &&
  controlState?.selectedMetricControls !== null;

// Saved metrics are names; anything else must carry a usable label.
const metricLabels = (value: unknown): string[] =>
  ensureIsArray(value as QueryFormMetric | QueryFormMetric[] | null).flatMap(
    metric => {
      if (typeof metric === 'string') return metric ? [metric] : [];
      try {
        return metric ? [getMetricLabel(metric)] : [];
      } catch {
        return [];
      }
    },
  );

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
  // Same inference as the Table charts: no explicit mode plus raw columns
  // means raw records.
  const queryMode =
    formData?.query_mode ??
    (ensureIsArray(formData?.all_columns).length > 0 ? QueryMode.Raw : null);
  if (queryMode && queryMode !== QueryMode.Aggregate) return [];
  const label = sortMetricLabel(value);
  return label === undefined ||
    getSelectedMetricLabels(formData, controlNames).includes(label)
    ? []
    : [semanticSortMetricError()];
}

type SortControlState = {
  value?: unknown;
  selectedMetricControls?: string[] | null;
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
  const dependants = Object.entries(controls).filter(
    ([name, control]) =>
      name !== changedControl &&
      control?.selectedMetricControls?.includes(changedControl),
  );
  if (dependants.length === 0) return [];
  const stillSelected = new Set(metricLabels(nextFormData?.[changedControl]));
  const removed = metricLabels(previousFormData?.[changedControl]).filter(
    label => !stillSelected.has(label),
  );
  if (removed.length === 0) return [];

  return dependants
    .filter(([, control]) => {
      const sources = control?.selectedMetricControls ?? [];
      const label = sortMetricLabel(control?.value);
      return (
        label !== undefined &&
        removed.includes(label) &&
        !getSelectedMetricLabels(nextFormData, sources).includes(label)
      );
    })
    .map(([name]) => name);
}

/**
 * Raw-records "Ordering" choices on a semantic view: ascending and descending
 * for each selected column, since a provider can only order by columns in the
 * query. Pair it with `rerender: ['order_by_cols']` on the columns control.
 */
export function semanticViewOrderByChoices(
  allColumns: unknown,
): [string, string][] {
  const selectedColumns = [
    ...new Set(
      ensureIsArray(allColumns as QueryFormColumn[] | null | undefined).filter(
        isPhysicalColumn,
      ),
    ),
  ];
  return selectedColumns.flatMap(column => [
    [JSON.stringify([column, true]), `${column} ${t('[asc]')}`],
    [JSON.stringify([column, false]), `${column} ${t('[desc]')}`],
  ]);
}

type OrderingControls =
  | Record<string, { value?: unknown } | null | undefined>
  | null
  | undefined;

/**
 * `mapStateToProps` result for a raw-records "Ordering" control on a semantic
 * view, for the chart `vizType`. A viz switch first builds the controls
 * against the previous chart's controls, and Explore sometimes rebuilds them
 * in one pass from an empty set. In both cases the Columns are missing or
 * belong to another chart, so the choices stay unset and the saved Ordering
 * is checked only against this chart's own Columns.
 */
export function semanticViewOrderByProps(
  controls: OrderingControls,
  vizType: string,
): { choices?: [string, string][] } {
  if (
    !controls?.all_columns ||
    (controls.viz_type && controls.viz_type.value !== vizType)
  ) {
    return {};
  }
  return { choices: semanticViewOrderByChoices(controls.all_columns.value) };
}

/**
 * A raw-records orderby on a semantic view, keeping only orderings on the
 * physical columns the query selects. A stored form_data (from the API, or
 * controls rebuilt in one pass) can carry an Ordering on a column that is
 * no longer selected, and providers may reject an ordering on a column the
 * query doesn't select.
 */
export function semanticViewRawOrderby(
  orderby: QueryFormOrderBy[] | null | undefined,
  columns: QueryFormColumn[] | null | undefined,
): QueryFormOrderBy[] {
  const selectedColumns = new Set(
    ensureIsArray(columns).filter(isPhysicalColumn),
  );
  return ensureIsArray(orderby).filter(
    ([column]) => isPhysicalColumn(column) && selectedColumns.has(column),
  );
}

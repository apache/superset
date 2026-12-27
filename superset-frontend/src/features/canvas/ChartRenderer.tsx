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
import { useEffect, useMemo, useState } from 'react';
import type { CanvasColors, CanvasRendererProps } from 'src/core/canvas/types';
import { t } from '@apache-superset/core/translation';
import {
  getClientErrorObject,
  type QueryFormData,
  type QueryObjectFilterClause,
  SupersetClient,
} from '@superset-ui/core';
import AssetChart from 'src/core/charts/AssetChart';
import { applyDefaultFormData } from 'src/explore/store';
import { globalTimeRange, runtimeFilters } from './echarts/chartData';
import { dataFilters } from './useWidgetRows';
import { WidgetError, WidgetSkeleton } from './WidgetStates';

/** What a canvas keeps of a saved chart: enough to draw it with its own settings. */
export interface SavedChart {
  vizType: string;
  datasourceId: number;
  datasourceType: string;
  params: Record<string, unknown>;
}

/** The chart's form data, as its `params` store it: a JSON object or nothing. */
const parseParams = (params: unknown): Record<string, unknown> => {
  if (typeof params !== 'string' || !params) return {};
  try {
    const parsed: unknown = JSON.parse(params);
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed)
      ? (parsed as Record<string, unknown>)
      : {};
  } catch {
    return {};
  }
};

const savedTimeColumnRange = (
  params: Record<string, unknown>,
): Record<string, unknown> => {
  const column = params.granularity_sqla;
  const filters = Array.isArray(params.adhoc_filters)
    ? (params.adhoc_filters as { subject?: unknown; comparator?: unknown }[])
    : [];
  if (
    column &&
    params.time_range === undefined &&
    filters.some(
      filter =>
        filter?.subject === column && filter?.comparator === 'No filter',
    )
  ) {
    return { ...params, time_range: 'No filter' };
  }
  return params;
};

/**
 * The saved params as a dashboard reads them (`Slice.form_data`): a legacy
 * `since`/`until` pair becomes `time_range`, and a time column filtered by
 * "No filter" gets that range, so the chart queries the same period.
 */
export function savedChartParams(raw: unknown): Record<string, unknown> {
  const params = parseParams(raw);
  if ('since' in params || 'until' in params) {
    const { since, until, ...rest } = params;
    return savedTimeColumnRange({
      ...rest,
      time_range: `${since || ''} : ${until || ''}`,
    });
  }
  return savedTimeColumnRange(params);
}

export async function fetchSavedChart(chartId: number): Promise<SavedChart> {
  const { json } = await SupersetClient.get({
    endpoint: `/api/v1/chart/${chartId}`,
  });
  const { result } = json as {
    result: {
      viz_type?: string;
      datasource_id?: number;
      datasource_type?: string;
      params?: string;
    };
  };
  return {
    vizType: result.viz_type ?? '',
    datasourceId: result.datasource_id ?? 0,
    datasourceType: result.datasource_type ?? 'table',
    params: savedChartParams(result.params),
  };
}

/**
 * The filter values reaching the chart as query filters on its own dataset,
 * as the placement data route applies them to a binding: a filter on another
 * dataset is left out rather than matched by column name.
 */
export function chartFilters(
  filters: CanvasRendererProps['filters'],
  chart: Pick<SavedChart, 'datasourceId' | 'datasourceType'>,
): QueryObjectFilterClause[] {
  // Canvas filters name a dataset by its tables id, which a semantic view
  // (or any non-table datasource) never matches.
  if (chart.datasourceType !== 'table') return [];
  return runtimeFilters(filters)
    .filter(filter => filter.datasetId === chart.datasourceId)
    .map((filter): QueryObjectFilterClause =>
      'timeRange' in filter
        ? { col: filter.column, op: 'TEMPORAL_RANGE', val: filter.timeRange }
        : {
            col: filter.column,
            op: filter.exclude ? 'NOT IN' : 'IN',
            val: filter.values,
          },
    );
}

/** The column a saved chart's `time_range` applies to, if it names one. */
const timeColumnOf = (params: SavedChart['params']): string | undefined => {
  const { granularity_sqla: granularity, x_axis: xAxis } = params as {
    granularity_sqla?: unknown;
    x_axis?: unknown;
  };
  if (typeof granularity === 'string' && granularity) return granularity;
  return typeof xAxis === 'string' && xAxis ? xAxis : undefined;
};

/**
 * The form data the chart is drawn from: its saved params with the control
 * panel's defaults filled in, as a dashboard hydrates its charts (a plugin
 * reads controls the chart never saved, such as a border color), the
 * identity its record carries (`slice_id` lets the server use the chart's
 * cache timeout), the canvas's colors, and the canvas's filters as
 * `extra_form_data`, the way a dashboard hands native filters to its charts.
 * A global `timeRange` becomes the chart's `time_range`, on its own time
 * column, as a dashboard's time range filter does, unless a time range
 * filter on the chart's dataset already applies: the server rewrites every
 * TEMPORAL_RANGE filter to `time_range`, so the global one would override it.
 * A time range filter on the chart's own time column becomes its `time_range`
 * too: the server replaces a TEMPORAL_RANGE filter on that column with the
 * chart's own range, which would drop the canvas's.
 */
export function chartFormData(
  chart: SavedChart,
  filters: QueryObjectFilterClause[],
  {
    chartId,
    colors,
    timeRange,
  }: { chartId?: number; colors?: CanvasColors; timeRange?: string } = {},
): QueryFormData {
  const saved = applyDefaultFormData({
    ...chart.params,
    viz_type: chart.vizType,
    datasource: `${chart.datasourceId}__${chart.datasourceType}`,
  } as Parameters<typeof applyDefaultFormData>[0]);
  const extra =
    saved.extra_form_data && typeof saved.extra_form_data === 'object'
      ? (saved.extra_form_data as Record<string, unknown>)
      : {};
  const savedLabelColors =
    saved.label_colors && typeof saved.label_colors === 'object'
      ? (saved.label_colors as Record<string, string>)
      : {};
  const labelColors = colors?.labelColors ?? {};
  const timeColumn = timeColumnOf(chart.params);
  const onTimeColumn = (clause: QueryObjectFilterClause) =>
    clause.op === 'TEMPORAL_RANGE' && clause.col === timeColumn;
  const ownRange = filters
    .filter(onTimeColumn)
    .map(clause => ('val' in clause ? clause.val : undefined))
    .pop();
  const queryFilters =
    ownRange === undefined
      ? filters
      : filters.filter(clause => !onTimeColumn(clause));
  const range = typeof ownRange === 'string' ? ownRange : timeRange;
  return {
    ...saved,
    ...(chartId ? { slice_id: chartId } : {}),
    ...(colors?.scheme ? { color_scheme: colors.scheme } : {}),
    ...(Object.keys(labelColors).length
      ? { label_colors: { ...savedLabelColors, ...labelColors } }
      : {}),
    extra_form_data: {
      ...extra,
      ...(queryFilters.length ? { filters: queryFilters } : {}),
      // The chart's own range wins over a range on another column: the
      // server sets every TEMPORAL_RANGE filter to one range either way.
      ...(range &&
      (ownRange !== undefined ||
        !queryFilters.some(({ op }) => op === 'TEMPORAL_RANGE'))
        ? { time_range: range }
        : {}),
    },
  } as QueryFormData;
}

const describe = async (error: unknown): Promise<string> => {
  if (error instanceof Error) return error.message;
  const { error: message } = await getClientErrorObject(
    error as Parameters<typeof getClientErrorObject>[0],
  );
  return message ?? t('Unknown error');
};

/**
 * Renders the `chart` widget: a saved chart drawn by its own plugin, narrowed
 * by the canvas filters on its dataset. The chart's record is read once per
 * id and the drawing is left to `AssetChart`, which runs the chart's query.
 */
export default function ChartRenderer(widget: CanvasRendererProps) {
  const { props, refreshKey, colors } = widget;
  const chartId =
    typeof props?.chartId === 'number' && props.chartId > 0
      ? props.chartId
      : undefined;
  const [attempt, setAttempt] = useState(0);
  const [state, setState] = useState<{
    chartId?: number;
    chart?: SavedChart;
    error?: string;
  }>({});

  useEffect(() => {
    if (!chartId) return undefined;
    let cancelled = false;
    setState({ chartId });
    fetchSavedChart(chartId)
      .then(chart => {
        if (!cancelled) setState({ chartId, chart });
      })
      .catch(async error => {
        const message = await describe(error);
        if (!cancelled) setState({ chartId, error: message });
      });
    return () => {
      cancelled = true;
    };
  }, [chartId, attempt]);

  const filters = dataFilters(widget);
  const timeRange = globalTimeRange(filters);
  const filtersKey = JSON.stringify([runtimeFilters(filters), timeRange]);
  const colorsKey = JSON.stringify(colors ?? null);
  const chart = state.chartId === chartId ? state.chart : undefined;
  // Identity is the signal `AssetChart` queries on: a new object per filter
  // change or refresh, the same one otherwise.
  const formData = useMemo(
    () =>
      chart
        ? chartFormData(chart, chartFilters(filters, chart), {
            chartId,
            colors,
            timeRange,
          })
        : null,
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [chart, chartId, filtersKey, colorsKey, refreshKey],
  );

  if (!chartId) {
    return <WidgetError title={t('This widget names no chart.')} />;
  }
  if (state.chartId === chartId && state.error) {
    return (
      <WidgetError
        message={state.error}
        onRetry={() => setAttempt(count => count + 1)}
      />
    );
  }
  if (!formData) return <WidgetSkeleton shape="chart" />;
  return <AssetChart formData={formData} height="100%" width="100%" />;
}

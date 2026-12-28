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
import { useCallback, useEffect, useMemo, useState } from 'react';
import rison from 'rison';
import {
  FeatureFlag,
  isFeatureEnabled,
  SupersetClient,
  type TimeRangeLimits,
} from '@superset-ui/core';
import {
  dashboardFilterLimits,
  type DashboardLimitsPayload,
  hasLimits,
  LIMIT_REQUEST_OPTIONS,
  tableDatasetId,
} from 'src/utils/timeRangeLimits';

type ChartDatasource = { id: number; form_data?: { datasource?: unknown } };

/** The limits of one Time Range filter of the report. */
export type ReportFilterLimits =
  | { status: 'off' }
  | { status: 'loading' }
  | { status: 'unavailable' }
  | { status: 'on'; limits: TimeRangeLimits };

/**
 * Which charts the report renders, as the server's report save check reads
 * them (`report_rendered_chart_ids`): the dashboard's charts and the charts
 * its layout places split into `rendered` and `hidden`, and whether a chart
 * the layout doesn't place renders.
 */
type RenderedCharts = {
  rendered: Set<number>;
  hidden: Set<number>;
  unplacedRendered: boolean;
};

type Loaded =
  | { status: 'loading' }
  | { status: 'failed' }
  | {
      status: 'loaded';
      payload: DashboardLimitsPayload;
      charts: Map<number, ChartDatasource> | null;
    };

type Rendered =
  | { status: 'loading' }
  | { status: 'failed' }
  | { status: 'loaded'; charts: RenderedCharts; dashboardId: number };

const OFF: ReportFilterLimits = { status: 'off' };
const UNAVAILABLE: ReportFilterLimits = { status: 'unavailable' };
const DATASOURCE = /^\d+__\w+$/;
// The keys of a report's dashboard state that pick the tabs it renders.
const PAGE_KEYS = ['anchor', 'hash', 'activeTabs'] as const;

class IncompleteResponse extends Error {}

const isObject = (value: unknown): value is Record<string, unknown> =>
  !!value && typeof value === 'object' && !Array.isArray(value);

const getResult = (endpoint: string) =>
  SupersetClient.get({ endpoint, ...LIMIT_REQUEST_OPTIONS }).then(
    ({ json }): unknown => (isObject(json) ? json.result : undefined),
  );

function limitsPayload(result: unknown): DashboardLimitsPayload {
  if (
    !isObject(result) ||
    !('global' in result) ||
    !('dashboard' in result) ||
    !Array.isArray(result.datasets)
  ) {
    throw new IncompleteResponse();
  }
  return result as DashboardLimitsPayload;
}

function chartsOf(result: unknown) {
  if (!Array.isArray(result)) {
    throw new IncompleteResponse();
  }
  return new Map(
    result
      .filter(
        (chart): chart is ChartDatasource =>
          isObject(chart) && Number.isInteger(chart.id),
      )
      .map(chart => [chart.id, chart]),
  );
}

const chartIds = (value: unknown) => {
  if (!Array.isArray(value) || !value.every(Number.isInteger)) {
    throw new IncompleteResponse();
  }
  return new Set(value as number[]);
};

function renderedChartsOf(result: unknown): RenderedCharts {
  if (!isObject(result) || typeof result.unplaced_rendered !== 'boolean') {
    throw new IncompleteResponse();
  }
  return {
    rendered: chartIds(result.rendered),
    hidden: chartIds(result.hidden),
    unplacedRendered: result.unplaced_rendered,
  };
}

async function loadLimits(dashboardId: number) {
  const payload = limitsPayload(
    await getResult(`/api/v1/dashboard/${dashboardId}/time_range_limits/`),
  );
  if (!payload.datasets.length) {
    return { payload, charts: null };
  }
  return {
    payload,
    charts: chartsOf(
      await getResult(`/api/v1/dashboard/${dashboardId}/charts`),
    ),
  };
}

/**
 * The parts of the report's dashboard state the server reads to pick the
 * tabs it renders, as rison. A key set to `undefined` is sent as `null`, so
 * it still hides the keys after it, as an `anchor` key does. The server
 * ignores them while `ALERT_REPORT_TABS` is off.
 */
function reportPages(dashboardState: unknown) {
  if (!isObject(dashboardState)) {
    return {};
  }
  return Object.fromEntries(
    PAGE_KEYS.filter(key => Object.hasOwn(dashboardState, key)).map(key => [
      key,
      dashboardState[key] ?? null,
    ]),
  );
}

const quoted = (value: string) =>
  `'${value.replace(/!/g, '!!').replace(/'/g, "!'")}'`;

/**
 * `value` as rison with every string quoted: the rison encoder leaves strings
 * such as `["TAB-1"]`, `[]` or `#h` bare, and the server's parser rejects them.
 */
function risonQuoted(value: unknown): string {
  if (typeof value === 'string') {
    return quoted(value);
  }
  if (Array.isArray(value)) {
    return `!(${value.map(risonQuoted).join(',')})`;
  }
  if (isObject(value)) {
    return `(${Object.entries(value)
      .filter(([, item]) => item !== undefined)
      .map(([key, item]) => `${quoted(key)}:${risonQuoted(item)}`)
      .join(',')})`;
  }
  return rison.encode(value ?? null);
}

const isRendered = (charts: RenderedCharts, chartId: number) =>
  charts.rendered.has(chartId) ||
  (!charts.hidden.has(chartId) && charts.unplacedRendered);

/**
 * The dataset ids of the charts in `chartsInScope` the report renders, or
 * `null` when one of them can't be mapped to its datasource.
 */
function renderedDatasets(
  charts: Map<number, ChartDatasource>,
  rendered: RenderedCharts,
  chartsInScope: number[] | undefined,
) {
  const scoped = chartsInScope ?? [
    ...new Set([...rendered.rendered, ...rendered.hidden, ...charts.keys()]),
  ];
  const datasetIds = new Set<number | null>();
  for (const chartId of scoped) {
    if (!isRendered(rendered, chartId)) {
      continue;
    }
    const datasource = charts.get(chartId)?.form_data?.datasource;
    if (typeof datasource !== 'string' || !DATASOURCE.test(datasource)) {
      return null;
    }
    const datasetId = tableDatasetId(datasource);
    if (datasetId !== null) {
      datasetIds.add(datasetId);
    }
  }
  return datasetIds;
}

/**
 * The limits of a report's dashboard Time Range filters (flag on only), as the
 * dashboard's own filter bar checks them: the global and dashboard policies
 * and the policies of the datasets of the charts in a filter's scope that the
 * report renders, as the server reports them for the report's tabs. Limits
 * that can't be loaded or come back incomplete, a dataset policy that failed
 * and a rendered chart in scope without a known datasource make the filter
 * `unavailable`; `retry` loads them again. While a tab change loads, the
 * last answer stays. With no `dashboardId` (no dashboard, or not a report)
 * every filter is `off`.
 */
export default function useDashboardFilterLimits(
  dashboardId: number | undefined,
  dashboardState: unknown,
) {
  const enabled =
    !!dashboardId && isFeatureEnabled(FeatureFlag.TimeRangeLimits);
  const [loaded, setLoaded] = useState<Loaded & { dashboardId?: number }>({
    status: 'loading',
  });
  const [rendered, setRendered] = useState<Rendered & { request?: string }>({
    status: 'loading',
  });
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (!enabled || !dashboardId) {
      return undefined;
    }
    let active = true;
    setLoaded({ status: 'loading', dashboardId });
    loadLimits(dashboardId)
      .then(({ payload, charts }) => {
        if (active) {
          setLoaded({ status: 'loaded', payload, charts, dashboardId });
        }
      })
      .catch(() => {
        if (active) {
          setLoaded({ status: 'failed', dashboardId });
        }
      });
    return () => {
      active = false;
    };
  }, [enabled, dashboardId, attempt]);

  const pages = useMemo(
    () => risonQuoted(reportPages(dashboardState)),
    [dashboardState],
  );
  const needsRendered =
    loaded.status === 'loaded' &&
    loaded.dashboardId === dashboardId &&
    !!loaded.charts;
  const request = `${dashboardId}:${pages}:${attempt}`;

  useEffect(() => {
    if (!needsRendered || !dashboardId) {
      return undefined;
    }
    let active = true;
    const query = `(dashboard_id:${dashboardId},dashboard_state:${pages})`;
    getResult(`/api/v1/report/rendered_charts/?q=${encodeURIComponent(query)}`)
      .then(result => {
        if (active) {
          setRendered({
            status: 'loaded',
            charts: renderedChartsOf(result),
            dashboardId,
            request,
          });
        }
      })
      .catch(() => {
        if (active) {
          setRendered({ status: 'failed', request });
        }
      });
    return () => {
      active = false;
    };
  }, [needsRendered, dashboardId, pages, request]);

  const retry = useCallback(() => setAttempt(current => current + 1), []);

  const limitsFor = useCallback(
    (chartsInScope: number[] | undefined): ReportFilterLimits => {
      if (!enabled) {
        return OFF;
      }
      if (loaded.dashboardId !== dashboardId || loaded.status === 'loading') {
        return { status: 'loading' };
      }
      if (loaded.status === 'failed') {
        return UNAVAILABLE;
      }
      const { payload, charts } = loaded;
      let datasetIds: Set<number | null> | null = null;
      if (charts) {
        const current =
          rendered.request === request ||
          (rendered.status === 'loaded' &&
            rendered.dashboardId === dashboardId);
        if (!current || rendered.status === 'loading') {
          return { status: 'loading' };
        }
        if (rendered.status === 'failed') {
          return UNAVAILABLE;
        }
        datasetIds = renderedDatasets(charts, rendered.charts, chartsInScope);
        if (
          !datasetIds ||
          payload.datasets.some(
            dataset => dataset.error && datasetIds?.has(dataset.id),
          )
        ) {
          return UNAVAILABLE;
        }
      }
      const limits = dashboardFilterLimits(payload, dashboardId, datasetIds);
      return hasLimits(limits.levels) ? { status: 'on', limits } : OFF;
    },
    [enabled, loaded, rendered, request, dashboardId],
  );

  return { limitsFor, retry };
}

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

/**
 * @fileoverview The serializable contract between snapshot capture, print
 * layout derivation, and whoever renders or ships the result (the print
 * view and the PDF endpoint).
 *
 * Everything here is plain JSON-compatible data. A `PrintLayout` refers to
 * widgets by node id only; the widget's type, props and style are read from
 * the `CanvasSnapshot` that always travels alongside it, so configuration
 * exists in exactly one place and cannot drift between the two.
 */

import { useEffect, useMemo, useRef, useState } from 'react';
import type { ReactElement } from 'react';
import { t } from '@apache-superset/core/translation';
import { useTheme } from '@apache-superset/core/theme';
import {
  getCategoricalSchemeRegistry,
  SupersetClient,
} from '@superset-ui/core';
import { SafeMarkdown, Typography } from '@superset-ui/core/components';
import {
  withTemporalValues,
  type DataBinding,
  type PlacementData,
} from '../echarts/chartData';
import { resolveOption } from '../echarts/resolveBindings';
import {
  applyStructuredSeries,
  type StructuredProps,
} from '../echarts/structuredSeries';
import {
  applyStructuredChrome,
  type EchartsChromeValue,
} from '../echarts/chrome';
import { themedOption, withLabelColors } from '../echarts/themedOption';
import { withNumberFormats } from '../echarts/numberFormat';
import { renderTemplate } from '../markdownTemplate';
import {
  columnNumberFormatter,
  formatMetric,
  metricLabels,
} from '../dataRenderers';
import PrintEchartsCanvas from './PrintEchartsCanvas';
import type {
  CanvasSnapshot,
  DashboardNode,
  PrintHeight,
  PrintReadiness,
} from './types';

interface Props {
  node: DashboardNode;
  snapshot: CanvasSnapshot;
  widthPx: number;
  height: PrintHeight;
  onStatusChange: (nodeId: string, status: PrintReadiness) => void;
}

/** The query comes from server-frozen props, never from this request's body. */
function usePrintQuery(node: DashboardNode, snapshot: CanvasSnapshot) {
  const binding = node.props?.dataBinding as DataBinding | undefined;
  const bound = Boolean(binding?.datasetId);
  const grain = binding?.timeGrain;
  const column = binding?.dimensions?.find(Boolean);
  const key = `${snapshot.jobId}:${node.id}`;
  const [state, setState] = useState<{
    key: string;
    data?: PlacementData;
    error?: boolean;
  }>({ key });
  useEffect(() => {
    let active = true;
    if (!bound) return undefined;
    setState({ key });
    SupersetClient.post({
      endpoint: `/api/v1/canvas_print/snapshot/${encodeURIComponent(snapshot.jobId ?? '')}/data/${encodeURIComponent(node.id)}`,
      jsonPayload: {},
      fetchRetryOptions: { retries: 0 },
    })
      .then(({ json }) => {
        const result = json.result as PlacementData;
        const grained = grain && column ? { grain, column } : undefined;
        if (active)
          setState({
            key,
            data: {
              ...result,
              rows: withTemporalValues(result.rows, result.coltypes, grained),
            },
          });
      })
      .catch(() => {
        if (active) setState({ key, error: true });
      });
    return () => {
      active = false;
    };
  }, [key, bound, grain, column, node.id, snapshot.jobId]);
  const current = state.key === key ? state : { key };
  return {
    data: current.data,
    status: (current.error
      ? 'failed'
      : !bound || current.data
        ? 'ready'
        : 'loading') as PrintReadiness,
  };
}

/** Wait for cached, delayed and broken images after Markdown commits. */
export async function waitForPrintImages(root: HTMLElement): Promise<void> {
  await Promise.all(
    Array.from(root.querySelectorAll('img')).map(
      image =>
        new Promise<void>((resolve, reject) => {
          const finish = () => {
            image.removeEventListener('load', loaded);
            image.removeEventListener('error', failed);
            if (image.naturalWidth > 0) resolve();
            else reject(new Error('Image failed to load'));
          };
          const loaded = () => finish();
          const failed = () => finish();
          image.loading = 'eager';
          image.addEventListener('load', loaded, { once: true });
          image.addEventListener('error', failed, { once: true });
          if (image.complete) finish();
        }),
    ),
  );
}

function Markdown({ node, snapshot, onStatusChange }: Props) {
  const root = useRef<HTMLDivElement>(null);
  const query = usePrintQuery(node, snapshot);
  const [committed, setCommitted] = useState<string>();
  const [renderFailed, setRenderFailed] = useState(false);
  const content = String(node.props?.content ?? '');
  const source = query.data
    ? renderTemplate(content, query.data.rows)
    : content;
  useEffect(() => {
    let active = true;
    onStatusChange(
      node.id,
      query.status === 'failed' || renderFailed ? 'failed' : 'loading',
    );
    if (
      renderFailed ||
      query.status !== 'ready' ||
      committed !== source ||
      !root.current
    )
      return undefined;
    waitForPrintImages(root.current).then(
      () => {
        if (active) onStatusChange(node.id, 'ready');
      },
      () => {
        if (active) onStatusChange(node.id, 'failed');
      },
    );
    return () => {
      active = false;
    };
  }, [source, committed, query.status, renderFailed, node.id, onStatusChange]);
  return (
    <div ref={root} className="canvas-print-markdown">
      <SafeMarkdown
        source={source}
        onReady={() => setCommitted(source)}
        onError={() => setRenderFailed(true)}
      />
    </div>
  );
}

/** Preserve configured column visibility, including all columns hidden. */
export function visiblePrintColumns(
  rows: PlacementData['rows'],
  configured: unknown,
): Array<{ field: string; label: string }> {
  if (Array.isArray(configured) && configured.length) {
    return configured.flatMap(def => {
      if (!def || typeof def !== 'object') return [];
      const { field, headerName, hide } = def as Record<string, unknown>;
      if (typeof field !== 'string' || hide === true) return [];
      return [
        { field, label: typeof headerName === 'string' ? headerName : field },
      ];
    });
  }
  return Object.keys(rows[0] ?? {}).map(field => ({ field, label: field }));
}

const EMPTY_ROWS: PlacementData['rows'] = [];

function DataWidget(props: Props) {
  const { node, snapshot, onStatusChange, widthPx, height } = props;
  const query = usePrintQuery(node, snapshot);
  const theme = useTheme();
  const [renderedHeight, setRenderedHeight] = useState<number>();
  const chartHeight = height.policy === 'fixed' ? height.px : 240;
  const [chartFailed, setChartFailed] = useState(false);
  const rows = query.data?.rows ?? EMPTY_ROWS;
  const isChart = node.type === 'echarts';
  const hasChartContent =
    isChart && (rows.length > 0 || !node.props?.dataBinding);
  const status: PrintReadiness =
    query.status === 'failed' || chartFailed
      ? 'failed'
      : query.status === 'loading' ||
          (hasChartContent && renderedHeight !== chartHeight)
        ? 'loading'
        : 'ready';
  useEffect(
    () => onStatusChange(node.id, status),
    [node.id, status, onStatusChange],
  );
  const option = useMemo(() => {
    if (!isChart || query.status !== 'ready') return {};
    const raw = (node.props?.echartsOptions ?? {}) as Record<string, unknown>;
    const structured = applyStructuredSeries(
      raw,
      node.props as StructuredProps | undefined,
    );
    const resolved = resolveOption(
      structured,
      { rows, theme: theme as unknown as Record<string, unknown> },
      raw,
    );
    const chromed = applyStructuredChrome(
      resolved,
      node.props?.chrome as EchartsChromeValue | undefined,
    );
    if (node.props?.title) delete chromed.title;
    const palette =
      getCategoricalSchemeRegistry().get(snapshot.colors.scheme)?.colors ?? [];
    return withNumberFormats(
      themedOption(
        withLabelColors(chromed, snapshot.colors.labelColors),
        theme,
        palette,
      ),
    );
  }, [isChart, rows, query.status, node.props, theme, snapshot.colors]);
  if (query.status === 'failed')
    return (
      <Typography.Text role="alert">Data could not be loaded.</Typography.Text>
    );
  if (query.status === 'loading') return <span>Loading…</span>;
  if (!rows.length && !hasChartContent) return <span>No data returned.</span>;
  if (isChart)
    return (
      <PrintEchartsCanvas
        width={widthPx}
        height={chartHeight}
        option={option}
        onFinished={() => setRenderedHeight(chartHeight)}
        onError={() => setChartFailed(true)}
      />
    );
  const metrics = metricLabels(node.props?.dataBinding);
  if (node.type === 'metric-tile') {
    const row = rows[0];
    const column =
      metrics.find(label => label in row) ??
      Object.keys(row).find(key => typeof row[key] === 'number');
    const raw = column ? row[column] : undefined;
    const value = typeof raw === 'number' ? raw : null;
    const decimals =
      typeof node.props?.decimals === 'number' ? node.props.decimals : 0;
    const label = node.props?.title
      ? ''
      : String(node.props?.label ?? column ?? '');
    return (
      <div>
        <div className="canvas-print-metric">
          {value !== null && String(node.props?.prefix ?? '')}
          {formatMetric(value, decimals).short}
          {value !== null && String(node.props?.suffix ?? '')}
        </div>
        {label && <div>{label}</div>}
      </div>
    );
  }
  const columns = visiblePrintColumns(rows, node.props?.columnDefs).map(
    column => ({
      ...column,
      format: columnNumberFormatter(column.field, rows, metrics),
    }),
  );
  return columns.length ? (
    <table className="canvas-print-table">
      <thead>
        <tr>
          {columns.map(c => (
            <th key={c.field} scope="col">
              {c.label}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {rows.map((row, index) => (
          <tr key={index}>
            {columns.map(c => (
              <td key={c.field}>
                {typeof row[c.field] === 'number'
                  ? c.format(row[c.field] as number)
                  : String(row[c.field] ?? '')}
              </td>
            ))}
          </tr>
        ))}
      </tbody>
    </table>
  ) : (
    <span>No visible columns.</span>
  );
}

export default function PrintWidget(props: Props): ReactElement {
  const { node, snapshot, onStatusChange } = props;
  const known = [
    'markdown',
    'echarts',
    'ag-grid-table',
    'metric-tile',
    'filter.select',
    'filter.time_range',
  ].includes(node.type);
  useEffect(() => {
    if (!known) onStatusChange(node.id, 'failed');
    else if (node.type.startsWith('filter.')) onStatusChange(node.id, 'ready');
  }, [known, node.id, node.type, onStatusChange]);
  if (!known)
    return (
      <Typography.Text role="alert">
        Unsupported widget type: {node.type}
      </Typography.Text>
    );
  if (node.type === 'markdown') return <Markdown {...props} />;
  if (node.type.startsWith('filter.')) {
    const value = snapshot.filters.find(f => f.sourceNodeId === node.id)?.value;
    const captured =
      value && typeof value === 'object'
        ? (value as { values?: unknown[]; timeRange?: string })
        : undefined;
    const selected =
      captured?.values?.map(String).join(', ') || captured?.timeRange;
    return (
      <span>
        {String(node.props?.column ?? t('Filter'))}: {selected || t('All')}
      </span>
    );
  }
  return <DataWidget {...props} />;
}

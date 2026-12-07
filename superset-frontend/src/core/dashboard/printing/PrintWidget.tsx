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
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

import { useEffect, useMemo, useState } from 'react';
import type { CSSProperties, ReactElement } from 'react';
import { dashboard as dashboardApi } from '@apache-superset/core';
import { useTheme } from '@apache-superset/core/theme';
import type { QueryFormMetric } from '@superset-ui/core';
import { SafeMarkdown, Typography } from '@superset-ui/core/components';
import { fetchQueryData } from '../chartData';
import { toAdhocFilters } from '../collectActiveFilters';
import { resolveBindings } from '../resolveBindings';
import {
  applyStructuredChrome,
  type EchartsChromeValue,
} from '../widgets/echartsStructuredChrome';
import {
  applyStructuredEchartsSeries,
  type EchartsChartType,
  type SeriesOverrideValue,
} from '../widgets/echartsStructuredSeries';
import type { CanvasSnapshot, PrintHeight, PrintReadiness } from './types';
import PrintEchartsCanvas from './PrintEchartsCanvas';
import { BALLOON_PALETTE } from '../widgets/BalloonsWidget';

type DashboardNode = dashboardApi.DashboardNode;
type DataBindingSpec = dashboardApi.DataBindingSpec;
type DataRow = dashboardApi.DataRow;
type QueryDataResult = dashboardApi.QueryDataResult;
type Theme = ReturnType<typeof useTheme>;
interface PrintWidgetProps {
  node: DashboardNode;
  snapshot: CanvasSnapshot;
  widthPx: number;
  height: PrintHeight;
  onStatusChange: (nodeId: string, status: PrintReadiness) => void;
}

interface QueryState {
  key: string;
  result?: QueryDataResult;
  error?: string;
}

function getSnapshotFiltersForDataset(
  datasetId: number,
  consumerNodeId: string,
  snapshot: CanvasSnapshot,
): Record<string, unknown>[] {
  return snapshot.filters.flatMap(({ sourceNodeId, resolved }) => {
    if (!resolved || sourceNodeId === consumerNodeId) return [];

    const rawTargets = (
      snapshot.nodes[sourceNodeId]?.props?.scope as
        | { targets?: string[] }
        | undefined
    )?.targets;
    const targets = rawTargets?.filter(target => target !== '');
    const applies =
      targets && targets.length > 0
        ? targets.includes(consumerNodeId)
        : resolved.datasource === datasetId;

    return applies ? toAdhocFilters(resolved) : [];
  });
}

function buildPrintEchartsOption(
  node: DashboardNode,
  rows: DataRow[],
  theme: Theme,
): Record<string, unknown> {
  const dataBinding = node.props?.dataBinding as DataBindingSpec | undefined;
  const resolved = resolveBindings(
    (node.props?.echartsOptions as Record<string, unknown>) ?? {},
    { rows, theme },
  );
  const withStructuredSeries = applyStructuredEchartsSeries(
    resolved,
    node.props?.chartType as EchartsChartType | null | undefined,
    (dataBinding?.metrics ?? []) as QueryFormMetric[],
    rows,
    (
      node.props?.customize as
        | { series?: Record<string, SeriesOverrideValue> }
        | undefined
    )?.series,
    dataBinding?.dimensions,
  );
  const withStructuredChrome = applyStructuredChrome(
    withStructuredSeries,
    node.props?.chrome as EchartsChromeValue | undefined,
  );
  const withoutTitle = { ...withStructuredChrome };
  delete withoutTitle.title;
  return withoutTitle;
}

function usePrintQuery(node: DashboardNode, snapshot: CanvasSnapshot) {
  const dataBinding = node.props?.dataBinding as DataBindingSpec | undefined;
  const validBinding =
    dataBinding && Number.isInteger(dataBinding.datasetId)
      ? {
          ...dataBinding,
          filters: [
            ...(dataBinding.filters ?? []),
            ...getSnapshotFiltersForDataset(
              dataBinding.datasetId,
              node.id,
              snapshot,
            ),
          ],
        }
      : undefined;
  const key = JSON.stringify(validBinding) ?? '';
  const [query, setQuery] = useState<QueryState>({ key: '' });
  const current = query.key === key ? query : { key };
  const status: PrintReadiness = current.error
    ? 'failed'
    : current.result
      ? 'ready'
      : 'loading';

  useEffect(() => {
    let cancelled = false;
    setQuery({
      key,
      ...(!validBinding
        ? { error: 'This widget has no valid dataset data binding.' }
        : {}),
    });
    if (!validBinding) return undefined;

    fetchQueryData(validBinding)
      .then(result => {
        if (!cancelled) setQuery({ key, result });
      })
      .catch(error => {
        if (!cancelled) {
          setQuery({
            key,
            error: error instanceof Error ? error.message : String(error),
          });
        }
      });

    return () => {
      cancelled = true;
    };
    // The serialized binding captures the snapshot filters and query inputs.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);

  return { ...current, status };
}

function useReportStatus(
  nodeId: string,
  status: PrintReadiness,
  onStatusChange: PrintWidgetProps['onStatusChange'],
): void {
  useEffect(() => {
    onStatusChange(nodeId, status);
  }, [nodeId, onStatusChange, status]);
}

function ErrorMessage({ message }: { message: string }) {
  return (
    <div className="canvas-print-error" role="alert">
      {message}
    </div>
  );
}

function PrintMarkdown({
  node,
  onStatusChange,
}: Pick<PrintWidgetProps, 'node' | 'onStatusChange'>) {
  const [status, setStatus] = useState<PrintReadiness>('loading');
  useReportStatus(node.id, status, onStatusChange);
  return (
    <div className="canvas-print-markdown">
      <SafeMarkdown
        source={String(node.props?.content ?? '')}
        onReady={() => setStatus('ready')}
        onError={() => setStatus('failed')}
      />
    </div>
  );
}

function cellText(value: unknown): string {
  if (value == null) return '';
  if (
    typeof value === 'string' ||
    typeof value === 'number' ||
    typeof value === 'boolean'
  ) {
    return String(value);
  }
  return JSON.stringify(value) ?? String(value);
}

function tableColumns(
  result: QueryDataResult,
  configured?: unknown,
): Array<{ field: string; label: string }> {
  if (Array.isArray(configured)) {
    const definitions = configured.flatMap(definition => {
      if (
        typeof definition !== 'object' ||
        definition === null ||
        Array.isArray(definition)
      ) {
        return [];
      }
      const { field, headerName } = definition as {
        field?: unknown;
        headerName?: unknown;
      };
      return typeof field === 'string'
        ? [
            {
              field,
              label: typeof headerName === 'string' ? headerName : field,
            },
          ]
        : [];
    });
    if (definitions.length > 0) return definitions;
  }
  return result.columns.map(field => ({ field, label: field }));
}

function PrintTable({
  node,
  snapshot,
  onStatusChange,
}: Pick<PrintWidgetProps, 'node' | 'snapshot' | 'onStatusChange'>) {
  const query = usePrintQuery(node, snapshot);
  useReportStatus(node.id, query.status, onStatusChange);
  if (query.error) return <ErrorMessage message={query.error} />;
  if (!query.result)
    return <div className="canvas-print-loading">Loading…</div>;

  const columns = tableColumns(query.result, node.props?.columnDefs);
  return (
    <div className="canvas-print-table-wrap">
      {columns.length > 0 ? (
        <table className="canvas-print-table">
          <thead>
            <tr>
              {columns.map(column => (
                <th key={column.field} scope="col">
                  {column.label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {query.result.rows.length === 0 ? (
              <tr>
                <td colSpan={columns.length}>No rows returned.</td>
              </tr>
            ) : (
              query.result.rows.map((row, index) => (
                <tr key={index}>
                  {columns.map(column => (
                    <td key={column.field}>{cellText(row[column.field])}</td>
                  ))}
                </tr>
              ))
            )}
          </tbody>
        </table>
      ) : (
        <div>No rows returned.</div>
      )}
    </div>
  );
}

function PrintChart({
  node,
  snapshot,
  widthPx,
  height,
  onStatusChange,
}: Pick<
  PrintWidgetProps,
  'node' | 'snapshot' | 'widthPx' | 'height' | 'onStatusChange'
>) {
  const theme = useTheme();
  const query = usePrintQuery(node, snapshot);
  const [readyRender, setReadyRender] = useState<{
    option: Record<string, unknown>;
    widthPx: number;
    heightPx: number;
  }>();
  const [canvasError, setCanvasError] = useState<string>();
  const rows = query.result?.rows;
  const chart = useMemo((): {
    option?: Record<string, unknown>;
    error?: string;
  } => {
    if (!rows?.length) return {};
    try {
      const option = buildPrintEchartsOption(node, rows, theme);
      if (
        !option.series ||
        (Array.isArray(option.series) && !option.series.length)
      ) {
        return {
          error:
            'Choose a chart type and metric, or configure ECharts series in the JSON editor.',
        };
      }
      return { option };
    } catch (error) {
      return {
        error: error instanceof Error ? error.message : String(error),
      };
    }
  }, [node, rows, theme]);
  const renderError = chart.error ?? canvasError;
  const chartOption = chart.option;
  const noData = query.result !== undefined && rows?.length === 0;
  const chartReady =
    chartOption !== undefined &&
    height.policy === 'fixed' &&
    readyRender?.option === chartOption &&
    readyRender.widthPx === widthPx &&
    readyRender.heightPx === height.px;
  const invalidDimensions =
    query.result !== undefined && !noData && height.policy !== 'fixed';
  const status: PrintReadiness =
    query.status === 'failed' || renderError || invalidDimensions
      ? 'failed'
      : query.status === 'loading' || (!noData && !chartReady)
        ? 'loading'
        : 'ready';
  useReportStatus(node.id, status, onStatusChange);

  if (query.error) return <ErrorMessage message={query.error} />;
  if (renderError) return <ErrorMessage message={renderError} />;
  if (!query.result)
    return <div className="canvas-print-loading">Loading…</div>;
  if (noData) return <div>No data returned.</div>;
  if (!chartOption || height.policy !== 'fixed') {
    return <ErrorMessage message="Chart print dimensions are unavailable." />;
  }

  return (
    <PrintEchartsCanvas
      width={widthPx}
      height={height.px}
      option={chartOption}
      onError={setCanvasError}
      onFinished={() =>
        setReadyRender({
          option: chartOption,
          widthPx,
          heightPx: height.px,
        })
      }
    />
  );
}

function formatMetric(value: unknown, decimals: number): string {
  if (value == null) return '—';
  const number = typeof value === 'number' ? value : Number(value);
  if (Number.isNaN(number)) return String(value);
  const digits = Number.isInteger(decimals)
    ? Math.max(0, Math.min(decimals, 20))
    : 0;
  return new Intl.NumberFormat(undefined, {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  }).format(number);
}

function PrintMetric({
  node,
  snapshot,
  onStatusChange,
}: Pick<PrintWidgetProps, 'node' | 'snapshot' | 'onStatusChange'>) {
  const theme = useTheme();
  const query = usePrintQuery(node, snapshot);
  useReportStatus(node.id, query.status, onStatusChange);
  if (query.error) return <ErrorMessage message={query.error} />;
  if (!query.result)
    return <div className="canvas-print-loading">Loading…</div>;

  const column = query.result.columns[0];
  const value = query.result.rows[0]?.[column];
  if (!query.result.rows.length || !column) return <div>No data returned.</div>;
  const decimals = node.props?.decimals;
  const prefix =
    typeof node.props?.prefix === 'string' ? node.props.prefix : '';
  const suffix =
    typeof node.props?.suffix === 'string' ? node.props.suffix : '';
  const decimalPlaces = typeof decimals === 'number' ? decimals : 0;
  const rawDelta = node.props?.delta;
  const delta =
    typeof rawDelta === 'object' &&
    rawDelta !== null &&
    !Array.isArray(rawDelta) &&
    typeof (rawDelta as { value?: unknown }).value === 'number'
      ? (rawDelta as {
          value: number;
          direction?: 'up' | 'down' | 'flat';
          suffix?: string;
        })
      : undefined;
  const deltaDirection = delta
    ? (delta.direction ??
      (delta.value > 0 ? 'up' : delta.value < 0 ? 'down' : 'flat'))
    : 'flat';
  const deltaColor =
    deltaDirection === 'up'
      ? theme.colorSuccess
      : deltaDirection === 'down'
        ? theme.colorError
        : theme.colorTextSecondary;

  return (
    <div>
      <div className="canvas-print-metric">
        {prefix}
        {formatMetric(value, decimalPlaces)}
        {suffix}
      </div>
      {delta && (
        <div style={{ color: deltaColor }}>
          {deltaDirection === 'up' ? '+' : deltaDirection === 'down' ? '-' : ''}
          {formatMetric(Math.abs(delta.value), 1)}
          {delta.suffix ?? ''}
        </div>
      )}
    </div>
  );
}

function PrintFilter({
  node,
  snapshot,
  onStatusChange,
}: Pick<PrintWidgetProps, 'node' | 'snapshot' | 'onStatusChange'>) {
  useReportStatus(node.id, 'ready', onStatusChange);
  const captured = snapshot.filters.find(
    filter => filter.sourceNodeId === node.id,
  );
  const label =
    typeof node.props?.label === 'string'
      ? node.props.label
      : typeof node.props?.column === 'string'
        ? node.props.column
        : 'Filter';
  return (
    <div className="canvas-print-filter">
      <strong>{label}:</strong>{' '}
      {captured?.resolved ? cellText(captured.selection) : 'All values'}
    </div>
  );
}

/** Render animated balloons as a deterministic, labelled vector illustration. */
function PrintBalloons({
  node,
  snapshot,
  widthPx,
  onStatusChange,
}: PrintWidgetProps) {
  const theme = useTheme();
  const query = usePrintQuery(node, snapshot);
  useReportStatus(node.id, query.status, onStatusChange);
  if (query.error) return <ErrorMessage message={query.error} />;
  if (!query.result) return <div>Loading…</div>;
  const binding = node.props?.dataBinding as DataBindingSpec | undefined;
  const dimensions = binding?.dimensions ?? [];
  const explicitColor = node.props?.colorDimension;
  const colorDimension =
    typeof explicitColor === 'string' && dimensions.includes(explicitColor)
      ? explicitColor
      : dimensions[dimensions.length - 1];
  const metric = query.result.columns.find(
    column => !dimensions.includes(column),
  );
  const styles = (
    node.props?.customize as
      | { series?: Record<string, { color?: string; sizeScale?: number }> }
      | undefined
  )?.series;
  const rows = query.result.rows.slice(0, 500);
  const series = [
    ...new Set(rows.map(row => String(row[colorDimension] ?? ''))),
  ];
  const max = Math.max(
    0,
    ...rows.map(row => Number(metric ? row[metric] : 0) || 0),
  );
  const columns = Math.max(1, Math.floor(widthPx / 120));
  const cellWidth = widthPx / columns;
  if (!rows.length) return <div>No data returned.</div>;
  return (
    <div className="canvas-print-balloons">
      {rows.map((row, index) => {
        const group = String(row[colorDimension] ?? '');
        const value = Number(metric ? row[metric] : 0) || 0;
        const label = dimensions
          .map(dimension => String(row[dimension] ?? ''))
          .join(' · ');
        const custom = styles?.[group];
        const diameter = Math.max(
          10,
          Math.min(
            80,
            (18 + (max > 0 ? Math.sqrt(Math.max(0, value) / max) : 0.5) * 54) *
              (custom?.sizeScale ?? 1),
          ),
        );
        return (
          <div
            key={index}
            style={{
              width: cellWidth,
              textAlign: 'center',
              breakInside: 'avoid-page',
            }}
          >
            <svg
              width="100%"
              height={120}
              viewBox={`0 0 ${cellWidth} 120`}
              // Inline SVG preserves vector output; an img cannot contain these shapes.
              // oxlint-disable-next-line jsx-a11y/prefer-tag-over-role
              role="img"
              aria-label={`${label}: ${value}`}
            >
              <title>{`${label}: ${value}`}</title>
              <ellipse
                cx={cellWidth / 2}
                cy={48}
                rx={diameter / 2}
                ry={diameter * 0.6}
                fill={
                  custom?.color ??
                  BALLOON_PALETTE[
                    series.indexOf(group) % BALLOON_PALETTE.length
                  ]
                }
              />
              <path
                d={`M ${cellWidth / 2} ${48 + diameter * 0.6} q -8 10 0 20 t 0 15`}
                stroke={theme.colorTextSecondary}
                fill="none"
              />
            </svg>
            <div>{label}</div>
            <strong>{value.toLocaleString()}</strong>
          </div>
        );
      })}
    </div>
  );
}

function UnsupportedWidget({
  node,
  onStatusChange,
}: Pick<PrintWidgetProps, 'node' | 'onStatusChange'>) {
  useReportStatus(node.id, 'failed', onStatusChange);
  return (
    <Typography.Text type="danger" role="alert">
      Unsupported widget type: {node.type}
    </Typography.Text>
  );
}

export default function PrintWidget(props: PrintWidgetProps): ReactElement {
  const { node } = props;
  const style = node.style as CSSProperties | undefined;

  let content: ReactElement;
  switch (node.type) {
    case 'markdown':
      content = (
        <PrintMarkdown node={node} onStatusChange={props.onStatusChange} />
      );
      break;
    case 'ag-grid-table':
      content = (
        <PrintTable
          node={node}
          snapshot={props.snapshot}
          onStatusChange={props.onStatusChange}
        />
      );
      break;
    case 'echarts':
      content = <PrintChart {...props} />;
      break;
    case 'balloons':
      content = <PrintBalloons {...props} />;
      break;
    case 'metric-tile':
      content = (
        <PrintMetric
          node={node}
          snapshot={props.snapshot}
          onStatusChange={props.onStatusChange}
        />
      );
      break;
    case 'filter.select':
      content = (
        <PrintFilter
          node={node}
          snapshot={props.snapshot}
          onStatusChange={props.onStatusChange}
        />
      );
      break;
    default:
      content = (
        <UnsupportedWidget node={node} onStatusChange={props.onStatusChange} />
      );
  }

  return (
    <div
      className="canvas-print-widget"
      data-print-node-id={node.id}
      data-print-widget-type={node.type}
      style={{
        ...style,
        width: '100%',
        height: 'auto',
        overflow: 'visible',
      }}
    >
      {content}
    </div>
  );
}

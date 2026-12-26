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
import { useMemo } from 'react';
import { GenericDataType } from '@apache-superset/core/common';
import type { CanvasRendererProps } from 'src/core/canvas/types';
import { css, styled, useTheme } from '@apache-superset/core/theme';
import { NumberFormats } from '@superset-ui/core';
import {
  Statistic,
  Table,
  TableSize,
  Tooltip,
  Typography,
} from '@superset-ui/core/components';
import { dataFilters, useWidgetRows } from './useWidgetRows';
import WithQuery from './WithQuery';
import type { FieldMetadata } from './echarts/chartData';
import {
  exactFormat,
  metricFormat,
  inheritsMetricFormats,
  valueFormatter,
  type ValueFormatter,
  type DisplayFormat,
} from './valueFormat';
import { formatTemporalLabel } from './temporalFormat';
import { WidgetError, WidgetNoData, WidgetSkeleton } from './WidgetStates';

type Props = CanvasRendererProps;

const Tile = styled.div`
  ${({ theme }) => css`
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: ${theme.sizeUnit}px;
  `}
`;

/** Shown for a metric with no value, which SMART_NUMBER would print as "null". */
export const NO_VALUE = '--';

const text = (value: unknown): string =>
  typeof value === 'string' ? value : '';

/** What each metric of a binding is called in its rows. */
const metricLabels = (binding: unknown): string[] => {
  const metrics = (binding as { metrics?: unknown[] } | undefined)?.metrics;
  if (!Array.isArray(metrics)) return [];
  return metrics
    .map(metric =>
      typeof metric === 'string'
        ? metric
        : (metric as { label?: unknown } | null)?.label,
    )
    .filter((label): label is string => typeof label === 'string');
};

/** Only ad-hoc metric aliases are explicitly authored display labels. */
const adhocMetricLabels = (binding: unknown): ReadonlySet<string> => {
  const metrics = (binding as { metrics?: unknown[] } | undefined)?.metrics;
  return new Set(
    metricLabels({
      metrics: Array.isArray(metrics)
        ? metrics.filter(metric => typeof metric !== 'string')
        : [],
    }),
  );
};

/**
 * The metric as a compact number, with the exact figure in a tooltip. A widget
 * or saved format keeps its currency, sign and percent scaling in both; only
 * its compaction is left out of the tooltip. Asking for decimal places shows the
 * full figure instead.
 */
export function formatMetric(
  value: number | null | undefined,
  decimals = 0,
  field?: FieldMetadata,
  suppressInherited = false,
  display: DisplayFormat = {},
): { short: string; full: string } {
  if (value === null || value === undefined || Number.isNaN(value)) {
    return { short: NO_VALUE, full: NO_VALUE };
  }
  const explicit =
    display.numberFormat || (decimals > 0 ? `,.${decimals}f` : undefined);
  const inherited = suppressInherited ? undefined : metricFormat(field);
  const short = valueFormatter(
    field,
    NumberFormats.SMART_NUMBER,
    explicit,
    suppressInherited,
    display.currencyFormat ?? undefined,
  )(value);
  const full = valueFormatter(
    field,
    ',',
    exactFormat(explicit ?? inherited?.d3format),
    suppressInherited,
    display.currencyFormat ?? undefined,
  )(value);
  return { short, full };
}

/** The first row's value of the tile's metric, as a big number. */
export function MetricTileRenderer(widget: Props) {
  const { props, refreshKey, title } = widget;
  const theme = useTheme();
  const filters = dataFilters(widget);
  const {
    rows,
    fields,
    loading,
    error,
    forbidden,
    query,
    language,
    datasource,
    retry,
  } = useWidgetRows(widget, filters, refreshKey);
  const metadata = inheritsMetricFormats(widget) ? fields : undefined;
  if (loading && rows.length === 0) return <WidgetSkeleton shape="metric" />;
  if (error) {
    return (
      <WidgetError message={error} forbidden={forbidden} onRetry={retry} />
    );
  }
  if (rows.length === 0)
    return (
      <WithQuery query={query} language={language} datasource={datasource}>
        <WidgetNoData filtered={filters.length > 0} />
      </WithQuery>
    );
  const [row] = rows;
  // The binding's own metric first: a dimension can be numeric too.
  const column =
    metricLabels(props?.dataBinding).find(label => label in row) ??
    Object.keys(row).find(key => typeof row[key] === 'number');
  const raw = column ? row[column] : undefined;
  const value = typeof raw === 'number' ? raw : null;
  const decimals = typeof props?.decimals === 'number' ? props.decimals : 0;
  const { short, full } = formatMetric(
    value,
    decimals,
    column ? metadata?.[column] : undefined,
    Boolean(text(props?.prefix) || text(props?.suffix)),
    props as DisplayFormat,
  );
  // Nothing to prefix or suffix when there is no value: `$--%` reads wrong.
  const prefix = value === null ? '' : text(props?.prefix);
  const suffix = value === null ? '' : text(props?.suffix);
  // The card's title is the label; only an untitled tile names it here.
  const label = title ? '' : text(props?.label) || column;
  return (
    <WithQuery query={query} language={language} datasource={datasource}>
      <Tile>
        <Tooltip
          title={value === null ? undefined : `${prefix}${full}${suffix}`}
        >
          {/* Prefix and suffix in the value: antd's own add a gap, `$ 10M`. */}
          <Statistic
            value={`${prefix}${short}${suffix}`}
            formatter={() => `${prefix}${short}${suffix}`}
            styles={{
              content: {
                fontSize: theme.fontSizeHeading3,
                fontWeight: theme.fontWeightStrong,
              },
            }}
            data-test="canvas-metric-value"
          />
        </Tooltip>
        {label && <Typography.Text type="secondary">{label}</Typography.Text>}
      </Tile>
    </WithQuery>
  );
}

interface ColumnDef extends DisplayFormat {
  dateFormat?: string | null;
  field?: string;
  headerName?: string;
}

/**
 * How a table column's numbers read: a metric in Superset's default number
 * format, as a classic table shows it; any other numeric column grouped,
 * with two decimals throughout once any of its values has a fraction.
 */
export function columnNumberFormatter(
  field: string,
  rows: Record<string, unknown>[],
  metrics: string[],
  metadata?: FieldMetadata,
  display: DisplayFormat = {},
): ValueFormatter {
  if (metrics.includes(field))
    return valueFormatter(
      metadata,
      NumberFormats.SMART_NUMBER,
      display.numberFormat || undefined,
      false,
      display.currencyFormat,
    );
  const integers = rows.every(row => {
    const value = row[field];
    return typeof value !== 'number' || Number.isInteger(value);
  });
  return valueFormatter(
    undefined,
    integers ? ',d' : ',.2f',
    display.numberFormat || undefined,
    false,
    display.currencyFormat,
  );
}

const HEADER_ABBREVIATIONS: Record<string, string> = {
  id: 'ID',
  uuid: 'UUID',
  url: 'URL',
  api: 'API',
  ip: 'IP',
  usd: 'USD',
  sku: 'SKU',
  kpi: 'KPI',
  utm: 'UTM',
};

/**
 * Humanize lowercase words and snake_case identifiers in any script with
 * case (`préstamo_total` → "Préstamo total"). Mixed case, expressions and
 * caseless scripts are left alone, and so is kebab-case, since a hyphen may
 * be a subtraction (`revenue-cost`) rather than a word separator.
 */
const humanizeHeader = (field: string): string => {
  if (!/^\p{Ll}[\p{Ll}\p{N}]*(?:_[\p{Ll}\p{N}]+)*$/u.test(field)) return field;
  return field
    .split('_')
    .map((word, index) => {
      if (Object.hasOwn(HEADER_ABBREVIATIONS, word))
        return HEADER_ABBREVIATIONS[word];
      if (index > 0) return word;
      const [first, ...rest] = word;
      return first.toLocaleUpperCase() + rest.join('');
    })
    .join(' ');
};

/** Explicit header → authored alias or humanized identifier. */
const columnTitle = (
  field: string,
  headerName: string | undefined,
  authored: ReadonlySet<string>,
): string =>
  headerName || (authored.has(field) ? field : humanizeHeader(field));

/** The query's rows as a table; `columnDefs` picks and names the columns. */
export function TableRenderer(widget: Props) {
  const { props, refreshKey } = widget;
  const filters = dataFilters(widget);
  const {
    rows,
    fields,
    coltypes,
    loading,
    error,
    forbidden,
    query,
    language,
    datasource,
    retry,
  } = useWidgetRows(widget, filters, refreshKey);
  const metadata = inheritsMetricFormats(widget) ? fields : undefined;
  const defs = (props?.columnDefs ?? []) as ColumnDef[];
  const binding = props?.dataBinding;
  const columns = useMemo(() => {
    const fields = defs.length
      ? defs.filter(def => def.field)
      : Object.keys(rows[0] ?? {}).map(field => ({ field }) as ColumnDef);
    const metrics = metricLabels(binding);
    const authoredLabels = adhocMetricLabels(binding);
    return fields.map(def => {
      const field = def.field as string;
      const format = columnNumberFormatter(
        field,
        rows,
        metrics,
        metadata?.[field],
        {
          numberFormat:
            def.numberFormat ||
            (metrics.includes(field)
              ? (props as DisplayFormat).numberFormat
              : undefined),
          currencyFormat:
            def.currencyFormat !== undefined
              ? def.currencyFormat
              : metrics.includes(field)
                ? ((props as DisplayFormat).currencyFormat ?? undefined)
                : undefined,
        },
      );
      return {
        key: field,
        dataIndex: field,
        title: columnTitle(field, def.headerName, authoredLabels),
        render: (value: unknown) =>
          coltypes?.[field] === GenericDataType.Temporal && def.dateFormat
            ? formatTemporalLabel(value, def.dateFormat)
            : typeof value === 'number'
              ? format(value)
              : String(value ?? ''),
      };
    });
  }, [defs, rows, binding, metadata, props, coltypes]);
  if (loading && rows.length === 0) return <WidgetSkeleton shape="table" />;
  if (error) {
    return (
      <WidgetError message={error} forbidden={forbidden} onRetry={retry} />
    );
  }
  if (rows.length === 0) {
    return (
      <WithQuery query={query} language={language} datasource={datasource}>
        <WidgetNoData filtered={filters.length > 0} />
      </WithQuery>
    );
  }
  return (
    <WithQuery query={query} language={language} datasource={datasource}>
      <Table
        data={rows.map((row, index) => ({ key: index, ...row }))}
        columns={columns}
        loading={loading}
        size={TableSize.Small}
        usePagination={false}
        sticky
      />
    </WithQuery>
  );
}

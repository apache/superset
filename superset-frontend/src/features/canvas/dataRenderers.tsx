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
import type { CanvasRendererProps } from 'src/core/canvas/types';
import { getNumberFormatter, NumberFormatter } from '@superset-ui/core';
import { t } from '@apache-superset/core/translation';
import { css, styled } from '@apache-superset/core/theme';
import {
  Empty,
  Loading,
  Table,
  TableSize,
  Typography,
} from '@superset-ui/core/components';
import { dataFilters, useWidgetRows } from './useWidgetRows';
import WithQuery from './WithQuery';

type Props = CanvasRendererProps;

const Tile = styled.div`
  ${({ theme }) => css`
    height: 100%;
    display: flex;
    flex-direction: column;
    justify-content: center;
    gap: ${theme.sizeUnit}px;
  `}
`;

const BigNumber = styled.div`
  ${({ theme }) => css`
    color: ${theme.colorTextHeading};
    font-size: ${theme.fontSizeHeading1}px;
    font-weight: ${theme.fontWeightStrong};
    line-height: 1.1;
  `}
`;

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

/** The first row's value of the tile's metric, as a big number. */
export function MetricTileRenderer(widget: Props) {
  const { props, refreshKey } = widget;
  const { rows, loading, error, query, language, datasource } = useWidgetRows(
    widget,
    dataFilters(widget),
    refreshKey,
  );
  if (loading) return <Loading position="inline-centered" />;
  if (error) return <Typography.Text type="danger">{error}</Typography.Text>;
  const row = rows[0] ?? {};
  // The binding's own metric first: a dimension can be numeric too.
  const column =
    metricLabels(props?.dataBinding).find(
      label => typeof row[label] === 'number',
    ) ?? Object.keys(row).find(key => typeof row[key] === 'number');
  const value = column ? (row[column] as number) : undefined;
  const decimals = typeof props?.decimals === 'number' ? props.decimals : 0;
  return (
    <WithQuery query={query} language={language} datasource={datasource}>
      <Tile>
        <BigNumber>
          {value === undefined
            ? '–'
            : `${text(props?.prefix)}${value.toLocaleString(undefined, {
                minimumFractionDigits: decimals,
                maximumFractionDigits: decimals,
              })}${text(props?.suffix)}`}
        </BigNumber>
        <Typography.Text type="secondary">
          {text(props?.label) || column}
        </Typography.Text>
      </Tile>
    </WithQuery>
  );
}

interface ColumnDef {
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
): NumberFormatter {
  if (metrics.includes(field)) return getNumberFormatter();
  const integers = rows.every(row => {
    const value = row[field];
    return typeof value !== 'number' || Number.isInteger(value);
  });
  return getNumberFormatter(integers ? ',d' : ',.2f');
}

/** The query's rows as a table; `columnDefs` picks and names the columns. */
export function TableRenderer(widget: Props) {
  const { props, refreshKey } = widget;
  const { rows, loading, error, query, language, datasource } = useWidgetRows(
    widget,
    dataFilters(widget),
    refreshKey,
  );
  const defs = (props?.columnDefs ?? []) as ColumnDef[];
  const binding = props?.dataBinding;
  const columns = useMemo(() => {
    const fields = defs.length
      ? defs.filter(def => def.field)
      : Object.keys(rows[0] ?? {}).map(field => ({ field }) as ColumnDef);
    const metrics = metricLabels(binding);
    return fields.map(def => {
      const field = def.field as string;
      const format = columnNumberFormatter(field, rows, metrics);
      return {
        key: field,
        dataIndex: field,
        title: def.headerName || field,
        render: (value: unknown) =>
          typeof value === 'number' ? format(value) : String(value ?? ''),
      };
    });
  }, [defs, rows, binding]);
  if (error) return <Typography.Text type="danger">{error}</Typography.Text>;
  if (!loading && rows.length === 0) {
    return (
      <WithQuery query={query} language={language} datasource={datasource}>
        <Empty description={t('No data')} />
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

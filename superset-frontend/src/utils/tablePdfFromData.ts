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
import {
  DataRecord,
  DataRecordValue,
  DateWithFormatter,
  getMetricLabel,
  isProbablyHTML,
  QueryFormMetric,
  removeHTMLTags,
  SMART_DATE_ID,
  TimeFormatter,
  TimeGranularity,
} from '@superset-ui/core';
import { GenericDataType } from '@apache-superset/core/common';
import { t } from '@apache-superset/core/translation';
import {
  getKnownColumnConfigKeys,
  normalizeColumnConfigKeys,
} from '@superset-ui/chart-controls';
import {
  formatColumnValue,
  getColumnFormatter,
} from '@superset-ui/plugin-chart-table';
import type { PdfTable } from './tableToPdf';

export interface TableQueryResult {
  data: Record<string, unknown>[];
  colnames: string[];
  coltypes: GenericDataType[];
  detected_currency?: string | null;
}

interface ColumnSettings {
  visible?: boolean;
  customColumnName?: string;
  d3NumberFormat?: string;
  d3TimeFormat?: string;
  currencyFormat?: { symbol?: string; symbolPosition?: string };
}

interface DatasourceFormats {
  verbose_map?: Record<string, string>;
  column_formats?: Record<string, string>;
  currency_formats?: Record<string, ColumnSettings['currencyFormat']>;
  currency_code_column?: string;
  columns?: { column_name?: string }[];
  metrics?: { metric_name?: string }[];
}

// outside what the built-in PDF fonts can draw (see tableToPdf)
const UNDRAWABLE = /[^ -~\u00A0-ÿ–—‘’“”•…€]/g;

const drawable = (text: string) => text.replace(UNDRAWABLE, '?');

/**
 * Turns the rows of a table chart's query into the text the PDF draws, with
 * the chart's column labels, formats and summary row.
 */
export default function tablePdfFromData(
  title: string,
  { data, colnames, coltypes, detected_currency }: TableQueryResult,
  formData: {
    column_config?: Record<string, ColumnSettings>;
    table_timestamp_format?: string;
    time_grain_sqla?: string;
    query_mode?: string;
    metrics?: QueryFormMetric[];
    percent_metrics?: QueryFormMetric[];
  },
  datasource: DatasourceFormats = {},
  totals?: Record<string, unknown>,
): PdfTable {
  const {
    verbose_map: verboseMap = {},
    column_formats: columnFormats = {},
    currency_formats: currencyFormats = {},
    currency_code_column: currencyCodeColumn,
  } = datasource;
  // as the table does, so settings saved under older keys still apply
  const settings = normalizeColumnConfigKeys(
    formData.column_config,
    colnames,
    getKnownColumnConfigKeys(colnames, datasource),
  );
  const records = data as DataRecord[];
  const metrics = new Set((formData.metrics ?? []).map(getMetricLabel));
  const rawPercentMetrics = new Set(
    (formData.percent_metrics ?? []).map(getMetricLabel),
  );

  const columns = colnames
    .map((name, index) => ({ name, dataType: coltypes[index] }))
    .filter(
      ({ name }) =>
        // a metric only added to percent metrics is not a column of the table
        !(rawPercentMetrics.has(name) && !metrics.has(name)) &&
        settings[name]?.visible !== false,
    )
    .map(({ name, dataType }) => {
      const config = settings[name] ?? {};
      const isPercentMetric =
        name.startsWith('%') && rawPercentMetrics.has(name.slice(1));
      const formatter = getColumnFormatter({
        key: name,
        dataType,
        config: config as never,
        savedFormat: columnFormats[name],
        savedCurrency: currencyFormats[name] as never,
        isMetric:
          metrics.has(name) &&
          records.every(row => typeof (row[name] ?? 0) === 'number'),
        isPercentMetric,
        records,
        granularity: formData.time_grain_sqla as TimeGranularity | undefined,
        isRawMode: formData.query_mode === 'raw',
        // the chart control's default, for forms saved without it
        tableTimestampFormat: formData.table_timestamp_format || SMART_DATE_ID,
        detectedCurrency: detected_currency,
        currencyCodeColumn,
        colnames,
      });
      const label =
        isPercentMetric && verboseMap[name.slice(1)]
          ? `%${verboseMap[name.slice(1)]}`
          : verboseMap[name] || name;
      return {
        key: name,
        label: config.customColumnName || label,
        dataType,
        formatter,
        config: config as never,
        currencyCodeColumn,
      };
    });

  const cell = (
    column: (typeof columns)[number],
    value: unknown,
    row?: DataRecord,
  ) => {
    const input =
      column.dataType === GenericDataType.Temporal
        ? (new DateWithFormatter(value as string, {
            formatter: column.formatter as TimeFormatter,
          }) as DataRecordValue)
        : (value as DataRecordValue);
    const [, text] = formatColumnValue(column, input, row);
    return drawable(isProbablyHTML(text) ? removeHTMLTags(text) : text);
  };

  return {
    title: drawable(title),
    headers: columns.map(({ label }) => drawable(label)),
    rows: records.map(row =>
      columns.map(column => cell(column, row[column.key], row)),
    ),
    // the same projection as the headers and rows, so a total can't move
    // under another column
    footerRows: totals && [
      columns.map((column, index) =>
        index === 0 ? t('Summary') : cell(column, totals[column.key]),
      ),
    ],
  };
}

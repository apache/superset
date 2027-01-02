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
  ensureIsArray,
  extractTimegrain,
  getMetricLabel,
  isProbablyHTML,
  QueryFormMetric,
  removeHTMLTags,
  SMART_DATE_ID,
  QueryFormData,
  TimeFormatter,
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
  processComparisonColumns,
  processComparisonDataRecords,
  processComparisonTotals,
} from '@superset-ui/plugin-chart-table';
import { drawable, PdfTable } from './tableToPdf';

// a cell's line breaks and tabs, which the PDF fonts cannot draw
const oneLine = (text: string) => text.replace(/\s+/g, ' ');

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
  // the name dashboard datasets give it
  currencyFormats?: Record<string, ColumnSettings['currencyFormat']>;
  currency_code_column?: string;
  columns?: { column_name?: string }[];
  metrics?: { metric_name?: string }[];
}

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
    time_compare?: string | string[];
    comparison_type?: string;
    start_date_offset?: string;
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
    currency_code_column: currencyCodeColumn,
  } = datasource;
  const currencyFormats =
    datasource.currencyFormats ?? datasource.currency_formats ?? {};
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

  // a dashboard's Time Grain filter wins over the saved one, as in the chart
  const granularity = extractTimegrain(formData as unknown as QueryFormData);

  const queryColumns = colnames
    .map((name, index) => ({ name, dataType: coltypes[index] }))
    // a metric only added to percent metrics is not a column of the table
    .filter(({ name }) => !(rawPercentMetrics.has(name) && !metrics.has(name)))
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
        granularity,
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
        isNumeric: dataType === GenericDataType.Numeric,
        isMetric: metrics.has(name),
        isPercentMetric,
        formatter,
        config: config as never,
        currencyCodeColumn,
      };
    });

  // time comparison as actual values: each metric becomes four columns
  const shifts = ensureIsArray(formData.time_compare);
  const offsets = [
    ...shifts.filter(shift => shift !== 'custom' && shift !== 'inherit'),
    ...(shifts.includes('custom') ? [formData.start_date_offset] : []),
    ...(shifts.includes('inherit') ? ['inherit'] : []),
  ];
  const suffix =
    formData.comparison_type === 'values' && formData.query_mode !== 'raw'
      ? offsets[0]
      : undefined;

  let tableColumns = queryColumns;
  let tableRecords = records;
  let tableTotals = totals;
  if (suffix) {
    tableColumns = processComparisonColumns(
      queryColumns as never,
      {
        datasource: {
          columnFormats,
          currencyFormats,
          currencyCodeColumn,
        },
        rawFormData: { column_config: formData.column_config },
        queriesData: [{ colnames, detected_currency }],
      } as never,
      suffix,
    ).map((column: any) => ({
      ...column,
      // one header row here, so the metric's name joins each of its columns;
      // the PDF fonts have no △
      label: column.originalLabel
        ? `${column.label === '△' ? '+/-' : column.label} ${column.originalLabel}`
        : column.label,
    }));
    // the labels above are built before a custom name replaces them
    tableColumns = tableColumns.map(column => ({
      ...column,
      label: (column.config as ColumnSettings).customColumnName || column.label,
    }));
    tableRecords = processComparisonDataRecords(
      records,
      queryColumns as never,
      suffix,
    ) as DataRecord[];
    tableTotals =
      totals && processComparisonTotals(suffix, [totals as DataRecord]);
  }
  const columns = tableColumns.filter(
    column => (column.config as ColumnSettings).visible !== false,
  );

  const cell = (
    column: (typeof queryColumns)[number],
    value: unknown,
    row?: DataRecord,
  ) => {
    // a summary row has no value under a dimension
    if (value === undefined) return '';
    const input =
      column.dataType === GenericDataType.Temporal
        ? (new DateWithFormatter(value as string, {
            formatter: column.formatter as TimeFormatter,
          }) as DataRecordValue)
        : (value as DataRecordValue);
    const [, text] = formatColumnValue(column, input, row);
    return oneLine(isProbablyHTML(text) ? removeHTMLTags(text) : text);
  };

  return {
    title: drawable(title),
    headers: columns.map(({ label }) => oneLine(label)),
    rows: tableRecords.map(row =>
      columns.map(column => cell(column, row[column.key], row)),
    ),
    // the same projection as the headers and rows, so a total can't move
    // under another column
    footerRows: tableTotals && [
      columns.map((column, index) =>
        index === 0 ? t('Summary') : cell(column, tableTotals[column.key]),
      ),
    ],
  };
}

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
  CurrencyFormatter,
  getMetricLabel,
  getNumberFormatter,
  getTimeFormatter,
  getTimeFormatterForGranularity,
  NumberFormats,
  QueryFormMetric,
  SMART_DATE_ID,
  TimeFormats,
  TimeGranularity,
} from "@superset-ui/core";
import { GenericDataType } from "@apache-superset/core/common";
import type { PdfTable } from "./tableToPdf";

export interface TableQueryResult {
  data: Record<string, unknown>[];
  colnames: string[];
  coltypes: GenericDataType[];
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
}

const HTML_TAG = /<\/?[a-z][^>]*>/gi;

// repeats until nothing matches, so a tag split by another tag can't survive
const stripTags = (text: string): string => {
  const stripped = text.replace(HTML_TAG, '');
  return stripped === text ? text : stripTags(stripped);
};
// outside what the built-in PDF fonts can draw (see tableToPdf)
const UNDRAWABLE = /[^ -~\u00a0-ÿ–—‘’“”•…€]/g;

const drawable = (text: string) => text.replace(UNDRAWABLE, "?");

/**
 * Turns the rows of a table chart's query into the text the PDF draws, with
 * the chart's column labels, number, currency and date formats.
 */
export default function tablePdfFromData(
  title: string,
  { data, colnames, coltypes }: TableQueryResult,
  formData: {
    column_config?: Record<string, ColumnSettings>;
    table_timestamp_format?: string;
    time_grain_sqla?: string;
    query_mode?: string;
    metrics?: QueryFormMetric[];
    percent_metrics?: QueryFormMetric[];
  },
  datasource: DatasourceFormats = {},
): PdfTable {
  const settings = formData.column_config ?? {};
  const {
    verbose_map: verboseMap = {},
    column_formats: columnFormats = {},
    currency_formats: currencyFormats = {},
  } = datasource;
  const isRaw = formData.query_mode === 'raw';
  const metrics = new Set(
    isRaw ? [] : (formData.metrics ?? []).map(metric => getMetricLabel(metric)),
  );
  const percentMetrics = new Set(
    isRaw
      ? []
      : (formData.percent_metrics ?? []).map(
          metric => `%${getMetricLabel(metric)}`,
        ),
  );
  const columns = colnames
    .map((name, index) => ({ name, type: coltypes[index] }))
    .filter(({ name }) => settings[name]?.visible !== false);

  // the same choice of formatter as the table chart's transformProps, so the
  // PDF reads like the screen
  const formatters = columns.map(({ name, type }) => {
    const config = settings[name] ?? {};
    const plain = (value: unknown) => stripTags(String(value));
    if (type === GenericDataType.Temporal || config.d3TimeFormat) {
      const custom = config.d3TimeFormat || columnFormats[name];
      const format =
        custom || formData.table_timestamp_format || SMART_DATE_ID;
      let formatTime: (date: Date) => string;
      if (format !== SMART_DATE_ID) {
        formatTime = getTimeFormatter(format);
      } else if (formData.time_grain_sqla && !isRaw) {
        formatTime = getTimeFormatterForGranularity(
          formData.time_grain_sqla as TimeGranularity,
        );
      } else if (custom) {
        formatTime = getTimeFormatter(custom);
      } else if (data.every(row => typeof (row[name] ?? 0) === 'number')) {
        formatTime = getTimeFormatter(TimeFormats.DATABASE_DATETIME);
      } else {
        return plain;
      }
      return (value: unknown) => formatTime(new Date(value as number));
    }
    const isNumber = type === GenericDataType.Numeric;
    const numberFormat = config.d3NumberFormat || columnFormats[name];
    const currency = config.currencyFormat?.symbol
      ? config.currencyFormat
      : currencyFormats[name];
    if (percentMetrics.has(name)) {
      const format = getNumberFormatter(
        numberFormat || NumberFormats.PERCENT_3_POINT,
      );
      return (value: unknown) => format(value as number);
    }
    if (metrics.has(name) || (isNumber && (numberFormat || currency))) {
      // ponytail: a currency detected from the data (AUTO) prints as a number
      const format =
        currency?.symbol && currency.symbol !== 'AUTO'
          ? new CurrencyFormatter({
              currency: currency as never,
              d3Format: numberFormat,
            })
          : getNumberFormatter(numberFormat);
      return (value: unknown) =>
        typeof value === 'number' ? format(value) : plain(value);
    }
    return plain;
  });

  return {
    title: drawable(title),
    headers: columns.map(({ name }) =>
      drawable(settings[name]?.customColumnName || verboseMap[name] || name),
    ),
    rows: data.map((row) =>
      columns.map(({ name }, index) => {
        const value = row[name];
        return value === null || value === undefined
          ? "N/A"
          : drawable(formatters[index](value));
      }),
    ),
  };
}

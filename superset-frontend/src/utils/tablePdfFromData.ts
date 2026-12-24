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
  getNumberFormatter,
  getTimeFormatter,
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

const HTML_TAG = /<\/?[a-z][^>]*>/gi;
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
  },
  verboseMap: Record<string, string> = {},
): PdfTable {
  const settings = formData.column_config ?? {};
  const columns = colnames
    .map((name, index) => ({ name, type: coltypes[index] }))
    .filter(({ name }) => settings[name]?.visible !== false);

  const formatters = columns.map(({ name, type }) => {
    const config = settings[name] ?? {};
    if (type === GenericDataType.Temporal) {
      const format = getTimeFormatter(
        config.d3TimeFormat || formData.table_timestamp_format,
      );
      return (value: unknown) => format(new Date(value as number));
    }
    if (type === GenericDataType.Numeric) {
      if (config.currencyFormat?.symbol) {
        const format = new CurrencyFormatter({
          currency: config.currencyFormat as never,
          d3Format: config.d3NumberFormat,
        });
        return (value: unknown) => format(value as number);
      }
      if (config.d3NumberFormat) {
        const format = getNumberFormatter(config.d3NumberFormat);
        return (value: unknown) => format(value as number);
      }
    }
    return (value: unknown) => String(value).replace(HTML_TAG, "");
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

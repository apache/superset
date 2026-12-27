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
  Currency,
  CurrencyFormatter,
  DataRecord,
  getNumberFormatter,
  getTimeFormatter,
  getTimeFormatterForGranularity,
  NumberFormats,
  resolveDetectedCurrency,
  SMART_DATE_ID,
  TimeFormats,
  TimeGranularity,
} from '@superset-ui/core';
import { GenericDataType } from '@apache-superset/core/common';
import { DataColumnMeta, TableColumnConfig } from '../types';

export function isNumeric(key: string, data: DataRecord[] = []) {
  return data.every(
    x => x[key] === null || x[key] === undefined || typeof x[key] === 'number',
  );
}

/**
 * The formatter of a table chart column, shared by the chart and by its PDF
 * export so that both read the same.
 */
export default function getColumnFormatter({
  key,
  dataType,
  config = {},
  savedFormat,
  savedCurrency,
  isMetric,
  isPercentMetric,
  records,
  granularity,
  isRawMode,
  tableTimestampFormat,
  detectedCurrency,
  currencyCodeColumn,
  colnames,
}: {
  key: string;
  dataType: GenericDataType;
  config?: TableColumnConfig;
  savedFormat?: string;
  savedCurrency?: Currency;
  isMetric: boolean;
  isPercentMetric: boolean;
  records?: DataRecord[];
  granularity?: TimeGranularity;
  isRawMode: boolean;
  tableTimestampFormat?: string;
  detectedCurrency?: string | null;
  currencyCodeColumn?: string;
  colnames?: string[];
}): DataColumnMeta['formatter'] {
  const numberFormat = config.d3NumberFormat || savedFormat;
  const currency = config.currencyFormat?.symbol
    ? config.currencyFormat
    : savedCurrency;

  if (dataType === GenericDataType.Temporal || config.d3TimeFormat) {
    // string types may also apply d3-time format
    // pick adhoc format first, fallback to column level formats defined in
    // datasource
    const customFormat = config.d3TimeFormat || savedFormat;
    const timeFormat = customFormat || tableTimestampFormat;
    // When format is "Adaptive Formatting" (smart_date)
    if (timeFormat === SMART_DATE_ID) {
      if (granularity && !isRawMode) {
        // time column use formats based on granularity
        return getTimeFormatterForGranularity(granularity);
      }
      if (customFormat) {
        // other columns respect the column-specific format
        return getTimeFormatter(customFormat);
      }
      if (isNumeric(key, records)) {
        // if column is numeric values, it is considered a timestamp64
        return getTimeFormatter(TimeFormats.DATABASE_DATETIME);
      }
      // if no column-specific format, print cell as is
      return String;
    }
    return timeFormat ? getTimeFormatter(timeFormat) : undefined;
  }
  if (isPercentMetric) {
    // percent metrics have a default format
    return getNumberFormatter(numberFormat || NumberFormats.PERCENT_3_POINT);
  }
  if (
    isMetric ||
    (dataType === GenericDataType.Numeric && (numberFormat || currency))
  ) {
    const resolvedCurrency = resolveDetectedCurrency(
      currency,
      detectedCurrency,
      currencyCodeColumn,
      colnames,
    );
    return resolvedCurrency?.symbol
      ? new CurrencyFormatter({
          d3Format: numberFormat,
          currency: resolvedCurrency,
        })
      : getNumberFormatter(numberFormat);
  }
  return undefined;
}

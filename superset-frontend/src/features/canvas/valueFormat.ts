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

import { getValueFormatter, type Currency } from '@superset-ui/core';
import type { CanvasRendererProps } from 'src/core/canvas/types';
import type { FieldMetadata } from './echarts/chartData';

export type ValueFormatter = (value: number) => string;

/** Only server-proven saved metrics supply inherited number/currency hints. */
export function metricFormat(field?: FieldMetadata): FieldMetadata | undefined {
  return field?.role === 'metric' && (field.d3format || field.currency?.symbol)
    ? field
    : undefined;
}

/** Old-version payloads cannot opt into a default they have not migrated to. */
export function inheritsMetricFormats(widget: CanvasRendererProps): boolean {
  return (
    (widget.schemaVersion === undefined || widget.schemaVersion >= 3) &&
    widget.props?.inheritMetricFormats !== false
  );
}

/** Classic chart formatting, with context-specific defaults and affix guards. */
export function valueFormatter(
  field: FieldMetadata | undefined,
  fallback: string,
  numberFormat?: string,
  suppressInherited = false,
): ValueFormatter {
  const inherited = suppressInherited ? undefined : metricFormat(field);
  const spec = numberFormat ?? inherited?.d3format ?? fallback;
  const savedCurrency = inherited?.currency;
  const currency: Currency | undefined = savedCurrency
    ? { ...savedCurrency, symbolPosition: savedCurrency.symbolPosition ?? '' }
    : undefined;
  // AUTO is deliberately unresolved: no currency-code query or row inference.
  return getValueFormatter(
    'value',
    currency ? { value: currency } : {},
    {},
    spec,
    undefined,
  );
}

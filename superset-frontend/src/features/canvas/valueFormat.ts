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
  getValueFormatter,
  NumberFormats,
  type Currency,
} from '@superset-ui/core';
import type { CanvasRendererProps } from 'src/core/canvas/types';
import type { FieldMetadata } from './echarts/chartData';

export interface DisplayFormat {
  numberFormat?: string | null;
  currencyFormat?: FieldMetadata['currency'] | null;
}

export type ValueFormatter = (value: number) => string;

/** Only server-proven saved metrics supply inherited number/currency hints. */
export function metricFormat(field?: FieldMetadata): FieldMetadata | undefined {
  return field?.role === 'metric' && (field.d3format || field.currency?.symbol)
    ? field
    : undefined;
}

/** d3-format's `[[fill]align][sign][symbol][0][width][,][.precision][~][type]`. */
const D3_SPECIFIER =
  /^((?:.?[<>=^])?[-+( ]?[$#]?0?\d*),?(?:\.\d+)?~?([a-zA-Z%])?$/;

// d3 reads a bare `,` as `,.12~g`. Spelled out, a spec cannot match a format
// the app registers under a short name: `+,`, which is also what a currency
// formatter leaves of `+$,`, is a signed integer format and would round.
const FULL = ',.12~g';

/**
 * `spec` without its compaction, for an exact figure beside a compact one.
 * Currency, sign and percent scaling are kept; SI prefixes and SMART_NUMBER
 * become a grouped full number. Other specs, including named formats d3 cannot
 * parse, are returned unchanged.
 */
export function exactFormat(spec: string | undefined): string | undefined {
  if (!spec) return undefined;
  if (spec === NumberFormats.SMART_NUMBER) return ',';
  if (spec === NumberFormats.SMART_NUMBER_SIGNED) return `+${FULL}`;
  const match = D3_SPECIFIER.exec(spec);
  // Keep fill, alignment, sign, currency and width; group the full figure.
  return match?.[2] === 's' ? `${match[1]}${FULL}` : spec;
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
  currencyFormat?: FieldMetadata['currency'] | null,
): ValueFormatter {
  const inherited = suppressInherited ? undefined : metricFormat(field);
  const spec = numberFormat ?? inherited?.d3format ?? fallback;
  const savedCurrency =
    currencyFormat === undefined ? inherited?.currency : currencyFormat;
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

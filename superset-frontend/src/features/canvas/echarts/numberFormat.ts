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

/**
 * @fileoverview The number format a canvas widget falls back to. ECharts
 * prints a value exactly as it arrives, so a measure that came back as
 * 226243.46999999997 reaches a viewer with its full floating-point tail.
 * Widgets get the same default Superset's own charts use, while anything the
 * widget author formatted is left alone.
 */

import { getNumberFormatter, NumberFormats } from '@superset-ui/core';

/** A value with no format of its own, as Superset's charts would show it. */
export const formatValue = (value: unknown): string => {
  if (typeof value !== 'number')
    return value === null ? '' : String(value ?? '');
  return Number.isFinite(value)
    ? getNumberFormatter(NumberFormats.SMART_NUMBER)(value)
    : String(value);
};

/**
 * The placeholders a label template may use: `{a}` the series name, `{b}` the
 * item name, `{c}` the value (`{c0}`, `{c1}`, … one dimension of it) and `{d}`
 * the percent. A template reaching for anything else — `{@dimension}`, say —
 * is left to ECharts rather than half-understood here.
 */
const PLACEHOLDER = /\{([^{}]*)\}/g;
const VALUE = /^c(\d*)$/;
const KNOWN = /^(?:a|b|d|c\d*)$/;

interface LabelParams {
  seriesName?: string;
  name?: string;
  value?: unknown;
  percent?: number;
}

/** One dimension of a value, or every dimension as ECharts joins them. */
const valueAt = (value: unknown, index: string): string => {
  if (index !== '') {
    return formatValue(Array.isArray(value) ? value[Number(index)] : value);
  }
  return Array.isArray(value)
    ? value.map(formatValue).join(', ')
    : formatValue(value);
};

/**
 * A label template compiled to a formatter that runs its values through
 * {@link formatValue}, or `undefined` when the template interpolates no value
 * or uses a placeholder this does not implement — in both cases the template
 * is better left to ECharts.
 */
export function formattedLabelTemplate(
  template: string,
): ((params: LabelParams) => string) | undefined {
  const tokens = [...template.matchAll(PLACEHOLDER)].map(([, token]) => token);
  if (!tokens.some(token => VALUE.test(token))) return undefined;
  if (!tokens.every(token => KNOWN.test(token))) return undefined;
  return (params: LabelParams) =>
    template.replace(PLACEHOLDER, (_, token: string) => {
      const value = VALUE.exec(token);
      if (value) return valueAt(params?.value, value[1]);
      if (token === 'a') return params?.seriesName ?? '';
      if (token === 'b') return params?.name ?? '';
      return params?.percent === undefined ? '' : String(params.percent);
    });
}

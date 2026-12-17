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

import { isPlainObject } from 'lodash-es';
import type { MonthlyFormats } from './chartData';
import { formatTemporalLabel } from '../temporalFormat';

type Option = Record<string, unknown>;

/** Only canonical month starts get the default; shifted buckets stay exact. */
const monthlyLabel = (value: unknown): string =>
  typeof value === 'string' && /^\d{4}-(0[1-9]|1[0-2])$/.test(value)
    ? formatTemporalLabel(value, '%b %Y')
    : String(value ?? '');

const record = (value: unknown): Option =>
  isPlainObject(value) ? (value as Option) : {};

const entries = (value: unknown): unknown[] =>
  Array.isArray(value) ? value : [value];

const pointerFormatter = (value: unknown): unknown =>
  record(record(record(value).axisPointer).label).formatter;

/**
 * Display monthly categories without replacing their values or query-owned order.
 * `structured` retains $bind lineage after structured series, before resolution; an
 * unrelated axis containing the same date-like strings must not inherit a format.
 * Call after chrome so every explicit axis formatter wins over the default.
 * Category-label layout must run after this pass and preserve its formatter;
 * measure displayed labels, not canonical values, if applying density rules.
 */
export function withMonthlyFormats(
  option: Option,
  structured: Option,
  formats: MonthlyFormats = {},
): Option {
  const next = { ...option };
  const inheritedPointer =
    pointerFormatter(option) !== undefined ||
    entries(option.tooltip).some(item => pointerFormatter(item) !== undefined);
  ['xAxis', 'yAxis'].forEach(key => {
    if (option[key] === undefined) return;
    const axes = entries(option[key]).map((item, index) => {
      const axis = record(item);
      const boundAxis = record(entries(structured[key])[index]);
      const bind = record(record(boundAxis.data).$bind);
      const format =
        bind.source === 'dimension' &&
        !bind.single &&
        typeof bind.alias === 'string' &&
        Object.hasOwn(formats, bind.alias)
          ? formats[bind.alias]
          : undefined;
      const label = record(axis.axisLabel);
      if (
        !format ||
        (axis.type !== undefined && axis.type !== 'category') ||
        label.formatter !== undefined
      ) {
        return item;
      }
      const pointer = record(axis.axisPointer);
      const pointerLabel = record(pointer.label);
      return {
        ...axis,
        axisLabel: {
          ...label,
          formatter: monthlyLabel,
        },
        // ECharts also uses this label for its default axis-tooltip header.
        ...(!inheritedPointer && pointerLabel.formatter === undefined
          ? {
              axisPointer: {
                ...pointer,
                label: {
                  ...pointerLabel,
                  formatter: (params: { value: unknown }) =>
                    monthlyLabel(params.value),
                },
              },
            }
          : {}),
      };
    });
    next[key] = Array.isArray(option[key]) ? axes : axes[0];
  });
  return next;
}

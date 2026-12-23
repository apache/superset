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
 * The axes a dataZoom controls: its explicit index, else the first axis it
 * runs along, as ECharts picks it. One that names axes by id is left alone.
 */
function zoomedAxes(zoom: Option): [string, number[]] | undefined {
  if (zoom.xAxisId !== undefined || zoom.yAxisId !== undefined)
    return undefined;
  if (zoom.xAxisIndex !== undefined)
    return ['xAxis', entries(zoom.xAxisIndex) as number[]];
  if (zoom.yAxisIndex !== undefined)
    return ['yAxis', entries(zoom.yAxisIndex) as number[]];
  return [zoom.orient === 'vertical' ? 'yAxis' : 'xAxis', [0]];
}

/**
 * Display monthly categories without replacing their values or query-owned order.
 * `structured` retains $bind lineage after structured series, before resolution; an
 * unrelated axis containing the same date-like strings must not inherit a format.
 * Call after chrome so every explicit axis formatter wins over the default.
 * A slider zoom on a formatted axis labels its handles the same way.
 * Category-label layout must run after this pass and preserve its formatter;
 * measure displayed labels, not canonical values, if applying density rules.
 */
export function withMonthlyFormats(
  option: Option,
  structured: Option,
  formats: MonthlyFormats = {},
): Option {
  const next = { ...option };
  const formatted: Record<string, Set<number>> = {
    xAxis: new Set(),
    yAxis: new Set(),
  };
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
      formatted[key].add(index);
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
  // A slider's handle labels read the raw category, not the axis formatter.
  if (option.dataZoom !== undefined) {
    const zooms = entries(option.dataZoom).map(item => {
      // ECharts skips an entry that is not an object; one with no type is a
      // slider, so the entry must not become one.
      if (!isPlainObject(item)) return item;
      const zoom = item as Option;
      const target = zoomedAxes(zoom);
      if (
        (zoom.type !== undefined && zoom.type !== 'slider') ||
        zoom.labelFormatter !== undefined ||
        !target ||
        !target[1].some(index => formatted[target[0]].has(index))
      ) {
        return item;
      }
      return {
        ...zoom,
        labelFormatter: (_value: unknown, valueStr: unknown) =>
          monthlyLabel(valueStr),
      };
    });
    next.dataZoom = Array.isArray(option.dataZoom) ? zooms : zooms[0];
  }
  return next;
}

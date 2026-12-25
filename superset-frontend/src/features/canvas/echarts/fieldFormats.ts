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
import { metricFormat } from '../valueFormat';
import type { FieldMetadata, PlacementData } from './chartData';

type Option = Record<string, unknown>;

/** Series types ECharts puts on a cartesian grid unless told otherwise. */
const GRID_SERIES = new Set([
  'bar',
  'line',
  'scatter',
  'effectScatter',
  'pictorialBar',
  'boxplot',
  'candlestick',
  'k',
  'heatmap',
  'custom',
]);

/** The grid series whose values a saved metric format can describe. */
const FORMATTED_SERIES = new Set([
  'bar',
  'line',
  'scatter',
  'effectScatter',
  'pictorialBar',
]);

/** Scalar metric bindings only: datasets/tuples/unknown lineage stay neutral. */
export function seriesFieldFormats(
  option: Option,
  fields: PlacementData['fields'],
): (FieldMetadata | undefined)[] {
  const series = Array.isArray(option.series) ? option.series : [option.series];
  return series.map(item => {
    if (!isPlainObject(item)) return undefined;
    if ((item as Option).encode !== undefined) return undefined;
    const data = (item as Option).data as Option | undefined;
    const bind = data?.$bind as Option | undefined;
    const recordFields = bind?.fields as Option | undefined;
    const alias =
      bind?.source === 'metric'
        ? bind.alias
        : bind?.source === 'records' && recordFields?.children === undefined
          ? recordFields?.value
          : undefined;
    return typeof alias === 'string' && !bind?.single
      ? metricFormat(fields?.[alias])
      : undefined;
  });
}

/** ECharts selects an explicit index first, then ID, otherwise the first axis. */
function selectedAxisIndex(
  option: Option,
  series: Option,
  key: string,
): number {
  const index = series[`${key}Index`];
  if (index !== undefined && index !== null)
    return typeof index === 'number' && Number.isInteger(index) ? index : -1;
  const id = series[`${key}Id`];
  if (id === undefined || id === null) return 0;
  const axes = Array.isArray(option[key]) ? option[key] : [option[key]];
  return (axes as unknown[]).findIndex(
    axis =>
      isPlainObject(axis) &&
      (axis as Option).id != null &&
      String((axis as Option).id) === String(id),
  );
}

/** An axis may inherit only if every attached scalar series has the same units. */
export function axisFieldFormat(
  option: Option,
  fields: (FieldMetadata | undefined)[],
  axis: 'xAxis' | 'yAxis',
  index: number,
): FieldMetadata | undefined {
  const series = Array.isArray(option.series) ? option.series : [option.series];
  const other = axis === 'xAxis' ? 'yAxis' : 'xAxis';
  const axes = Array.isArray(option[other])
    ? (option[other] as Option[])
    : [option[other] as Option];
  const attached = series.flatMap((item, i) => {
    if (!isPlainObject(item)) return [];
    const record = item as Option;
    const type = String(record.type);
    const onGrid =
      record.coordinateSystem === undefined
        ? GRID_SERIES.has(type)
        : record.coordinateSystem === 'cartesian2d';
    if (!onGrid || selectedAxisIndex(option, record, axis) !== index) return [];
    // Another series on this axis, such as a boxplot, has no metric lineage.
    if (!FORMATTED_SERIES.has(type)) return [undefined];
    const otherAxis = axes[selectedAxisIndex(option, record, other)];
    // Two numeric axes or an encode need dimension lineage, not a series guess.
    const categorical =
      otherAxis?.type === 'category' ||
      otherAxis?.type === 'time' ||
      (other === 'xAxis' && otherAxis?.type === undefined);
    return [categorical && record.encode === undefined ? fields[i] : undefined];
  });
  const [first] = attached;
  return first &&
    attached.every(
      field =>
        field &&
        field.d3format === first.d3format &&
        field.currency?.symbol === first.currency?.symbol &&
        field.currency?.symbolPosition === first.currency?.symbolPosition,
    )
    ? first
    : undefined;
}

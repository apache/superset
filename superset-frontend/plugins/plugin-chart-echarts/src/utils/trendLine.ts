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
  DataRecordValue,
  DTTM_ALIAS,
  TimeseriesChartDataResponseResult,
  TimeseriesDataRecord,
} from '@superset-ui/core';
import type { SupersetTheme } from '@apache-superset/core/theme';
import type { SeriesOption } from 'echarts';
import type { LineStyleOption } from 'echarts/types/src/util/types';

/** Suffix of the columns added by the `linear_trend` post-processing step. */
const TREND_SUFFIX = '__linear_trend';

type LabelMap = Record<string, string[]>;

/** The trend line of each series: its value at each x-axis value. */
export type TrendLines = Map<string, Map<DataRecordValue, number>>;

/**
 * Takes the trend line columns out of a query result, so that only the plotted
 * values reach the sorting, stacking, legend and labels of the chart. The trend
 * lines are keyed by the name of their series after `verboseMap` is applied.
 */
export function splitTrendLines(
  queryData: TimeseriesChartDataResponseResult,
  {
    xAxis = DTTM_ALIAS,
    verboseMap = {},
  }: {
    xAxis?: string;
    verboseMap?: Record<string, string>;
  },
): {
  data: TimeseriesDataRecord[];
  labelMap: LabelMap;
  trendLines: TrendLines;
} {
  const data = queryData.data ?? [];
  const labelMap = queryData.label_map ?? {};
  const trendLines: TrendLines = new Map();
  const columns = new Set(Object.keys(data[0] ?? {}));
  const trendColumns = [...columns].filter(
    column =>
      column.endsWith(TREND_SUFFIX) &&
      columns.has(column.slice(0, -TREND_SUFFIX.length)),
  );
  if (trendColumns.length === 0) {
    return { data, labelMap, trendLines };
  }

  trendColumns.forEach(column => {
    const seriesName = column.slice(0, -TREND_SUFFIX.length);
    const values = new Map<DataRecordValue, number>();
    data.forEach(row => {
      const value = row[column];
      const x = row[xAxis];
      if (typeof value === 'number') {
        values.set(typeof x === 'bigint' ? Number(x) : x, value);
      }
    });
    trendLines.set(verboseMap[seriesName] || seriesName, values);
  });

  const withoutTrends = <V>(record: Record<string, V>) =>
    Object.fromEntries(
      Object.entries(record).filter(([key]) => !trendColumns.includes(key)),
    );
  return {
    data: data.map(row => withoutTrends(row) as TimeseriesDataRecord),
    labelMap: withoutTrends(labelMap),
    trendLines,
  };
}

/**
 * The line drawn for the trend of a series. It has the name of the series, so
 * both share a legend entry, and leaves the tooltip to the plotted values.
 */
export function transformTrendLine(
  series: SeriesOption,
  seriesData: SeriesOption['data'],
  trendLine: Map<DataRecordValue, number>,
  {
    isHorizontal = false,
    logAxis = false,
    theme,
  }: { isHorizontal?: boolean; logAxis?: boolean; theme: SupersetTheme },
): SeriesOption {
  const { id, name, itemStyle, lineStyle, yAxisIndex } =
    series as SeriesOption & {
      itemStyle?: { color?: string };
      lineStyle?: LineStyleOption;
      yAxisIndex?: number;
    };
  const points = (seriesData as DataRecordValue[][]).map(point => {
    const x = point[isHorizontal ? 1 : 0];
    const value = trendLine.get(x);
    // a logarithmic axis has no position for zero or negative values
    const y = value === undefined || (logAxis && value <= 0) ? null : value;
    return isHorizontal ? [y, x] : [x, y];
  });
  return {
    id: `${id}${TREND_SUFFIX}`,
    name,
    type: 'line',
    yAxisIndex,
    data: points,
    silent: true,
    showSymbol: false,
    tooltip: { show: false },
    lineStyle: {
      // bars colored by the primary axis have no color of their own
      color: itemStyle?.color ?? theme.colorText,
      opacity: lineStyle?.opacity,
      type: 'dashed',
      width: 2,
      // keeps the line visible on top of bars of its own color
      ...(series.type === 'bar' && {
        shadowColor: theme.colorBgContainer,
        shadowBlur: 3,
      }),
    },
  } as SeriesOption;
}

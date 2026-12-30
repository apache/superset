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
  NumberFormats,
  getMetricLabel,
  getSequentialSchemeRegistry,
  getTimeFormatter,
  getValueFormatter,
  rgbToHex,
  addAlpha,
  tooltipHtml,
  DataRecordValue,
} from '@superset-ui/core';
import { logging } from '@apache-superset/core/utils';
import { GenericDataType } from '@apache-superset/core/common';
import { memoizeOne } from 'memoize-one';
import { maxBy, minBy } from 'lodash-es';
import type { ComposeOption } from 'echarts/core';
import type { HeatmapSeriesOption } from 'echarts/charts';
import type { CallbackDataParams } from 'echarts/types/src/util/types';
import {
  HeatmapChartProps,
  HeatmapTransformedProps,
  SORT_Y_AXIS_NONE,
} from './types';
import { getDefaultTooltip } from '../utils/tooltip';
import { Refs } from '../types';
import { parseAxisBound } from '../utils/controls';
import { getPercentFormatter } from '../utils/formatters';
import { OpacityEnum } from '../constants';
import { getColtypesMapping } from '../utils/series';
import { convertInteger } from '../utils/convertInteger';
import { getSelectedHeatmapKeys, heatmapCellKey } from './crossFilter';

type EChartsOption = ComposeOption<HeatmapSeriesOption>;

const DEFAULT_ECHARTS_BOUNDS = [0, 200];

/**
 * Column name for the rank values added by the backend's rank post-processing operation.
 * This is used when the heatmap is in normalized mode to color cells by percentile rank.
 */
const RANK_COLUMN_NAME = 'rank';

/**
 * Extract unique values for an axis from the data.
 * Filters out null and undefined values.
 *
 * @param data - The dataset to extract values from
 * @param columnName - The column to extract unique values from
 * @returns Array of unique values from the specified column
 */
function extractUniqueValues(
  data: Record<string, DataRecordValue>[],
  columnName: string,
): DataRecordValue[] {
  const uniqueSet = new Set<DataRecordValue>();
  data.forEach(row => {
    const value = row[columnName];
    if (value !== null && value !== undefined) {
      uniqueSet.add(value);
    }
  });
  return Array.from(uniqueSet);
}

/**
 * Sort axis values based on the sort configuration.
 * Supports alphabetical (with numeric awareness) and metric value-based sorting.
 *
 * @param values - The unique values to sort
 * @param data - The full dataset
 * @param sortOption - Sort option string (e.g., 'alpha_asc', 'value_desc')
 * @param metricLabel - Label of the metric for value-based sorting
 * @param axisColumn - Column name for the axis being sorted
 * @returns Sorted array of values
 */
function sortAxisValues(
  values: DataRecordValue[],
  data: Record<string, DataRecordValue>[],
  sortOption: string | undefined,
  metricLabel: string,
  axisColumn: string,
): DataRecordValue[] {
  if (!sortOption) {
    // No sorting specified, return values as they appear in the data
    return values;
  }

  const isAscending = sortOption.includes('asc');
  const isValueSort = sortOption.includes('value');

  if (isValueSort) {
    // Sort by metric value - aggregate metric values for each axis category
    const valueMap = new Map<DataRecordValue, number>();
    data.forEach(row => {
      const axisValue = row[axisColumn];
      const metricValue = row[metricLabel];
      if (
        axisValue !== null &&
        axisValue !== undefined &&
        typeof metricValue === 'number'
      ) {
        const current = valueMap.get(axisValue) || 0;
        valueMap.set(axisValue, current + metricValue);
      }
    });

    return [...values].sort((a, b) => {
      const aValue = valueMap.get(a) || 0;
      const bValue = valueMap.get(b) || 0;
      return isAscending ? aValue - bValue : bValue - aValue;
    });
  }

  // Alphabetical/lexicographic sort
  return [...values].sort((a, b) => {
    // Check if both values are numeric for proper numeric sorting
    const aNum = typeof a === 'number' ? a : Number(a);
    const bNum = typeof b === 'number' ? b : Number(b);
    const aIsNumeric = Number.isFinite(aNum);
    const bIsNumeric = Number.isFinite(bNum);

    if (aIsNumeric && bIsNumeric) {
      // Both are numeric, sort numerically
      return isAscending ? aNum - bNum : bNum - aNum;
    }

    // At least one is non-numeric, use locale-aware string comparison
    const aStr = String(a);
    const bStr = String(b);
    const comparison = aStr.localeCompare(bStr, undefined, { numeric: true });
    return isAscending ? comparison : -comparison;
  });
}

// Calculated totals per x and y categories plus total
const calculateTotals = memoizeOne(
  (
    data: Record<string, any>[],
    xAxis: string,
    groupby: string,
    metric: string,
  ) =>
    data.reduce(
      (acc, row) => {
        const value = row[metric];
        if (typeof value !== 'number') {
          return acc;
        }
        const x = row[xAxis] as string;
        const y = row[groupby] as string;
        const xTotal = acc.x[x] || 0;
        const yTotal = acc.y[y] || 0;
        return {
          x: { ...acc.x, [x]: xTotal + value },
          y: { ...acc.y, [y]: yTotal + value },
          total: acc.total + value,
        };
      },
      { x: {}, y: {}, total: 0 },
    ),
);

export default function transformProps(
  chartProps: HeatmapChartProps,
): HeatmapTransformedProps {
  const refs: Refs = {};
  const {
    width,
    height,
    formData,
    queriesData,
    datasource,
    theme,
    hooks = {},
    filterState,
    emitCrossFilters = false,
  } = chartProps;
  const {
    bottomMargin,
    linearColorScheme,
    leftMargin,
    legendType = 'continuous',
    metric = '',
    normalizeAcross,
    normalized,
    borderColor,
    borderWidth = 0,
    showLegend,
    showPercentage,
    showValues,
    xscaleInterval,
    yscaleInterval,
    valueBounds,
    yAxisFormat,
    xAxisTimeFormat,
    xAxisLabelRotation,
    currencyFormat,
    sortXAxis,
    sortYAxis,
    xAxisTitle,
    xAxisTitleMargin = 40,
    yAxisTitle,
    yAxisTitleMargin = 50,
    yAxisTitlePosition = 'Left',
  } = formData;
  const hasAxisTitle = !!xAxisTitle || !!yAxisTitle;
  const metricLabel = getMetricLabel(metric);
  const [{ data, colnames, coltypes, detected_currency: detectedCurrency }] =
    queriesData;
  const {
    columnFormats = {},
    currencyFormats = {},
    currencyCodeColumn,
  } = datasource;
  const colorColumn = normalized ? RANK_COLUMN_NAME : metricLabel;
  const colors = getSequentialSchemeRegistry().get(linearColorScheme)?.colors;
  const getAxisFormatter =
    (colType: GenericDataType) => (value: number | string) => {
      if (colType === GenericDataType.Temporal) {
        if (typeof value === 'string') {
          return getTimeFormatter(xAxisTimeFormat)(Number.parseInt(value, 10));
        }
        return getTimeFormatter(xAxisTimeFormat)(value);
      }
      return String(value);
    };

  const xAxisFormatter = getAxisFormatter(coltypes[0]);
  const yAxisFormatter = getAxisFormatter(coltypes[1]);
  const percentFormatter = getPercentFormatter(NumberFormats.PERCENT_2_POINT);
  const valueFormatter = getValueFormatter(
    metric,
    currencyFormats,
    columnFormats,
    yAxisFormat,
    currencyFormat,
    undefined,
    data,
    currencyCodeColumn,
    detectedCurrency,
  );

  let [min, max] = (valueBounds || []).map(parseAxisBound);
  if (min === undefined) {
    min =
      (minBy(data, row => row[colorColumn])?.[colorColumn] as number) ||
      DEFAULT_ECHARTS_BOUNDS[0];
  }
  if (max === undefined) {
    max =
      (maxBy(data, row => row[colorColumn])?.[colorColumn] as number) ||
      DEFAULT_ECHARTS_BOUNDS[1];
  }

  // Extract and sort unique axis values
  // Use colnames to get the actual column names in the data
  const [xAxisColumnName, yAxisColumnName] = colnames;

  const xAxisValues = extractUniqueValues(data, xAxisColumnName);
  const yAxisValues = extractUniqueValues(data, yAxisColumnName);

  const sortedXAxisValues = sortAxisValues(
    xAxisValues,
    data,
    sortXAxis,
    metricLabel,
    xAxisColumnName,
  );
  // Unlike the X-axis (often a temporal column that already arrives from
  // the backend in a natural, e.g. chronological, order), the Y-axis
  // groupby dimension has no such natural ordering to fall back on, so
  // default it to ascending sort when the user hasn't chosen one.
  // SORT_Y_AXIS_NONE is an explicit "keep original order" selection (distinct
  // from null/undefined, which means the control was never touched or was
  // cleared, and both map to the alpha_asc default).
  const effectiveSortYAxis =
    sortYAxis === SORT_Y_AXIS_NONE ? undefined : (sortYAxis ?? 'alpha_asc');
  const sortedYAxisValues = sortAxisValues(
    yAxisValues,
    data,
    effectiveSortYAxis,
    metricLabel,
    yAxisColumnName,
  );

  // Create lookup maps for axis indices
  const xAxisIndexMap = new Map<DataRecordValue, number>(
    sortedXAxisValues.map((value, index) => [value, index]),
  );
  const yAxisIndexMap = new Map<DataRecordValue, number>(
    sortedYAxisValues.map((value, index) => [value, index]),
  );

  const coltypeMapping = getColtypesMapping(queriesData[0]);
  const selectedKeys = getSelectedHeatmapKeys(filterState?.selectedValues);
  const hasSelection = selectedKeys.length > 0;

  // Heatmap cells are uniformly sized because both axes are categorical and
  // divide the plot area evenly. Estimate a single cell's footprint so the
  // in-cell value labels can be shrunk to fit (and hidden when they cannot).
  // The plot area is approximated from the full chart size; exact margins
  // (legend, axis labels) aren't known here but the estimate is close enough
  // to drive font sizing.
  const numXCategories = sortedXAxisValues.length;
  const numYCategories = sortedYAxisValues.length;
  const cellWidth = numXCategories > 0 ? width / numXCategories : width;
  const cellHeight = numYCategories > 0 ? height / numYCategories : height;

  // Size the value-label font to the widest value so no cell overflows.
  // Approximate digit width as ~0.6em, clamp to a readable range, and hide
  // the labels entirely when even the minimum size cannot fit.
  const VALUE_LABEL_MAX_FONT_SIZE = 12;
  const VALUE_LABEL_MIN_FONT_SIZE = 6;
  const VALUE_LABEL_CHAR_WIDTH_RATIO = 0.6;
  const VALUE_LABEL_PADDING = 4;
  const longestValueLength = showValues
    ? data.reduce((longest, row) => {
        const formatted = valueFormatter(row[metricLabel] as number);
        return Math.max(longest, formatted.length);
      }, 0)
    : 0;
  const horizontalFitFontSize =
    longestValueLength > 0
      ? (cellWidth - VALUE_LABEL_PADDING) /
        (longestValueLength * VALUE_LABEL_CHAR_WIDTH_RATIO)
      : VALUE_LABEL_MAX_FONT_SIZE;
  const verticalFitFontSize = cellHeight - VALUE_LABEL_PADDING;
  const fittedValueFontSize = Math.floor(
    Math.min(
      VALUE_LABEL_MAX_FONT_SIZE,
      horizontalFitFontSize,
      verticalFitFontSize,
    ),
  );
  const showValueLabels =
    showValues && fittedValueFontSize >= VALUE_LABEL_MIN_FONT_SIZE;

  const series: HeatmapSeriesOption[] = [
    {
      name: metricLabel,
      type: 'heatmap',
      cursor: emitCrossFilters ? 'pointer' : 'default',
      data: data.flatMap(row => {
        const xValue = row[xAxisColumnName];
        const yValue = row[yAxisColumnName];
        const metricValue = row[metricLabel];
        const rankValue = row[RANK_COLUMN_NAME];

        // Convert to axis indices for ECharts when explicit axis data is provided
        const xIndex = xAxisIndexMap.get(xValue);
        const yIndex = yAxisIndexMap.get(yValue);

        if (xIndex === undefined || yIndex === undefined) {
          // Log a warning for debugging
          logging.warn(
            `Heatmap: Skipping row due to missing axis value. xValue: ${xValue}, yValue: ${yValue}, metricValue: ${metricValue}`,
            row,
          );
          return [];
        }
        if (normalized && rankValue === undefined) {
          logging.error(
            `Heatmap: Skipping row due to missing rank value. xValue: ${xValue}, yValue: ${yValue}, metricValue: ${metricValue}`,
            row,
          );
          return [];
        }

        const cellKey = heatmapCellKey(xValue, yValue);
        const isSelected = selectedKeys.includes(cellKey);
        const cellValue = normalized
          ? [xIndex, yIndex, metricValue, rankValue]
          : [xIndex, yIndex, metricValue];

        return [
          {
            value: cellValue,
            xValue,
            yValue,
            ...(hasSelection && {
              itemStyle: isSelected
                ? {
                    opacity: OpacityEnum.NonTransparent,
                    borderColor: theme.colorText,
                    borderWidth: 2,
                  }
                : {
                    opacity: OpacityEnum.SemiTransparent,
                  },
            }),
          },
        ];
      }) as any,
      label: {
        show: showValueLabels,
        fontSize: fittedValueFontSize,
        formatter: (params: CallbackDataParams) => {
          const paramsValue = params.value as (string | number)[];
          return valueFormatter(paramsValue?.[2] as number | null | undefined);
        },
      },
      itemStyle: {
        borderColor: addAlpha(
          rgbToHex(borderColor.r, borderColor.g, borderColor.b),
          borderColor.a,
        ),
        borderWidth,
      },
      emphasis: {
        itemStyle: {
          borderColor: 'transparent',
          shadowBlur: 10,
          shadowColor: addAlpha(theme.colorText, 0.3),
        },
      },
    },
  ];

  const echartOptions: EChartsOption = {
    grid: {
      // Legacy containLabel only fits the tick labels, so an axis title
      // would be clipped. With a title set, the grid's own box has to
      // contain the axis names as well as the labels.
      ...(hasAxisTitle
        ? {
            outerBoundsMode: 'same' as const,
            outerBoundsContain: 'all' as const,
          }
        : { containLabel: true }),
      bottom: bottomMargin,
      left: leftMargin,
    },
    legend: {
      show: false,
    },
    series,
    tooltip: {
      ...getDefaultTooltip(refs),
      formatter: (params: CallbackDataParams) => {
        const totals = calculateTotals(
          data,
          xAxisColumnName,
          yAxisColumnName,
          metricLabel,
        );
        const paramsValue = params.value as (string | number)[];
        // paramsValue contains [xIndex, yIndex, metricValue, rankValue?]
        // We need to look up the actual axis values from the sorted arrays
        const xIndex = paramsValue?.[0] as number;
        const yIndex = paramsValue?.[1] as number;
        const value = paramsValue?.[2] as number | null | undefined;
        const xValue = sortedXAxisValues[xIndex];
        const yValue = sortedYAxisValues[yIndex];
        // Format the axis values for display (handle null/undefined with empty string fallback)
        // Convert to string/number for formatter compatibility
        const formattedX =
          xValue !== null && xValue !== undefined
            ? xAxisFormatter(xValue as string | number)
            : '';
        const formattedY =
          yValue !== null && yValue !== undefined
            ? yAxisFormatter(yValue as string | number)
            : '';
        const formattedValue = valueFormatter(value);
        let percentage = 0;
        let suffix = 'heatmap';
        if (typeof value === 'number') {
          if (normalizeAcross === 'x') {
            percentage = value / totals.x[String(xValue)];
            suffix = formattedX;
          } else if (normalizeAcross === 'y') {
            percentage = value / totals.y[String(yValue)];
            suffix = formattedY;
          } else {
            percentage = value / totals.total;
            suffix = 'heatmap';
          }
        }
        const title = `${formattedX} (${formattedY})`;
        const row = [colnames[2], formattedValue];
        if (showPercentage) {
          row.push(`${percentFormatter(percentage)} (${suffix})`);
        }
        return tooltipHtml([row], title);
      },
    },
    visualMap: {
      type: legendType,
      min,
      max,
      calculable: true,
      orient: 'horizontal',
      right: 0,
      top: 0,
      itemHeight: legendType === 'continuous' ? 300 : 14,
      itemWidth: 15,
      formatter: (min: number) => valueFormatter(min),
      inRange: {
        color: colors,
      },
      show: showLegend,
      // By default, ECharts uses the last dimension which is rank
      dimension: normalized ? 3 : 2,
    },
    xAxis: {
      type: 'category',
      data: sortedXAxisValues,
      ...(!!xAxisTitle && {
        name: xAxisTitle,
        nameGap: convertInteger(xAxisTitleMargin),
        nameLocation: 'middle' as const,
      }),
      axisLabel: {
        formatter: xAxisFormatter,
        interval: xscaleInterval === -1 ? 'auto' : xscaleInterval - 1,
        rotate: xAxisLabelRotation,
        // Drop any labels that still collide after layout. This keeps
        // narrow dashboard tiles readable, matching the behaviour that
        // Explore's wider canvas gets from interval skipping alone.
        hideOverlap: true,
        // Label room is measured with this font rather than the global textStyle.
        fontFamily: theme.fontFamily,
      },
    },
    yAxis: {
      type: 'category',
      data: sortedYAxisValues,
      ...(!!yAxisTitle && {
        name: yAxisTitle,
        nameGap: convertInteger(yAxisTitleMargin),
        nameLocation:
          yAxisTitlePosition === 'Left'
            ? ('middle' as const)
            : ('end' as const),
      }),
      axisLabel: {
        formatter: yAxisFormatter,
        interval: yscaleInterval === -1 ? 'auto' : yscaleInterval - 1,
        hideOverlap: true,
        fontFamily: theme.fontFamily,
      },
    },
  };
  return {
    refs,
    echartOptions,
    width,
    height,
    formData,
    onContextMenu: hooks.onContextMenu,
    setDataMask: hooks.setDataMask,
    filterState,
    emitCrossFilters,
    coltypeMapping,
  };
}

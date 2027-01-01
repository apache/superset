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
  DataRecord,
  DataRecordValue,
  ensureIsArray,
  getMetricLabel,
  getNumberFormatter,
  getTimeFormatter,
  isAdhocColumn,
  NumberFormatter,
  rgbToHex,
  tooltipHtml,
} from '@superset-ui/core';
import { GenericDataType } from '@apache-superset/core/common';
import type { ComposeOption } from 'echarts/core';
import type { BarSeriesOption } from 'echarts/charts';
import {
  EchartsWaterfallChartProps,
  ISeriesData,
  WaterfallChartTransformedProps,
  ICallbackDataParams,
} from './types';
import { getDefaultTooltip } from '../utils/tooltip';
import { defaultGrid, defaultYAxis } from '../defaults';
import { ASSIST_MARK, LEGEND, TOKEN, TOTAL_MARK } from './constants';
import { getColtypesMapping, sanitizeHtml } from '../utils/series';
import { normalizeRgbaColor } from '../utils/colors';
import { Refs } from '../types';
import { EMPTY_STRING, NULL_STRING, OpacityEnum } from '../constants';
import { getSelectedCrossFilterKeys } from '../utils/crossFilter';
import { isWaterfallBarDimmed, WaterfallCategory } from './crossFilter';

type EChartsOption = ComposeOption<BarSeriesOption>;

/**
 * A data row plus its provenance. Synthetic total rows are flagged here
 * rather than identified by comparing a category or breakdown value with
 * the total label, so data values that happen to equal that label (for
 * example a category named "Total") render as regular bars.
 */
type WaterfallRow = {
  data: DataRecord;
  isTotal: boolean;
};

function formatTooltip({
  params,
  breakdownName,
  defaultFormatter,
  xAxisFormatter,
  totalMark,
  isTotalByIndex,
}: {
  params: ICallbackDataParams[];
  breakdownName?: string;
  defaultFormatter: NumberFormatter | CurrencyFormatter;
  xAxisFormatter: (value: number | string, index: number) => string;
  totalMark: string;
  isTotalByIndex: boolean[];
}) {
  const series = params.find(
    param => param.seriesName !== ASSIST_MARK && param.data.value !== TOKEN,
  );

  // We may have no matching series depending on the legend state
  if (!series) {
    return '';
  }

  const isTotal = Boolean(isTotalByIndex[series.dataIndex]);

  const title =
    !isTotal || breakdownName
      ? sanitizeHtml(xAxisFormatter(series.name, series.dataIndex))
      : undefined;
  const rows: string[][] = [];
  if (!isTotal) {
    rows.push([
      series.seriesName!,
      defaultFormatter(series.data.originalValue),
    ]);
  }
  rows.push([totalMark, defaultFormatter(series.data.totalSum)]);
  return tooltipHtml(rows, title);
}

function transformer({
  data,
  xAxis,
  metric,
  breakdown,
  totalMark,
  showTotal,
}: {
  data: DataRecord[];
  xAxis: string;
  metric: string;
  breakdown?: string;
  totalMark: string;
  showTotal: boolean;
}) {
  // Group by series (temporary map)
  const groupedData = data.reduce((acc, cur) => {
    const categoryLabel = cur[xAxis] as string;
    const categoryData = acc.get(categoryLabel) || [];
    categoryData.push(cur);
    acc.set(categoryLabel, categoryData);
    return acc;
  }, new Map<string, DataRecord[]>());

  const transformedData: WaterfallRow[] = [];

  if (breakdown) {
    groupedData.forEach((value, key) => {
      // Calc total per period
      const sum = value.reduce(
        (acc, cur) => acc + ((cur[metric] as number) ?? 0),
        0,
      );
      transformedData.push(...value.map(data => ({ data, isTotal: false })));
      // Push total per period to the end of period values array
      if (showTotal) {
        transformedData.push({
          data: {
            [xAxis]: key,
            [breakdown]: totalMark,
            [metric]: sum,
          },
          isTotal: true,
        });
      }
    });
  } else {
    let total = 0;
    groupedData.forEach((value, key) => {
      const sum = value.reduce(
        (acc, cur) => acc + ((cur[metric] as number) ?? 0),
        0,
      );
      transformedData.push({
        data: {
          [xAxis]: key,
          [metric]: sum,
        },
        isTotal: false,
      });
      total += sum;
    });
    if (showTotal) {
      transformedData.push({
        data: {
          [xAxis]: totalMark,
          [metric]: total,
        },
        isTotal: true,
      });
    }
  }

  return transformedData;
}

export default function transformProps(
  chartProps: EchartsWaterfallChartProps,
): WaterfallChartTransformedProps {
  const {
    emitCrossFilters,
    filterState,
    width,
    height,
    formData,
    legendState,
    queriesData,
    hooks,
    theme,
    inContextMenu,
  } = chartProps;
  const refs: Refs = {};
  const [queryData] = queriesData;
  const data = queryData?.data ?? [];
  const coltypeMapping = getColtypesMapping({
    coltypes: queryData?.coltypes ?? [],
    colnames: queryData?.colnames ?? [],
  });
  const selectedKeys = getSelectedCrossFilterKeys(filterState?.selectedValues);
  const { setDataMask = () => {}, onContextMenu, onLegendStateChanged } = hooks;
  const {
    currencyFormat,
    granularitySqla = '',
    groupby,
    increaseColor: rawIncreaseColor,
    decreaseColor: rawDecreaseColor,
    totalColor: rawTotalColor,
    metric = '',
    xAxis,
    xTicksLayout,
    xAxisTimeFormat,
    showLegend,
    showXAxis = true,
    showYAxis = true,
    yAxisLabel,
    xAxisLabel,
    yAxisFormat,
    showValue,
    showTotal,
    totalLabel,
    increaseLabel,
    decreaseLabel,
  } = formData;
  // `increase_color` / `decrease_color` are shared control names; tolerate the
  // hex strings other charts save under them (e.g. after a viz type switch).
  const increaseColor = normalizeRgbaColor(rawIncreaseColor, {
    r: 90,
    g: 193,
    b: 137,
    a: 1,
  });
  const decreaseColor = normalizeRgbaColor(rawDecreaseColor, {
    r: 224,
    g: 67,
    b: 85,
    a: 1,
  });
  const totalColor = normalizeRgbaColor(rawTotalColor, {
    r: 102,
    g: 102,
    b: 102,
    a: 1,
  });
  const defaultFormatter = currencyFormat?.symbol
    ? new CurrencyFormatter({ d3Format: yAxisFormat, currency: currencyFormat })
    : getNumberFormatter(yAxisFormat);

  const totalMark = totalLabel || TOTAL_MARK;
  const legendNames = {
    INCREASE: increaseLabel || LEGEND.INCREASE,
    DECREASE: decreaseLabel || LEGEND.DECREASE,
    TOTAL: totalLabel || LEGEND.TOTAL,
  };

  const seriesformatter = (params: ICallbackDataParams) => {
    const { data } = params;
    const { originalValue } = data;
    return defaultFormatter(originalValue as number);
  };
  const groupbyArray = ensureIsArray(groupby);
  const breakdownColumn = groupbyArray.length ? groupbyArray[0] : undefined;
  const breakdownName = isAdhocColumn(breakdownColumn)
    ? breakdownColumn.label!
    : breakdownColumn;
  const xAxisColumn = xAxis || granularitySqla;
  const xAxisName = isAdhocColumn(xAxisColumn)
    ? xAxisColumn.label!
    : xAxisColumn;
  const metricLabel = getMetricLabel(metric);

  const transformedData = transformer({
    data,
    breakdown: breakdownName,
    xAxis: xAxisName,
    metric: metricLabel,
    totalMark,
    showTotal,
  });

  const assistData: ISeriesData[] = [];
  const increaseData: ISeriesData[] = [];
  const decreaseData: ISeriesData[] = [];
  const totalData: ISeriesData[] = [];

  let previousTotal = 0;
  const categories: WaterfallCategory[] = [];

  transformedData.forEach((row, index, self) => {
    const { data: datum, isTotal } = row;
    const isPeriodTotal = Boolean(breakdownName && isTotal);
    const isGrandTotal = !breakdownName && isTotal;
    categories.push({
      isGrandTotal,
      xOnly: !breakdownColumn || isPeriodTotal,
      xColumn: xAxisColumn,
      xValue: (isGrandTotal ? null : datum[xAxisName]) as DataRecordValue,
      breakdownColumn,
      breakdownValue:
        isPeriodTotal || !breakdownName
          ? undefined
          : (datum[breakdownName] as DataRecordValue),
    });
    // The cumulative sum runs over data rows only; synthetic total rows
    // display the running sum without contributing to it.
    const totalSum = self
      .slice(0, index + 1)
      .reduce(
        (prev, cur) =>
          cur.isTotal ? prev : prev + ((cur.data[metricLabel] as number) ?? 0),
        0,
      );

    const originalValue = datum[metricLabel] as number;
    let value = originalValue;
    const oppositeSigns = Math.sign(previousTotal) !== Math.sign(totalSum);
    if (oppositeSigns) {
      value = Math.sign(value) * (Math.abs(value) - Math.abs(previousTotal));
    }

    if (isTotal) {
      increaseData.push({ value: TOKEN });
      decreaseData.push({ value: TOKEN });
      totalData.push({
        value: totalSum,
        originalValue: totalSum,
        totalSum,
      });
    } else if (value < 0) {
      increaseData.push({ value: TOKEN });
      decreaseData.push({
        value: totalSum < 0 ? value : -value,
        originalValue,
        totalSum,
      });
      totalData.push({ value: TOKEN });
    } else {
      increaseData.push({
        value: totalSum > 0 ? value : -value,
        originalValue,
        totalSum,
      });
      decreaseData.push({ value: TOKEN });
      totalData.push({ value: TOKEN });
    }

    const color = oppositeSigns
      ? value > 0
        ? rgbToHex(increaseColor.r, increaseColor.g, increaseColor.b)
        : rgbToHex(decreaseColor.r, decreaseColor.g, decreaseColor.b)
      : 'transparent';

    let opacity = 1;
    if (legendState?.[legendNames.INCREASE] === false && value > 0) {
      opacity = 0;
    } else if (legendState?.[legendNames.DECREASE] === false && value < 0) {
      opacity = 0;
    }

    if (isTotal) {
      assistData.push({ value: TOKEN });
    } else if (index === 0) {
      assistData.push({
        value: 0,
      });
    } else if (oppositeSigns || Math.abs(totalSum) > Math.abs(previousTotal)) {
      assistData.push({
        value: previousTotal,
        itemStyle: { color, opacity },
      });
    } else {
      assistData.push({
        value: totalSum,
        itemStyle: { color, opacity },
      });
    }

    previousTotal = totalSum;
  });

  const applyCrossFilterStyle = (item: ISeriesData, index: number) => {
    const category = categories[index];
    if (
      !category ||
      item.value === TOKEN ||
      !isWaterfallBarDimmed(category, selectedKeys) ||
      item.itemStyle?.opacity === 0
    ) {
      return item;
    }
    return {
      ...item,
      itemStyle: {
        ...item.itemStyle,
        opacity: OpacityEnum.SemiTransparent,
      },
    };
  };

  const xAxisColumns: string[] = [];
  const xAxisData = transformedData.map(row => {
    let column = xAxisName;
    let value = row.data[xAxisName];
    if (breakdownName && !row.isTotal) {
      column = breakdownName;
      value = row.data[breakdownName];
    }
    if (value == null) {
      value = NULL_STRING;
    } else if (value === '') {
      value = EMPTY_STRING;
    }
    if (typeof value !== 'string' && typeof value !== 'number') {
      value = String(value);
    }
    xAxisColumns.push(column);
    return value;
  });

  const xAxisFormatter = (value: number | string, index: number) => {
    // Only the synthetic total label skips axis formatting; a data value
    // equal to the label formats like any other category value.
    if (transformedData[index]?.isTotal && value === totalMark) {
      return totalMark;
    }
    if (coltypeMapping[xAxisColumns[index]] === GenericDataType.Temporal) {
      if (typeof value === 'string') {
        return getTimeFormatter(xAxisTimeFormat)(Number.parseInt(value, 10));
      }
      return getTimeFormatter(xAxisTimeFormat)(value);
    }
    return String(value);
  };

  let axisLabel: {
    rotate?: number;
    hideOverlap?: boolean;
    show?: boolean;
    formatter?: typeof xAxisFormatter;
  };
  if (xTicksLayout === '45°') {
    axisLabel = { rotate: -45 };
  } else if (xTicksLayout === '90°') {
    axisLabel = { rotate: -90 };
  } else if (xTicksLayout === 'flat') {
    axisLabel = { rotate: 0 };
  } else if (xTicksLayout === 'staggered') {
    axisLabel = { rotate: -45 };
  } else {
    axisLabel = { show: true };
  }
  axisLabel.formatter = xAxisFormatter;
  axisLabel.hideOverlap = false;

  const seriesProps: Pick<
    BarSeriesOption,
    'type' | 'stack' | 'emphasis' | 'cursor'
  > = {
    type: 'bar',
    stack: 'stack',
    cursor: emitCrossFilters ? 'pointer' : 'default',
    emphasis: {
      disabled: true,
    },
  };
  const labelProps = {
    show: showValue,
    formatter: seriesformatter,
    color: theme.colorText,
    borderColor: theme.colorBgBase,
    borderWidth: 1,
  };
  const barSeries: BarSeriesOption[] = [
    {
      ...seriesProps,
      name: ASSIST_MARK,
      // Spacers share this series with the sign-crossing segments. A pointer
      // on the whole series invites clicks on the empty area under a bar.
      cursor: 'default',
      data: assistData.map(applyCrossFilterStyle),
    },
    {
      ...seriesProps,
      name: legendNames.INCREASE,
      label: {
        ...labelProps,
        position: 'top',
      },
      itemStyle: {
        color: rgbToHex(increaseColor.r, increaseColor.g, increaseColor.b),
      },
      data: increaseData.map(applyCrossFilterStyle),
    },
    {
      ...seriesProps,
      name: legendNames.DECREASE,
      label: {
        ...labelProps,
        position: 'bottom',
      },
      itemStyle: {
        color: rgbToHex(decreaseColor.r, decreaseColor.g, decreaseColor.b),
      },
      data: decreaseData.map(applyCrossFilterStyle),
    },
    {
      ...seriesProps,
      name: legendNames.TOTAL,
      label: {
        ...labelProps,
        position: 'top',
      },
      itemStyle: {
        color: rgbToHex(totalColor.r, totalColor.g, totalColor.b),
      },
      data: totalData.map(applyCrossFilterStyle),
    },
  ];

  const echartOptions: EChartsOption = {
    grid: {
      ...defaultGrid,
      top: theme.sizeUnit * 7,
      // Reclaim the axis-oriented padding when an axis is hidden so an
      // axis-free chart gets a clean, tight layout instead of empty margins.
      bottom: theme.sizeUnit * (showXAxis ? 7 : 3),
      left: theme.sizeUnit * (showYAxis ? 5 : 2),
      right: theme.sizeUnit * 7,
    },
    legend: {
      show: showLegend,
      selected: legendState,
      data: [legendNames.INCREASE, legendNames.DECREASE, legendNames.TOTAL],
    },
    xAxis: {
      show: showXAxis,
      data: xAxisData,
      type: 'category',
      name: xAxisLabel,
      nameTextStyle: {
        padding: [theme.sizeUnit * 4, 0, 0, 0],
      },
      nameLocation: 'middle',
      axisLabel,
    },
    yAxis: {
      ...defaultYAxis,
      show: showYAxis,
      type: 'value',
      nameTextStyle: {
        padding: [0, 0, theme.sizeUnit * 5, 0],
      },
      nameLocation: 'middle',
      name: yAxisLabel,
      axisLabel: { formatter: defaultFormatter },
    },
    tooltip: {
      ...getDefaultTooltip(refs),
      appendToBody: true,
      trigger: 'axis',
      show: !inContextMenu,
      formatter: (params: any) =>
        formatTooltip({
          params,
          breakdownName,
          defaultFormatter,
          xAxisFormatter,
          totalMark,
          isTotalByIndex: transformedData.map(row => row.isTotal),
        }),
    },
    series: barSeries,
  };

  return {
    refs,
    formData,
    width,
    height,
    echartOptions,
    setDataMask,
    onContextMenu,
    onLegendStateChanged,
    emitCrossFilters,
    filterState,
    coltypeMapping,
    categories,
  };
}

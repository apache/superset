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
import type { ComposeOption } from 'echarts/core';
import type { BarSeriesOption } from 'echarts/charts';
import type { GridComponentOption } from 'echarts/components';
import type { CallbackDataParams } from 'echarts/types/src/util/types';
import { isEmpty } from 'lodash-es';
import {
  CategoricalColorNamespace,
  DataRecordValue,
  NumberFormats,
  ensureIsArray,
  getColumnLabel,
  getValueFormatter,
  tooltipHtml,
  tooltipMarker,
} from '@superset-ui/core';
import { t } from '@apache-superset/core/translation';
import { HistogramChartProps, HistogramTransformedProps } from './types';
import { LegendOrientation, LegendType, Refs } from '../types';
import { defaultGrid, defaultYAxis } from '../defaults';
import { OpacityEnum } from '../constants';
import {
  calculateLowerLogTick,
  getColtypesMapping,
  getLegendProps,
  getLegendScrollDataIndex,
} from '../utils/series';
import { getDefaultTooltip } from '../utils/tooltip';
import { getPercentFormatter } from '../utils/formatters';
import { getSelectedCrossFilterKeys } from '../utils/crossFilter';
import {
  HistogramBin,
  getHistogramCrossFilterKey,
  parseBinKey,
} from './crossFilter';

// keep in sync with COLUMN_FIELD_NAME in
// superset/utils/pandas_postprocessing/histogram.py
const COLUMN_FIELD_NAME = '__column__';

export default function transformProps(
  chartProps: HistogramChartProps,
): HistogramTransformedProps {
  const refs: Refs = {};
  let focusedSeries: number | undefined;
  const {
    datasource: { currencyFormats = {}, columnFormats = {} },
    emitCrossFilters,
    filterState,
    formData,
    height,
    hooks,
    legendState = {},
    legendIndex,
    queriesData,
    theme,
    width,
  } = chartProps;
  const {
    onContextMenu,
    onLegendScroll,
    onLegendStateChanged,
    setDataMask = () => {},
  } = hooks;
  const {
    colorScheme,
    column,
    groupby = [],
    normalize,
    showLegend,
    showSelectorLegend,
    showValue,
    sliceId,
    xAxisFormat,
    xAxisTitle,
    yAxisTitle,
    yAxisFormat,
    yAxisLogScale,
  } = formData;
  const queryData = queriesData[0] ?? { data: [] };
  const data = queryData.data ?? [];
  const coltypeMapping = getColtypesMapping(queryData);
  const selectedKeys = getSelectedCrossFilterKeys(filterState?.selectedValues);
  const columns = ensureIsArray(column);
  const isMultiColumn = columns.length > 1;
  // A bar of a multi-column chart cannot say which column it filters on, so
  // cross-filtering is limited to single-column charts.
  const canCrossFilter = Boolean(emitCrossFilters) && !isMultiColumn;
  const colorFn = CategoricalColorNamespace.getScale(colorScheme);

  const formatter = (format: string) =>
    getValueFormatter(
      columns[0],
      currencyFormats,
      columnFormats,
      format,
      undefined,
    );
  const xAxisFormatter = formatter(xAxisFormat);
  const yAxisFormatter = formatter(yAxisFormat);

  const percentFormatter = getPercentFormatter(NumberFormats.PERCENT_2_POINT);
  const groupbySet = new Set(groupby.map(getColumnLabel));
  const [firstRow] = data;
  const binKeys = firstRow
    ? Object.keys(firstRow).filter(
        key => !groupbySet.has(key) && parseBinKey(key) !== undefined,
      )
    : [];
  const bins: HistogramBin[] = binKeys.map((key, index) => {
    const edges = parseBinKey(key);
    const start = edges?.start ?? Number.NaN;
    const end = edges?.end ?? Number.NaN;
    const startLabel = xAxisFormatter(start);
    const endLabel = xAxisFormatter(end);
    return {
      start,
      end,
      isLast: index === binKeys.length - 1,
      label: `${startLabel} - ${endLabel}`,
      endLabel,
    };
  });
  const xAxisData = bins.map(bin => bin.label);
  const seriesGroupby: DataRecordValue[][] = [];
  const rows = data.map(datum => ({
    datum,
    groupbyValues: groupby.map(
      key => datum[getColumnLabel(key)] as DataRecordValue,
    ),
  }));
  // Bin edges come from the current result. A key from older edges matches
  // no bar, so dimming every bar would hide that the selection is stale.
  const hasMatchingSelection =
    selectedKeys.length > 0 &&
    rows.some(({ groupbyValues }) =>
      bins.some(bin =>
        selectedKeys.includes(getHistogramCrossFilterKey(bin, groupbyValues)),
      ),
    );
  const barSeries: BarSeriesOption[] = rows.map(({ datum, groupbyValues }) => {
    seriesGroupby.push(groupbyValues);
    // With several columns every column becomes its own series, named after the
    // column (prefixed by the group values when grouping).
    const seriesNameParts = [
      groupby.length > 0 ? groupbyValues.join(', ') : null,
      isMultiColumn ? (datum[COLUMN_FIELD_NAME] as string) : null,
    ].filter((part): part is string => part !== null && part !== undefined);
    const seriesName =
      seriesNameParts.length > 0
        ? seriesNameParts.join(', ')
        : getColumnLabel(columns[0]);
    const seriesData = bins.map((bin, index) => {
      const filterKey = getHistogramCrossFilterKey(bin, groupbyValues);
      const isDimmed =
        hasMatchingSelection && !selectedKeys.includes(filterKey);
      const value = datum[binKeys[index]] as number;
      return isDimmed
        ? { value, itemStyle: { opacity: OpacityEnum.SemiTransparent } }
        : { value };
    });
    return {
      name: seriesName,
      type: 'bar',
      cursor: canCrossFilter ? 'pointer' : 'default',
      data: seriesData,
      itemStyle: {
        color: colorFn(seriesName, sliceId),
      },
      label: {
        show: showValue,
        position: 'top',
        formatter: params => {
          const { value } = params;
          return yAxisFormatter.format(value as number);
        },
      },
    };
  });

  // Log axes only render strictly positive values and start bars at 1 by
  // default, so anchor both the axis minimum and the bar baseline strictly
  // below the smallest positive bin value (normalized bins are fractions
  // below 1, and a bin sitting on the baseline would have no height).
  let yAxisLogMin: number | undefined;
  if (yAxisLogScale) {
    const minPositiveValue = rows.reduce(
      (min, { datum }) =>
        binKeys.reduce((rowMin, key) => {
          const value = datum[key];
          return typeof value === 'number' && value > 0
            ? Math.min(rowMin, value)
            : rowMin;
        }, min),
      Number.POSITIVE_INFINITY,
    );
    if (Number.isFinite(minPositiveValue)) {
      const lowerTick = calculateLowerLogTick(minPositiveValue);
      yAxisLogMin = lowerTick < minPositiveValue ? lowerTick : lowerTick / 10;
    }
  }

  const legendOptions = barSeries.map(series => series.name as string);
  if (isEmpty(legendState)) {
    legendOptions.forEach(legend => {
      legendState[legend] = true;
    });
  }

  const tooltipFormatter = (params: CallbackDataParams[]) => {
    const title = params[0].name;
    const rows = params.map(param => {
      const { color, seriesName, value } = param;
      return [
        `${tooltipMarker(color)}${seriesName}`,
        yAxisFormatter.format(value as number),
      ];
    });
    if (groupby.length > 0) {
      const total = params.reduce(
        (acc, param) => acc + (param.value as number),
        0,
      );
      if (!normalize) {
        rows.forEach((row, i) =>
          row.push(
            percentFormatter.format((params[i].value as number) / (total || 1)),
          ),
        );
      }
      const totalRow = [t('Total'), yAxisFormatter.format(total)];
      if (!normalize) {
        totalRow.push(percentFormatter.format(1));
      }
      rows.push(totalRow);
    }
    return tooltipHtml(rows, title, focusedSeries);
  };

  const onFocusedSeries = (index?: number | undefined) => {
    focusedSeries = index;
  };

  type EChartsOption = ComposeOption<GridComponentOption | BarSeriesOption>;

  const echartOptions: EChartsOption = {
    grid: {
      ...defaultGrid,
      left: '5%',
      right: '5%',
      top: '10%',
      bottom: '10%',
    },
    xAxis: {
      data: xAxisData,
      name: xAxisTitle,
      nameGap: 35,
      type: 'category',
      nameLocation: 'middle',
    },
    yAxis: {
      ...defaultYAxis,
      name: yAxisTitle,
      nameGap: normalize ? 55 : 40,
      type: yAxisLogScale ? 'log' : 'value',
      ...(yAxisLogMin !== undefined && {
        min: yAxisLogMin,
        startValue: yAxisLogMin,
      }),
      nameLocation: 'middle',
      axisLabel: {
        formatter: (value: number) => yAxisFormatter.format(value),
      },
    },
    series: barSeries,
    legend: {
      ...getLegendProps(
        LegendType.Scroll,
        LegendOrientation.Top,
        showLegend,
        theme,
        showSelectorLegend,
        false,
        legendState,
      ),
      scrollDataIndex: getLegendScrollDataIndex(
        legendIndex,
        legendOptions.length,
      ),
      data: legendOptions,
    },
    tooltip: {
      ...getDefaultTooltip(refs),
      trigger: 'axis',
      formatter: tooltipFormatter,
    },
  };

  return {
    refs,
    formData,
    width,
    height,
    echartOptions,
    onFocusedSeries,
    onLegendStateChanged,
    onLegendScroll,
    onContextMenu,
    setDataMask,
    emitCrossFilters: canCrossFilter,
    filterState,
    coltypeMapping,
    bins,
    seriesGroupby,
  };
}

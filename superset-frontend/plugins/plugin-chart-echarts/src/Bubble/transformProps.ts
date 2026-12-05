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
import type { EChartsCoreOption } from 'echarts/core';
import type { ScatterSeriesOption } from 'echarts/charts';
import { extent } from 'd3-array';
import {
  CategoricalColorNamespace,
  getNumberFormatter,
  AxisType,
  getColumnLabel,
  getMetricLabel,
  NumberFormatter,
  tooltipHtml,
} from '@superset-ui/core';
import type {
  BubbleChartTransformedProps,
  EchartsBubbleChartProps,
  EchartsBubbleFormData,
} from './types';
import { DEFAULT_FORM_DATA, MINIMUM_BUBBLE_SIZE } from './constants';
import { defaultGrid } from '../defaults';
import {
  getColtypesMapping,
  getLegendProps,
  getLegendScrollDataIndex,
  getMinAndMaxFromBounds,
  sanitizeHtml,
} from '../utils/series';
import { resolveLegendLayout } from '../utils/legendLayout';
import { LegendOrientation, LegendType, Refs } from '../types';
import { parseAxisBound } from '../utils/controls';
import { getDefaultTooltip } from '../utils/tooltip';
import { getPadding } from '../Timeseries/transformers';
import { convertInteger } from '../utils/convertInteger';
import { OpacityEnum } from '../constants';
import { getSelectedCrossFilterKeys } from '../utils/crossFilter';
import { formatBubbleValue, getBubbleCrossFilterKey } from './crossFilter';
import type { TimeseriesCustomLegend } from '../Timeseries/types';

const isIterable = (obj: any): obj is Iterable<any> =>
  obj != null && typeof obj[Symbol.iterator] === 'function';

function normalizeSymbolSize(
  nodes: ScatterSeriesOption[],
  maxBubbleValue: number,
) {
  const [bubbleMinValue, bubbleMaxValue] = extent<ScatterSeriesOption, number>(
    nodes,
    x => {
      const tmpValue = x.data?.[0];
      const result = isIterable(tmpValue) ? tmpValue[2] : null;
      if (typeof result === 'number') {
        return result;
      }
      return null;
    },
  );
  if (bubbleMinValue !== undefined && bubbleMaxValue !== undefined) {
    const nodeSpread = bubbleMaxValue - bubbleMinValue;
    nodes.forEach(node => {
      const tmpValue = node.data?.[0];
      const calculated = isIterable(tmpValue) ? tmpValue[2] : null;
      if (typeof calculated === 'number') {
        // eslint-disable-next-line no-param-reassign
        node.symbolSize =
          (((calculated - bubbleMinValue) / nodeSpread) *
            (maxBubbleValue * 2) || 0) + MINIMUM_BUBBLE_SIZE;
      }
    });
  }
}

export function formatTooltip(
  params: any,
  xAxisLabel: string,
  yAxisLabel: string,
  sizeLabel: string,
  xAxisFormatter: NumberFormatter,
  yAxisFormatter: NumberFormatter,
  tooltipSizeFormatter: NumberFormatter,
) {
  const [, , , entityValue, seriesValue] = params.data ?? [];
  const title =
    seriesValue != null
      ? `${formatBubbleValue(seriesValue)} (${formatBubbleValue(entityValue)})`
      : formatBubbleValue(entityValue);

  return tooltipHtml(
    [
      [xAxisLabel, xAxisFormatter(params.data[0])],
      [yAxisLabel, yAxisFormatter(params.data[1])],
      [sizeLabel, tooltipSizeFormatter(params.data[2])],
    ],
    // Escape labels such as <NULL> so the sanitizer keeps them as text.
    sanitizeHtml(title),
  );
}

export default function transformProps(
  chartProps: EchartsBubbleChartProps,
): BubbleChartTransformedProps {
  const {
    height,
    width,
    hooks,
    queriesData,
    formData,
    inContextMenu,
    theme,
    filterState,
    emitCrossFilters,
    legendState,
    legendIndex,
  } = chartProps;

  const [queryData] = queriesData;
  const { data = [] } = queryData;
  const coltypeMapping = getColtypesMapping(queryData);
  const selectedKeys = getSelectedCrossFilterKeys(filterState?.selectedValues);
  const {
    x,
    y,
    size,
    entity,
    maxBubbleSize,
    colorScheme,
    series: bubbleSeries,
    xAxisLabel: bubbleXAxisTitle,
    yAxisLabel: bubbleYAxisTitle,
    xAxisBounds,
    xAxisFormat,
    yAxisFormat,
    yAxisBounds,
    logXAxis,
    logYAxis,
    xAxisTitleMargin,
    yAxisTitleMargin,
    truncateXAxis,
    truncateYAxis,
    xAxisLabelRotation,
    xAxisLabelInterval,
    yAxisLabelRotation,
    tooltipSizeFormat,
    opacity,
    showLegend,
    showSelectorLegend,
    legendOrientation,
    legendMargin,
    legendType,
    legendSort,
    sliceId,
  }: EchartsBubbleFormData = { ...DEFAULT_FORM_DATA, ...formData };
  const colorFn = CategoricalColorNamespace.getScale(colorScheme as string);

  const legends = new Set<string>();
  const series: ScatterSeriesOption[] = [];

  const xAxisLabel: string = getMetricLabel(x);
  const yAxisLabel: string = getMetricLabel(y);
  const sizeLabel: string = getMetricLabel(size);
  const entityLabel: string = getColumnLabel(entity);
  const seriesLabel: string | undefined = bubbleSeries
    ? getColumnLabel(bubbleSeries)
    : undefined;

  const refs: Refs = {};

  data.forEach(datum => {
    const dataName = seriesLabel ? datum[seriesLabel] : datum[entityLabel];
    const name = formatBubbleValue(dataName);
    const bubbleSeriesValue = seriesLabel ? datum[seriesLabel] : null;

    const filterKey = getBubbleCrossFilterKey(
      datum[entityLabel],
      bubbleSeriesValue,
      Boolean(seriesLabel),
    );
    const isDimmed =
      selectedKeys.length > 0 && !selectedKeys.includes(filterKey);

    series.push({
      name,
      data: [
        [
          datum[xAxisLabel],
          datum[yAxisLabel],
          datum[sizeLabel],
          datum[entityLabel],
          bubbleSeriesValue as any,
        ],
      ],
      type: 'scatter',
      cursor: emitCrossFilters ? 'pointer' : 'default',
      itemStyle: {
        color: colorFn(name, sliceId),
        opacity: isDimmed ? opacity * OpacityEnum.SemiTransparent : opacity,
      },
    });
    legends.add(name);
  });

  normalizeSymbolSize(series, maxBubbleSize);

  const xAxisFormatter = getNumberFormatter(xAxisFormat);
  const yAxisFormatter = getNumberFormatter(yAxisFormat);
  const tooltipSizeFormatter = getNumberFormatter(tooltipSizeFormat);
  const legendData = Array.from(legends).sort((a: string, b: string) => {
    if (!legendSort) return 0;
    return legendSort === 'asc' ? a.localeCompare(b) : b.localeCompare(a);
  });
  const { effectiveLegendMargin, effectiveLegendType } = resolveLegendLayout({
    chartHeight: height,
    chartWidth: width,
    legendItems: legendData,
    legendMargin,
    orientation: legendOrientation,
    show: showLegend,
    showSelectors: showSelectorLegend !== false,
    theme,
    type: legendType,
  });
  const usesCustomLegend = showLegend && legendType === LegendType.Plain;
  const nativeLegendVisible = showLegend && !usesCustomLegend;

  const [xAxisMin, xAxisMax] = (xAxisBounds || []).map(parseAxisBound);
  const [yAxisMin, yAxisMax] = (yAxisBounds || []).map(parseAxisBound);

  const padding = getPadding(
    nativeLegendVisible,
    legendOrientation,
    true,
    false,
    effectiveLegendMargin,
    true,
    'Left',
    convertInteger(yAxisTitleMargin),
    convertInteger(xAxisTitleMargin),
  );
  const customLegend: TimeseriesCustomLegend | undefined = usesCustomLegend
    ? {
        grid: {
          top: padding.top,
          bottom: padding.bottom,
        },
        items: legendData.map(name => ({
          color: colorFn(name, sliceId),
          icon: {
            opacity: 1,
            shape: 'symbol',
            symbol: 'circle',
          },
          interactive: true,
          name,
          selected: legendState?.[name] !== false,
        })),
        orientation: legendOrientation,
        showSelectors: showSelectorLegend !== false,
      }
    : undefined;

  const xAxisType = logXAxis ? AxisType.Log : AxisType.Value;
  const echartOptions: EChartsCoreOption = {
    series,
    xAxis: {
      axisLabel: {
        formatter: xAxisFormatter,
        rotate: xAxisLabelRotation,
        interval: xAxisLabelInterval,
      },
      splitLine: {
        lineStyle: {
          type: 'dashed',
        },
      },
      scale: true,
      name: bubbleXAxisTitle,
      nameLocation: 'middle',
      nameTextStyle: {
        fontWeight: 'bolder',
      },
      nameGap: convertInteger(xAxisTitleMargin),
      type: xAxisType,
      ...getMinAndMaxFromBounds(xAxisType, truncateXAxis, xAxisMin, xAxisMax),
    },
    yAxis: {
      axisLabel: { formatter: yAxisFormatter, rotate: yAxisLabelRotation },
      splitLine: {
        lineStyle: {
          type: 'dashed',
        },
      },
      scale: truncateYAxis,
      name: bubbleYAxisTitle,
      nameLocation: 'middle',
      nameTextStyle: {
        fontWeight: 'bolder',
      },
      nameGap: convertInteger(yAxisTitleMargin),
      min: yAxisMin,
      max: yAxisMax,
      type: logYAxis ? AxisType.Log : AxisType.Value,
    },
    legend: {
      ...getLegendProps(
        effectiveLegendType,
        legendOrientation,
        nativeLegendVisible,
        theme,
        showSelectorLegend !== false,
        false,
        legendState,
      ),
      ...(nativeLegendVisible &&
      effectiveLegendType === LegendType.Scroll &&
      legendOrientation === LegendOrientation.Top
        ? { selector: false }
        : {}),
      scrollDataIndex: getLegendScrollDataIndex(legendIndex, legendData.length),
      data: legendData,
    },
    tooltip: {
      show: !inContextMenu,
      ...getDefaultTooltip(refs),
      formatter: (params: any): string =>
        formatTooltip(
          params,
          xAxisLabel,
          yAxisLabel,
          sizeLabel,
          xAxisFormatter,
          yAxisFormatter,
          tooltipSizeFormatter,
        ),
    },
    grid: { ...defaultGrid, ...padding },
  };

  const {
    onContextMenu,
    setDataMask = () => {},
    onLegendStateChanged,
    onLegendScroll,
  } = hooks;

  return {
    refs,
    height,
    width,
    echartOptions,
    onContextMenu,
    setDataMask,
    onLegendStateChanged,
    onLegendScroll,
    formData,
    filterState,
    emitCrossFilters,
    coltypeMapping,
    customLegend,
  };
}

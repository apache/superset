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
  CategoricalColorNamespace,
  ensureIsInt,
  getColumnLabel,
  getMetricLabel,
  getNumberFormatter,
  getTimeFormatter,
  NumberFormatter,
  isDefined,
} from '@superset-ui/core';
import type { CallbackDataParams } from 'echarts/types/src/util/types';
import type { RadarSeriesDataItemOption } from 'echarts/types/src/chart/radar/RadarSeries';
import type { EChartsCoreOption } from 'echarts/core';
import type { RadarSeriesOption } from 'echarts/charts';
import {
  DEFAULT_FORM_DATA as DEFAULT_RADAR_FORM_DATA,
  EchartsRadarChartProps,
  EchartsRadarFormData,
  EchartsRadarLabelType,
  RadarChartTransformedProps,
  SeriesNormalizedMap,
} from './types';
import { DEFAULT_LEGEND_FORM_DATA, OpacityEnum } from '../constants';
import {
  extractGroupbyLabel,
  getChartPadding,
  getColtypesMapping,
  getLegendProps,
  getLegendScrollDataIndex,
} from '../utils/series';
import { resolveLegendLayout } from '../utils/legendLayout';
import { defaultGrid } from '../defaults';
import { LabelPositionEnum, Refs } from '../types';
import { getDefaultTooltip } from '../utils/tooltip';
import { findGlobalMax, renderNormalizedTooltip } from './utils';

// ZRender anchors an "inside*" label to the named edge of its target and
// grows the text inward from there (see `calculateTextPosition` in
// zrender/src/contain/text.ts). A radar point symbol is far smaller than its
// label, so the text overflows out the opposite side: "Inside Top" lands
// below the point, "Inside Left" lands to its right, and the corner
// positions land on the opposite diagonal. This is geometry on a small
// symbol, not radar-specific. Map each directional inside position to its
// opposite so the label lands where its name says.
const RADAR_LABEL_POSITION_OVERRIDES: Partial<
  Record<LabelPositionEnum, LabelPositionEnum>
> = {
  [LabelPositionEnum.InsideTop]: LabelPositionEnum.InsideBottom,
  [LabelPositionEnum.InsideBottom]: LabelPositionEnum.InsideTop,
  [LabelPositionEnum.InsideLeft]: LabelPositionEnum.InsideRight,
  [LabelPositionEnum.InsideRight]: LabelPositionEnum.InsideLeft,
  [LabelPositionEnum.InsideTopLeft]: LabelPositionEnum.InsideBottomRight,
  [LabelPositionEnum.InsideBottomLeft]: LabelPositionEnum.InsideTopRight,
  [LabelPositionEnum.InsideTopRight]: LabelPositionEnum.InsideBottomLeft,
  [LabelPositionEnum.InsideBottomRight]: LabelPositionEnum.InsideTopLeft,
};

export function formatLabel({
  params,
  labelType,
  numberFormatter,
  getDenormalizedSeriesValue,
  metricsWithCustomBounds,
  metricLabels,
}: {
  params: CallbackDataParams;
  labelType: EchartsRadarLabelType;
  numberFormatter: NumberFormatter;
  getDenormalizedSeriesValue: (
    seriesName: string,
    value: string,
  ) => number | null;
  metricsWithCustomBounds: Set<string>;
  metricLabels: string[];
}): string {
  const { name = '', value, dimensionIndex = 0 } = params;
  const metricLabel = metricLabels[dimensionIndex];

  const rawValue = metricsWithCustomBounds.has(metricLabel)
    ? (value as number | null)
    : getDenormalizedSeriesValue(name, String(value));

  // A missing metric is preserved as null so it renders as a gap; skip
  // formatting it into a misleading "NaN" label.
  const formattedValue = rawValue == null ? '' : numberFormatter(rawValue);

  switch (labelType) {
    case EchartsRadarLabelType.Value:
      return formattedValue;
    case EchartsRadarLabelType.KeyValue:
      return formattedValue ? `${name}: ${formattedValue}` : name;
    default:
      return name;
  }
}

// Text MIN/MAX metrics arrive as numeric strings; convert them so they plot,
// and leave null/undefined and non-numeric values untouched.
const toNumericValue = (value: unknown): unknown => {
  if (typeof value === 'string' && value.trim() !== '') {
    const parsed = Number(value);
    return Number.isFinite(parsed) ? parsed : value;
  }
  return value;
};

export default function transformProps(
  chartProps: EchartsRadarChartProps,
): RadarChartTransformedProps {
  const {
    formData,
    height,
    hooks,
    filterState,
    queriesData,
    width,
    theme,
    inContextMenu,
    emitCrossFilters,
    legendState,
    legendIndex,
  } = chartProps;
  const refs: Refs = {};
  const [{ data = [] }] = queriesData;
  const globalMax = findGlobalMax(data, Object.keys(data[0] || {}));
  const coltypeMapping = getColtypesMapping(queriesData[0]);

  const {
    colorScheme,
    groupby,
    labelType,
    labelPosition,
    legendOrientation,
    legendType,
    legendMargin,
    metrics = [],
    numberFormat,
    dateFormat,
    showLabels,
    showLegend,
    showSelectorLegend,
    legendSort,
    isCircle,
    columnConfig,
    sliceId,
  }: EchartsRadarFormData = {
    ...DEFAULT_LEGEND_FORM_DATA,
    ...DEFAULT_RADAR_FORM_DATA,
    ...formData,
  };
  const {
    setDataMask = () => {},
    onContextMenu,
    onLegendStateChanged,
    onLegendScroll,
  } = hooks ?? {};
  const colorFn = CategoricalColorNamespace.getScale(colorScheme as string);
  const numberFormatter = getNumberFormatter(numberFormat);
  const denormalizedSeriesValues: SeriesNormalizedMap = {};

  const getDenormalizedSeriesValue = (
    seriesName: string,
    normalizedValue: string,
  ): number | null => {
    const seriesMap = denormalizedSeriesValues?.[seriesName];
    // A missing metric is recorded explicitly as `null`, so use
    // `hasOwnProperty` rather than `??`/`?.` to distinguish "recorded as
    // null" from "never recorded" (which falls back to parsing the raw
    // normalized value).
    if (
      seriesMap &&
      Object.prototype.hasOwnProperty.call(seriesMap, normalizedValue)
    ) {
      return seriesMap[normalizedValue];
    }
    return Number(normalizedValue);
  };

  const metricLabels = metrics.map(getMetricLabel);

  const metricsWithCustomBounds = new Set<string>(
    metricLabels.filter(metricLabel => {
      const config = columnConfig?.[metricLabel];
      const hasMax = !!isDefined(config?.radarMetricMaxValue);
      const hasMin =
        isDefined(config?.radarMetricMinValue) &&
        config?.radarMetricMinValue !== 0;
      return hasMax || hasMin;
    }),
  );

  const formatter = (params: CallbackDataParams) =>
    formatLabel({
      params,
      numberFormatter,
      labelType,
      getDenormalizedSeriesValue,
      metricsWithCustomBounds,
      metricLabels,
    });

  const groupbyLabels = groupby.map(getColumnLabel);

  const metricLabelAndMaxValueMap = new Map<string, number>();
  const metricLabelAndMinValueMap = new Map<string, number>();
  const columnsLabelMap = new Map<string, string[]>();
  const transformedData: RadarSeriesDataItemOption[] = [];
  data.forEach(datum => {
    const joinedName = extractGroupbyLabel({
      datum,
      groupby: groupbyLabels,
      coltypeMapping,
      timeFormatter: getTimeFormatter(dateFormat),
    });
    // map(joined_name: [columnLabel_1, columnLabel_2, ...])
    columnsLabelMap.set(
      joinedName,
      groupbyLabels.map(col => datum[col] as string),
    );

    // put max value of series into metricLabelAndMaxValueMap
    // eslint-disable-next-line no-restricted-syntax
    for (const [metricLabel, value] of Object.entries(datum)) {
      if (metricLabelAndMaxValueMap.has(metricLabel)) {
        metricLabelAndMaxValueMap.set(
          metricLabel,
          Math.max(
            value as number,
            ensureIsInt(
              metricLabelAndMaxValueMap.get(metricLabel),
              Number.MIN_SAFE_INTEGER,
            ),
          ),
        );
      } else {
        metricLabelAndMaxValueMap.set(metricLabel, value as number);
      }

      if (metricLabelAndMinValueMap.has(metricLabel)) {
        metricLabelAndMinValueMap.set(
          metricLabel,
          Math.min(
            value as number,
            ensureIsInt(
              metricLabelAndMinValueMap.get(metricLabel),
              Number.MAX_SAFE_INTEGER,
            ),
          ),
        );
      } else {
        metricLabelAndMinValueMap.set(metricLabel, value as number);
      }
    }

    const isFiltered =
      filterState.selectedValues &&
      !filterState.selectedValues.includes(joinedName);

    // generate transformedData
    transformedData.push({
      value: metricLabels.map(metricLabel =>
        toNumericValue(datum[metricLabel]),
      ),
      name: joinedName,
      itemStyle: {
        color: colorFn(joinedName, sliceId),
        opacity: isFiltered
          ? OpacityEnum.Transparent
          : OpacityEnum.NonTransparent,
      },
      lineStyle: {
        opacity: isFiltered
          ? OpacityEnum.SemiTransparent
          : OpacityEnum.NonTransparent,
      },
      label: {
        show: showLabels,
        position:
          RADAR_LABEL_POSITION_OVERRIDES[labelPosition] ?? labelPosition,
        formatter,
      },
    } as RadarSeriesDataItemOption);
  });

  const selectedValues = (filterState.selectedValues || []).reduce(
    (acc: Record<string, number>, selectedValue: string) => {
      const index = transformedData.findIndex(
        ({ name }) => name === selectedValue,
      );
      return {
        ...acc,
        [index]: selectedValue,
      };
    },
    {},
  );

  const normalizeArray = (
    arr: (number | null)[],
    decimals = 10,
    seriesName: string,
  ): (number | null)[] =>
    arr.map((value, index) => {
      const metricLabel = metricLabels[index];
      if (metricsWithCustomBounds.has(metricLabel)) {
        return value;
      }

      // Preserve missing (null/undefined) metric values so they render as a
      // gap. Dividing null/undefined by max coerces it to 0, which would plot
      // the point at the center of the radar as if it were a real zero.
      // Explicitly record the denormalized entry as null (rather than
      // leaving it unset) so downstream label/tooltip lookups can tell a
      // recorded gap apart from an unrecorded value and skip formatting it.
      if (value == null || !Number.isFinite(value)) {
        denormalizedSeriesValues[seriesName][String(null)] = null;
        return null;
      }

      const max = Math.max(
        ...arr.filter((v): v is number => v != null && Number.isFinite(v)),
      );
      // A series whose only finite value is a real 0 has max === 0, and
      // dividing by it turns that 0 into NaN. Pass the value through
      // unscaled instead so the lone zero still plots at the center.
      const normalizedValue =
        max === 0 ? value : Number((value / max).toFixed(decimals));

      denormalizedSeriesValues[seriesName][String(normalizedValue)] = value;
      return normalizedValue;
    });

  // Normalize the transformed data
  const normalizedTransformedData = transformedData.map(series => {
    if (Array.isArray(series.value)) {
      const seriesName = String(series?.name || '');
      denormalizedSeriesValues[seriesName] = {};

      return {
        ...series,
        value: normalizeArray(
          series.value as (number | null)[],
          10,
          seriesName,
        ),
      };
    }
    return series;
  });

  const indicator = metricLabels.map(metricLabel => {
    const isMetricWithCustomBounds = metricsWithCustomBounds.has(metricLabel);
    if (!isMetricWithCustomBounds) {
      return {
        name: metricLabel,
        max: 1,
        min: 0,
      };
    }
    const maxValueInControl = columnConfig?.[metricLabel]?.radarMetricMaxValue;
    const minValueInControl = columnConfig?.[metricLabel]?.radarMetricMinValue;

    // Ensure that 0 is at the center of the polar coordinates
    const maxValue =
      metricLabelAndMaxValueMap.get(metricLabel) === 0
        ? Number.MAX_SAFE_INTEGER
        : globalMax;
    const max = isDefined(maxValueInControl) ? maxValueInControl : maxValue;

    let min: number;
    if (isDefined(minValueInControl)) {
      min = minValueInControl;
    } else {
      min = 0;
    }

    return {
      name: metricLabel,
      max,
      min,
    };
  });
  const legendData = Array.from(columnsLabelMap.keys()).sort(
    (a: string, b: string) => {
      if (!legendSort) return 0;
      return legendSort === 'asc' ? a.localeCompare(b) : b.localeCompare(a);
    },
  );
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

  const chartPadding = getChartPadding(
    showLegend,
    legendOrientation,
    effectiveLegendMargin,
  );

  const series: RadarSeriesOption[] = [
    {
      type: 'radar',
      ...chartPadding,
      animation: false,
      emphasis: {
        label: {
          show: true,
          fontWeight: 'bold',
        },
      },
      data: normalizedTransformedData,
    },
  ];

  const NormalizedTooltipFormater = (
    params: CallbackDataParams & {
      color: string;
      name: string;
      value: (number | null)[];
    },
  ) =>
    renderNormalizedTooltip(
      params,
      metricLabels,
      getDenormalizedSeriesValue,
      metricsWithCustomBounds,
      numberFormatter,
    );

  const centerX = width
    ? ((width + chartPadding.left - chartPadding.right) / 2 / width) * 100
    : 50;
  const centerY = height
    ? ((height + chartPadding.top - chartPadding.bottom) / 2 / height) * 100
    : 50;

  const radarCenter: [string, string] = [`${centerX}%`, `${centerY}%`];

  const echartOptions: EChartsCoreOption = {
    grid: {
      ...defaultGrid,
    },
    tooltip: {
      ...getDefaultTooltip(refs),
      show: !inContextMenu,
      trigger: 'item',
      formatter: NormalizedTooltipFormater,
    },
    legend: {
      ...getLegendProps(
        effectiveLegendType,
        legendOrientation,
        showLegend,
        theme,
        showSelectorLegend,
        false,
        legendState,
      ),
      scrollDataIndex: getLegendScrollDataIndex(legendIndex, legendData.length),
      data: legendData,
    },
    series,
    radar: {
      shape: isCircle ? 'circle' : 'polygon',
      indicator,
      splitLine: {
        show: true,
        lineStyle: {
          color: theme.colorSplit,
        },
      },
      center: radarCenter,
      splitArea: {
        show: true,
        areaStyle: {
          color: [theme.colorBgLayout, theme.colorBgContainer],
        },
      },
      axisLine: {
        lineStyle: {
          color: theme.colorSplit,
        },
      },
    },
  };

  return {
    formData,
    width,
    height,
    echartOptions,
    emitCrossFilters,
    setDataMask,
    labelMap: Object.fromEntries(columnsLabelMap),
    groupby,
    selectedValues,
    onContextMenu,
    onLegendStateChanged,
    onLegendScroll,
    refs,
    coltypeMapping,
  };
}

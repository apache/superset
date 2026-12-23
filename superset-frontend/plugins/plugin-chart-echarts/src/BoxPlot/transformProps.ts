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
  DataRecord,
  getColumnLabel,
  QueryFormColumn,
  getMetricLabel,
  getNumberFormatter,
  getTimeFormatter,
} from '@superset-ui/core';
import { parseNumericValue } from '@superset-ui/chart-controls';
import { t } from '@apache-superset/core/translation';
import type { EChartsCoreOption } from 'echarts/core';
import type { BoxplotSeriesOption } from 'echarts/charts';
import type { CallbackDataParams } from 'echarts/types/src/util/types';
import {
  BoxPlotChartTransformedProps,
  BoxPlotQueryFormData,
  EchartsBoxPlotChartProps,
  Stats,
  DEFAULT_FORM_DATA,
  ViolinItem,
} from './types';
import {
  extractGroupbyLabel,
  getColtypesMapping,
  sanitizeHtml,
} from '../utils/series';
import type {
  CustomSeriesRenderItem,
  CustomSeriesRenderItemParams,
  CustomSeriesRenderItemAPI,
} from 'echarts';
import { convertInteger } from '../utils/convertInteger';
import { defaultGrid, defaultYAxis } from '../defaults';
import { getPadding } from '../Timeseries/transformers';
import { OpacityEnum } from '../constants';
import { getDefaultTooltip } from '../utils/tooltip';
import { Refs } from '../types';

// custom rendering for a violin plot based on a violin item
const renderViolin =
  (
    violinItems: ViolinItem[],
    peakForViolinItem: (violinItem: ViolinItem) => number,
  ): CustomSeriesRenderItem =>
  (params: CustomSeriesRenderItemParams, api: CustomSeriesRenderItemAPI) => {
    const item = violinItems[params.dataIndex];
    // nothing to draw for a missing item or an empty curve
    if (!item || item.density.length === 0) {
      return null;
    }
    const category = api.value(0);
    const bandwidth = (api.size?.([1, 0]) as number[] | undefined)?.[0] ?? 0;

    const [cx] = api.coord([category, item.stats.median]);

    const style = {
      fill: item.color,
      stroke: item.color,
      opacity: item.isFiltered ? OpacityEnum.SemiTransparent : 0.6,
    };

    // a constant group has a single density point, so draw it as a dot
    if (item.density.length === 1) {
      const [, y] = api.coord([category, item.density[0][0]]);
      return {
        type: 'circle',
        shape: {
          cx,
          cy: y,
          r: 4,
        },
        style,
      };
    }

    const peak = peakForViolinItem(item) || 1;
    // each half of the violin is at most 40% of the category width
    const maxWidthOfTheBand = 0.4;
    // outline of the density curve, mirrored on both sides of the centre
    const rightOutline = item.density.map(([value, density]) => {
      const [, y] = api.coord([category, value]);

      return [cx + (density / peak) * maxWidthOfTheBand * bandwidth, y];
    });

    const leftOutline = item.density.map(([value, density]) => {
      const [, y] = api.coord([category, value]);

      return [cx - (density / peak) * maxWidthOfTheBand * bandwidth, y];
    });

    return {
      type: 'polygon',
      shape: {
        points: [...rightOutline, ...leftOutline.reverse()],
      },
      style,
    };
  };

export default function transformProps(
  chartProps: EchartsBoxPlotChartProps,
): BoxPlotChartTransformedProps {
  const {
    width,
    height,
    formData,
    hooks,
    filterState,
    queriesData,
    inContextMenu,
    emitCrossFilters,
  } = chartProps;
  const [{ data = [] }] = queriesData;
  const { setDataMask = () => {}, onContextMenu } = hooks;
  const coltypeMapping = getColtypesMapping(queriesData[0]);
  const {
    colorScheme,
    groupby = [],
    metrics = [],
    numberFormat,
    dateFormat,
    xTicksLayout,
    legendOrientation = 'top',
    xAxisTitle,
    yAxisTitle,
    xAxisTitleMargin,
    yAxisTitleMargin,
    yAxisTitlePosition,
    sliceId,
    zoomable,
    yAxisSlider,
    distributionStyle,
    showInnerBox = DEFAULT_FORM_DATA.showInnerBox,
    statsInput,
    lowerWhiskerColumn,
    q1Column,
    medianColumn,
    q3Column,
    upperWhiskerColumn,
    meanColumn,
    countColumn,
    outliersColumn,
  } = formData as BoxPlotQueryFormData;
  const isPrecomputed = statsInput === 'precomputed';
  const refs: Refs = {};
  const colorFn = CategoricalColorNamespace.getScale(colorScheme as string);
  const numberFormatter = getNumberFormatter(numberFormat);
  // a precomputed row is one box, so it behaves like a single metric
  const metricLabels = isPrecomputed ? [''] : metrics.map(getMetricLabel);
  const groupbyLabels = groupby.map(getColumnLabel);
  const isViolin = !isPrecomputed && distributionStyle === 'violin';
  const precomputedColumns: Record<
    string,
    { column?: QueryFormColumn; label?: string }
  > = {
    min: { column: lowerWhiskerColumn, label: t('Lower whisker') },
    q1: { column: q1Column, label: t('1st quartile') },
    median: { column: medianColumn, label: t('Median') },
    q3: { column: q3Column, label: t('3rd quartile') },
    max: { column: upperWhiskerColumn, label: t('Upper whisker') },
    mean: { column: meanColumn, label: t('Mean') },
    count: { column: countColumn, label: t('Observation count') },
    outliers: { column: outliersColumn, label: t('Outliers') },
  };
  // outliers arrive as an array, or as its JSON text from some databases
  const parseOutliers = (value: unknown): unknown[] => {
    if (typeof value === 'string') {
      try {
        return parseOutliers(JSON.parse(value));
      } catch {
        return [];
      }
    }
    return Array.isArray(value) ? value : [];
  };
  let dataError: string | undefined;
  if (isPrecomputed) {
    for (const [stat, { column, label }] of Object.entries(
      precomputedColumns,
    )) {
      if (!column || !label) continue;

      const columnName = getColumnLabel(column);
      const hasInvalidValue = data.some(row => {
        const value = row[columnName];
        if (stat === 'outliers') {
          return parseOutliers(value).some(
            item => item != null && parseNumericValue(item) === undefined,
          );
        }
        return value != null && parseNumericValue(value) === undefined;
      });
      if (hasInvalidValue) {
        dataError = t(
          '%(statistic)s requires numeric values. Check column "%(column)s".',
          { statistic: label, column: columnName },
        );
        break;
      }
    }
  }
  const readStat = (
    datum: DataRecord,
    metric: string,
    stat: string,
  ): number => {
    if (!isPrecomputed) {
      return datum[`${metric}__${stat}`] as number;
    }
    const { column } = precomputedColumns[stat];
    const value = column ? datum[getColumnLabel(column)] : undefined;
    return (parseNumericValue(value) ?? value) as number;
  };
  const toOutliers = (value: unknown): number[] =>
    parseOutliers(value)
      .map(parseNumericValue)
      .filter((item): item is number => item !== undefined);

  const statFormatter = (name: string, stats: Stats): string => {
    const headline = name
      ? `<p><strong>${sanitizeHtml(name)}</strong></p>`
      : '';
    const statsArray = [
      `Max: ${numberFormatter(stats.max)}`,
      `3rd Quartile: ${numberFormatter(stats.q3)}`,
      ...(stats.mean == null ? [] : [`Mean: ${numberFormatter(stats.mean)}`]),
      `Median: ${numberFormatter(stats.median)}`,
      `1st Quartile: ${numberFormatter(stats.q1)}`,
      `Min: ${numberFormatter(stats.min)}`,
      ...(stats.count == null ? [] : [`# Observations: ${stats.count}`]),
    ];
    if (stats.outliers && stats.outliers.length > 0) {
      statsArray.push(`# Outliers: ${stats.outliers.length}`);
    }
    return headline + statsArray.join('<br />');
  };
  // one item per group and metric, shared by the box, violin and outlier series
  const items = data
    .map((datum: any) => {
      const groupbyLabel = extractGroupbyLabel({
        datum,
        groupby: groupbyLabels,
        coltypeMapping,
        timeFormatter: getTimeFormatter(dateFormat),
      });
      return metricLabels.map(metric => {
        const name =
          metricLabels.length === 1
            ? groupbyLabel
            : `${groupbyLabel}, ${metric}`;
        const isFiltered =
          filterState.selectedValues &&
          !filterState.selectedValues.includes(name);
        const density = datum[`${metric}__density`] ?? [];

        return {
          name,
          color: colorFn(groupbyLabel, sliceId),
          isFiltered,
          density,
          stats: {
            min: readStat(datum, metric, 'min'),
            q1: readStat(datum, metric, 'q1'),
            median: readStat(datum, metric, 'median'),
            q3: readStat(datum, metric, 'q3'),
            max: readStat(datum, metric, 'max'),
            mean: readStat(datum, metric, 'mean'),
            count: readStat(datum, metric, 'count'),
            outliers: toOutliers(readStat(datum, metric, 'outliers')),
          },
        };
      });
    })
    .flatMap(row => row);

  const violinItems = items.map(i => ({
    ...i,
    peak: Math.max(0, ...i.density.map((d: [number, number]) => d[1])),
  }));
  const transformedData = items.map(i => ({
    name: i.name,
    value: [
      i.stats.min,
      i.stats.q1,
      i.stats.median,
      i.stats.q3,
      i.stats.max,
      i.stats.mean,
      i.stats.count,
      i.stats.outliers,
    ],
    itemStyle: {
      color: i.color,
      opacity: i.isFiltered ? OpacityEnum.SemiTransparent : 0.6,
      borderColor: i.color,
    },
  }));
  const outlierData = items.map((i, index) => ({
    name: 'outlier',
    type: 'scatter',
    data: i.stats.outliers.map(val => [index, val]),
    tooltip: {
      ...getDefaultTooltip(refs),
      formatter: (param: { data: [number, number] }) => {
        const [, stats] = param.data;
        const headline = groupbyLabels.length
          ? `<p><strong>${sanitizeHtml(i.name)}</strong></p>`
          : '';
        return `${headline}${numberFormatter(stats)}`;
      },
    },
    itemStyle: {
      color: i.color,
      opacity: i.isFiltered
        ? OpacityEnum.SemiTransparent
        : OpacityEnum.NonTransparent,
    },
  }));

  const peakForViolinItem = (violinItem: ViolinItem) => violinItem.peak;

  const violinTooltip = (params: CallbackDataParams) => {
    const item = violinItems[params.dataIndex];
    if (!item) return '';
    return statFormatter(item.name, item.stats);
  };

  const labelMap = data.reduce((acc: Record<string, string[]>, datum) => {
    const label = extractGroupbyLabel({
      datum,
      groupby: groupbyLabels,
      coltypeMapping,
      timeFormatter: getTimeFormatter(dateFormat),
    });
    return {
      ...acc,
      [label]: groupbyLabels.map(col => datum[col] as string),
    };
  }, {});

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

  let axisLabel;
  if (xTicksLayout === '45°') axisLabel = { rotate: -45 };
  else if (xTicksLayout === '90°') axisLabel = { rotate: -90 };
  else if (xTicksLayout === 'flat') axisLabel = { rotate: 0 };
  else if (xTicksLayout === 'staggered') axisLabel = { rotate: -45 };
  else axisLabel = { show: true };

  const violinSeries = {
    name: 'violin',
    type: 'custom',
    renderItem: renderViolin(violinItems, peakForViolinItem),
    clip: true,
    // Formatted labels can repeat, so align each violin with its box by index.
    data: violinItems.map((violin, index) => ({
      name: violin.name,
      value: [index, violin.density[0]?.[0], violin.density.at(-1)?.[0]],
    })),
    encode: { x: 0, y: [1, 2] },
    tooltip: {
      ...getDefaultTooltip(refs),
      formatter: violinTooltip,
    },
  };

  const boxSeries: BoxplotSeriesOption = {
    name: 'boxplot',
    type: 'boxplot',
    // past the five box values, mean, count and outliers ride along for the tooltip
    data: transformedData as BoxplotSeriesOption['data'],
    tooltip: {
      ...getDefaultTooltip(refs),
      formatter: (param: CallbackDataParams) => {
        // @ts-expect-error
        const {
          value,
          name,
        }: {
          value: [
            number,
            number,
            number,
            number,
            number,
            number,
            number,
            number,
            number[],
          ];
          name: string;
        } = param;
        const stats = {
          min: value[1],
          q1: value[2],
          median: value[3],
          q3: value[4],
          max: value[5],
          mean: value[6],
          count: value[7],
          outliers: value[8],
        };
        return statFormatter(name, stats);
      },
    },
  };

  // in violin mode, the inner box and outliers are drawn on top of the curve
  const series = isViolin
    ? [
        violinSeries,
        ...(showInnerBox ? [{ ...boxSeries, boxWidth: [4, 12] }] : []),
        ...outlierData,
      ]
    : [boxSeries, ...outlierData];

  const addYAxisTitleOffset =
    !!yAxisTitle && convertInteger(yAxisTitleMargin) !== 0;
  const addXAxisTitleOffset =
    !!xAxisTitle && convertInteger(xAxisTitleMargin) !== 0;
  const chartPadding = getPadding(
    true,
    legendOrientation,
    addYAxisTitleOffset,
    false,
    null,
    addXAxisTitleOffset,
    yAxisTitlePosition,
    convertInteger(yAxisTitleMargin),
    convertInteger(xAxisTitleMargin),
  );
  const dataZoom = [
    ...(zoomable
      ? [
          {
            type: 'inside',
            zoomOnMouseWheel: false,
            moveOnMouseWheel: true,
          },
        ]
      : []),
    ...(yAxisSlider
      ? [
          {
            type: 'slider',
            show: true,
            yAxisIndex: [0],
            // Adjust the axis window without dropping data points outside the range.
            filterMode: 'none',
          },
        ]
      : []),
  ];
  const echartOptions: EChartsCoreOption = {
    grid: {
      ...defaultGrid,
      ...chartPadding,
    },
    xAxis: {
      type: 'category',
      data: transformedData.map(row => row.name),
      axisLabel,
      name: xAxisTitle,
      nameGap: convertInteger(xAxisTitleMargin),
      nameLocation: 'middle',
    },
    yAxis: {
      ...defaultYAxis,
      type: 'value',
      axisLabel: { formatter: numberFormatter },
      name: yAxisTitle,
      nameGap: convertInteger(yAxisTitleMargin),
      nameLocation: yAxisTitlePosition === 'Left' ? 'middle' : 'end',
    },
    tooltip: {
      ...getDefaultTooltip(refs),
      show: !inContextMenu,
      trigger: 'item',
      axisPointer: {
        type: 'shadow',
      },
    },
    series,
    toolbox: {
      show: zoomable,
      feature: {
        dataZoom: {
          title: {
            zoom: 'zoom area',
            back: 'restore zoom',
          },
        },
      },
    },
    dataZoom,
  };

  return {
    formData,
    width,
    height,
    echartOptions,
    dataError,
    setDataMask,
    emitCrossFilters,
    labelMap,
    groupby,
    selectedValues,
    onContextMenu,
    refs,
    coltypeMapping,
  };
}

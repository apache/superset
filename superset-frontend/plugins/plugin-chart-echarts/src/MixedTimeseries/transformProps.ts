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
/* eslint-disable camelcase */
import { invert } from 'lodash-es';
import {
  AnnotationLayer,
  AxisType,
  buildCustomFormatters,
  CategoricalColorNamespace,
  CurrencyFormatter,
  ensureIsArray,
  getCustomFormatter,
  getNumberFormatter,
  getXAxisLabel,
  isDefined,
  isEventAnnotationLayer,
  isFormulaAnnotationLayer,
  isIntervalAnnotationLayer,
  isPhysicalColumn,
  isTimeseriesAnnotationLayer,
  isXAxisSet,
  QueryFormData,
  QueryFormMetric,
  resolveAutoCurrency,
  TimeseriesChartDataResponseResult,
  TimeseriesDataRecord,
  tooltipHtml,
  truncateLabel,
  ValueFormatter,
} from '@superset-ui/core';
import { GenericDataType } from '@apache-superset/core/common';
import {
  getOriginalSeries,
  getTimeOffset,
  isDerivedSeries,
} from '@superset-ui/chart-controls';
import type { EChartsCoreOption } from 'echarts/core';
import type { SeriesOption } from 'echarts';
import type { LineStyleOption } from 'echarts/types/src/util/types';
import {
  DEFAULT_FORM_DATA,
  EchartsMixedTimeseriesChartTransformedProps,
  EchartsMixedTimeseriesFormData,
  EchartsMixedTimeseriesProps,
} from './types';
import {
  EchartsTimeseriesSeriesType,
  ForecastSeriesEnum,
  LegendOrientation,
  Refs,
} from '../types';
import { BarValueLabelPosition } from '../Timeseries/types';
import { parseAxisBound } from '../utils/controls';
import { safeParseEChartOptions } from '../utils/safeEChartOptionsParser';
import {
  boundaryLabelsFitUnderBars,
  dedupSeries,
  extractDataTotalValues,
  extractSeries,
  extractShowValueIndexes,
  extractTooltipKeys,
  getAxisType,
  getColtypesMapping,
  getDerivedSeriesDashPattern,
  getDerivedSeriesPatternIndex,
  getHorizontalLegendAvailableWidth,
  getLegendProps,
  getLegendScrollDataIndex,
  getMinAndMaxFromBounds,
  getOverMaxHiddenFormatter,
  getTemporalAxisTickConfig,
  resolveTemporalTickValues,
} from '../utils/series';
import { resolveLegendLayout } from '../utils/legendLayout';
import {
  extractAnnotationLabels,
  getAnnotationData,
} from '../utils/annotation';
import {
  collapseForecastKeys,
  extractForecastSeriesContext,
  extractForecastValuesFromTooltipParams,
  formatForecastTooltipSeries,
  rebaseForecastDatum,
  reorderForecastSeries,
} from '../utils/forecast';
import { splitTrendLines, transformTrendLine } from '../utils/trendLine';
import { convertInteger } from '../utils/convertInteger';
import { defaultGrid, defaultYAxis } from '../defaults';
import {
  getPadding,
  transformEventAnnotation,
  transformFormulaAnnotation,
  transformIntervalAnnotation,
  transformSeries,
  transformTimeseriesAnnotation,
} from '../Timeseries/transformers';
import {
  TIMEGRAIN_TO_TIMESTAMP,
  TIMESERIES_CONSTANTS,
  OpacityEnum,
} from '../constants';
import { getDefaultTooltip } from '../utils/tooltip';
import {
  createPaddedExtentFloorFormatter,
  createSpacedXAxisFormatter,
  getBoundaryTimeFormatter,
  getZoomLabelOptions,
  getTooltipTimeFormatter,
  getXAxisDomain,
  getXAxisFormatter,
  getYAxisFormatter,
} from '../utils/formatters';
import { getMetricDisplayName } from '../utils/metricDisplayName';
import { mergeCustomEChartOptions } from '../utils/mergeCustomEChartOptions';

const getFormatter = (
  customFormatters: Record<string, ValueFormatter>,
  defaultFormatter: ValueFormatter,
  metrics: QueryFormMetric[],
  formatterKey: string,
  forcePercentFormat: boolean,
) => {
  if (forcePercentFormat) {
    return getNumberFormatter(',.0%');
  }
  return (
    getCustomFormatter(customFormatters, metrics, formatterKey) ??
    defaultFormatter
  );
};

export default function transformProps(
  chartProps: EchartsMixedTimeseriesProps,
): EchartsMixedTimeseriesChartTransformedProps {
  const {
    width,
    height,
    formData: { echartOptions: _echartOptions, ...formData },
    queriesData,
    hooks,
    filterState,
    datasource,
    theme,
    inContextMenu,
    emitCrossFilters,
    legendState,
    legendIndex,
  } = chartProps;

  let focusedSeries: string | null = null;

  const {
    verboseMap = {},
    currencyFormats = {},
    columnFormats = {},
    currencyCodeColumn,
  } = datasource;
  // "raw" because these are keyed by the backend column labels; the maps
  // returned to the component are re-keyed by the rendered series names below.
  const { detected_currency: backendDetectedCurrency } =
    queriesData[0] as TimeseriesChartDataResponseResult;
  const { detected_currency: backendDetectedCurrencyB } =
    queriesData[1] as TimeseriesChartDataResponseResult;
  const [
    { data: data1, labelMap: rawLabelMap, trendLines },
    { data: data2, labelMap: rawLabelMapB, trendLines: trendLinesB },
  ] = queriesData.slice(0, 2).map(queryData =>
    splitTrendLines(queryData as TimeseriesChartDataResponseResult, {
      xAxis: getXAxisLabel(chartProps.rawFormData as QueryFormData),
      verboseMap,
    }),
  );
  const annotationData = getAnnotationData(chartProps);
  const coltypeMapping = {
    ...getColtypesMapping(queriesData[0]),
    ...getColtypesMapping(queriesData[1]),
  };
  const {
    area,
    areaB,
    annotationLayers,
    colorScheme,
    timeShiftColor,
    contributionMode,
    legendOrientation,
    legendMargin,
    legendType,
    legendSort,
    logAxis,
    logAxisSecondary,
    markerEnabled,
    markerEnabledB,
    markerSize,
    markerSizeB,
    opacity,
    opacityB,
    minorSplitLine,
    minorTicks,
    gridlines,
    axisTicks,
    valueAxisLabels,
    seriesType,
    seriesTypeB,
    showLegend,
    showSelectorLegend,
    showValue,
    showValueB,
    labelPosition,
    labelPositionB,
    onlyTotal,
    onlyTotalB,
    stack,
    stackB,
    truncateXAxis,
    truncateYAxis,
    tooltipTimeFormat,
    yAxisFormat,
    currencyFormat,
    yAxisFormatSecondary,
    currencyFormatSecondary,
    xAxisTimeFormat,
    yAxisBounds,
    yAxisBoundsSecondary,
    yAxisIndex,
    yAxisIndexB,
    yAxisTitleSecondary,
    zoomable,
    richTooltip,
    tooltipSortByMetric,
    tooltipTruncation,
    xAxisBounds,
    xAxisLabelRotation,
    xAxisLabelInterval,
    groupby,
    groupbyB,
    xAxis: xAxisOrig,
    xAxisForceCategorical,
    xAxisContinuousNumeric,
    xAxisTitle,
    yAxisTitle,
    xAxisTitleMargin,
    yAxisTitleMargin,
    yAxisTitlePosition,
    sliceId,
    sortSeriesType,
    sortSeriesTypeB,
    sortSeriesAscending,
    sortSeriesAscendingB,
    timeGrainSqla,
    forceMaxInterval,
    percentageThreshold,
    showQueryIdentifiers = false,
    truncateMetric,
    truncateMetricB,
    metrics = [],
    metricsB = [],
  }: EchartsMixedTimeseriesFormData = { ...DEFAULT_FORM_DATA, ...formData };

  const refs: Refs = {};
  const colorScale = CategoricalColorNamespace.getScale(colorScheme as string);

  const xAxisColumn = getXAxisLabel(
    chartProps.rawFormData as QueryFormData,
  ) as string;
  let xAxisLabel = xAxisColumn;
  if (
    isPhysicalColumn(chartProps.rawFormData?.x_axis) &&
    isDefined(verboseMap[xAxisLabel])
  ) {
    xAxisLabel = verboseMap[xAxisLabel];
  }

  const rebasedDataA = rebaseForecastDatum(data1, verboseMap);
  const { totalStackedValues, thresholdValues } = extractDataTotalValues(
    rebasedDataA,
    {
      stack,
      percentageThreshold,
      xAxisCol: xAxisLabel,
    },
  );

  const MetricDisplayNameA: string =
    getMetricDisplayName(metrics[0], verboseMap) || '';
  const MetricDisplayNameB: string =
    getMetricDisplayName(metricsB[0], verboseMap) || '';

  const dataTypes = getColtypesMapping(queriesData[0]);
  const rawXAxisDataType = dataTypes?.[xAxisLabel] ?? dataTypes?.[xAxisOrig];

  // A dashboard-level time grain override (e.g. via a filter or the temporal
  // range control) is delivered in extraFormData and should take precedence
  // over the chart's own time grain when formatting temporal axes/tooltips.
  const resolvedTimeGrain =
    formData.extraFormData?.time_grain_sqla ?? timeGrainSqla;

  // `coltypes` on the query response can fail to mark the designated x-axis
  // column Temporal for reasons unrelated to what the column actually is —
  // see the matching comment in Timeseries/transformProps.ts for the full
  // rationale. Cross-reference the datasource's own column definition for
  // the x-axis column (`is_dttm`/`type_generic`) instead of a resolved
  // time grain, which can come from an unrelated dashboard-level
  // cross-filter that applies to every chart regardless of whether that
  // chart's own x-axis is temporal. The column identifier mirrors
  // getXAxisColumn's own precedence (isXAxisSet, true for either a
  // physical or a valid ad-hoc x_axis) — see the matching comment in
  // Timeseries/transformProps.ts for why an ad-hoc x_axis must not fall
  // through to granularity_sqla's metadata.
  const rawXAxisDataTypeIsUsable = typeof rawXAxisDataType === 'number';
  const rawXAxisColumnName = isXAxisSet(chartProps.rawFormData)
    ? isPhysicalColumn(chartProps.rawFormData.x_axis)
      ? chartProps.rawFormData.x_axis
      : undefined
    : ((chartProps.rawFormData as { granularity_sqla?: string })
        ?.granularity_sqla ?? undefined);
  const xAxisDatasourceColumn = datasource.columns?.find(
    column => column.column_name === rawXAxisColumnName,
  );
  const isDesignatedTemporalColumn =
    !!xAxisDatasourceColumn?.is_dttm ||
    xAxisDatasourceColumn?.type_generic === GenericDataType.Temporal;
  const xAxisDataType =
    !rawXAxisDataTypeIsUsable && isDesignatedTemporalColumn
      ? GenericDataType.Temporal
      : rawXAxisDataType;
  const xAxisType = getAxisType(
    stack,
    xAxisForceCategorical,
    xAxisDataType,
    // Bar series in either query put a numeric x-axis on categories by
    // default; the `xAxisContinuousNumeric` opt-out keeps the Value axis.
    xAxisContinuousNumeric
      ? undefined
      : seriesType === EchartsTimeseriesSeriesType.Bar ||
          seriesTypeB === EchartsTimeseriesSeriesType.Bar
        ? EchartsTimeseriesSeriesType.Bar
        : seriesType,
  );

  const [rawSeriesA, sortedTotalValuesA] = extractSeries(rebasedDataA, {
    fillNeighborValue: stack ? 0 : undefined,
    xAxis: xAxisLabel,
    sortSeriesType,
    sortSeriesAscending,
    stack,
    totalStackedValues,
    xAxisType,
  });
  const rebasedDataB = rebaseForecastDatum(data2, verboseMap);
  const {
    totalStackedValues: totalStackedValuesB,
    thresholdValues: thresholdValuesB,
  } = extractDataTotalValues(rebasedDataB, {
    stack: Boolean(stackB),
    percentageThreshold,
    xAxisCol: xAxisLabel,
  });
  const [rawSeriesB, sortedTotalValuesB] = extractSeries(rebasedDataB, {
    fillNeighborValue: stackB ? 0 : undefined,
    xAxis: xAxisLabel,
    sortSeriesType: sortSeriesTypeB,
    sortSeriesAscending: sortSeriesAscendingB,
    stack: Boolean(stackB),
    totalStackedValues: totalStackedValuesB,
    xAxisType,
  });

  const series: SeriesOption[] = [];
  // kept apart, since value labels rely on the position of the other series
  const trendLineSeries: SeriesOption[] = [];

  const resolvedCurrency = resolveAutoCurrency(
    currencyFormat,
    backendDetectedCurrency,
    data1,
    currencyCodeColumn,
  );
  const resolvedCurrencySecondary = resolveAutoCurrency(
    currencyFormatSecondary,
    backendDetectedCurrencyB,
    data2,
    currencyCodeColumn,
  );

  const formatter = contributionMode
    ? getNumberFormatter(',.0%')
    : resolvedCurrency?.symbol
      ? new CurrencyFormatter({
          d3Format: yAxisFormat,
          currency: resolvedCurrency,
        })
      : getNumberFormatter(yAxisFormat);
  const formatterSecondary = contributionMode
    ? getNumberFormatter(',.0%')
    : resolvedCurrencySecondary?.symbol
      ? new CurrencyFormatter({
          d3Format: yAxisFormatSecondary,
          currency: resolvedCurrencySecondary,
        })
      : getNumberFormatter(yAxisFormatSecondary);
  const customFormatters = buildCustomFormatters(
    [...ensureIsArray(metrics), ...ensureIsArray(metricsB)],
    currencyFormats,
    columnFormats,
    yAxisFormat,
    resolvedCurrency,
    data1,
    currencyCodeColumn,
  );
  const customFormattersSecondary = buildCustomFormatters(
    [...ensureIsArray(metrics), ...ensureIsArray(metricsB)],
    currencyFormats,
    columnFormats,
    yAxisFormatSecondary,
    resolvedCurrencySecondary,
    data2,
    currencyCodeColumn,
  );
  const getAxisFormatterConfig = (axisIndex?: number) =>
    axisIndex === 1
      ? {
          customFormatters: customFormattersSecondary,
          formatter: formatterSecondary,
        }
      : {
          customFormatters,
          formatter,
        };

  const primarySeries = new Set<string>();
  const secondarySeries = new Set<string>();
  const mapSeriesIdToAxis = (
    seriesOption: SeriesOption,
    index?: number,
  ): void => {
    if (index === 1) {
      secondarySeries.add(seriesOption.id as string);
    } else {
      primarySeries.add(seriesOption.id as string);
    }
  };

  annotationLayers
    .filter((layer: AnnotationLayer) => layer.show)
    .forEach((layer: AnnotationLayer) => {
      if (isFormulaAnnotationLayer(layer))
        series.push(
          transformFormulaAnnotation(
            layer,
            rebasedDataA as TimeseriesDataRecord[],
            xAxisLabel,
            xAxisType,
            colorScale,
            sliceId,
          ),
        );
      else if (isIntervalAnnotationLayer(layer)) {
        series.push(
          ...transformIntervalAnnotation(
            layer,
            data1,
            annotationData,
            colorScale,
            theme,
            sliceId,
          ),
        );
      } else if (isEventAnnotationLayer(layer)) {
        series.push(
          ...transformEventAnnotation(
            layer,
            data1,
            annotationData,
            colorScale,
            theme,
            sliceId,
          ),
        );
      } else if (isTimeseriesAnnotationLayer(layer)) {
        series.push(
          ...transformTimeseriesAnnotation(
            layer,
            markerSize,
            data1,
            annotationData,
            colorScale,
            sliceId,
          ),
        );
      }
    });

  // yAxisBounds need to be parsed to replace incompatible values with undefined
  const [xAxisMin, xAxisMax] = (xAxisBounds || []).map(parseAxisBound);
  let [yAxisMin, yAxisMax] = (yAxisBounds || []).map(parseAxisBound);
  let [minSecondary, maxSecondary] = (yAxisBoundsSecondary || []).map(
    parseAxisBound,
  );
  const getAxisMax = (axisIndex?: number) =>
    axisIndex === 1 ? maxSecondary : yAxisMax;

  const array = ensureIsArray(chartProps.rawFormData?.time_compare);
  const inverted = invert(verboseMap);
  // Tracks a stable pattern index per time offset so that derived series
  // sharing the same comparison window (across both queries A and B) get
  // the same dash pattern, mirroring the regular Timeseries transform.
  const offsetPatterns: { [key: string]: number } = {};
  const getDerivedLineStyle = (
    entry: SeriesOption,
    derivedSeries: boolean,
    seriesName: string,
  ): LineStyleOption => {
    if (!derivedSeries || !timeShiftColor) {
      return {};
    }
    const offset = getTimeOffset(entry, array) || seriesName;
    return {
      type: getDerivedSeriesDashPattern(
        getDerivedSeriesPatternIndex(offsetPatterns, offset),
      ),
      opacity: OpacityEnum.DerivedSeries,
    };
  };

  // With "Truncate Metric", the backend drops the metric from the series names
  // of a single-metric query with dimensions (see renameOperator), so those
  // names are rendered as they come. When both queries are truncated and share
  // a series name that no query identifier tells apart, both keep the metric
  // so that each series stays distinguishable (#38190).
  const isMetricTruncatedA =
    Boolean(truncateMetric) &&
    groupby.length > 0 &&
    ensureIsArray(metrics).length === 1;
  const isMetricTruncatedB =
    Boolean(truncateMetricB) &&
    groupbyB.length > 0 &&
    ensureIsArray(metricsB).length === 1;
  const seriesNamesA = new Set(
    rawSeriesA.map(entry => String(entry.name || '')),
  );
  const truncatedNamesClash =
    isMetricTruncatedA &&
    isMetricTruncatedB &&
    !showQueryIdentifiers &&
    rawSeriesB.some(entry => seriesNamesA.has(String(entry.name || '')));
  const keepTruncatedNamesA = isMetricTruncatedA && !truncatedNamesClash;
  const keepTruncatedNamesB = isMetricTruncatedB && !truncatedNamesClash;

  // The rendered ECharts series names are display names that can diverge from
  // the backend `label_map` keys: the metric display name is prepended when
  // dimensions are present and the metric is not truncated, query identifiers
  // may be appended, and verbose names replace the raw column labels.
  // Cross-filtering and drill lookups in EchartsMixedTimeseries resolve the
  // clicked series name through the label map, so expose maps re-keyed by the
  // rendered series names to keep those lookups working (#41622).
  const displayLabelMap: Record<string, string[]> = {};
  const displayLabelMapB: Record<string, string[]> = {};

  // Value labels are matched against the ECharts series index, which also
  // counts the annotation series and, for Query B, the Query A series
  // rendered before them.
  const showValueIndexesA = extractShowValueIndexes(rawSeriesA, {
    stack,
    onlyTotal,
    seriesIndexOffset: series.length,
  });

  rawSeriesA.forEach(entry => {
    const entryName = String(entry.name || '');
    const seriesName = inverted[entryName] || entryName;
    const derivedSeries = isDerivedSeries(
      entry,
      chartProps.rawFormData,
      seriesName,
    );
    const lineStyle = getDerivedLineStyle(entry, derivedSeries, seriesName);
    const colorScaleKey = getOriginalSeries(seriesName, array);

    const labelMapValues = rawLabelMap?.[seriesName];

    let displayName: string;

    if (groupby.length > 0 && !keepTruncatedNamesA) {
      // When we have groupby, format as "metric, dimension". Each series
      // belongs to the metric recorded in its label-map tuple
      // ([metric, ...dimensions]) — always using the first metric would
      // prepend it to every other metric's series (#37921). Tuples without
      // a metric part fall back to the first metric as before.
      const metricDisplayName =
        labelMapValues && labelMapValues.length > 1
          ? getMetricDisplayName(labelMapValues[0], verboseMap)
          : MetricDisplayNameA;
      const metricPart: string = showQueryIdentifiers
        ? `${metricDisplayName} (Query A)`
        : metricDisplayName;
      displayName = entryName.includes(metricPart)
        ? entryName
        : `${metricPart}, ${entryName}`;
    } else {
      // When no groupby or a truncated metric, format as just the entry name
      // with optional query identifier
      displayName = showQueryIdentifiers ? `${entryName} (Query A)` : entryName;
    }
    if (labelMapValues) {
      displayLabelMap[displayName] = labelMapValues;
    }

    const axisFormatterConfig = getAxisFormatterConfig(yAxisIndex);

    const seriesFormatter = getFormatter(
      axisFormatterConfig.customFormatters,
      axisFormatterConfig.formatter,
      metrics,
      labelMapValues?.[0],
      !!contributionMode,
    );

    const transformedSeries = transformSeries(
      {
        ...entry,
        id: `${displayName || ''}`,
        name: `${displayName || ''}`,
      },
      colorScale,
      colorScaleKey,
      {
        area,
        markerEnabled,
        markerSize,
        areaOpacity: opacity,
        seriesType,
        showValue,
        valueLabelPosition: BarValueLabelPosition.OutsideEnd,
        onlyTotal,
        stack: Boolean(stack),
        stackIdSuffix: '\na',
        yAxisIndex,
        filterState,
        seriesKey: entry.name,
        sliceId,
        queryIndex: 0,
        formatter:
          seriesType === EchartsTimeseriesSeriesType.Bar
            ? getOverMaxHiddenFormatter({
                max: getAxisMax(yAxisIndex),
                formatter: seriesFormatter,
              })
            : seriesFormatter,
        totalStackedValues: sortedTotalValuesA,
        showValueIndexes: showValueIndexesA,
        thresholdValues,
        timeShiftColor,
        theme,
        labelPosition,
        lineStyle,
      },
    );

    if (transformedSeries) {
      series.push(transformedSeries);
      mapSeriesIdToAxis(transformedSeries, yAxisIndex);
      const trendLine = trendLines.get(entryName);
      if (trendLine && !stack) {
        trendLineSeries.push(
          transformTrendLine(transformedSeries, entry.data, trendLine, {
            logAxis: yAxisIndex === 1 ? logAxisSecondary : logAxis,
            theme,
          }),
        );
      }
    }
  });

  // Annotation layers come first in `series`, so Query B starts here.
  const queryBStartIndex = series.length;
  const showValueIndexesB = extractShowValueIndexes(rawSeriesB, {
    stack: stackB,
    onlyTotal: onlyTotalB,
    seriesIndexOffset: queryBStartIndex,
  });

  rawSeriesB.forEach(entry => {
    const entryName = String(entry.name || '');
    const seriesEntry = inverted[entryName] || entryName;
    const derivedSeries = isDerivedSeries(
      entry,
      chartProps.rawFormData,
      seriesEntry,
    );
    const lineStyle = getDerivedLineStyle(entry, derivedSeries, seriesEntry);

    const colorScaleKey = getOriginalSeries(seriesEntry, array);

    const labelMapValuesB = rawLabelMapB?.[seriesEntry];

    let displayName: string;

    if (groupbyB.length > 0 && !keepTruncatedNamesB) {
      // When we have groupby, format as "metric, dimension". Each series
      // belongs to the metric recorded in its label-map tuple
      // ([metric, ...dimensions]) — always using the first metric would
      // prepend it to every other metric's series (#37921). Tuples without
      // a metric part fall back to the first metric as before.
      const metricDisplayName =
        labelMapValuesB && labelMapValuesB.length > 1
          ? getMetricDisplayName(labelMapValuesB[0], verboseMap)
          : MetricDisplayNameB;
      const metricPart: string = showQueryIdentifiers
        ? `${metricDisplayName} (Query B)`
        : metricDisplayName;
      displayName = entryName.includes(metricPart)
        ? entryName
        : `${metricPart}, ${entryName}`;
    } else {
      // When no groupby or a truncated metric, format as just the entry name
      // with optional query identifier
      displayName = showQueryIdentifiers ? `${entryName} (Query B)` : entryName;
    }
    if (labelMapValuesB) {
      displayLabelMapB[displayName] = labelMapValuesB;
    }

    const axisFormatterConfig = getAxisFormatterConfig(yAxisIndexB);

    const seriesFormatter = getFormatter(
      axisFormatterConfig.customFormatters,
      axisFormatterConfig.formatter,
      metricsB,
      labelMapValuesB?.[0],
      !!contributionMode,
    );

    const transformedSeries = transformSeries(
      {
        ...entry,
        id: `${displayName || ''}`,
        name: `${displayName || ''}`,
      },

      colorScale,
      colorScaleKey,
      {
        area: areaB,
        markerEnabled: markerEnabledB,
        markerSize: markerSizeB,
        areaOpacity: opacityB,
        seriesType: seriesTypeB,
        showValue: showValueB,
        valueLabelPosition: BarValueLabelPosition.OutsideEnd,
        onlyTotal: onlyTotalB,
        stack: Boolean(stackB),
        stackIdSuffix: '\nb',
        yAxisIndex: yAxisIndexB,
        filterState,
        seriesKey: entry.name,
        sliceId,
        queryIndex: 1,
        formatter:
          seriesTypeB === EchartsTimeseriesSeriesType.Bar
            ? getOverMaxHiddenFormatter({
                max: getAxisMax(yAxisIndexB),
                formatter: seriesFormatter,
              })
            : seriesFormatter,
        totalStackedValues: sortedTotalValuesB,
        showValueIndexes: showValueIndexesB,
        thresholdValues: thresholdValuesB,
        timeShiftColor,
        theme,
        labelPosition: labelPositionB,
        lineStyle,
      },
    );

    if (transformedSeries) {
      series.push(transformedSeries);
      mapSeriesIdToAxis(transformedSeries, yAxisIndexB);
      const trendLine = trendLinesB.get(entryName);
      if (trendLine && !stackB) {
        trendLineSeries.push(
          transformTrendLine(transformedSeries, entry.data, trendLine, {
            logAxis: yAxisIndexB === 1 ? logAxisSecondary : logAxis,
            theme,
          }),
        );
      }
    }
  });

  // default to 0-100% range when doing row-level contribution chart
  if (contributionMode === 'row' && stack) {
    if (yAxisMin === undefined) yAxisMin = 0;
    if (yAxisMax === undefined) yAxisMax = 1;
    if (minSecondary === undefined) minSecondary = 0;
    if (maxSecondary === undefined) maxSecondary = 1;
  }

  const tooltipFormatter =
    xAxisDataType === GenericDataType.Temporal
      ? getTooltipTimeFormatter(tooltipTimeFormat, resolvedTimeGrain)
      : String;
  const xAxisFormatter =
    xAxisDataType === GenericDataType.Temporal
      ? getXAxisFormatter(xAxisTimeFormat, resolvedTimeGrain)
      : String;

  // hideOverlap must stay off so the forced boundary label from showMaxLabel
  // is never suppressed (#39899). The formatter itself dedupes consecutive
  // identical labels and thins out labels that would otherwise visually
  // collide, since hideOverlap can no longer do that for us.
  const showMaxLabel =
    xAxisType === AxisType.Time &&
    xAxisLabelRotation === 0 &&
    !!resolvedTimeGrain;
  // "All" (interval === '0') means every label is meant to show, so the
  // spacing check below (which blanks labels that would otherwise visually
  // collide) has to be bypassed too, not just ECharts' own hideOverlap.
  const showAllLabels = xAxisLabelInterval === '0';
  const xAxisDomain: [number | undefined, number | undefined] =
    xAxisType === AxisType.Time
      ? getXAxisDomain(
          [
            rebasedDataA as Record<string, unknown>[],
            rebasedDataB as Record<string, unknown>[],
          ],
          xAxisLabel,
        )
      : [undefined, undefined];
  const boundaryFormatter = getBoundaryTimeFormatter(
    xAxisTimeFormat,
    resolvedTimeGrain,
  );
  const plotWidth = Math.max(
    width - 2 * TIMESERIES_CONSTANTS.gridOffsetLeft,
    0,
  );
  const paddedExtentFormatter =
    xAxisType === AxisType.Time
      ? createPaddedExtentFloorFormatter(xAxisFormatter, ...xAxisDomain)
      : xAxisFormatter;
  const paddedExtentBoundaryFormatter =
    xAxisType === AxisType.Time
      ? createPaddedExtentFloorFormatter(boundaryFormatter, ...xAxisDomain)
      : boundaryFormatter;
  const deduplicatedFormatter = showMaxLabel
    ? createSpacedXAxisFormatter(
        paddedExtentFormatter,
        ...xAxisDomain,
        plotWidth,
        showAllLabels,
        paddedExtentBoundaryFormatter,
      )
    : paddedExtentFormatter;

  const yAxisTitleMarginPx = convertInteger(yAxisTitleMargin);
  const xAxisTitleMarginPx = convertInteger(xAxisTitleMargin);
  const addYAxisTitleOffset =
    !!(yAxisTitle || yAxisTitleSecondary) && yAxisTitleMarginPx !== 0;
  const addXAxisTitleOffset = !!xAxisTitle && xAxisTitleMarginPx !== 0;
  const baseChartPadding = getPadding(
    showLegend,
    legendOrientation,
    addYAxisTitleOffset,
    zoomable,
    legendMargin,
    addXAxisTitleOffset,
    yAxisTitlePosition,
    yAxisTitleMarginPx,
    xAxisTitleMarginPx,
  );
  const legendData = series
    .filter(
      entry =>
        extractForecastSeriesContext((entry.name || '') as string).type ===
        ForecastSeriesEnum.Observation,
    )
    .map(entry => entry.name)
    .filter((name): name is string => Boolean(name))
    .concat(extractAnnotationLabels(annotationLayers))
    .sort((a: string, b: string) => {
      if (!legendSort) return 0;
      return legendSort === 'asc' ? a.localeCompare(b) : b.localeCompare(a);
    });
  const { effectiveLegendMargin, effectiveLegendType } = resolveLegendLayout({
    availableWidth:
      legendOrientation === LegendOrientation.Top ||
      legendOrientation === LegendOrientation.Bottom
        ? getHorizontalLegendAvailableWidth({
            chartWidth: width,
            orientation: legendOrientation,
            padding: baseChartPadding,
            zoomable,
          })
        : undefined,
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

  const chartPadding = getPadding(
    showLegend,
    legendOrientation,
    addYAxisTitleOffset,
    zoomable,
    effectiveLegendMargin,
    addXAxisTitleOffset,
    yAxisTitlePosition,
    yAxisTitleMarginPx,
    xAxisTitleMarginPx,
  );

  const {
    setDataMask = () => {},
    onContextMenu,
    onLegendStateChanged,
    onLegendScroll,
  } = hooks;

  const alignTicks = yAxisIndex !== yAxisIndexB;

  // Both queries share the axis, so a bucket contributed by either needs a tick.
  const temporalTickValues = resolveTemporalTickValues(
    [...rebasedDataA, ...rebasedDataB],
    xAxisLabel,
    xAxisType,
    resolvedTimeGrain,
    annotationLayers,
  );

  const temporalAxisTickConfig = getTemporalAxisTickConfig(
    temporalTickValues,
    showMaxLabel,
    xAxisType,
    xAxisLabelRotation,
    showAllLabels ? 0 : xAxisLabelInterval,
    deduplicatedFormatter,
    false,
    zoomable,
    (seriesType === EchartsTimeseriesSeriesType.Bar ||
      seriesTypeB === EchartsTimeseriesSeriesType.Bar) &&
      boundaryLabelsFitUnderBars(
        xAxisDomain,
        resolvedTimeGrain,
        plotWidth,
        boundaryFormatter,
      ),
  );

  const echartOptions: EChartsCoreOption = {
    useUTC: true,
    grid: {
      ...defaultGrid,
      ...chartPadding,
    },
    xAxis: {
      type: xAxisType,
      name: xAxisTitle,
      nameGap: xAxisTitleMarginPx,
      nameLocation: 'middle',
      ...temporalAxisTickConfig,
      minorTick: { show: minorTicks },
      axisTick: {
        ...temporalAxisTickConfig.axisTick,
        show: axisTicks ? 'auto' : false,
      },
      ...(gridlines ? {} : { splitLine: { show: false } }),
      minInterval:
        xAxisType === AxisType.Time && resolvedTimeGrain && !forceMaxInterval
          ? (TIMEGRAIN_TO_TIMESTAMP[
              resolvedTimeGrain as keyof typeof TIMEGRAIN_TO_TIMESTAMP
            ] ?? 0)
          : 0,
      maxInterval:
        xAxisType === AxisType.Time && resolvedTimeGrain && forceMaxInterval
          ? TIMEGRAIN_TO_TIMESTAMP[
              resolvedTimeGrain as keyof typeof TIMEGRAIN_TO_TIMESTAMP
            ]
          : undefined,
      ...getMinAndMaxFromBounds(
        xAxisType,
        truncateXAxis,
        xAxisMin,
        xAxisMax,
        seriesType === EchartsTimeseriesSeriesType.Bar ||
          seriesTypeB === EchartsTimeseriesSeriesType.Bar
          ? EchartsTimeseriesSeriesType.Bar
          : undefined,
      ),
    },
    yAxis: [
      {
        ...defaultYAxis,
        type: logAxis ? 'log' : 'value',
        min: yAxisMin,
        max: yAxisMax,
        minorTick: { show: minorTicks },
        axisTick: { show: axisTicks ? 'auto' : false },
        splitLine: { show: gridlines },
        minorSplitLine: { show: minorSplitLine },
        axisLabel: {
          show: valueAxisLabels,
          formatter: getYAxisFormatter(
            metrics,
            !!contributionMode,
            customFormatters,
            formatter,
            yAxisFormat,
          ),
        },
        scale: truncateYAxis,
        name: yAxisTitle,
        nameGap: yAxisTitleMarginPx,
        nameLocation: yAxisTitlePosition === 'Left' ? 'middle' : 'end',
        alignTicks,
      },
      {
        ...defaultYAxis,
        type: logAxisSecondary ? 'log' : 'value',
        min: minSecondary,
        max: maxSecondary,
        minorTick: { show: minorTicks },
        axisTick: { show: axisTicks ? 'auto' : false },
        splitLine: { show: false },
        minorSplitLine: { show: minorSplitLine },
        axisLabel: {
          show: valueAxisLabels,
          formatter: getYAxisFormatter(
            metricsB,
            !!contributionMode,
            customFormattersSecondary,
            formatterSecondary,
            yAxisFormatSecondary,
          ),
        },
        scale: truncateYAxis,
        name: yAxisTitleSecondary,
        nameGap: yAxisTitleMarginPx,
        nameLocation: yAxisTitlePosition === 'Left' ? 'middle' : 'end',
        alignTicks,
      },
    ],
    tooltip: {
      ...getDefaultTooltip(refs),
      show: !inContextMenu,
      trigger: richTooltip ? 'axis' : 'item',
      formatter: (params: any) => {
        const xValue: number = richTooltip
          ? params[0].value[0]
          : params.value[0];
        const forecastValue: any[] = richTooltip ? params : [params];

        const sortedKeys = collapseForecastKeys(
          extractTooltipKeys(
            forecastValue,
            // horizontal mode is not supported in mixed series chart
            1,
            richTooltip,
            tooltipSortByMetric,
          ),
        );

        const rows: string[][] = [];
        const forecastValues =
          extractForecastValuesFromTooltipParams(forecastValue);

        const keys = Object.keys(forecastValues);
        let focusedRow;
        sortedKeys
          .filter(key => keys.includes(key))
          .forEach(key => {
            const value = forecastValues[key];
            // The tooltip key is the rendered series name; resolve it through
            // the display-keyed maps, whose values lead with the raw metric
            // label both with and without dimensions. Fall back to the
            // verbose-name inversion for series absent from the maps.
            let formatterKey;
            if (primarySeries.has(key)) {
              formatterKey = displayLabelMap[key]?.[0] ?? inverted[key];
            } else {
              formatterKey = displayLabelMapB[key]?.[0] ?? inverted[key];
            }
            const tooltipFormatter = getFormatter(
              customFormatters,
              formatter,
              metrics,
              formatterKey,
              !!contributionMode,
            );
            const tooltipFormatterSecondary = getFormatter(
              customFormattersSecondary,
              formatterSecondary,
              metricsB,
              formatterKey,
              !!contributionMode,
            );
            const row = formatForecastTooltipSeries({
              ...value,
              seriesName: key,
              formatter: primarySeries.has(key)
                ? tooltipFormatter
                : tooltipFormatterSecondary,
              truncation: tooltipTruncation,
            });
            rows.push(row);
            if (key === focusedSeries) {
              focusedRow = rows.length - 1;
            }
          });
        return tooltipHtml(
          rows,
          truncateLabel(tooltipFormatter(xValue), tooltipTruncation),
          focusedRow,
          tooltipTruncation,
        );
      },
    },
    legend: {
      ...getLegendProps(
        effectiveLegendType,
        legendOrientation,
        showLegend,
        theme,
        showSelectorLegend,
        zoomable,
        legendState,
        chartPadding,
      ),
      scrollDataIndex: getLegendScrollDataIndex(legendIndex, legendData.length),
      data: legendData,
    },
    series: dedupSeries([
      ...(reorderForecastSeries(series) as SeriesOption[]),
      ...trendLineSeries,
    ]),
    toolbox: {
      show: zoomable,
      top: TIMESERIES_CONSTANTS.toolboxTop,
      right: TIMESERIES_CONSTANTS.toolboxRight,
      feature: {
        dataZoom: {
          yAxisIndex: false,
          title: {
            zoom: 'zoom area',
            back: 'restore zoom',
          },
        },
      },
    },
    dataZoom: zoomable
      ? [
          {
            type: 'slider',
            start: TIMESERIES_CONSTANTS.dataZoomStart,
            end: TIMESERIES_CONSTANTS.dataZoomEnd,
            bottom: TIMESERIES_CONSTANTS.zoomBottom,
            ...(xAxisType === AxisType.Time
              ? getZoomLabelOptions(width, xAxisDomain, boundaryFormatter)
              : {}),
          },
        ]
      : [],
  };

  const onFocusedSeries = (seriesName: string | null) => {
    focusedSeries = seriesName;
  };

  let customEchartOptions;
  try {
    // Parse custom EChart options safely using AST analysis
    // This replaces the unsafe `new Function()` approach with a secure parser
    // that only allows static data structures (no function callbacks)
    customEchartOptions = safeParseEChartOptions(_echartOptions);
  } catch (_) {
    customEchartOptions = undefined;
  }

  const mergedEchartOptions = customEchartOptions
    ? mergeCustomEChartOptions(echartOptions, customEchartOptions)
    : echartOptions;

  return {
    formData,
    width,
    height,
    echartOptions: mergedEchartOptions,
    setDataMask,
    emitCrossFilters,
    labelMap: displayLabelMap,
    labelMapB: displayLabelMapB,
    groupby,
    groupbyB,
    seriesBreakdown: queryBStartIndex,
    resolvedTimeGrain,
    selectedValues: filterState.selectedValues || [],
    onContextMenu,
    onFocusedSeries,
    onLegendStateChanged,
    onLegendScroll,
    xValueFormatter: tooltipFormatter,
    xAxis: {
      label: xAxisLabel,
      column: xAxisColumn,
      type: xAxisType,
    },
    refs,
    coltypeMapping,
  };
}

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
  ColorFormatters,
  ConditionalFormattingConfig,
  DEFAULT_NUMBER_FORMAT,
  getColorFormatters,
  Metric,
} from '@superset-ui/chart-controls';
import {
  getMetricLabel,
  extractTimegrain,
  QueryFormData,
  QueryFormMetric,
  getValueFormatter,
} from '@superset-ui/core';
import { GenericDataType } from '@apache-superset/core/common';
import {
  BigNumberTotalChartProps,
  BigNumberVizProps,
  SecondaryMetricDisplay,
} from '../types';
import {
  COMPLIANCE_RATIO_COLUMN,
  DEFAULT_METRIC_SEPARATOR,
  PROPORTION,
} from '../constants';
import { getDateFormatter, getOriginalLabel, parseMetricValue } from '../utils';
import { Refs } from '../../types';

function parseDisplayValue(rawValue: number | string | null | undefined) {
  const parsedValue = rawValue == null ? null : parseMetricValue(rawValue);
  return parsedValue === null &&
    typeof rawValue === 'string' &&
    rawValue.trim() !== ''
    ? rawValue
    : parsedValue;
}

function toFiniteNumber(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

export default function transformProps(
  chartProps: BigNumberTotalChartProps,
): BigNumberVizProps {
  const {
    width,
    height,
    queriesData,
    formData,
    rawFormData,
    hooks,
    datasource: {
      currencyFormats = {},
      columnFormats = {},
      currencyCodeColumn,
      metrics: datasourceMetrics,
      columns: datasourceColumns,
      verboseMap,
    },
    theme,
  } = chartProps;
  const {
    metricNameFontSize,
    headerFontSize,
    metric = 'value',
    secondaryMetric,
    secondaryMetricSeparator,
    subtitle,
    subtitleFontSize,
    forceTimestampFormatting,
    timeFormat,
    yAxisFormat,
    conditionalFormatting,
    currencyFormat,
    subheader,
    subheaderFontSize,
    headerAlignment,
  } = formData;
  const refs: Refs = {};
  const {
    data = [],
    colnames = [],
    coltypes = [],
    detected_currency: detectedCurrency,
  } = queriesData[0] || {};
  const granularity = extractTimegrain(rawFormData as QueryFormData);
  const metrics = datasourceMetrics || [];
  const originalLabel = getOriginalLabel(metric, metrics, verboseMap);
  const showMetricName = chartProps.rawFormData?.show_metric_name ?? false;
  const formattedSubtitle = subtitle?.trim() ? subtitle : subheader || '';
  const formattedSubtitleFontSize = subtitle?.trim()
    ? (subtitleFontSize ?? PROPORTION.SUBHEADER)
    : (subheaderFontSize ?? subtitleFontSize ?? PROPORTION.SUBHEADER);

  const isNonNumericColumn = (
    colType?: GenericDataType,
    applyForceTimestamp = false,
  ) =>
    colType === GenericDataType.Temporal ||
    colType === GenericDataType.String ||
    (applyForceTimestamp && Boolean(forceTimestampFormatting));

  const resolveMetricFormatter = (
    currentMetric: QueryFormMetric,
    isNonNumeric: boolean,
  ) => {
    const metricEntry: Metric | undefined = metrics.find(
      metricItem => metricItem.metric_name === currentMetric,
    );
    if (isNonNumeric) {
      return getDateFormatter(timeFormat, granularity, metricEntry?.d3format);
    }
    return getValueFormatter(
      currentMetric,
      currencyFormats,
      columnFormats,
      (yAxisFormat && yAxisFormat !== DEFAULT_NUMBER_FORMAT
        ? yAxisFormat
        : metricEntry?.d3format || yAxisFormat) || undefined,
      currencyFormat,
      undefined,
      data,
      currencyCodeColumn,
      detectedCurrency,
    );
  };

  const resolveMetricData = (
    currentMetric: QueryFormMetric,
    fallbackColIndex: number,
    applyForceTimestamp = false,
  ) => {
    const name = getMetricLabel(currentMetric);
    const rawValue = data.length === 0 ? null : data[0][name];
    const value = parseDisplayValue(rawValue);
    const colIndex = colnames.indexOf(name);
    const colType =
      colIndex >= 0 ? coltypes[colIndex] : coltypes[fallbackColIndex];
    const isNonNumeric = isNonNumericColumn(colType, applyForceTimestamp);
    const formatter = resolveMetricFormatter(currentMetric, isNonNumeric);
    const numericValue = isNonNumeric ? null : toFiniteNumber(value);

    return { name, value, formatter, numericValue };
  };

  const {
    name: metricName,
    value: bigNumber,
    formatter: headerFormatter,
    numericValue: primaryNumericValue,
  } = resolveMetricData(metric, 0, true);

  let secondaryMetricDisplay: SecondaryMetricDisplay | undefined;
  let complianceRatio: number | null = null;
  let hasLiteralRatioMetric = false;
  let colorThresholdValues: Record<string, number | null> | undefined;
  if (secondaryMetric != null && secondaryMetric !== '') {
    // Keep secondary formatting independent of primary column type so a
    // temporal or string primary never forces date formatting on a numeric secondary.
    const secondaryData = resolveMetricData(secondaryMetric, 1);
    const secondaryLabel = getOriginalLabel(
      secondaryMetric,
      metrics,
      verboseMap,
    );
    secondaryMetricDisplay = {
      value: secondaryData.value,
      formatter: secondaryData.formatter,
      label: secondaryLabel,
      separator: secondaryMetricSeparator ?? DEFAULT_METRIC_SEPARATOR,
    };
    complianceRatio =
      primaryNumericValue !== null &&
      secondaryData.numericValue !== null &&
      secondaryData.numericValue !== 0
        ? (primaryNumericValue * 100) / secondaryData.numericValue
        : null;
    hasLiteralRatioMetric =
      metricName === COMPLIANCE_RATIO_COLUMN ||
      secondaryData.name === COMPLIANCE_RATIO_COLUMN;
    colorThresholdValues = {
      [metricName]: primaryNumericValue,
      ...(secondaryData.name !== metricName
        ? { [secondaryData.name]: secondaryData.numericValue }
        : {}),
      ...(!hasLiteralRatioMetric
        ? { [COMPLIANCE_RATIO_COLUMN]: complianceRatio }
        : {}),
    };
  }

  const { onContextMenu } = hooks;

  const defaultColorFormatters = [] as ColorFormatters;
  const knownOtherColumns = !secondaryMetricDisplay
    ? new Set<string>([
        ...Object.keys(data[0] ?? {}),
        ...metrics.map(m => m.metric_name),
        ...(datasourceColumns || []).map(c => c.column_name),
      ])
    : undefined;
  knownOtherColumns?.delete(metricName);

  const activeConditionalFormatting = secondaryMetricDisplay
    ? conditionalFormatting
    : conditionalFormatting?.filter((rule: ConditionalFormattingConfig) => {
        if (!rule.column || rule.column === metricName) {
          return true;
        }
        if (rule.column === COMPLIANCE_RATIO_COLUMN) {
          return false;
        }
        return !knownOtherColumns?.has(rule.column);
      });
  const formatterData =
    secondaryMetricDisplay && !hasLiteralRatioMetric && data.length > 0
      ? [
          { ...data[0], [COMPLIANCE_RATIO_COLUMN]: complianceRatio },
          ...data.slice(1),
        ]
      : data;

  const colorThresholdFormatters =
    getColorFormatters(
      activeConditionalFormatting,
      formatterData,
      theme,
      false,
    ) ?? defaultColorFormatters;
  return {
    width,
    height,
    bigNumber,
    headerFormatter,
    headerFontSize,
    subheaderFontSize,
    subtitleFontSize: formattedSubtitleFontSize,
    subtitle: formattedSubtitle,
    onContextMenu,
    refs,
    colorThresholdFormatters,
    metricName: originalLabel,
    showMetricName,
    metricNameFontSize,
    headerAlignment,
    ...(secondaryMetricDisplay
      ? {
          secondaryMetric: secondaryMetricDisplay,
          colorThresholdValues,
        }
      : {}),
  };
}

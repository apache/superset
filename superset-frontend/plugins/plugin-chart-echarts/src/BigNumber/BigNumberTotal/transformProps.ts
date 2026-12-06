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
import { COMPLIANCE_RATIO_COLUMN, PROPORTION } from '../constants';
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
  const metrics = chartProps.datasource?.metrics || [];
  const originalLabel = getOriginalLabel(
    metric,
    metrics,
    chartProps.datasource?.verboseMap,
  );
  const metricName = getMetricLabel(metric);
  const showMetricName = chartProps.rawFormData?.show_metric_name ?? false;
  const formattedSubtitle = subtitle?.trim() ? subtitle : subheader || '';
  const formattedSubtitleFontSize = subtitle?.trim()
    ? (subtitleFontSize ?? PROPORTION.SUBHEADER)
    : (subheaderFontSize ?? subtitleFontSize ?? PROPORTION.SUBHEADER);
  const rawValue = data.length === 0 ? null : data[0][metricName];
  const bigNumber = parseDisplayValue(rawValue);

  const isNonNumericColumn = (
    colType?: GenericDataType,
    applyForceTimestamp = false,
  ) =>
    colType === GenericDataType.Temporal ||
    colType === GenericDataType.String ||
    (applyForceTimestamp && Boolean(forceTimestampFormatting));

  const resolveMetricFormatter = (
    targetMetric: QueryFormMetric,
    colType?: GenericDataType,
    applyForceTimestamp = false,
  ) => {
    const metricEntry: Metric | undefined =
      chartProps.datasource?.metrics?.find(
        metricItem => metricItem.metric_name === targetMetric,
      );
    const formatTime = getDateFormatter(
      timeFormat,
      granularity,
      metricEntry?.d3format,
    );
    const numberFormatter = getValueFormatter(
      targetMetric,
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
    const formatter = isNonNumericColumn(colType, applyForceTimestamp)
      ? formatTime
      : numberFormatter;

    return { formatter, formatTime };
  };

  const primaryColIndex = colnames.indexOf(metricName);
  const primaryColType =
    primaryColIndex >= 0 ? coltypes[primaryColIndex] : coltypes[0];
  const { formatter: headerFormatter, formatTime } = resolveMetricFormatter(
    metric,
    primaryColType,
    true,
  );

  const primaryNumericValue = isNonNumericColumn(primaryColType, true)
    ? null
    : toFiniteNumber(bigNumber);

  let secondaryMetricDisplay: SecondaryMetricDisplay | undefined;
  let complianceRatio: number | null = null;
  let colorThresholdValues: Record<string, number | null> | undefined;
  if (secondaryMetric != null && secondaryMetric !== '') {
    const secondaryMetricName = getMetricLabel(secondaryMetric);
    const secondaryRawValue =
      data.length === 0 ? null : data[0][secondaryMetricName];
    const secondaryBigNumber = parseDisplayValue(secondaryRawValue);
    const secondaryColIndex = colnames.indexOf(secondaryMetricName);
    const secondaryColType =
      secondaryColIndex >= 0 ? coltypes[secondaryColIndex] : coltypes[1];
    // Keep secondary formatting independent of primary column type so a
    // temporal or string primary never forces date formatting on a numeric secondary.
    const { formatter: secondaryFormatter } = resolveMetricFormatter(
      secondaryMetric,
      secondaryColType,
    );
    const secondaryLabel = getOriginalLabel(
      secondaryMetric,
      metrics,
      chartProps.datasource?.verboseMap,
    );
    secondaryMetricDisplay = {
      value: secondaryBigNumber,
      formatter: secondaryFormatter,
      label: secondaryLabel,
      separator: secondaryMetricSeparator ?? '/',
    };
    const secondaryNumericValue = isNonNumericColumn(secondaryColType)
      ? null
      : toFiniteNumber(secondaryBigNumber);
    complianceRatio =
      primaryNumericValue !== null &&
      secondaryNumericValue !== null &&
      secondaryNumericValue !== 0
        ? (primaryNumericValue / secondaryNumericValue) * 100
        : null;
    colorThresholdValues = {
      [metricName]: primaryNumericValue,
      [secondaryMetricName]: secondaryNumericValue,
      [COMPLIANCE_RATIO_COLUMN]: complianceRatio,
    };
  }

  const { onContextMenu } = hooks;

  const defaultColorFormatters = [] as ColorFormatters;
  const activeConditionalFormatting = secondaryMetricDisplay
    ? conditionalFormatting
    : conditionalFormatting?.filter(
        (rule: ConditionalFormattingConfig) =>
          rule.column !== COMPLIANCE_RATIO_COLUMN,
      );
  const formatterData =
    secondaryMetricDisplay && data.length > 0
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
    formatTime,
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

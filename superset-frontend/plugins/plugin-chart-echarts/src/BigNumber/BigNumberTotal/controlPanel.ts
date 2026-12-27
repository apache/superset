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
import { t } from '@apache-superset/core/translation';
import { getMetricLabel, SMART_DATE_ID } from '@superset-ui/core';
import { GenericDataType } from '@apache-superset/core/common';
import {
  ControlPanelConfig,
  D3_FORMAT_DOCS,
  D3_TIME_FORMAT_OPTIONS,
  Dataset,
  getStandardizedControls,
} from '@superset-ui/chart-controls';
import {
  headerFontSize,
  subtitleFontSize,
  subtitleControl,
  showMetricNameControl,
  metricNameFontSizeWithVisibility,
  headerAlignmentControl,
} from '../sharedControls';
import {
  COMPLIANCE_RATIO_COLUMN,
  DEFAULT_METRIC_SEPARATOR,
} from '../constants';

export default {
  controlPanelSections: [
    {
      label: t('Query'),
      expanded: true,
      controlSetRows: [['metric'], ['secondary_metric'], ['adhoc_filters']],
    },
    {
      label: t('Chart Options'),
      expanded: true,
      controlSetRows: [
        [headerFontSize],
        [subtitleControl],
        [subtitleFontSize],
        [showMetricNameControl],
        [metricNameFontSizeWithVisibility],
        [
          {
            name: 'secondary_metric_separator',
            config: {
              type: 'TextControl',
              label: t('Metric separator'),
              default: DEFAULT_METRIC_SEPARATOR,
              renderTrigger: true,
              resetOnHide: false,
              description: t(
                'Text displayed between the primary and secondary metrics',
              ),
              visibility: ({ controls }) =>
                Boolean(controls?.secondary_metric?.value),
            },
          },
        ],
        ['y_axis_format'],
        ['currency_format'],
        [
          {
            name: 'time_format',
            config: {
              type: 'SelectControl',
              freeForm: true,
              label: t('Date format'),
              renderTrigger: true,
              choices: D3_TIME_FORMAT_OPTIONS,
              description: D3_FORMAT_DOCS,
              default: SMART_DATE_ID,
            },
          },
        ],
        [
          {
            name: 'force_timestamp_formatting',
            config: {
              type: 'CheckboxControl',
              label: t('Force date format'),
              renderTrigger: true,
              default: false,
              description: t(
                'Use date formatting even when metric value is not a timestamp',
              ),
            },
          },
        ],
        [
          {
            name: 'conditional_formatting',
            config: {
              type: 'ConditionalFormattingControl',
              renderTrigger: true,
              label: t('Conditional Formatting'),
              description: t('Apply conditional color formatting to metric'),
              shouldMapStateToProps() {
                return true;
              },
              mapStateToProps(explore, _, chart) {
                const rawVerboseMap = explore?.datasource?.hasOwnProperty(
                  'verbose_map',
                )
                  ? (explore?.datasource as Dataset)?.verbose_map
                  : (explore?.datasource?.columns ?? {});
                const isRawVerboseMapArray = Array.isArray(rawVerboseMap);
                const verboseMapObject: Record<string, string> =
                  rawVerboseMap && !isRawVerboseMapArray
                    ? { ...(rawVerboseMap as Record<string, string>) }
                    : {};
                const secondaryMetricValue =
                  explore?.controls && 'secondary_metric' in explore.controls
                    ? explore.controls.secondary_metric?.value
                    : explore?.form_data?.secondary_metric;
                const hasSecondaryMetric = Boolean(secondaryMetricValue);
                const previousSecondaryMetric =
                  chart?.latestQueryFormData?.secondary_metric ??
                  explore?.form_data?.secondary_metric;
                const secondaryMetricCleared =
                  Boolean(previousSecondaryMetric) && !hasSecondaryMetric;
                const primaryMetricValue =
                  explore?.controls && 'metric' in explore.controls
                    ? explore.controls.metric?.value
                    : explore?.form_data?.metric;
                const primaryMetricLabel = primaryMetricValue
                  ? getMetricLabel(primaryMetricValue)
                  : undefined;
                const secondaryMetricLabel = hasSecondaryMetric
                  ? getMetricLabel(secondaryMetricValue)
                  : undefined;
                const clearedSecondaryLabel = secondaryMetricCleared
                  ? getMetricLabel(previousSecondaryMetric)
                  : undefined;
                const { colnames, coltypes } =
                  chart?.queriesResponse?.[0] ?? {};
                const numericColumns =
                  Array.isArray(colnames) && Array.isArray(coltypes)
                    ? colnames
                        .filter(
                          (_: string, index: number) =>
                            coltypes[index] === GenericDataType.Numeric,
                        )
                        .map((colname: string | number) => ({
                          value: colname,
                          label:
                            (isRawVerboseMapArray
                              ? rawVerboseMap[colname as number]
                              : rawVerboseMap?.[colname as string]) ?? colname,
                          dataType:
                            colnames && coltypes[colnames?.indexOf(colname)],
                        }))
                    : [];
                const filteredNumericColumns =
                  clearedSecondaryLabel &&
                  clearedSecondaryLabel !== primaryMetricLabel
                    ? numericColumns.filter(
                        col => col.value !== clearedSecondaryLabel,
                      )
                    : numericColumns;
                const hasLiteralRatioMetric =
                  primaryMetricLabel === COMPLIANCE_RATIO_COLUMN ||
                  secondaryMetricLabel === COMPLIANCE_RATIO_COLUMN ||
                  filteredNumericColumns.some(
                    col => col.value === COMPLIANCE_RATIO_COLUMN,
                  );
                const ratioLabel = t('Ratio (%)');
                const columnOptions =
                  hasSecondaryMetric && !hasLiteralRatioMetric
                    ? [
                        ...filteredNumericColumns,
                        {
                          value: COMPLIANCE_RATIO_COLUMN,
                          label: ratioLabel,
                          dataType: GenericDataType.Numeric,
                        },
                      ]
                    : filteredNumericColumns;
                const verboseMap =
                  hasSecondaryMetric && !hasLiteralRatioMetric
                    ? {
                        ...verboseMapObject,
                        [COMPLIANCE_RATIO_COLUMN]: ratioLabel,
                      }
                    : verboseMapObject;
                const shouldPruneClearedSecondary =
                  secondaryMetricCleared &&
                  ['success', 'rendered'].includes(chart?.chartStatus ?? '');
                return {
                  columnOptions,
                  verboseMap,
                  removeIrrelevantConditions: shouldPruneClearedSecondary,
                };
              },
            },
          },
        ],
        [headerAlignmentControl],
      ],
    },
  ],
  controlOverrides: {
    secondary_metric: {
      label: t('Secondary Metric'),
      default: null,
      validators: [],
      description: t(
        'Optional secondary metric displayed alongside the primary metric (X/Y)',
      ),
    },
    y_axis_format: {
      label: t('Number format'),
    },
  },
  formDataOverrides: formData => ({
    ...formData,
    metric: getStandardizedControls().shiftMetric(),
    secondary_metric: null,
  }),
} as ControlPanelConfig;

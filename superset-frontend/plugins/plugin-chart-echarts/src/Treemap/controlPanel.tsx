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
import {
  ControlPanelConfig,
  ControlPanelsContainerProps,
  ControlSubSectionHeader,
  D3_FORMAT_DOCS,
  D3_NUMBER_FORMAT_DESCRIPTION_VALUES_TEXT,
  D3_FORMAT_OPTIONS,
  D3_TIME_FORMAT_OPTIONS,
  getStandardizedControls,
  Comparator,
} from '@superset-ui/chart-controls';
import {
  DEFAULT_FORM_DATA,
  EchartsTreemapColorConvention,
  EchartsTreemapHighlightTarget,
} from './types';

const {
  labelType,
  numberFormat,
  showLabels,
  showUpperLabels,
  dateFormat,
  colorRange,
  colorConvention,
  showGroupAverage,
  highlightOperator,
} = DEFAULT_FORM_DATA;

const hasColorMetric = ({ controls }: ControlPanelsContainerProps) =>
  Boolean(controls?.secondary_metric?.value);

const hasHighlightCondition = (props: ControlPanelsContainerProps) =>
  hasColorMetric(props) && Boolean(props.controls?.highlight_condition?.value);

const config: ControlPanelConfig = {
  controlPanelSections: [
    {
      label: t('Query'),
      expanded: true,
      controlSetRows: [
        ['groupby'],
        ['metric'],
        ['secondary_metric'],
        [
          {
            name: 'time_compare',
            config: {
              type: 'SelectControl',
              label: t('Color: compare with'),
              clearable: true,
              default: null,
              placeholder: t('No comparison'),
              choices: [
                ['1 day ago', t('1 day ago')],
                ['1 week ago', t('1 week ago')],
                ['1 month ago', t('1 month ago')],
              ],
              description: t(
                '[optional] Color the cells by the % change of the color ' +
                  'metric from the same metric in a shifted time range, ' +
                  'e.g. the close price against 1 day ago. Needs a time ' +
                  'range filter with both start and end.',
              ),
              visibility: hasColorMetric,
            },
          },
        ],
        ['row_limit'],
        ['sort_by_metric'],
        ['adhoc_filters'],
      ],
    },
    {
      label: t('Chart Options'),
      expanded: true,
      controlSetRows: [
        ['color_scheme'],
        [
          {
            name: 'color_range',
            config: {
              type: 'TextControl',
              isFloat: true,
              label: t('Color range'),
              renderTrigger: true,
              default: colorRange,
              description: t(
                'Values at or beyond ±this value get the darkest color. ' +
                  'Use the same unit as the color metric ' +
                  '(e.g. 5 for ±5% when the metric is in percent).',
              ),
              visibility: hasColorMetric,
            },
          },
        ],
        [
          {
            name: 'color_convention',
            config: {
              type: 'SelectControl',
              label: t('Color convention'),
              renderTrigger: true,
              default: colorConvention,
              choices: [
                [
                  EchartsTreemapColorConvention.Kr,
                  t('Increase red, decrease blue'),
                ],
                [
                  EchartsTreemapColorConvention.Us,
                  t('Increase green, decrease red'),
                ],
              ],
              description: t('Colors used for positive and negative values.'),
              visibility: hasColorMetric,
            },
          },
        ],
        [
          {
            name: 'show_group_average',
            config: {
              type: 'CheckboxControl',
              label: t('Show group average'),
              renderTrigger: true,
              default: showGroupAverage,
              description: t(
                'Show the average of the color metric, weighted by the ' +
                  'size metric, next to each group name in the header.',
              ),
              visibility: hasColorMetric,
            },
          },
        ],
        [
          {
            name: 'highlight_condition',
            config: {
              type: 'SelectControl',
              label: t('Highlight condition'),
              renderTrigger: true,
              clearable: true,
              default: null,
              placeholder: t('No highlight'),
              choices: [
                [EchartsTreemapHighlightTarget.Size, t('Size metric')],
                [EchartsTreemapHighlightTarget.Color, t('Color metric')],
              ],
              description: t(
                'Draw a thick border around the cells whose metric value ' +
                  'matches the condition below, like the conditional ' +
                  'formatting of the table chart.',
              ),
              visibility: hasColorMetric,
            },
          },
          {
            name: 'highlight_operator',
            config: {
              type: 'SelectControl',
              label: t('Operator'),
              renderTrigger: true,
              clearable: false,
              default: highlightOperator,
              choices: [
                Comparator.GreaterThan,
                Comparator.GreaterOrEqual,
                Comparator.LessThan,
                Comparator.LessOrEqual,
                Comparator.Equal,
              ].map(operator => [operator, operator]),
              visibility: hasHighlightCondition,
            },
          },
          {
            name: 'highlight_threshold',
            config: {
              type: 'TextControl',
              isFloat: true,
              label: t('Threshold'),
              renderTrigger: true,
              description: t(
                'Use the same unit as the chosen metric. ' +
                  'Nothing is highlighted while this is empty.',
              ),
              visibility: hasHighlightCondition,
            },
          },
        ],
        [<ControlSubSectionHeader>{t('Labels')}</ControlSubSectionHeader>],
        [
          {
            name: 'show_labels',
            config: {
              type: 'CheckboxControl',
              label: t('Show Labels'),
              renderTrigger: true,
              default: showLabels,
              description: t('Whether to display the labels.'),
            },
          },
        ],
        [
          {
            name: 'show_upper_labels',
            config: {
              type: 'CheckboxControl',
              label: t('Show Upper Labels'),
              renderTrigger: true,
              default: showUpperLabels,
              description: t('Show labels when the node has children.'),
            },
          },
        ],
        [
          {
            name: 'label_type',
            config: {
              type: 'SelectControl',
              label: t('Label Type'),
              default: labelType,
              renderTrigger: true,
              choices: [
                ['Key', t('Key')],
                ['value', t('Value')],
                ['key_value', t('Category and Value')],
                ['template', t('Template')],
              ],
              description: t('What should be shown on the label?'),
            },
          },
        ],
        [
          {
            name: 'label_template',
            config: {
              type: 'TextControl',
              label: t('Label Template'),
              renderTrigger: true,
              description: t(
                'Format cell labels. ' +
                  'Use variables: {name}, {size}, {color}. ' +
                  '{color} is the color metric value. ' +
                  '\\n represents a new line.',
              ),
              visibility: ({ controls }: ControlPanelsContainerProps) =>
                controls?.label_type?.value === 'template',
            },
          },
        ],
        [
          {
            name: 'number_format',
            config: {
              type: 'SelectControl',
              freeForm: true,
              label: t('Number format'),
              renderTrigger: true,
              default: numberFormat,
              choices: D3_FORMAT_OPTIONS,
              description: `${D3_FORMAT_DOCS} ${D3_NUMBER_FORMAT_DESCRIPTION_VALUES_TEXT}`,
            },
          },
        ],
        ['currency_format'],
        [
          {
            name: 'date_format',
            config: {
              type: 'SelectControl',
              freeForm: true,
              label: t('Date format'),
              renderTrigger: true,
              choices: D3_TIME_FORMAT_OPTIONS,
              default: dateFormat,
              description: D3_FORMAT_DOCS,
            },
          },
        ],
      ],
    },
  ],
  controlOverrides: {
    secondary_metric: {
      label: t('Color metric'),
      default: null,
      description: t(
        '[optional] Metric that decides the cell color, separately from ' +
          'the size metric. Colors diverge around 0 (e.g. price change). ' +
          'When omitted, the color is categorical and based on labels.',
      ),
    },
    color_scheme: {
      visibility: ({ controls }: ControlPanelsContainerProps) =>
        !controls?.secondary_metric?.value,
    },
  },
  formDataOverrides: formData => ({
    ...formData,
    metric: getStandardizedControls().shiftMetric(),
    groupby: getStandardizedControls().popAllColumns(),
  }),
};

export default config;

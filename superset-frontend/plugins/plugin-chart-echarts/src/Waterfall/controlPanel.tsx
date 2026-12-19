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
  ensureIsArray,
  getMetricLabel,
  QueryFormMetric,
} from '@superset-ui/core';
import { t } from '@apache-superset/core/translation';
import {
  columnChoices,
  ControlPanelConfig,
  ControlSubSectionHeader,
  D3_TIME_FORMAT_DOCS,
  DEFAULT_TIME_FORMAT,
  formatSelectOptions,
  getStandardizedControls,
  sharedControls,
} from '@superset-ui/chart-controls';
import { showValueControl } from '../controls';

const config: ControlPanelConfig = {
  controlPanelSections: [
    {
      label: t('Query'),
      expanded: true,
      controlSetRows: [
        ['x_axis'],
        ['x_axis_time_filter_declined'],
        ['time_grain_sqla'],
        ['groupby'],
        ['metric'],
        [
          {
            name: 'x_axis_sort',
            config: {
              // XAxisSortControl (rather than SelectControl) is what honors
              // `shouldReset`, clearing the stored value when it goes stale.
              type: 'XAxisSortControl',
              label: t('Sort by'),
              default: null,
              clearable: true,
              freeForm: false,
              description: t(
                'Column or metric used to order the X-axis categories. ' +
                  'Pick a dedicated sort column to control the category ' +
                  'order — for example, to drive a waterfall movement ' +
                  'narrative. A column that is not the X-axis or the ' +
                  'breakdown is ordered by its lowest value within each ' +
                  'category, so the sort never changes what the bars ' +
                  'aggregate. Leave empty to sort by the X-axis value.',
              ),
              // Re-run on every state change so the choices (and the reset
              // check below) stay in sync when the metric changes.
              shouldMapStateToProps: () => true,
              mapStateToProps: ({ datasource, controls }, controlState) => {
                const columns = columnChoices(datasource);
                const metric = controls?.metric?.value as
                  | QueryFormMetric
                  | undefined;
                const metricLabel = metric ? getMetricLabel(metric) : undefined;
                const choices =
                  metricLabel &&
                  !columns.some(([value]) => value === metricLabel)
                    ? [...columns, [metricLabel, metricLabel]]
                    : columns;
                // Reset the stored value when it is no longer a valid column
                // or metric (e.g. the referenced metric was changed) so a
                // stale key cannot leak into the query as an unknown column.
                // An empty value has nothing to reset.
                const currentValue = controlState?.value;
                const shouldReset =
                  currentValue !== null &&
                  currentValue !== undefined &&
                  currentValue !== '' &&
                  !(
                    typeof currentValue === 'string' &&
                    choices.some(([value]) => value === currentValue)
                  );
                return { choices, shouldReset };
              },
            },
          },
        ],
        [
          {
            name: 'x_axis_sort_asc',
            config: {
              type: 'CheckboxControl',
              label: t('Sort ascending'),
              default: true,
              description: t(
                'Whether the X-axis categories are ordered ascending or ' +
                  'descending by the selected sort field.',
              ),
              visibility: ({ controls }) =>
                Boolean(controls?.x_axis_sort?.value),
            },
          },
        ],
        ['adhoc_filters'],
        ['row_limit'],
      ],
    },
    {
      label: t('Chart Options'),
      expanded: true,
      controlSetRows: [
        [showValueControl],
        [
          {
            name: 'show_legend',
            config: {
              type: 'CheckboxControl',
              label: t('Show legend'),
              renderTrigger: true,
              default: false,
              description: t('Whether to display a legend for the chart'),
            },
          },
        ],
      ],
    },
    {
      label: t('Series settings'),
      expanded: true,
      controlSetRows: [
        [
          <ControlSubSectionHeader>
            {t('Series increase setting')}
          </ControlSubSectionHeader>,
        ],
        [
          {
            name: 'increase_color',
            config: {
              label: t('Increase color'),
              type: 'ColorPickerControl',
              default: { r: 90, g: 193, b: 137, a: 1 },
              renderTrigger: true,
              description: t(
                'Select the color used for values that indicate an increase in the chart',
              ),
            },
          },
          {
            name: 'increase_label',
            config: {
              label: t('Increase label'),
              type: 'TextControl',
              renderTrigger: true,
              description: t(
                'Customize the label displayed for increasing values in the chart tooltips and legend.',
              ),
            },
          },
        ],
        [
          <ControlSubSectionHeader>
            {t('Series decrease setting')}
          </ControlSubSectionHeader>,
        ],
        [
          {
            name: 'decrease_color',
            config: {
              label: t('Decrease color'),
              type: 'ColorPickerControl',
              default: { r: 224, g: 67, b: 85, a: 1 },
              renderTrigger: true,
              description: t(
                'Select the color used for values ​​that indicate a decrease in the chart.',
              ),
            },
          },
          {
            name: 'decrease_label',
            config: {
              label: t('Decrease label'),
              type: 'TextControl',
              renderTrigger: true,
              description: t(
                'Customize the label displayed for decreasing values in the chart tooltips and legend.',
              ),
            },
          },
        ],
        [
          <ControlSubSectionHeader>
            {t('Series total setting')}
          </ControlSubSectionHeader>,
        ],
        [
          {
            name: 'show_total',
            config: {
              type: 'CheckboxControl',
              label: t('Show total'),
              renderTrigger: true,
              default: true,
              description: t('Display cumulative total at end'),
            },
          },
        ],
        [
          {
            name: 'total_color',
            config: {
              label: t('Total color'),
              type: 'ColorPickerControl',
              default: { r: 102, g: 102, b: 102, a: 1 },
              renderTrigger: true,
              description: t(
                'Select the color used for values that represent total bars in the chart',
              ),
            },
          },

          {
            name: 'total_label',
            config: {
              label: t('Total label'),
              type: 'TextControl',
              renderTrigger: true,
              description: t(
                'Customize the label displayed for total values in the chart tooltips, legend, and chart axis.',
              ),
            },
          },
        ],
      ],
    },
    {
      label: t('X Axis'),
      expanded: true,
      controlSetRows: [
        [
          {
            name: 'show_x_axis',
            config: {
              type: 'CheckboxControl',
              label: t('Show X axis'),
              renderTrigger: true,
              default: true,
              description: t('Show or hide the X axis line, ticks, and labels'),
            },
          },
        ],
        [
          {
            name: 'x_axis_label',
            config: {
              type: 'TextControl',
              label: t('X Axis Label'),
              renderTrigger: true,
              default: '',
              visibility: ({ controls }) =>
                controls?.show_x_axis?.value !== false,
            },
          },
        ],
        [
          {
            name: 'x_axis_time_format',
            config: {
              ...sharedControls.x_axis_time_format,
              default: DEFAULT_TIME_FORMAT,
              description: `${D3_TIME_FORMAT_DOCS}.`,
              visibility: ({ controls }) =>
                controls?.show_x_axis?.value !== false,
            },
          },
        ],
        [
          {
            name: 'x_ticks_layout',
            config: {
              type: 'SelectControl',
              label: t('X Tick Layout'),
              choices: formatSelectOptions([
                'auto',
                'flat',
                '45°',
                '90°',
                'staggered',
              ]),
              default: 'auto',
              clearable: false,
              renderTrigger: true,
              description: t('The way the ticks are laid out on the X-axis'),
              visibility: ({ controls }) =>
                controls?.show_x_axis?.value !== false,
            },
          },
        ],
      ],
    },
    {
      label: t('Y Axis'),
      expanded: true,
      controlSetRows: [
        [
          {
            name: 'show_y_axis',
            config: {
              type: 'CheckboxControl',
              label: t('Show Y axis'),
              renderTrigger: true,
              default: true,
              description: t(
                'Show or hide the Y axis line, ticks, gridlines, and labels',
              ),
            },
          },
        ],
        [
          {
            name: 'y_axis_label',
            config: {
              type: 'TextControl',
              label: t('Y Axis Label'),
              renderTrigger: true,
              default: '',
              visibility: ({ controls }) =>
                controls?.show_y_axis?.value !== false,
            },
          },
        ],
        ['y_axis_format'],
        ['currency_format'],
      ],
    },
  ],
  controlOverrides: {
    // Note: y_axis_format and currency_format are intentionally NOT gated on
    // show_y_axis. They drive `defaultFormatter`, which formats the bar labels
    // and tooltips as well as the axis, so they must stay configurable even
    // when the Y axis itself is hidden.
    groupby: {
      label: t('Breakdowns'),
      description:
        t(`Breaks down the series by the category specified in this control.
      This can help viewers understand how each category affects the overall value.`),
      multi: false,
    },
  },
  formDataOverrides: formData => ({
    ...formData,
    metric: getStandardizedControls().shiftMetric(),
    // Waterfall's `groupby` is a single-value control (multi: false;
    // buildQuery groups by the whole array but transformProps only reads
    // groupby[0]), so only one column should be taken off the queue here.
    // Using popAllColumns() would let a memorized multi-column breakdown
    // (e.g. from Table/Pivot) push extra dimensions into the SQL query
    // that never surface in the rendered chart.
    groupby: ensureIsArray(getStandardizedControls().shiftColumn()),
  }),
};

export default config;

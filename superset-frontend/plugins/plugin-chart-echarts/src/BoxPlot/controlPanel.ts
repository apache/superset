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
  ensureIsArray,
  isAdhocColumn,
  isPhysicalColumn,
  validateNonEmpty,
  validateNumber,
  withLabel,
} from '@superset-ui/core';
import {
  D3_FORMAT_DOCS,
  D3_NUMBER_FORMAT_DESCRIPTION_VALUES_TEXT,
  D3_FORMAT_OPTIONS,
  D3_TIME_FORMAT_OPTIONS,
  sections,
  ControlPanelConfig,
  getStandardizedControls,
  ControlState,
  ControlPanelState,
  ControlPanelsContainerProps,
  getTemporalColumns,
  sharedControls,
  sortByAnyMetric,
  DEFAULT_TIME_FORMAT,
} from '@superset-ui/chart-controls';
import { DEFAULT_FORM_DATA } from './types';

export const MIN_DENSITY_BANDWIDTH = 0.1;
export const MAX_DENSITY_BANDWIDTH = 5;
export const MAX_RIDGELINE_OVERLAP = 2;

export const validateDensityBandwidth = (value: unknown): string | false => {
  const notANumber = validateNumber(value);
  if (notANumber) {
    return notANumber;
  }
  if (Number(value) < MIN_DENSITY_BANDWIDTH) {
    return t('must be at least %s', MIN_DENSITY_BANDWIDTH);
  }
  if (Number(value) > MAX_DENSITY_BANDWIDTH) {
    return t('cannot exceed %s', MAX_DENSITY_BANDWIDTH);
  }
  return false;
};

const isPrecomputed = ({ controls }: ControlPanelsContainerProps) =>
  controls?.stats_input?.value === 'precomputed';

const isCalculated = (props: ControlPanelsContainerProps) =>
  !isPrecomputed(props);

const getStyle = ({ controls }: ControlPanelsContainerProps) =>
  controls?.distribution_style?.value ?? DEFAULT_FORM_DATA.distributionStyle;
const isViolin = (props: ControlPanelsContainerProps) =>
  isCalculated(props) && getStyle(props) === 'violin';
const isRidgeline = (props: ControlPanelsContainerProps) =>
  isCalculated(props) && getStyle(props) === 'ridgeline';

// Hidden controls are still validated, so a control that is only needed in
// one statistics mode must be required in that mode alone.
const requiredInMode = (
  precomputed: boolean,
  base: {
    mapStateToProps?: (
      state: ControlPanelState,
      controlState: ControlState,
    ) => object;
  } = {},
) => ({
  shouldMapStateToProps: () => true,
  mapStateToProps: (state: ControlPanelState, controlState: ControlState) => ({
    ...base.mapStateToProps?.(state, controlState),
    isPrecomputed: state?.form_data?.stats_input === 'precomputed',
  }),
  validators: [
    (value: unknown, state?: ControlState) =>
      state?.isPrecomputed === precomputed ? validateNonEmpty(value) : false,
  ],
  validationDependencies: ['stats_input'],
});

// Fills an empty statistic from the dataset column with its default name, only
// on a new chart in precomputed mode. A control the user just cleared (its
// previous value was set) is not filled again.
const autoMappedColumn = (
  name: string,
  state: ControlPanelState,
  controlState: ControlState,
) => {
  if (
    controlState?.value !== undefined ||
    state?.controls?.[name]?.value !== undefined ||
    state?.form_data?.stats_input !== 'precomputed' ||
    state?.form_data?.slice_id ||
    state?.slice?.slice_id
  ) {
    return {};
  }
  const stat = name.replace(/_column$/, '');
  const match = (
    (state?.datasource?.columns ?? []) as { column_name?: string }[]
  ).find(column => column.column_name?.toLowerCase() === stat);
  return match?.column_name ? { value: match.column_name } : {};
};

const statsInputChanged = (
  prevState: ControlPanelState,
  state: ControlPanelState,
) => prevState?.form_data?.stats_input !== state?.form_data?.stats_input;

const statColumn = (
  name: string,
  label: string,
  description: string,
  required: boolean,
) => {
  const mapStateToProps = (
    state: ControlPanelState,
    controlState: ControlState,
  ) => ({
    ...sharedControls.series.mapStateToProps?.(state, controlState),
    ...autoMappedColumn(name, state, controlState),
  });
  return [
    {
      name,
      config: {
        ...sharedControls.series,
        label,
        description,
        visibility: isPrecomputed,
        resetOnHide: false,
        ...(required
          ? requiredInMode(true, { mapStateToProps })
          : { mapStateToProps, validationDependencies: ['stats_input'] }),
        // recomputed only when the mode changes, so a cleared control stays empty
        shouldMapStateToProps: statsInputChanged,
      },
    },
  ];
};

const config: ControlPanelConfig = {
  controlPanelSections: [
    {
      label: t('Query'),
      expanded: true,
      controlSetRows: [
        [
          {
            name: 'stats_input',
            config: {
              type: 'RadioButtonControl',
              label: t('Statistics source'),
              default: 'calculated',
              options: [
                ['calculated', t('Calculated')],
                ['precomputed', t('Precomputed')],
              ],
              description: t(
                'Calculate statistics from metrics, or read precomputed values from columns.',
              ),
            },
          },
        ],
        ['columns'],
        [
          {
            name: 'time_grain_sqla',
            config: {
              ...sharedControls.time_grain_sqla,
              resetOnHide: false,
              visibility: props => {
                const { controls } = props;
                if (isPrecomputed(props)) {
                  return false;
                }
                const dttmLookup = Object.fromEntries(
                  ensureIsArray(controls?.columns?.options).map(option => [
                    option.column_name,
                    option.is_dttm,
                  ]),
                );

                return ensureIsArray(controls?.columns.value)
                  .map(selection => {
                    if (isAdhocColumn(selection)) {
                      return true;
                    }
                    if (isPhysicalColumn(selection)) {
                      return !!dttmLookup[selection];
                    }
                    return false;
                  })
                  .some(Boolean);
              },
            },
          },
          'temporal_columns_lookup',
        ],
        ['groupby'],
        statColumn(
          'lower_whisker_column',
          t('Lower whisker'),
          t('Column holding the lower whisker of each box.'),
          true,
        ),
        statColumn(
          'q1_column',
          t('1st quartile'),
          t('Column holding the first quartile of each box.'),
          true,
        ),
        statColumn(
          'median_column',
          t('Median'),
          t('Column holding the median of each box.'),
          true,
        ),
        statColumn(
          'q3_column',
          t('3rd quartile'),
          t('Column holding the third quartile of each box.'),
          true,
        ),
        statColumn(
          'upper_whisker_column',
          t('Upper whisker'),
          t('Column holding the upper whisker of each box.'),
          true,
        ),
        statColumn(
          'mean_column',
          t('Mean'),
          t('Optional column holding the mean, shown in the tooltip.'),
          false,
        ),
        statColumn(
          'count_column',
          t('Observation count'),
          t(
            'Optional column holding the number of observations, shown in the tooltip.',
          ),
          false,
        ),
        statColumn(
          'outliers_column',
          t('Outliers'),
          t(
            'Optional column holding an array of outlier values, such as a JSON array or a database array.',
          ),
          false,
        ),
        ['metrics'],
        ['adhoc_filters'],
        ['series_limit'],
        [
          {
            // Ranks which series to keep; it does not sort rows, so semantic
            // views keep offering every metric here.
            name: 'series_limit_metric',
            override: {
              ...sortByAnyMetric(),
              visibility: isCalculated,
              resetOnHide: false,
            },
          },
        ],
        ['row_limit'],
        [
          {
            name: 'distribution_style',
            config: {
              type: 'RadioButtonControl',
              label: t('Distribution style'),
              default: DEFAULT_FORM_DATA.distributionStyle,
              visibility: isCalculated,
              options: [
                ['box', t('Box')],
                ['violin', t('Violin')],
                ['ridgeline', t('Ridgeline')],
              ],
              description: t(
                'Box shows quartiles and whiskers. Violin also draws the shape of each distribution as a smoothed curve, which reveals clusters and multiple peaks that a box can hide. Ridgeline draws one curve per row on a shared value axis, which makes it easier to follow how a distribution shifts across ordered groups such as months.',
              ),
            },
          },
        ],
        [
          {
            name: 'whiskerOptions',
            config: {
              clearable: false,
              type: 'SelectControl',
              freeForm: true,
              label: t('Whisker/outlier options'),
              default: 'Tukey',
              visibility: isCalculated,
              resetOnHide: false,
              description: t(
                'Determines how whiskers and outliers are calculated.',
              ),
              choices: [
                ['Tukey', t('Tukey')],
                ['Min/max (no outliers)', t('Min/max (no outliers)')],
                ['2/98 percentiles', t('2/98 percentiles')],
                ['5/95 percentiles', t('5/95 percentiles')],
                ['9/91 percentiles', t('9/91 percentiles')],
                ['10/90 percentiles', t('10/90 percentiles')],
              ],
            },
          },
        ],
        [
          {
            name: 'density_bandwidth',
            config: {
              type: 'SelectControl',
              freeForm: true,
              clearable: false,
              label: t('Curve smoothness'),
              default: DEFAULT_FORM_DATA.densityBandwidth,
              choices: [
                [0.5, t('0.5 (more detail)')],
                [1, t('1 (default)')],
                [1.5, '1.5'],
                [2, t('2 (smoother)')],
              ],
              description: t(
                'Multiplies the automatically chosen kernel bandwidth. Higher values give a smoother curve; lower values follow the data more closely. Must be between %s and %s.',
                MIN_DENSITY_BANDWIDTH,
                MAX_DENSITY_BANDWIDTH,
              ),
              shouldMapStateToProps: () => true,
              mapStateToProps: state => ({
                hasDensity:
                  state?.form_data?.stats_input !== 'precomputed' &&
                  (state?.form_data?.distribution_style ??
                    DEFAULT_FORM_DATA.distributionStyle) !== 'box',
              }),
              validators: [
                withLabel(
                  (value: unknown, state?: ControlState) =>
                    state?.hasDensity === true
                      ? validateDensityBandwidth(value)
                      : false,
                  t('Curve smoothness'),
                ),
              ],
              validationDependencies: ['distribution_style', 'stats_input'],
              visibility: props => isViolin(props) || isRidgeline(props),
            },
          },
        ],
        [
          {
            name: 'show_inner_box',
            config: {
              type: 'CheckboxControl',
              label: t('Show inner box'),
              default: DEFAULT_FORM_DATA.showInnerBox,
              renderTrigger: true,
              description: t(
                'Draws a narrow box plot inside each violin to mark the median and quartiles.',
              ),
              visibility: isViolin,
            },
          },
        ],
        [
          {
            name: 'ridgeline_overlap',
            config: {
              type: 'SliderControl',
              label: t('Overlap'),
              default: DEFAULT_FORM_DATA.ridgelineOverlap,
              renderTrigger: true,
              min: 0,
              max: MAX_RIDGELINE_OVERLAP,
              step: 0.1,
              description: t(
                'How far each curve may extend into the rows above it. 0 keeps every curve inside its own row; 1 lets it reach one full row higher.',
              ),
              visibility: isRidgeline,
            },
          },
        ],
      ],
    },
    sections.titleControls,
    {
      label: t('Chart Options'),
      expanded: true,
      controlSetRows: [
        ['color_scheme'],
        [
          {
            name: 'x_ticks_layout',
            config: {
              type: 'SelectControl',
              label: t('X Tick Layout'),
              choices: [
                ['auto', t('auto')],
                ['flat', t('flat')],
                ['45°', '45°'],
                ['90°', '90°'],
                ['staggered', t('staggered')],
              ],
              default: 'auto',
              clearable: false,
              renderTrigger: true,
              description: t('The way the ticks are laid out on the X-axis'),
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
              default: 'SMART_NUMBER',
              choices: D3_FORMAT_OPTIONS,
              description: `${D3_FORMAT_DOCS} ${D3_NUMBER_FORMAT_DESCRIPTION_VALUES_TEXT}`,
            },
          },
        ],
        [
          {
            name: 'date_format',
            config: {
              type: 'SelectControl',
              freeForm: true,
              label: t('Date format'),
              renderTrigger: true,
              choices: D3_TIME_FORMAT_OPTIONS,
              default: DEFAULT_TIME_FORMAT,
              description: D3_FORMAT_DOCS,
            },
          },
        ],
        ['zoomable'],
        [
          {
            name: 'y_axis_slider',
            config: {
              type: 'CheckboxControl',
              label: t('Y-axis range slider'),
              default: false,
              renderTrigger: true,
              description: t(
                'Show a draggable slider to control the visible range of the Y-axis.',
              ),
              visibility: props => !isRidgeline(props),
            },
          },
        ],
      ],
    },
  ],
  controlOverrides: {
    metrics: {
      ...requiredInMode(false, sharedControls.metrics),
      visibility: isCalculated,
      resetOnHide: false,
    },
    series_limit: { visibility: isCalculated, resetOnHide: false },
    row_limit: { visibility: isCalculated },
    groupby: {
      label: t('Dimensions'),
      description: t(
        'Categories to group by on the x-axis, or one row each in the ridgeline style.',
      ),
      ...requiredInMode(true, sharedControls.groupby),
    },
    columns: {
      label: t('Distribute across'),
      multi: true,
      description: t('Columns to calculate distribution across.'),
      initialValue: (
        control: ControlState,
        state: ControlPanelState | null,
      ) => {
        if (
          state &&
          (!control?.value ||
            (Array.isArray(control?.value) && control.value.length === 0))
        ) {
          const { defaultTemporalColumn } = getTemporalColumns(
            state.datasource,
          );
          return defaultTemporalColumn ? [defaultTemporalColumn] : [];
        }
        return control.value;
      },
      ...requiredInMode(false, sharedControls.columns),
      visibility: isCalculated,
      resetOnHide: false,
    },
  },
  formDataOverrides: formData => {
    const groupby = getStandardizedControls().controls.columns.filter(
      col => !ensureIsArray(formData.columns).includes(col),
    );
    getStandardizedControls().controls.columns =
      getStandardizedControls().controls.columns.filter(
        col => !groupby.includes(col),
      );

    return {
      ...formData,
      metrics: getStandardizedControls().popAllMetrics(),
      groupby,
    };
  },
};
export default config;

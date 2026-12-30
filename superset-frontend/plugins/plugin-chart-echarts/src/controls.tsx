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
  getColumnLabel,
  QueryFormColumn,
  VizType,
} from '@superset-ui/core';
import { GenericDataType } from '@apache-superset/core/common';
import {
  checkColumnType,
  ControlPanelsContainerProps,
  ControlSetItem,
  ControlSetRow,
  ControlSubSectionHeader,
  CustomControlItem,
  DEFAULT_SORT_SERIES_DATA,
  SORT_SERIES_CHOICES,
  sharedControls,
} from '@superset-ui/chart-controls';
import {
  DEFAULT_HIGHLIGHT_FORM_DATA,
  DEFAULT_LEGEND_FORM_DATA,
  StackControlOptions,
  StackControlOptionsWithoutStream,
} from './constants';
import { DEFAULT_FORM_DATA } from './Timeseries/constants';
import { BarValueLabelPosition } from './Timeseries/types';
import { defaultXAxis } from './defaults';

const {
  legendMargin,
  legendOrientation,
  legendType,
  showLegend,
  showSelectorLegend,
} = DEFAULT_LEGEND_FORM_DATA;
const { showHighlightLegend, highlightOpacity, highlightDeselectedSeries } =
  DEFAULT_HIGHLIGHT_FORM_DATA;

export const showLegendControl: ControlSetItem = {
  name: 'show_legend',
  config: {
    type: 'CheckboxControl',
    label: t('Show legend'),
    renderTrigger: true,
    default: showLegend,
    description: t('Whether to display a legend for the chart'),
  },
};

export const showSelectorLegendControl: ControlSetItem = {
  name: 'show_selector_legend',
  config: {
    type: 'CheckboxControl',
    label: t('Show control buttons in legend'),
    renderTrigger: true,
    default: showSelectorLegend,
    description: t(
      'Toggle to show/hide the All, Invert, and Highlight buttons in the legend.',
    ),
    visibility: ({ controls }: ControlPanelsContainerProps) =>
      Boolean(controls?.show_legend?.value),
  },
};

const showHighlightLegendControl: ControlSetItem = {
  name: 'show_highlight_legend',
  config: {
    type: 'CheckboxControl',
    label: t('Show Highlight button in legend'),
    renderTrigger: true,
    default: showHighlightLegend,
    description: t('Enable the Highlight button in the legend.'),
    visibility: ({ controls }: ControlPanelsContainerProps) =>
      Boolean(
        controls?.show_legend?.value && controls?.show_selector_legend?.value,
      ),
    disableStash: true,
    resetOnHide: false,
  },
};

const highlightOpacityControl: ControlSetItem = {
  name: 'highlight_opacity',
  config: {
    type: 'SliderControl',
    label: t('Deselected series opacity'),
    renderTrigger: true,
    min: 0,
    max: 1,
    step: 0.1,
    default: highlightOpacity,
    description: t('Opacity of deselected series.'),
  },
};

/**
 * The series of the rendered chart as choices, for a control that picks some
 * of them. A picked series the chart no longer has stays listed as missing.
 */
const legendSeriesChoices: NonNullable<
  CustomControlItem['config']['mapStateToProps']
> = (_explore, control, chart) => {
  const names: string[] | undefined = chart?.legendNames;
  const selected = ensureIsArray(control?.value).filter(
    (value): value is string => typeof value === 'string',
  );
  const available = new Set(names ?? []);
  const choices: [string, string][] = (names ?? []).map(name => [name, name]);
  selected.forEach(name => {
    if (!available.has(name)) {
      choices.push([name, names ? t('%s (missing)', name) : name]);
    }
  });
  return {
    choices,
    placeholder: names?.length
      ? t('Select series')
      : names
        ? t('No series available')
        : t('Run the chart to load series'),
  };
};

const deselectedSeriesControl: ControlSetItem = {
  name: 'highlight_deselected_series',
  config: {
    type: 'SelectControl',
    label: t('Deselected series'),
    multi: true,
    freeForm: false,
    choices: [],
    default: highlightDeselectedSeries,
    renderTrigger: true,
    description: t('Select the legend series to fade.'),
    shouldMapStateToProps: () => true,
    mapStateToProps: legendSeriesChoices,
  },
};

const lineStyleSeriesControl = (
  name: string,
  label: string,
  description: string,
): ControlSetItem => ({
  name,
  config: {
    type: 'SelectControl',
    label,
    multi: true,
    freeForm: false,
    choices: [],
    default: [],
    renderTrigger: true,
    description,
    shouldMapStateToProps: () => true,
    mapStateToProps: legendSeriesChoices,
  },
});

export const lineStyleSection: ControlSetRow[] = [
  [<ControlSubSectionHeader>{t('Line Style')}</ControlSubSectionHeader>],
  [
    lineStyleSeriesControl(
      'dashed_series',
      t('Dashed series'),
      t(
        'Select the legend series to draw with a dashed line. Time comparisons use other patterns.',
      ),
    ),
  ],
  [
    lineStyleSeriesControl(
      'dotted_series',
      t('Dotted series'),
      t(
        'Select the legend series to draw with a dotted line. Time comparisons use other patterns.',
      ),
    ),
  ],
];

const legendMarginControl: ControlSetItem = {
  name: 'legendMargin',
  config: {
    type: 'TextControl',
    label: t('Margin'),
    renderTrigger: true,
    isInt: true,
    default: legendMargin,
    description: t('Additional padding for legend.'),
    visibility: ({ controls }: ControlPanelsContainerProps) =>
      Boolean(controls?.show_legend?.value),
  },
};

const legendTypeControl: ControlSetItem = {
  name: 'legendType',
  config: {
    type: 'SelectControl',
    freeForm: false,
    label: t('Type'),
    choices: [
      ['scroll', t('Scroll')],
      ['plain', t('List')],
    ],
    default: legendType,
    renderTrigger: true,
    description: t('Legend type'),
    visibility: ({ controls }: ControlPanelsContainerProps) =>
      Boolean(controls?.show_legend?.value),
  },
};

const legendOrientationControl: ControlSetItem = {
  name: 'legendOrientation',
  config: {
    type: 'SelectControl',
    freeForm: false,
    label: t('Orientation'),
    choices: [
      ['top', t('Top')],
      ['bottom', t('Bottom')],
      ['left', t('Left')],
      ['right', t('Right')],
    ],
    default: legendOrientation,
    renderTrigger: true,
    description: t('Legend Orientation'),
    visibility: ({ controls }: ControlPanelsContainerProps) =>
      Boolean(controls?.show_legend?.value),
  },
};

export const legendSortControl: ControlSetItem = {
  name: 'legendSort',
  config: {
    type: 'SelectControl',
    label: t('Sort legend'),
    default: null,
    renderTrigger: true,
    choices: [
      ['asc', t('Label ascending')],
      ['desc', t('Label descending')],
      [null, t('Sort by data')],
    ],
    description: t('Changes the sort value of the items in the legend only'),
    visibility: ({ controls }: ControlPanelsContainerProps) =>
      Boolean(controls?.show_legend?.value),
  },
};

export const legendSection: ControlSetRow[] = [
  [<ControlSubSectionHeader>{t('Legend')}</ControlSubSectionHeader>],
  [showLegendControl],
  [showSelectorLegendControl],
  [legendTypeControl],
  [legendOrientationControl],
  [legendMarginControl],
  [legendSortControl],
];

export const highlightSection: ControlSetRow[] = [
  [<ControlSubSectionHeader>{t('Highlight')}</ControlSubSectionHeader>],
  [showHighlightLegendControl],
  [deselectedSeriesControl],
  [highlightOpacityControl],
];

export const showValueControl: ControlSetItem = {
  name: 'show_value',
  config: {
    type: 'CheckboxControl',
    label: t('Show value'),
    default: false,
    renderTrigger: true,
    description: t('Show series values on the chart'),
  },
};

// Bar-only: fit-aware placement (Auto avoids/suppresses colliding labels on
// stacked segments) plus explicit end/center/base positions. Wired into
// showValueSectionWithoutStream (Bar charts) instead of labelPositionControl
// below, which stays the generic picker for every other "Show value" chart.
export const valueLabelPositionControl: ControlSetItem = {
  name: 'value_label_position',
  config: {
    type: 'SelectControl',
    freeForm: false,
    clearable: false,
    label: t('Value label position'),
    choices: [
      [BarValueLabelPosition.Auto, t('Auto')],
      [BarValueLabelPosition.InsideEnd, t('Inside End')],
      [BarValueLabelPosition.OutsideEnd, t('Outside End')],
      [BarValueLabelPosition.InsideCenter, t('Inside Center')],
      [BarValueLabelPosition.InsideBase, t('Inside Base')],
    ],
    default: DEFAULT_FORM_DATA.valueLabelPosition,
    renderTrigger: true,
    description: t('Choose where to display values relative to the bars'),
    visibility: ({ controls }: ControlPanelsContainerProps) =>
      Boolean(controls?.show_value?.value),
  },
};

export const labelPositionControl: ControlSetItem = {
  name: 'label_position',
  config: {
    type: 'SelectControl',
    freeForm: false,
    label: t('Label Position'),
    choices: [
      ['auto', t('Auto')],
      ['top', t('Top')],
      ['inside', t('Inside')],
      ['bottom', t('Bottom')],
      ['left', t('Left')],
      ['right', t('Right')],
    ],
    default: 'auto',
    renderTrigger: true,
    description: t('Position of the data label relative to the data point'),
    visibility: ({ controls }: ControlPanelsContainerProps) =>
      Boolean(controls?.show_value?.value),
  },
};

export const colorByPrimaryAxisControl: ControlSetItem = {
  name: 'color_by_primary_axis',
  config: {
    type: 'CheckboxControl',
    label: t('Color By X-Axis'),
    default: false,
    renderTrigger: true,
    description: t('Color bars by x-axis'),
    visibility: ({ controls }: { controls: any }) =>
      (!controls?.stack?.value || controls?.stack?.value === null) &&
      (!controls?.groupby?.value || controls?.groupby?.value?.length === 0),
    shouldMapStateToProps: () => true,
    mapStateToProps: (state: any) => {
      const isHorizontal = state?.controls?.orientation?.value === 'horizontal';
      return {
        label: isHorizontal ? t('Color By Y-Axis') : t('Color By X-Axis'),
        description: isHorizontal
          ? t('Color bars by y-axis')
          : t('Color bars by x-axis'),
      };
    },
  },
};

export const stackControl: ControlSetItem = {
  name: 'stack',
  config: {
    type: 'SelectControl',
    label: t('Stacked Style'),
    renderTrigger: true,
    choices: StackControlOptions,
    default: null,
    description: t('Stack series on top of each other'),
  },
};

export const stackControlWithoutStream: ControlSetItem = {
  ...stackControl,
  config: {
    ...stackControl.config,
    choices: StackControlOptionsWithoutStream,
  },
};

// Without a forecast, stacking fills the points next to a gap with 0, so there
// is nothing to connect. transformProps ignores the setting in the same case.
export const connectNullsControl: ControlSetItem = {
  name: 'connectNulls',
  config: {
    type: 'CheckboxControl',
    label: t('Connect null values'),
    renderTrigger: true,
    default: DEFAULT_FORM_DATA.connectNulls,
    description: t(
      'Draw the line through missing values instead of leaving a gap',
    ),
    visibility: ({ controls }: ControlPanelsContainerProps) =>
      !controls?.stack?.value || Boolean(controls?.forecastEnabled?.value),
  },
};

export const onlyTotalControl: ControlSetItem = {
  name: 'only_total',
  config: {
    type: 'CheckboxControl',
    label: t('Only Total'),
    default: true,
    renderTrigger: true,
    description: t(
      'Only show the total value on the stacked chart, and not show on the selected category',
    ),
    visibility: ({ controls }: ControlPanelsContainerProps) =>
      Boolean(controls?.show_value?.value) && Boolean(controls?.stack?.value),
  },
};

export const percentageThresholdControl: ControlSetItem = {
  name: 'percentage_threshold',
  config: {
    type: 'TextControl',
    label: t('Percentage threshold'),
    renderTrigger: true,
    isFloat: true,
    default: DEFAULT_FORM_DATA.percentageThreshold,
    description: t(
      'Minimum threshold in percentage points for showing labels.',
    ),
    visibility: ({ controls }: ControlPanelsContainerProps) =>
      Boolean(controls?.show_value?.value) &&
      Boolean(controls?.stack?.value) &&
      Boolean(!controls?.only_total?.value),
  },
};

export const showValueSection: ControlSetRow[] = [
  [showValueControl],
  [labelPositionControl],
  [stackControl],
  [onlyTotalControl],
  [percentageThresholdControl],
];

export const colorByPrimaryAxisSection: ControlSetRow[] = [
  [colorByPrimaryAxisControl],
];

export const showValueSectionWithoutStack: ControlSetRow[] = [
  [showValueControl],
  [labelPositionControl],
  [onlyTotalControl],
];

// Bar charts (the only consumer of this section) use the fit-aware
// valueLabelPositionControl instead of the generic labelPositionControl.
export const showValueSectionWithoutStream: ControlSetRow[] = [
  [showValueControl],
  [valueLabelPositionControl],
  [stackControlWithoutStream],
  [onlyTotalControl],
  [percentageThresholdControl],
];

const richTooltipControl: ControlSetItem = {
  name: 'rich_tooltip',
  config: {
    type: 'CheckboxControl',
    label: t('Rich tooltip'),
    renderTrigger: true,
    default: true,
    description: t(
      'Shows a list of all series available at that point in time',
    ),
  },
};

export const tooltipTimeFormatControl: ControlSetItem = {
  name: 'tooltipTimeFormat',
  config: {
    ...sharedControls.x_axis_time_format,
    label: t('Tooltip time format'),
    clearable: false,
  },
};

export const tooltipValuesFormatControl: CustomControlItem = {
  name: 'tooltipValuesFormat',
  config: {
    ...sharedControls.y_axis_format,
    label: t('Number format'),
    clearable: false,
  },
};

const tooltipSortByMetricControl: ControlSetItem = {
  name: 'tooltipSortByMetric',
  config: {
    type: 'CheckboxControl',
    label: t('Tooltip sort by metric'),
    renderTrigger: true,
    default: false,
    description: t(
      'Whether to sort tooltip by the selected metric in descending order. On stacked charts, values are shown in ascending order.',
    ),
    visibility: ({ controls }: ControlPanelsContainerProps) =>
      Boolean(controls?.rich_tooltip?.value),
  },
};

const tooltipTotalControl: ControlSetItem = {
  name: 'showTooltipTotal',
  config: {
    type: 'CheckboxControl',
    label: t('Show total'),
    renderTrigger: true,
    default: true,
    description: t('Whether to display the total value in the tooltip'),
    visibility: ({ controls, form_data }: ControlPanelsContainerProps) =>
      Boolean(controls?.rich_tooltip?.value) &&
      form_data.viz_type !== VizType.MixedTimeseries,
  },
};

const tooltipPercentageControl: ControlSetItem = {
  name: 'showTooltipPercentage',
  config: {
    type: 'CheckboxControl',
    label: t('Show percentage'),
    renderTrigger: true,
    default: false,
    description: t('Whether to display the percentage value in the tooltip'),
    visibility: ({ controls, form_data }: ControlPanelsContainerProps) =>
      Boolean(controls?.rich_tooltip?.value) &&
      !controls?.contributionMode?.value &&
      form_data.viz_type !== VizType.MixedTimeseries,
  },
};

const tooltipTruncationControl: ControlSetItem = {
  name: 'tooltipTruncation',
  config: {
    type: 'SelectControl',
    freeForm: false,
    label: t('Truncate labels'),
    renderTrigger: true,
    default: 'end',
    clearable: false,
    choices: [
      ['off', t('Off')],
      ['end', t('End')],
      ['start', t('Start')],
      ['middle', t('Middle')],
    ],
    description: t(
      'Where to place the ellipsis when a tooltip label is too long. Choose Off to always show the full label, or Start when labels share a common prefix.',
    ),
  },
};

export const richTooltipSection: ControlSetRow[] = [
  [<ControlSubSectionHeader>{t('Tooltip')}</ControlSubSectionHeader>],
  [richTooltipControl],
  [tooltipTotalControl],
  [tooltipPercentageControl],
  [tooltipSortByMetricControl],
  [tooltipTimeFormatControl],
  [tooltipTruncationControl],
];

const sortSeriesType: ControlSetItem = {
  name: 'sort_series_type',
  config: {
    type: 'SelectControl',
    freeForm: false,
    label: t('Sort Series By'),
    choices: SORT_SERIES_CHOICES,
    default: DEFAULT_SORT_SERIES_DATA.sort_series_type,
    renderTrigger: true,
    description: t(
      'Based on what should series be ordered on the chart and legend',
    ),
  },
};

const sortSeriesAscending: ControlSetItem = {
  name: 'sort_series_ascending',
  config: {
    type: 'CheckboxControl',
    label: t('Sort Series Ascending'),
    default: DEFAULT_SORT_SERIES_DATA.sort_series_ascending,
    renderTrigger: true,
    description: t('Sort series in ascending order'),
  },
};

export const xAxisLabelRotation = {
  name: 'xAxisLabelRotation',
  config: {
    type: 'SelectControl',
    freeForm: true,
    clearable: false,
    label: t('Rotate x axis label'),
    choices: [
      [0, '0°'],
      [45, '45°'],
      [90, '90°'],
    ],
    default: defaultXAxis.xAxisLabelRotation,
    renderTrigger: true,
    description: t('Input field supports custom rotation. e.g. 30 for 30°'),
  },
};

export const xAxisLabelInterval = {
  name: 'xAxisLabelInterval',
  config: {
    type: 'SelectControl',
    freeForm: false,
    clearable: false,
    label: t('X Axis Label Interval'),
    choices: [
      ['auto', t('Auto')],
      ['0', t('All')],
    ],
    default: defaultXAxis.xAxisLabelInterval,
    renderTrigger: true,
    description: t('Choose how many X-Axis labels to show'),
  },
};

export const forceMaxInterval = {
  name: 'force_max_interval',
  config: {
    type: 'CheckboxControl',
    label: t('Force Time Grain as Max Interval'),
    renderTrigger: true,
    default: false,
    description: t(
      'Forces selected Time Grain as the maximum interval for X Axis Labels',
    ),
    visibility: ({ controls }: ControlPanelsContainerProps) =>
      Boolean(controls?.time_grain_sqla?.value),
  },
};

export const xAxisMinInterval = {
  name: 'x_axis_min_interval',
  config: {
    type: 'TextControl',
    label: t('X Axis Minimum Interval'),
    renderTrigger: true,
    isFloat: true,
    default: null,
    description: t(
      'Minimum gap between two axis ticks. Only applies to numeric and time ' +
        'axes, where time is expressed in milliseconds. Leave empty for automatic.',
    ),
  },
};

export const yAxisMinInterval = {
  name: 'y_axis_min_interval',
  config: {
    type: 'TextControl',
    label: t('Y Axis Minimum Interval'),
    renderTrigger: true,
    isFloat: true,
    default: null,
    description: t(
      'Minimum gap between two axis ticks. Useful to avoid fractional ticks ' +
        'on integer metrics. Leave empty for automatic.',
    ),
  },
};

export const seriesOrderSection: ControlSetRow[] = [
  [<ControlSubSectionHeader>{t('Series Order')}</ControlSubSectionHeader>],
  [sortSeriesType],
  [sortSeriesAscending],
];

export const truncateXAxis: ControlSetItem = {
  name: 'truncateXAxis',
  config: {
    type: 'CheckboxControl',
    label: t('Truncate X Axis'),
    default: DEFAULT_FORM_DATA.truncateXAxis,
    renderTrigger: true,
    description: t(
      'Truncate X Axis. Can be overridden by specifying a min or max bound. Only applicable for numerical X axis.',
    ),
  },
};

/**
 * Opt-out from the Category axis that bar series get on a numeric x-axis.
 * The default lives in transformProps (via `getAxisType`), not in stored
 * control state, so it follows series-type changes and covers charts saved
 * before this control existed. `hasBarSeries` tells whether the chart
 * currently renders any bar series.
 */
export const createXAxisContinuousNumericControl = (
  hasBarSeries: (controls: ControlPanelsContainerProps['controls']) => boolean,
): ControlSetItem => ({
  name: 'xAxisContinuousNumeric',
  config: {
    type: 'CheckboxControl',
    label: t('Continuous numeric axis'),
    default: DEFAULT_FORM_DATA.xAxisContinuousNumeric,
    renderTrigger: true,
    description: t(
      'Bar series on a numeric x-axis use a categorical axis by default, so bars do not overflow and tick labels line up with the data. Enable to use a continuous numeric axis that preserves spacing for missing values.',
    ),
    visibility: ({ controls }: ControlPanelsContainerProps) =>
      !controls?.xAxisForceCategorical?.value &&
      // Stacked series always sit on a Category axis (see `getAxisType`), so
      // the box could not change anything. On Mixed charts only Query A's
      // `stack` feeds the x-axis type.
      !controls?.stack?.value &&
      hasBarSeries(controls) &&
      checkColumnType(
        getColumnLabel(controls?.x_axis?.value as QueryFormColumn),
        controls?.datasource?.datasource,
        [GenericDataType.Numeric],
      ),
  },
});

export const xAxisBounds: ControlSetItem = {
  name: 'xAxisBounds',
  config: {
    type: 'BoundsControl',
    label: t('X Axis Bounds'),
    renderTrigger: true,
    default: DEFAULT_FORM_DATA.xAxisBounds,
    description: t(
      'Bounds for numerical X axis. Not applicable for temporal or categorical axes. ' +
        'When left empty, the bounds are dynamically defined based on the min/max of the data. ' +
        "Note that this feature will only expand the axis range. It won't " +
        "narrow the data's extent.",
    ),
    visibility: ({ controls }: ControlPanelsContainerProps) =>
      Boolean(controls?.truncateXAxis?.value),
  },
};

export const minorTicks: ControlSetItem = {
  name: 'minorTicks',
  config: {
    type: 'CheckboxControl',
    label: t('Minor ticks'),
    default: false,
    renderTrigger: true,
    description: t('Show minor ticks on axes.'),
  },
};

export const axisTicks: ControlSetItem = {
  name: 'axisTicks',
  config: {
    type: 'CheckboxControl',
    label: t('Axis ticks'),
    default: true,
    renderTrigger: true,
    description: t('Show the main ticks on axes.'),
  },
};

export const gridlines: ControlSetItem = {
  name: 'gridlines',
  config: {
    type: 'CheckboxControl',
    label: t('Gridlines'),
    default: true,
    renderTrigger: true,
    description: t('Draw split lines for the main value axis ticks.'),
  },
};

export const valueAxisLabels: ControlSetItem = {
  name: 'valueAxisLabels',
  config: {
    type: 'CheckboxControl',
    label: t('Value axis labels'),
    default: true,
    renderTrigger: true,
    description: t('Show the numbers along the value axis.'),
  },
};

export const forceCategorical: ControlSetItem = {
  name: 'forceCategorical',
  config: {
    type: 'CheckboxControl',
    label: t('Force categorical'),
    default: false,
    renderTrigger: true,
    description: t('Make the x-axis categorical'),
  },
};

export const showExtraControls: CustomControlItem = {
  name: 'show_extra_controls',
  config: {
    type: 'CheckboxControl',
    label: t('Extra Controls'),
    renderTrigger: true,
    default: false,
  },
};

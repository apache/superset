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

import { isPlainObject, mergeWith } from 'lodash-es';
import type { SupersetTheme } from '@apache-superset/core/theme';

type Option = Record<string, unknown>;

// ECharts' own axis-label size, set explicitly so the label layout measures
// the size that is drawn.
const AXIS_LABEL_FONT_SIZE = 12;

const axis = (theme: SupersetTheme) => ({
  nameTextStyle: { color: theme.colorTextSecondary },
  axisLine: { lineStyle: { color: theme.colorSplit } },
  axisLabel: {
    color: theme.colorTextSecondary,
    fontSize: AXIS_LABEL_FONT_SIZE,
  },
  splitLine: { lineStyle: { color: theme.colorSplit } },
  minorSplitLine: { lineStyle: { color: theme.colorBorderSecondary } },
  breakArea: {
    itemStyle: {
      color: theme.colorBgContainer,
      borderColor: theme.colorBorder,
    },
  },
});

// Applied only when the option uses the component, so a default never adds
// an axis or calendar the author didn't ask for.
const COMPONENTS: Record<string, (theme: SupersetTheme) => Option> = {
  xAxis: axis,
  yAxis: axis,
  angleAxis: axis,
  radiusAxis: axis,
  singleAxis: axis,
  parallelAxis: axis,
  radar: theme => ({
    axisName: { color: theme.colorTextSecondary },
    axisLine: { lineStyle: { color: theme.colorSplit } },
    splitLine: { lineStyle: { color: theme.colorSplit } },
  }),
  calendar: theme => ({
    itemStyle: {
      color: theme.colorBgContainer,
      borderColor: theme.colorBorderSecondary,
    },
    splitLine: { lineStyle: { color: theme.colorBorder } },
    dayLabel: { color: theme.colorTextSecondary },
    monthLabel: { color: theme.colorTextSecondary },
    yearLabel: { color: theme.colorTextSecondary },
  }),
  visualMap: theme => ({ textStyle: { color: theme.colorTextSecondary } }),
};

const items = (value: unknown): Option[] =>
  (Array.isArray(value) ? value : [value]).filter(isPlainObject) as Option[];

/**
 * A cartesian grid as tight as Superset's own ECharts charts, with axis
 * labels kept inside it and flush with the card's title on the left. Room is
 * left for a legend or a slider zoom where the option has one. Axis names
 * are not contained, so a long name never shrinks the plot; the label
 * layout pass makes an overflowing name yield instead.
 */
const grid = (option: Option, theme: SupersetTheme): Option => {
  const edge = theme.sizeUnit * 5;
  // The defaults always add a legend, so one is drawn even when the option
  // names none.
  const legends = (
    option.legend === undefined ? [{}] : items(option.legend)
  ).filter(legend => legend.show !== false);
  // ECharts 6 puts an unplaced legend at the bottom, and the chrome's
  // "bottom" position sets `top: 'bottom'` rather than `bottom`.
  const atBottom = (legend: Option) =>
    legend.bottom !== undefined ||
    legend.top === undefined ||
    legend.top === 'bottom';
  const legendAt = (side: 'top' | 'bottom') =>
    legends.some(legend => (side === 'top') !== atBottom(legend));
  const slider = items(option.dataZoom).some(zoom => zoom.type === 'slider');
  return {
    top: legendAt('top') ? edge * 2 : edge,
    right: edge,
    bottom: slider || legendAt('bottom') ? edge * 3 : edge,
    left: 0,
    outerBoundsMode: 'same',
    outerBoundsContain: 'axisLabel',
  };
};

// Arrays in a later source replace earlier ones; an object merged onto an
// array applies to each item, as for Superset's own ECharts charts.
const merge = (...sources: unknown[]): Option => {
  const customizer = (target: unknown, source: unknown): unknown => {
    if (Array.isArray(source)) return source;
    if (Array.isArray(target) && isPlainObject(source)) {
      return target.map(item =>
        isPlainObject(item) ? mergeWith({}, item, source, customizer) : item,
      );
    }
    return undefined;
  };
  return mergeWith({}, ...sources, customizer);
};

// Label positions outside a series' shapes, where ECharts' fixed dark grey
// would sit on the page background instead of on the shape.
const OUTSIDE_POSITIONS = new Set([
  'top',
  'bottom',
  'left',
  'right',
  'outside',
]);

/**
 * Series labels outlined in the background color (ECharts' white outline
 * ghosts light text in dark mode) and, when outside the shapes, in the theme's
 * text color. A series' own label settings win.
 */
function themedSeries(item: unknown, theme: SupersetTheme): unknown {
  if (!isPlainObject(item)) return item;
  const series = item as Option;
  const label = isPlainObject(series.label) ? (series.label as Option) : {};
  const position =
    label.position ?? (series.type === 'pie' ? 'outside' : undefined);
  const outside =
    typeof position === 'string' && OUTSIDE_POSITIONS.has(position);
  const defaults = {
    label: {
      textBorderColor: theme.colorBgContainer,
      ...(outside ? { color: theme.colorText } : {}),
    },
  };
  return merge(defaults, series);
}

type LegendSide = 'top' | 'bottom' | 'left' | 'right';

/** The side of the chart the (first) legend sits on, if one is shown. */
function legendSide(legend: unknown): LegendSide | undefined {
  const first = Array.isArray(legend) ? legend[0] : legend;
  if (!isPlainObject(first)) return undefined;
  const { show, orient, top, left, right } = first as Option;
  if (show === false) return undefined;
  if (orient === 'vertical' || top === 'middle') {
    return left === 'right' || (left === undefined && right !== undefined)
      ? 'right'
      : 'left';
  }
  // ECharts places a horizontal legend at the bottom unless `top` is set.
  return top === undefined || top === 'bottom' ? 'bottom' : 'top';
}

// ECharts centers a pie in the whole chart, so its outside labels can run
// under a legend. Moved away from the legend instead.
const PIE_CENTER: Record<LegendSide, string[]> = {
  top: ['50%', '56%'],
  bottom: ['50%', '44%'],
  left: ['58%', '50%'],
  right: ['42%', '50%'],
};

function pieLayout(item: unknown, side: LegendSide | undefined): unknown {
  if (
    !isPlainObject(item) ||
    (item as Option).type !== 'pie' ||
    (item as Option).center !== undefined ||
    (item as Option).radius !== undefined
  ) {
    return item;
  }
  return side ? { ...(item as Option), center: PIE_CENTER[side] } : item;
}

const withColor = (item: Option, color: string | undefined): Option => {
  if (!color) return item;
  const itemStyle = isPlainObject(item.itemStyle)
    ? (item.itemStyle as Option)
    : {};
  return itemStyle.color === undefined
    ? { ...item, itemStyle: { ...itemStyle, color } }
    : item;
};

/**
 * The canvas's fixed label colors applied to series and named data items
 * that set no color of their own.
 */
export function withLabelColors(
  option: Option,
  labelColors: Record<string, string>,
): Option {
  if (!Object.keys(labelColors).length) return option;
  const colorSeries = (series: unknown): unknown => {
    if (!isPlainObject(series)) return series;
    const item = series as Option;
    const named = withColor(
      item,
      typeof item.name === 'string' ? labelColors[item.name] : undefined,
    );
    if (!Array.isArray(named.data)) return named;
    return {
      ...named,
      data: named.data.map(datum =>
        isPlainObject(datum) && typeof (datum as Option).name === 'string'
          ? withColor(
              datum as Option,
              labelColors[(datum as Option).name as string],
            )
          : datum,
      ),
    };
  };
  const { series } = option;
  return {
    ...option,
    series: Array.isArray(series)
      ? series.map(colorSeries)
      : colorSeries(series),
  };
}

/**
 * ECharts steps wrapped axis-label lines by the font size when no line
 * height is set. Making that explicit per axis, from the axis' own size,
 * keeps drawn and measured lines equal, including for an authored size.
 */
function withLabelLineHeight(axes: unknown): unknown {
  const apply = (item: unknown): unknown => {
    if (!isPlainObject(item)) return item;
    const axisItem = item as Option;
    const label = isPlainObject(axisItem.axisLabel)
      ? (axisItem.axisLabel as Option)
      : {};
    if (label.lineHeight !== undefined || typeof label.fontSize !== 'number')
      return item;
    return {
      ...axisItem,
      axisLabel: { ...label, lineHeight: label.fontSize },
    };
  };
  return Array.isArray(axes) ? axes.map(apply) : apply(axes);
}

// Value axes keep ECharts' tick count however short the plot, so a chart a
// few rows tall would draw its labels on top of each other. As in Superset's
// own charts, labels that would overlap are left out instead.
const VALUE_AXIS_TYPES = new Set(['value', 'log']);

function withValueLabelOverlap(axes: unknown, defaultType: string): unknown {
  const apply = (item: unknown): unknown => {
    if (!isPlainObject(item)) return item;
    const axisItem = item as Option;
    if (!VALUE_AXIS_TYPES.has(String(axisItem.type ?? defaultType)))
      return item;
    const label = isPlainObject(axisItem.axisLabel)
      ? (axisItem.axisLabel as Option)
      : {};
    if (label.hideOverlap !== undefined) return item;
    return { ...axisItem, axisLabel: { ...label, hideOverlap: true } };
  };
  return Array.isArray(axes) ? axes.map(apply) : apply(axes);
}

/**
 * An ECharts option styled by the Superset theme: text, tooltips, legends and
 * the coordinate systems the option uses follow the theme (dark mode
 * included), the canvas's color scheme is the default palette, and the
 * theme's ECharts overrides apply last. Anything the option sets itself wins
 * over the defaults.
 */
export function themedOption(
  option: Option,
  theme: SupersetTheme,
  palette: string[],
): Option {
  const defaults: Option = {
    ...(palette.length > 0 ? { color: palette } : {}),
    backgroundColor: 'transparent',
    textStyle: { color: theme.colorText, fontFamily: theme.fontFamily },
    title: {
      textStyle: { color: theme.colorText },
      subtextStyle: { color: theme.colorTextSecondary },
    },
    legend: {
      type: 'scroll',
      textStyle: { color: theme.colorTextSecondary },
      pageTextStyle: { color: theme.colorTextSecondary },
      pageIconColor: theme.colorTextSecondary,
      pageIconInactiveColor: theme.colorTextDisabled,
      inactiveColor: theme.colorTextDisabled,
    },
    tooltip: {
      backgroundColor: theme.colorBgElevated,
      borderColor: theme.colorBorderSecondary,
      textStyle: { color: theme.colorText },
    },
    axisPointer: {
      lineStyle: { color: theme.colorPrimary },
      label: { color: theme.colorText },
    },
  };
  Object.entries(COMPONENTS).forEach(([key, style]) => {
    if (option[key] !== undefined) defaults[key] = style(theme);
  });
  const overrides = theme.echartsOptionsOverrides ?? {};
  if (option.xAxis !== undefined || option.yAxis !== undefined) {
    // Laid out around the legend as drawn, which the theme can place.
    defaults.grid = grid(merge(option, overrides), theme);
  }
  const themed = merge(defaults, option, overrides);
  (['xAxis', 'yAxis'] as const).forEach(key => {
    if (themed[key] !== undefined)
      themed[key] = withValueLabelOverlap(
        withLabelLineHeight(themed[key]),
        key === 'xAxis' ? 'category' : 'value',
      );
  });
  const { series } = themed;
  const side = legendSide(themed.legend);
  const style = (item: unknown) => pieLayout(themedSeries(item, theme), side);
  if (Array.isArray(series)) {
    themed.series = series.map(style);
  } else if (isPlainObject(series)) {
    themed.series = style(series);
  }
  return themed;
}

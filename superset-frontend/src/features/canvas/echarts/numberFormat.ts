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

/**
 * @fileoverview Superset's default number format for the numbers an ECharts
 * option would otherwise print raw (`3919615.659999997`): series labels,
 * tooltips and value-axis labels. A JSON option cannot carry the formatter
 * functions this takes, so they are added here, at render time. A formatter
 * the option sets itself wins, except that an ECharts template string's
 * `{c}` (or an axis template's `{value}`) only places the value, so it gets
 * the default format too.
 */
import { isPlainObject } from 'lodash-es';
import { getNumberFormatter, NumberFormats } from '@superset-ui/core';
import {
  exactFormat,
  metricFormat,
  valueFormatter,
  type ValueFormatter,
} from '../valueFormat';
import type { FieldMetadata } from './chartData';
import { axisFieldFormat } from './fieldFormats';

type Option = Record<string, unknown>;
type Params = Record<string, unknown>;

/** A number in Superset's default format; anything else as text. */
export function formatNumberValue(
  value: unknown,
  format?: ValueFormatter,
): string {
  if (typeof value === 'number') {
    return Number.isFinite(value)
      ? (format ?? getNumberFormatter())(value)
      : '-';
  }
  if (value === null || value === undefined || value === '') return '-';
  return String(value);
}

const formatValue = (value: unknown): unknown =>
  Array.isArray(value)
    ? value.map(item =>
        typeof item === 'number' ? formatNumberValue(item) : item,
      )
    : typeof value === 'number'
      ? formatNumberValue(value)
      : value;

const tooltipValue = (value: unknown): string | string[] =>
  Array.isArray(value)
    ? value.map(item => formatNumberValue(item))
    : formatNumberValue(value);

// ECharts' `{a}`..`{e}` name the params' `$vars` in order; `{c1}` reads the
// second item of an axis tooltip.
const TEMPLATE_ALIASES = 'abcde';
const TEMPLATE_VAR = /\{([a-e])(\d*)\}/g;
const DEFAULT_VARS = ['seriesName', 'name', 'value'];
const VALUE_PLACEHOLDER = /\{c\d*\}/;

/**
 * An ECharts template string as the function ECharts would otherwise run it
 * as, with the values formatted. Templates reading a dimension (`{@name}`)
 * are left alone: only ECharts can resolve those. Tooltips are rich text
 * (see `resolveOption`), so nothing is HTML-escaped.
 */
function valueTemplate(
  template: unknown,
): ((params: unknown) => string) | undefined {
  if (
    typeof template !== 'string' ||
    !VALUE_PLACEHOLDER.test(template) ||
    template.includes('{@')
  ) {
    return undefined;
  }
  const source: string = template;
  return (params: unknown) => {
    const list = (Array.isArray(params) ? params : [params]).filter(
      isPlainObject,
    ) as Params[];
    if (list.length === 0) return '';
    const vars = Array.isArray(list[0].$vars)
      ? (list[0].$vars as string[])
      : DEFAULT_VARS;
    return source.replace(
      TEMPLATE_VAR,
      (match, alias: string, index: string) => {
        const name = vars[TEMPLATE_ALIASES.indexOf(alias)];
        const item = list[index === '' ? 0 : Number(index)];
        if (!name || !item) return match;
        const raw = item[name];
        const value = name === 'value' ? formatValue(raw) : raw;
        return value === null || value === undefined ? '' : String(value);
      },
    );
  };
}

// Types whose label, unset, shows the data value; others (pie, treemap...)
// show the name.
const VALUE_LABEL_TYPES = new Set([
  'bar',
  'line',
  'scatter',
  'effectScatter',
  'pictorialBar',
]);

const isScalarDatum = (datum: unknown): boolean =>
  datum === null ||
  datum === undefined ||
  datum === '-' ||
  typeof datum === 'number' ||
  (isPlainObject(datum) &&
    ((datum as Params).value === undefined ||
      (datum as Params).value === null ||
      typeof (datum as Params).value === 'number'));

// Only one number per item, so the label's value is that number. Array items
// and datasets label one of several dimensions, chosen by ECharts.
const labelsScalarValues = (series: Option): boolean =>
  typeof series.type === 'string' &&
  VALUE_LABEL_TYPES.has(series.type) &&
  series.encode === undefined &&
  Array.isArray(series.data) &&
  series.data.every(isScalarDatum);

const labelDefault = (params: unknown): string =>
  formatNumberValue(isPlainObject(params) ? (params as Params).value : params);

function withLabelFormat(
  label: unknown,
  valueLabel: boolean,
  format?: ValueFormatter,
): unknown {
  if (label !== undefined && !isPlainObject(label)) return label;
  const record = (label ?? {}) as Option;
  if (record.formatter === undefined) {
    return valueLabel
      ? {
          ...record,
          formatter: format
            ? (params: unknown) =>
                formatNumberValue(
                  isPlainObject(params) ? (params as Params).value : params,
                  format,
                )
            : labelDefault,
        }
      : label;
  }
  const formatter = valueTemplate(record.formatter);
  return formatter ? { ...record, formatter } : label;
}

function withTooltipFormat(
  tooltip: unknown,
  templates: boolean,
  values: boolean,
): unknown {
  if (!isPlainObject(tooltip)) return tooltip;
  const record = tooltip as Option;
  if (record.formatter === undefined) {
    return values && record.valueFormatter === undefined
      ? { ...record, valueFormatter: tooltipValue }
      : tooltip;
  }
  const formatter = templates ? valueTemplate(record.formatter) : undefined;
  return formatter ? { ...record, formatter } : tooltip;
}

function withSeriesFormat(
  item: unknown,
  templates: boolean,
  field?: FieldMetadata,
  inheritTooltip = true,
): unknown {
  if (!isPlainObject(item)) return item;
  const series = item as Option;
  const next: Option = { ...series };
  const format = field
    ? valueFormatter(field, NumberFormats.SMART_NUMBER)
    : undefined;
  const label = withLabelFormat(
    series.label,
    labelsScalarValues(series),
    format,
  );
  if (label !== undefined) next.label = label;
  if (isPlainObject(series.upperLabel)) {
    next.upperLabel = withLabelFormat(series.upperLabel, false);
  }
  if (isPlainObject(series.emphasis)) {
    const emphasis = series.emphasis as Option;
    if (isPlainObject(emphasis.label)) {
      next.emphasis = {
        ...emphasis,
        label: withLabelFormat(emphasis.label, false),
      };
    }
  }
  // A series' tooltip settings layer over the root's, which already carries
  // the default `valueFormatter`; only its own template needs formatting.
  if (isPlainObject(series.tooltip)) {
    const tooltip = series.tooltip as Option;
    const formatter = templates ? valueTemplate(tooltip.formatter) : undefined;
    if (formatter) next.tooltip = { ...tooltip, formatter };
  }
  if (
    format &&
    inheritTooltip &&
    series.tooltip !== false &&
    (!isPlainObject(series.tooltip) ||
      ((series.tooltip as Option).formatter === undefined &&
        (series.tooltip as Option).valueFormatter === undefined))
  ) {
    next.tooltip = {
      ...(series.tooltip as Option | undefined),
      valueFormatter: (value: unknown) => formatNumberValue(value, format),
    };
  }
  return next;
}

const axisLabelDefault = (value: unknown): string => formatNumberValue(value);

// The default format keeps three significant digits, so on an axis that need
// not start at zero (`scale`, or a `min`) neighbouring ticks can read the same:
// years 2016 and 2018 both as `2.02k`. Such an axis keeps every digit, grouped.
const axisLabelFull = (value: unknown): string =>
  typeof value === 'number' && Number.isFinite(value)
    ? getNumberFormatter(',')(value)
    : formatNumberValue(value);

const isOffsetAxis = (axis: Option): boolean =>
  axis.scale === true || (axis.min !== undefined && axis.min !== 0);

function withAxisFormat(
  axis: unknown,
  defaultType: string,
  field?: FieldMetadata,
): unknown {
  if (!isPlainObject(axis)) return axis;
  const record = axis as Option;
  const type = record.type ?? defaultType;
  if (type !== 'value' && type !== 'log') return axis;
  const axisLabel = isPlainObject(record.axisLabel)
    ? (record.axisLabel as Option)
    : {};
  const { formatter } = axisLabel;
  const format = isOffsetAxis(record) ? axisLabelFull : axisLabelDefault;
  // An offset axis keeps the saved currency and units but never compacts,
  // which would print neighbouring ticks alike.
  const inherited = field
    ? valueFormatter(
        field,
        isOffsetAxis(record) ? ',' : NumberFormats.SMART_NUMBER,
        isOffsetAxis(record)
          ? exactFormat(metricFormat(field)?.d3format)
          : undefined,
      )
    : undefined;
  if (formatter === undefined) {
    return {
      ...record,
      axisLabel: {
        ...axisLabel,
        formatter: inherited
          ? (value: unknown) => formatNumberValue(value, inherited)
          : format,
      },
    };
  }
  if (typeof formatter === 'string' && formatter.includes('{value}')) {
    return {
      ...record,
      axisLabel: {
        ...axisLabel,
        formatter: (value: unknown) =>
          formatter.replace(/\{value\}/g, format(value)),
      },
    };
  }
  return axis;
}

const mapOneOrMany = (
  value: unknown,
  apply: (item: unknown, index: number) => unknown,
): unknown => (Array.isArray(value) ? value.map(apply) : apply(value, 0));

const hasTimeAxis = (option: Option): boolean =>
  ['xAxis', 'yAxis', 'singleAxis', 'angleAxis', 'radiusAxis'].some(key => {
    const axes = option[key];
    return (Array.isArray(axes) ? axes : [axes]).some(
      axis => isPlainObject(axis) && (axis as Option).type === 'time',
    );
  });

const TYPED_DIMENSIONS = new Set(['time', 'ordinal']);

const seriesDimensions = (option: Option, series: Option): unknown[] => {
  if (Array.isArray(series.dimensions)) return series.dimensions;
  const datasets = Array.isArray(option.dataset)
    ? option.dataset
    : [option.dataset];
  const dataset = datasets[Number(series.datasetIndex ?? 0)];
  return isPlainObject(dataset) && Array.isArray((dataset as Option).dimensions)
    ? ((dataset as Option).dimensions as unknown[])
    : [];
};

// A tooltip's valueFormatter gets every value it shows, dates and categories
// included, without their dimension's type, so it would format a timestamp
// or a year as a number. Those are only shown when `encode.tooltip` names a
// time or ordinal dimension.
const tooltipShowsTypedValues = (option: Option): boolean =>
  (Array.isArray(option.series) ? option.series : [option.series]).some(
    item => {
      if (!isPlainObject(item)) return false;
      const series = item as Option;
      const encode = series.encode as Option | undefined;
      const shown = encode?.tooltip;
      if (shown === undefined) return false;
      const typed = new Set<unknown>();
      seriesDimensions(option, series).forEach((dimension, index) => {
        if (
          isPlainObject(dimension) &&
          TYPED_DIMENSIONS.has((dimension as Option).type as string)
        ) {
          typed.add((dimension as Option).name);
          typed.add(index);
        }
      });
      return (Array.isArray(shown) ? shown : [shown]).some(dimension =>
        typed.has(dimension),
      );
    },
  );

/**
 * `option` with Superset's default number format on every series label,
 * tooltip and value-axis label that has no formatter of its own.
 */
export function withNumberFormats(
  option: Option,
  fields: (FieldMetadata | undefined)[] = [],
): Option {
  // On a time axis ECharts fills a tooltip template's date tokens before
  // its `{c}`; a function standing in for the template can't.
  const tooltipTemplates = !hasTimeAxis(option);
  const tooltipValues = !tooltipShowsTypedValues(option);
  const next: Option = { ...option };
  if (option.tooltip !== undefined) {
    next.tooltip = mapOneOrMany(option.tooltip, tooltip =>
      withTooltipFormat(tooltip, tooltipTemplates, tooltipValues),
    );
  }
  if (option.series !== undefined) {
    const roots = Array.isArray(option.tooltip)
      ? option.tooltip
      : [option.tooltip];
    const inheritTooltip = !roots.some(
      tooltip =>
        isPlainObject(tooltip) &&
        ((tooltip as Option).formatter !== undefined ||
          (tooltip as Option).valueFormatter !== undefined),
    );
    next.series = mapOneOrMany(option.series, (series, index) =>
      withSeriesFormat(series, tooltipTemplates, fields[index], inheritTooltip),
    );
  }
  if (option.xAxis !== undefined) {
    next.xAxis = mapOneOrMany(option.xAxis, (axis, index) =>
      withAxisFormat(
        axis,
        'category',
        axisFieldFormat(option, fields, 'xAxis', index),
      ),
    );
  }
  if (option.yAxis !== undefined) {
    next.yAxis = mapOneOrMany(option.yAxis, (axis, index) =>
      withAxisFormat(
        axis,
        'value',
        axisFieldFormat(option, fields, 'yAxis', index),
      ),
    );
  }
  return next;
}

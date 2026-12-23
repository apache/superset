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

import { isPlainObject } from 'lodash-es';
import type { EChartsType } from 'echarts';
import { NULL_STRING } from 'src/utils/common';

type Option = Record<string, unknown>;
type AxisDimension = 'xAxis' | 'yAxis';
export type MeasureLabel = (text: string, font: string) => number;

// Small nominal comparisons benefit from all ticks; dense/time axes keep
// ECharts' automatic thinning. This is a ceiling, not a guarantee of fit.
const MAX_CATEGORIES = 12;
// ECharts' axis-label font size when the label sets none.
const DEFAULT_FONT_SIZE = 12;
// Clear space kept between neighbouring labels along the axis.
const LABEL_GAP = 6;
// Most of the chart an x axis' labels may take vertically, in px and as a
// share of the chart height; y-axis labels likewise take width.
const MAX_X_LABEL_HEIGHT = 120;
const X_LABEL_HEIGHT_SHARE = 0.3;
const MAX_Y_LABEL_WIDTH = 200;
const Y_LABEL_WIDTH_SHARE = 0.35;
// zrender truncates at a width less 1px and sums per-character widths,
// which can exceed a whole-string (kerned) measurement; keep that margin.
const WIDTH_SLACK = 2;
const WIDTH_SLACK_SHARE = 1.05;
// The second pass sees the room ECharts reserved for the first pass' labels.
const LAYOUT_PASSES = 2;
// zrender's `overflow: 'break'` keeps runs of these letters whole and breaks
// anywhere else, CJK included (`isAlphabeticLetter`/`isWordBreakChar` in
// zrender's parseText).
const ALPHABETIC = /[\u0020-\u024F\u0370-\u10FF\u1200-\u13FF\u1E00-\u206F]/u;
const BREAK_CHARACTERS = new Set(',&?/;]');
// ECharts' gap between an axis and its name when the axis sets none.
const DEFAULT_NAME_GAP = 15;
// Room ECharts leaves between the tick-label box and a name centred below it.
const NAME_MARGIN = 8;
// Name settings that make the author's placement authoritative. A
// `nameLocation` of 'end', ECharts' default, is not a placement choice.
const NAME_POLICY_KEYS = ['nameGap', 'nameRotate', 'nameTruncate'];
const NAME_STYLE_POLICY_KEYS = [
  'align',
  'verticalAlign',
  'width',
  'overflow',
  'padding',
];
const MONTH_NAME =
  /^(jan(uary)?|feb(ruary)?|mar(ch)?|apr(il)?|may|jun(e)?|jul(y)?|aug(ust)?|sep(tember)?|oct(ober)?|nov(ember)?|dec(ember)?)$/i;
// ISO dates and bucket labels from formatTemporal, not arbitrary browser dates.
const TEMPORAL_LABEL =
  /^\d{4}(?: Q[1-4]|-(?:0[1-9]|1[0-2])(?:-(?:0[1-9]|[12]\d|3[01])(?:[T ](?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?)?)?$/;
const LABEL_POLICY_KEYS = new Set([
  'interval',
  'rotate',
  'width',
  'height',
  'overflow',
  'hideOverlap',
  'inside',
  'show',
  'rich',
  'align',
  'verticalAlign',
  'padding',
  'showMinLabel',
  'showMaxLabel',
]);
const AXES: AxisDimension[] = ['xAxis', 'yAxis'];
const record = (value: unknown): Option =>
  isPlainObject(value) ? (value as Option) : {};
const axes = (value: unknown): Option[] =>
  (Array.isArray(value) ? value : [value]).map(record);
/** Whether the axis itself asks for its label and name tooltip. */
const ownTooltip = (axis: Option): boolean =>
  record(axis.tooltip).show === true;

interface LayoutContext {
  width: number;
  height: number;
  bands: Partial<Record<AxisDimension, number[]>>;
  measure: MeasureLabel;
  unmanagedAxes?: Partial<Record<AxisDimension, boolean[]>>;
}

/**
 * Category axes with a null category named `<NULL>`, as Superset's own charts
 * name it, where ECharts would draw the word "null". Only the names change:
 * series values stay matched to them by index. Returns `option` itself when
 * no category axis has a null category.
 */
export function withNullCategoryNames(option: Option): Option {
  let next = option;
  for (const dimension of AXES) {
    const value = option[dimension];
    if (value === undefined) continue;
    let changed = false;
    const updated = (Array.isArray(value) ? value : [value]).map(item => {
      const axis = record(item);
      const { data } = axis;
      if (
        (axis.type ?? (dimension === 'xAxis' ? 'category' : 'value')) !==
          'category' ||
        !Array.isArray(data) ||
        !data.some(name => name === null || name === undefined)
      )
        return item;
      changed = true;
      return { ...axis, data: data.map(name => name ?? NULL_STRING) };
    });
    if (changed)
      next = {
        ...next,
        [dimension]: Array.isArray(value) ? updated : updated[0],
      };
  }
  return next;
}

/**
 * Exclude temporal bindings and saved chrome rotations. Zero is the unset
 * value (chrome.ts only applies a truthy rotation), so only a non-zero
 * rotation counts as an author choice.
 */
export function unmanagedCategoryAxes(
  option: Option,
  columns: ReadonlySet<string>,
  chrome: Option = {},
) {
  return Object.fromEntries(
    AXES.map(dimension => [
      dimension,
      axes(option[dimension]).map((axis, index) => {
        const { alias } = record(record(axis.data).$bind);
        return (
          (index === 0 && Boolean(chrome[`${dimension}Rotate`])) ||
          (typeof alias === 'string' && columns.has(alias))
        );
      }),
    ]),
  );
}

interface BreakUnit {
  text: string;
  spaced: boolean;
}

/**
 * The pieces `overflow: 'break'` keeps on one line: whitespace-separated
 * words, further split after break characters and around letters zrender
 * may break between, such as CJK. Extra whitespace adds no pieces.
 */
function breakUnits(text: string): BreakUnit[] {
  return text
    .split(/\s+/u)
    .filter(Boolean)
    .flatMap(word => {
      const pieces: string[] = [];
      let piece = '';
      for (const character of word) {
        piece += character;
        if (!ALPHABETIC.test(character) || BREAK_CHARACTERS.has(character)) {
          pieces.push(piece);
          piece = '';
        }
      }
      if (piece) pieces.push(piece);
      return pieces.map((value, index) => ({
        text: value,
        spaced: index === pieces.length - 1,
      }));
    });
}

/** Conservative greedy packing: counts the space after words and explicit line breaks. */
function wrappedLines(
  text: string,
  width: number,
  font: string,
  measure: MeasureLabel,
): number {
  return text.split('\n').reduce((total, paragraph) => {
    let lines = 1;
    let used = 0;
    for (const unit of breakUnits(paragraph)) {
      const length = measure(unit.spaced ? `${unit.text} ` : unit.text, font);
      if (used && used + length > width) {
        lines += 1;
        used = 0;
      }
      used += length;
    }
    return total + lines;
  }, 0);
}

/**
 * The font ECharts draws an axis label with: the axis default size (12px)
 * unless the label sets one, since the root `textStyle` size never reaches
 * axis labels, while style, weight and family fall back to the root style.
 */
function labelFont(label: Option, root: Option): { css: string; size: number } {
  const size =
    typeof label.fontSize === 'number' ? label.fontSize : DEFAULT_FONT_SIZE;
  const pick = (key: string, fallback: string) =>
    label[key] ?? root[key] ?? fallback;
  return {
    size,
    css: `${pick('fontStyle', 'normal')} ${pick('fontWeight', 'normal')} ${size}px ${pick('fontFamily', 'sans-serif')}`,
  };
}

/** Axis-only presentation patches; values, order, grids and formatters stay intact. */
export function categoryLabelPatch(
  option: Option,
  context: LayoutContext,
): Option {
  const { width, height, bands, measure, unmanagedAxes } = context;
  const patch: Option = {};
  if (
    !(width > 0 && height > 0) ||
    option.baseOption ||
    option.media ||
    option.timeline
  )
    return patch;
  for (const dimension of AXES) {
    let changed = false;
    const updates = axes(option[dimension]).map((axis, index) => {
      const label = record(axis.axisLabel);
      const { data } = axis;
      if (
        (axis.type ?? (dimension === 'xAxis' ? 'category' : 'value')) !==
          'category' ||
        unmanagedAxes?.[dimension]?.[index] ||
        axis.show === false ||
        !Array.isArray(data) ||
        data.length < 2 ||
        data.length > MAX_CATEGORIES ||
        !data.every(
          value =>
            typeof value === 'string' &&
            value.length > 0 &&
            !TEMPORAL_LABEL.test(value) &&
            !MONTH_NAME.test(value),
        ) ||
        Object.keys(label).some(key => LABEL_POLICY_KEYS.has(key)) ||
        (label.formatter !== undefined &&
          (typeof label.formatter !== 'string' ||
            !label.formatter.includes('{value}')))
      )
        return {};
      const band = bands[dimension]?.[index];
      if (!band || !Number.isFinite(band) || band <= 0) return {};
      const font = labelFont(label, record(option.textStyle));
      const { size } = font;
      // ECharts steps wrapped lines by the font size when no line height is set.
      const lineHeight =
        typeof label.lineHeight === 'number' ? label.lineHeight : size;
      const text = data.map(value =>
        typeof label.formatter === 'string'
          ? label.formatter.replaceAll('{value}', value)
          : value,
      );
      const lengths = text.map(value => measure(value, font.css));
      const words = text
        .flatMap(breakUnits)
        .map(unit => measure(unit.text, font.css));
      // Whitespace-only labels leave nothing to measure.
      if (
        !words.length ||
        ![...lengths, ...words, lineHeight].every(
          value => Number.isFinite(value) && value > 0,
        )
      )
        return {};
      const longestWord = Math.max(...words);
      const vertical = dimension === 'xAxis';
      const budget = Math.floor(
        vertical
          ? Math.min(MAX_X_LABEL_HEIGHT, height * X_LABEL_HEIGHT_SHARE)
          : Math.min(MAX_Y_LABEL_WIDTH, width * Y_LABEL_WIDTH_SHARE),
      );
      const available = Math.max(1, Math.floor(band - LABEL_GAP));
      // A label width reserves its whole box, so a budget wider than the
      // longest label would take plot space for nothing.
      const across = Math.min(
        budget,
        Math.ceil(Math.max(...lengths) * WIDTH_SLACK_SHARE) + WIDTH_SLACK,
      );
      let rotate = 0;
      let labelWidth = vertical ? available : across;
      let overflow = 'break';
      let interval: number | 'auto' = 0;
      if (
        vertical &&
        (longestWord > available ||
          text.some(
            value =>
              wrappedLines(value, available, font.css, measure) * lineHeight >
              budget,
          ))
      ) {
        // Rotation is a fallback for words that wrapping would split apart.
        rotate = lineHeight * Math.SQRT2 <= available ? 45 : 90;
        labelWidth = across;
        overflow = 'truncate';
      } else if (
        !vertical &&
        (longestWord > budget ||
          text.some(
            value =>
              wrappedLines(value, budget, font.css, measure) * lineHeight >
              available,
          ))
      ) {
        overflow = 'truncate';
      }
      // Too little room for even one line: thin ticks at 0° rather than mix
      // in the width chosen for wrapping or rotation above. The width stays
      // the longest label's, so ECharts thins to whole labels instead of
      // cutting every label to the band.
      if (lineHeight > available || budget < lineHeight) {
        interval = 'auto';
        rotate = 0;
        labelWidth = across;
        overflow = 'truncate';
      }
      changed = true;
      // Emit every owned key on every pass: omitted keys survive setOption's
      // merge and would leave narrow-card rotation active after growing.
      return {
        ...(typeof axis.id === 'string' ? { id: axis.id } : {}),
        axisLabel: { interval, rotate, width: labelWidth, overflow },
        // ECharts keeps axis labels silent unless the axis triggers events,
        // and shows their full-text tooltip only with an axis-level tooltip.
        triggerEvent: overflow === 'truncate' || axis.triggerEvent === true,
        tooltip: { show: overflow === 'truncate' || ownTooltip(axis) },
      };
    });
    if (changed)
      patch[dimension] = Array.isArray(option[dimension])
        ? updates
        : updates[0];
  }
  return patch;
}

/**
 * ECharts' values for the keys a patch owns. Eligible axes author none of
 * the label or name keys, so their defaults are the values to restore.
 */
const resetValues = (axis: Option, owned: string): unknown =>
  ({
    axisLabel: { interval: 'auto', rotate: 0, width: null, overflow: 'none' },
    triggerEvent: axis.triggerEvent === true,
    tooltip: { show: ownTooltip(axis) },
    nameLocation: 'end',
    nameGap: DEFAULT_NAME_GAP,
    nameTruncate: { maxWidth: null },
    nameTextStyle: { align: null },
  })[owned];

/**
 * The next patch plus reset values for every key an earlier patch applied
 * to an axis that this patch leaves alone. setOption merges, so a key that
 * is merely omitted would otherwise stay applied.
 */
function withResets(option: Option, previous: Option, next: Option): Option {
  const result: Option = { ...next };
  for (const dimension of AXES) {
    const source = axes(option[dimension]);
    const before = axes(previous[dimension]);
    const after = axes(next[dimension]);
    let changed = false;
    const merged = source.map((axis, index) => {
      const update = { ...after[index] };
      for (const owned of Object.keys(before[index] ?? {})) {
        if (owned === 'id' || owned in update) continue;
        update[owned] = resetValues(axis, owned);
        if (typeof axis.id === 'string') update.id = axis.id;
        changed = true;
      }
      return update;
    });
    if (changed)
      result[dimension] = Array.isArray(option[dimension]) ? merged : merged[0];
  }
  return result;
}

interface PlotRect {
  left: number;
  right: number;
  top: number;
  bottom: number;
}

interface NameContext {
  width: number;
  height: number;
  /** The drawn plot area of each grid, by grid index. */
  plots: (PlotRect | undefined)[];
  measure: MeasureLabel;
}

/**
 * Names at ECharts' default end location yield when they don't fit there,
 * rather than shrinking the plot: an x-axis name beside the axis end moves
 * to the middle, below the tick labels, and a y-axis name over the axis
 * turns toward the plot and closes its gap to the chart top. Both truncate,
 * keeping the full name in a tooltip, when even that is too long. Other
 * authored placements are left as drawn.
 */
export function axisNamePatch(option: Option, context: NameContext): Option {
  const { width, height, plots, measure } = context;
  const patch: Option = {};
  if (
    !(width > 0 && height > 0) ||
    option.baseOption ||
    option.media ||
    option.timeline
  )
    return patch;
  const root = record(option.textStyle);
  const grids = axes(option.grid);
  for (const dimension of AXES) {
    let changed = false;
    const horizontal = dimension === 'xAxis';
    const updates = axes(option[dimension]).map((axis, index) => {
      const { name } = axis;
      const style = record(axis.nameTextStyle);
      const gridIndex = typeof axis.gridIndex === 'number' ? axis.gridIndex : 0;
      const plot = plots[gridIndex];
      const position =
        axis.position ??
        (horizontal
          ? index === 0
            ? 'bottom'
            : 'top'
          : index === 0
            ? 'left'
            : 'right');
      if (
        typeof name !== 'string' ||
        !name.trim() ||
        axis.show === false ||
        !plot ||
        (axis.nameLocation !== undefined && axis.nameLocation !== 'end') ||
        NAME_POLICY_KEYS.some(key => axis[key] !== undefined) ||
        NAME_STYLE_POLICY_KEYS.some(key => style[key] !== undefined) ||
        (horizontal
          ? position !== 'bottom'
          : axis.inverse === true ||
            (position !== 'left' && position !== 'right'))
      )
        return {};
      const font = labelFont(style, root);
      const lineHeight =
        typeof style.lineHeight === 'number' ? style.lineHeight : font.size;
      const length = Math.max(
        ...name.split('\n').map(line => measure(line, font.css)),
      );
      if (!Number.isFinite(length) || length <= 0) return {};
      let update: Option;
      let maxWidth: number | null;
      if (horizontal) {
        const end = axis.inverse === true ? 'left' : 'right';
        // ECharts moves an end name past the labels of a y axis on that
        // side, so the gap beside the plot is not room it can use.
        const blocked = axes(option.yAxis).some(
          (other, otherIndex) =>
            other.show !== false &&
            (typeof other.gridIndex === 'number' ? other.gridIndex : 0) ===
              gridIndex &&
            (other.position ?? (otherIndex === 0 ? 'left' : 'right')) === end,
        );
        const room = blocked
          ? 0
          : Math.floor(
              end === 'left'
                ? plot.left - DEFAULT_NAME_GAP
                : width - plot.right - DEFAULT_NAME_GAP,
            );
        if (length <= room) return {};
        const { bottom } = grids[gridIndex] ?? {};
        const below =
          typeof bottom === 'number'
            ? bottom
            : typeof bottom === 'string' && bottom.endsWith('%')
              ? (parseFloat(bottom) / 100) * height
              : 0;
        if (below >= lineHeight + NAME_MARGIN) {
          const center = (plot.left + plot.right) / 2;
          maxWidth = Math.floor(2 * Math.min(center, width - center));
          update = { nameLocation: 'middle', nameTruncate: { maxWidth } };
        } else {
          maxWidth = Math.max(0, room);
          update = { nameTruncate: { maxWidth } };
        }
      } else {
        const offset = typeof axis.offset === 'number' ? axis.offset : 0;
        const x =
          position === 'left' ? plot.left - offset : plot.right + offset;
        const centered = length / 2 <= Math.min(x, width - x);
        const gap = Math.min(
          DEFAULT_NAME_GAP,
          Math.max(0, Math.floor(plot.top - lineHeight)),
        );
        if (centered && gap === DEFAULT_NAME_GAP) return {};
        maxWidth = centered
          ? null
          : Math.max(0, Math.floor(position === 'left' ? width - x : x));
        update = {
          nameGap: gap,
          nameTextStyle: { align: centered ? null : position },
          nameTruncate: { maxWidth },
        };
      }
      changed = true;
      return {
        ...(typeof axis.id === 'string' ? { id: axis.id } : {}),
        ...update,
        // A truncated name shows its full text on hover only when the axis
        // triggers events and has an axis-level tooltip.
        ...(maxWidth !== null && maxWidth < length
          ? { triggerEvent: true, tooltip: { show: true } }
          : {}),
      };
    });
    if (changed)
      patch[dimension] = Array.isArray(option[dimension])
        ? updates
        : updates[0];
  }
  return patch;
}

/** The plot area of a grid, found with ECharts' public containPixel. */
function plotRect(
  chart: Pick<EChartsType, 'containPixel'>,
  gridIndex: number,
  width: number,
  height: number,
): PlotRect | undefined {
  const finder = { gridIndex };
  const x = width / 2;
  const y = height / 2;
  if (!chart.containPixel(finder, [x, y])) return undefined;
  // Bisect between a point inside the plot and the chart's edge, keeping
  // the outer end so the room measured beyond the plot is never too large.
  const edge = (from: number, to: number, inside: (at: number) => boolean) => {
    let within = from;
    let beyond = to;
    while (Math.abs(beyond - within) > 0.25) {
      const middle = (within + beyond) / 2;
      if (inside(middle)) within = middle;
      else beyond = middle;
    }
    return beyond;
  };
  const row = (at: number) => chart.containPixel(finder, [at, y]);
  const column = (at: number) => chart.containPixel(finder, [x, at]);
  return {
    left: edge(x, 0, row),
    right: edge(x, width, row),
    top: edge(y, 0, column),
    bottom: edge(y, height, column),
  };
}

/** Label and name updates for the same axis, merged into one patch. */
function combine(option: Option, labels: Option, names: Option): Option {
  const result: Option = {};
  for (const dimension of AXES) {
    if (!(dimension in labels) && !(dimension in names)) continue;
    const first = axes(labels[dimension]);
    const second = axes(names[dimension]);
    const merged = axes(option[dimension]).map((_, index) => {
      const label = first[index] ?? {};
      const name = second[index] ?? {};
      const update = { ...label, ...name };
      if ('triggerEvent' in label || 'triggerEvent' in name)
        update.triggerEvent =
          label.triggerEvent === true || name.triggerEvent === true;
      if ('tooltip' in label || 'tooltip' in name)
        update.tooltip = {
          show:
            record(label.tooltip).show === true ||
            record(name.tooltip).show === true,
        };
      return update;
    });
    result[dimension] = Array.isArray(option[dimension]) ? merged : merged[0];
  }
  return result;
}

/** Read bands and plot areas from the drawn chart, including inverse axes and boundaryGap:false. */
export function updateCategoryLabels(
  chart: Pick<
    EChartsType,
    'containPixel' | 'convertToPixel' | 'getWidth' | 'getHeight' | 'setOption'
  >,
  option: Option,
  measure: MeasureLabel,
  unmanagedAxes: LayoutContext['unmanagedAxes'] = {},
  previousPatch = '',
): string {
  const width = chart.getWidth();
  const height = chart.getHeight();
  // Also rejects NaN sizes from a chart that has not been measured.
  if (!(width > 0 && height > 0)) return previousPatch;
  let previous = previousPatch;
  for (let pass = 0; pass < LAYOUT_PASSES; pass += 1) {
    const bands: LayoutContext['bands'] = {};
    for (const dimension of AXES) {
      bands[dimension] = axes(option[dimension]).map((axis, index) => {
        if (!Array.isArray(axis.data) || axis.data.length < 2) return 0;
        const finder = { [`${dimension}Index`]: index };
        const first = chart.convertToPixel(finder, 0);
        const second = chart.convertToPixel(finder, 1);
        return typeof first === 'number' && typeof second === 'number'
          ? Math.abs(second - first)
          : 0;
      });
    }
    const patch = combine(
      option,
      categoryLabelPatch(option, {
        width,
        height,
        bands,
        measure,
        unmanagedAxes,
      }),
      axisNamePatch(option, {
        width,
        height,
        plots: axes(option.grid).map((_, index) =>
          plotRect(chart, index, width, height),
        ),
        measure,
      }),
    );
    const key = JSON.stringify(patch);
    if (key === (previous || '{}')) break;
    chart.setOption(
      withResets(option, previous ? JSON.parse(previous) : {}, patch),
    );
    previous = key === '{}' ? '' : key;
  }
  return previous;
}

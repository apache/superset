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

interface LayoutContext {
  width: number;
  height: number;
  bands: Partial<Record<AxisDimension, number[]>>;
  measure: MeasureLabel;
  unmanagedAxes?: Partial<Record<AxisDimension, boolean[]>>;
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
      // in the width chosen for wrapping or rotation above.
      if (lineHeight > available || budget < lineHeight) {
        interval = 'auto';
        rotate = 0;
        labelWidth = vertical ? available : across;
        overflow = 'truncate';
      }
      changed = true;
      // Emit every owned key on every pass: omitted keys survive setOption's
      // merge and would leave narrow-card rotation active after growing.
      return {
        ...(typeof axis.id === 'string' ? { id: axis.id } : {}),
        axisLabel: { interval, rotate, width: labelWidth, overflow },
        // ECharts keeps axis labels silent, without their full-text tooltip,
        // unless the axis triggers events.
        triggerEvent: overflow === 'truncate' || axis.triggerEvent === true,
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
 * the label keys, so their defaults are the values to restore.
 */
const resetValues = (axis: Option, owned: string): unknown =>
  ({
    axisLabel: { interval: 'auto', rotate: 0, width: null, overflow: 'none' },
    triggerEvent: axis.triggerEvent === true,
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

/** Read bands from the drawn axes, including inverse axes and boundaryGap:false. */
export function updateCategoryLabels(
  chart: Pick<
    EChartsType,
    'convertToPixel' | 'getWidth' | 'getHeight' | 'setOption'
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
    const patch = categoryLabelPatch(option, {
      width,
      height,
      bands,
      measure,
      unmanagedAxes,
    });
    const key = JSON.stringify(patch);
    if (key === (previous || '{}')) break;
    chart.setOption(
      withResets(option, previous ? JSON.parse(previous) : {}, patch),
    );
    previous = key === '{}' ? '' : key;
  }
  return previous;
}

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
import memoizeOne, { type MemoizedFn } from 'memoize-one';
import { isString, isBoolean } from 'lodash-es';
import { isBlank } from '@apache-superset/core/utils';
import { addAlpha, DataRecord, rgbaToHex } from '@superset-ui/core';
import { type RGBColor } from '@superset-ui/core/components';
import { colord, extend } from 'colord';
import a11yPlugin from 'colord/plugins/a11y';
import namesPlugin from 'colord/plugins/names';
import {
  ColorFormatters,
  Comparator,
  ConditionalFormattingConfig,
  MultipleValueComparators,
  ResolvedColorFormatterResult,
  ColorSchemeEnum,
  BoundUnit,
  PercentDenominator,
  ObjectFormattingEnum,
  ConditionJoin,
  FormattingCondition,
} from '../types';

// contrast() picks the text color; user configs can use color names such as `red`
extend([a11yPlugin, namesPlugin]);

const NO_VALUE_COMPARATORS = [
  Comparator.None,
  Comparator.IsTrue,
  Comparator.IsFalse,
  Comparator.IsNull,
  Comparator.IsNotNull,
];

export function isConditionComplete(condition?: FormattingCondition): boolean {
  if (condition?.column === undefined || condition.operator === undefined) {
    return false;
  }
  const { operator, targetValue, targetValueLeft, targetValueRight } =
    condition;
  if (NO_VALUE_COMPARATORS.includes(operator)) {
    return true;
  }
  if (MultipleValueComparators.includes(operator)) {
    return targetValueLeft !== undefined && targetValueRight !== undefined;
  }
  return targetValue !== undefined;
}

export const round = (num: number, precision = 0) =>
  Number(`${Math.round(Number(`${num}e+${precision}`))}e-${precision}`);

// A datasource can deliver a numeric column as strings ("1.00"). Anything
// geometric — a bar's range, a bound's percentage of the column — has to read
// the magnitude, so the string is parsed the same way the XLSX export reads
// it. Infinity is not a magnitude, and it would collapse a range, so only
// finite numbers count.
export const parseNumericValue = (value: unknown): number | undefined => {
  if (typeof value === 'number') {
    return Number.isFinite(value) ? value : undefined;
  }
  if (typeof value === 'string' && value.trim() !== '') {
    const parsed = Number(value);
    if (Number.isFinite(parsed)) {
      return parsed;
    }
  }
  return undefined;
};

// These comparators only ever match text. Handing them a parsed number makes
// them miss the very cells they were written for, so a numeric-looking string
// must reach them unchanged.
const STRING_COMPARATORS = new Set<string>([
  Comparator.BeginsWith,
  Comparator.EndsWith,
  Comparator.Containing,
  Comparator.NotContaining,
]);

// Whether a rule reads its cell as a magnitude. A cell bar is drawn from a
// number, so its rule compares numerically — except for a text comparator, and
// except when the control persisted the target as text, because a text column
// renders a text input and Equal compares that target strictly. The renderer
// and the bounds have to agree on this, or a bar is scaled against a range its
// own rule never saw.
export const comparesNumerically = (rule: {
  objectFormatting?: ObjectFormattingEnum;
  operator?: Comparator;
  targetValue?: number | string;
}): boolean =>
  rule.objectFormatting === ObjectFormattingEnum.CELL_BAR &&
  !(rule.operator !== undefined && STRING_COMPARATORS.has(rule.operator)) &&
  typeof rule.targetValue !== 'string';

const MIN_OPACITY_BOUNDED = 0.05;
const MIN_OPACITY_UNBOUNDED = 0;
const MAX_OPACITY = 1;
const READABLE_TEXT_COLORS = [
  { r: 0, g: 0, b: 0 },
  { r: 255, g: 255, b: 255 },
];

export const getOpacity = (
  value: number | string | boolean | null,
  cutoffPoint: number | string,
  extremeValue: number | string,
  minOpacity = MIN_OPACITY_BOUNDED,
  maxOpacity = MAX_OPACITY,
) => {
  if (extremeValue === cutoffPoint || typeof value !== 'number') {
    return maxOpacity;
  }
  const numCutoffPoint =
    typeof cutoffPoint === 'string' ? parseFloat(cutoffPoint) : cutoffPoint;
  const numExtremeValue =
    typeof extremeValue === 'string' ? parseFloat(extremeValue) : extremeValue;

  if (isNaN(numCutoffPoint) || isNaN(numExtremeValue)) {
    return maxOpacity;
  }

  return Math.min(
    maxOpacity,
    round(
      Math.abs(
        ((maxOpacity - minOpacity) / (numExtremeValue - numCutoffPoint)) *
          (value - numCutoffPoint),
      ) + minOpacity,
      2,
    ),
  );
};

// saved configs can hold a hex code without `#`
const parseColor = (color: string) => {
  const parsed = colord(color);
  return parsed.isValid() ? parsed : colord(`#${color}`);
};

const parseColorToRgb = (color: RGBColor | string) => {
  if (typeof color === 'string') {
    const { r, g, b } = parseColor(color).toRgb();
    return { r, g, b };
  }
  return { r: color.r, g: color.g, b: color.b };
};

export const getDivergingColor = (
  value: number,
  cutoffValue: number,
  centerValue: number,
  extremeValue: number,
  lowColor: RGBColor | string,
  midColor: RGBColor | string,
  highColor: RGBColor | string,
): string => {
  const clampedValue = Math.min(Math.max(value, cutoffValue), extremeValue);
  const belowCenter = clampedValue <= centerValue;
  const from = parseColorToRgb(belowCenter ? lowColor : midColor);
  const to = parseColorToRgb(belowCenter ? midColor : highColor);
  const rangeStart = belowCenter ? cutoffValue : centerValue;
  const rangeEnd = belowCenter ? centerValue : extremeValue;
  const ratio =
    rangeEnd === rangeStart
      ? 1
      : (clampedValue - rangeStart) / (rangeEnd - rangeStart);
  return rgbaToHex({
    r: from.r + (to.r - from.r) * ratio,
    g: from.g + (to.g - from.g) * ratio,
    b: from.b + (to.b - from.b) * ratio,
    a: 1,
  });
};

const isValidDivergingConfig = (
  centerValue: number | undefined,
  lowColor: RGBColor | string | undefined,
  midColor: RGBColor | string | undefined,
  highColor: RGBColor | string | undefined,
  cutoffValue: number | string,
  extremeValue: number | string,
): centerValue is number =>
  centerValue !== undefined &&
  lowColor !== undefined &&
  midColor !== undefined &&
  highColor !== undefined &&
  typeof cutoffValue === 'number' &&
  typeof extremeValue === 'number' &&
  centerValue > cutoffValue &&
  centerValue < extremeValue;

const isSpecialColor = (value: unknown): value is ColorSchemeEnum =>
  Object.values(ColorSchemeEnum).includes(value as ColorSchemeEnum);

export const getColorFunction = (
  {
    operator,
    targetValue,
    targetValueLeft,
    targetValueRight,
    colorScheme,
    useGradient,
    minBound: rawMinBound,
    maxBound: rawMaxBound,
    centerValue: rawCenterValue,
    lowColor,
    midColor,
    highColor,
    boundUnit,
    percentDenominator,
  }: ConditionalFormattingConfig,
  columnValues: number[] | string[] | (boolean | null)[],
  alpha?: boolean,
) => {
  const resolvePercentBound = (bound: number | undefined) => {
    if (boundUnit !== BoundUnit.Percent || bound === undefined) {
      return bound;
    }
    const numericColumnValues = (
      columnValues as (number | string | boolean | null)[]
    ).filter((value): value is number => typeof value === 'number');
    if (numericColumnValues.length === 0) {
      return undefined;
    }
    // Sum magnitudes independently so mixed signs do not cancel into an
    // unstable denominator. A non-positive column maximum cannot produce
    // ordered percentage bounds, so it falls back to the automatic range.
    const denominatorValue =
      percentDenominator === PercentDenominator.Sum
        ? numericColumnValues.reduce((sum, value) => sum + Math.abs(value), 0)
        : numericColumnValues.reduce(
            (max, value) => (value > max ? value : max),
            -Infinity,
          );
    if (denominatorValue <= 0) {
      return undefined;
    }
    return (bound / 100) * denominatorValue;
  };

  const minBound = resolvePercentBound(rawMinBound);
  const maxBound = resolvePercentBound(rawMaxBound);
  const centerValue = resolvePercentBound(rawCenterValue);

  let minOpacity = MIN_OPACITY_BOUNDED;
  const maxOpacity = MAX_OPACITY;

  type ComparatorFunction = (
    value: number | string | boolean | null,
    allValues: number[] | string[] | (boolean | null)[],
  ) =>
    | false
    | {
        cutoffValue: number | string;
        extremeValue: number | string;
        opacityValue?: number;
      };
  // Forward-compat: TS 6.0 checks each branch's narrower comparator against
  // `ComparatorFunction` contravariantly and rejects the assignment. Each
  // branch is only ever invoked below with a `value`/`allValues` pair whose
  // runtime type matches its own operator (callers pick the operator based
  // on the column's actual type), so the cast is safe.
  let comparatorFunction: ComparatorFunction;
  if (operator === undefined || colorScheme === undefined) {
    return () => undefined;
  }
  if (
    MultipleValueComparators.includes(operator) &&
    (targetValueLeft === undefined || targetValueRight === undefined)
  ) {
    return () => undefined;
  }
  if (
    !NO_VALUE_COMPARATORS.includes(operator) &&
    !MultipleValueComparators.includes(operator) &&
    targetValue === undefined
  ) {
    return () => undefined;
  }
  switch (operator) {
    case Comparator.None:
      minOpacity = MIN_OPACITY_UNBOUNDED;
      comparatorFunction = ((value: number | string, allValues: number[]) => {
        if (typeof value !== 'number') {
          return { cutoffValue: value!, extremeValue: value! };
        }
        const cutoffValue = minBound ?? Math.min(...allValues);
        const extremeValue = maxBound ?? Math.max(...allValues);
        const hasManualBound = minBound !== undefined || maxBound !== undefined;
        if (cutoffValue > extremeValue) {
          return false;
        }
        if (hasManualBound) {
          return {
            cutoffValue,
            extremeValue,
            opacityValue: Math.min(Math.max(value, cutoffValue), extremeValue),
          };
        }
        return value >= cutoffValue && value <= extremeValue
          ? { cutoffValue, extremeValue }
          : false;
      }) as ComparatorFunction;
      break;
    case Comparator.GreaterThan:
      comparatorFunction = ((value: number, allValues: number[]) =>
        typeof targetValue === 'number' && value > targetValue!
          ? {
              cutoffValue: targetValue!,
              extremeValue:
                maxBound !== undefined && maxBound > targetValue
                  ? maxBound
                  : Math.max(...allValues),
            }
          : false) as ComparatorFunction;
      break;
    case Comparator.LessThan:
      comparatorFunction = ((value: number, allValues: number[]) =>
        typeof targetValue === 'number' && value < targetValue!
          ? {
              cutoffValue: targetValue!,
              extremeValue:
                minBound !== undefined && minBound < targetValue
                  ? minBound
                  : Math.min(...allValues),
            }
          : false) as ComparatorFunction;
      break;
    case Comparator.GreaterOrEqual:
      comparatorFunction = ((value: number, allValues: number[]) =>
        typeof targetValue === 'number' && value >= targetValue!
          ? {
              cutoffValue: targetValue!,
              extremeValue:
                maxBound !== undefined && maxBound > targetValue
                  ? maxBound
                  : Math.max(...allValues),
            }
          : false) as ComparatorFunction;
      break;
    case Comparator.LessOrEqual:
      comparatorFunction = ((value: number, allValues: number[]) =>
        typeof targetValue === 'number' && value <= targetValue!
          ? {
              cutoffValue: targetValue!,
              extremeValue:
                minBound !== undefined && minBound < targetValue
                  ? minBound
                  : Math.min(...allValues),
            }
          : false) as ComparatorFunction;
      break;
    case Comparator.Equal:
      comparatorFunction = ((value: number | string) =>
        value === targetValue!
          ? { cutoffValue: targetValue!, extremeValue: targetValue! }
          : false) as ComparatorFunction;
      break;
    case Comparator.NotEqual:
      comparatorFunction = ((value: number, allValues: number[]) => {
        if (typeof targetValue === 'number') {
          if (value === targetValue!) {
            return false;
          }
          const max = Math.max(...allValues);
          const min = Math.min(...allValues);
          return {
            cutoffValue: targetValue!,
            extremeValue:
              Math.abs(targetValue! - min) > Math.abs(max - targetValue!)
                ? min
                : max,
          };
        }
        return false;
      }) as ComparatorFunction;

      break;
    case Comparator.Between:
      comparatorFunction = ((value: number) =>
        value > targetValueLeft! && value < targetValueRight!
          ? { cutoffValue: targetValueLeft!, extremeValue: targetValueRight! }
          : false) as ComparatorFunction;
      break;
    case Comparator.BetweenOrEqual:
      comparatorFunction = ((value: number) =>
        value >= targetValueLeft! && value <= targetValueRight!
          ? { cutoffValue: targetValueLeft!, extremeValue: targetValueRight! }
          : false) as ComparatorFunction;
      break;
    case Comparator.BetweenOrLeftEqual:
      comparatorFunction = ((value: number) =>
        value >= targetValueLeft! && value < targetValueRight!
          ? { cutoffValue: targetValueLeft!, extremeValue: targetValueRight! }
          : false) as ComparatorFunction;
      break;
    case Comparator.BetweenOrRightEqual:
      comparatorFunction = ((value: number) =>
        value > targetValueLeft! && value <= targetValueRight!
          ? { cutoffValue: targetValueLeft!, extremeValue: targetValueRight! }
          : false) as ComparatorFunction;
      break;
    case Comparator.BeginsWith:
      comparatorFunction = ((value: string) =>
        isString(value) && value?.startsWith(targetValue as string)
          ? { cutoffValue: targetValue!, extremeValue: targetValue! }
          : false) as ComparatorFunction;
      break;
    case Comparator.EndsWith:
      comparatorFunction = ((value: string) =>
        isString(value) && value?.endsWith(targetValue as string)
          ? { cutoffValue: targetValue!, extremeValue: targetValue! }
          : false) as ComparatorFunction;
      break;
    case Comparator.Containing:
      comparatorFunction = ((value: string) =>
        isString(value) &&
        value?.toLowerCase().includes((targetValue as string).toLowerCase())
          ? { cutoffValue: targetValue!, extremeValue: targetValue! }
          : false) as ComparatorFunction;
      break;
    case Comparator.NotContaining:
      comparatorFunction = ((value: string) =>
        isString(value) &&
        !value?.toLowerCase().includes((targetValue as string).toLowerCase())
          ? { cutoffValue: targetValue!, extremeValue: targetValue! }
          : false) as ComparatorFunction;

      break;
    case Comparator.IsTrue:
      comparatorFunction = ((value: boolean | null) =>
        isBoolean(value) && value
          ? { cutoffValue: targetValue!, extremeValue: targetValue! }
          : false) as ComparatorFunction;
      break;
    case Comparator.IsFalse:
      comparatorFunction = ((value: boolean | null) =>
        isBoolean(value) && !value
          ? { cutoffValue: targetValue!, extremeValue: targetValue! }
          : false) as ComparatorFunction;
      break;
    case Comparator.IsNull:
      comparatorFunction = ((value: boolean | null) =>
        value === null
          ? { cutoffValue: targetValue!, extremeValue: targetValue! }
          : false) as ComparatorFunction;
      break;
    case Comparator.IsNotNull:
      comparatorFunction = ((value: boolean | null) =>
        isBoolean(value) && value !== null
          ? { cutoffValue: targetValue!, extremeValue: targetValue! }
          : false) as ComparatorFunction;
      break;
    default:
      comparatorFunction = () => false;
      break;
  }

  return (value: number | string | boolean | null) => {
    if (isBlank(value) && operator !== Comparator.IsNull) {
      return undefined;
    }
    const compareResult = comparatorFunction(value, columnValues);
    if (compareResult === false) return undefined;
    const { cutoffValue, extremeValue, opacityValue } = compareResult;
    const resolvedValue = opacityValue ?? value;

    if (
      useGradient !== false &&
      operator === Comparator.None &&
      typeof resolvedValue === 'number' &&
      isValidDivergingConfig(
        centerValue,
        lowColor,
        midColor,
        highColor,
        cutoffValue,
        extremeValue,
      )
    ) {
      return getDivergingColor(
        resolvedValue,
        cutoffValue as number,
        centerValue,
        extremeValue as number,
        lowColor!,
        midColor!,
        highColor!,
      );
    }

    if (typeof colorScheme === 'string') {
      if (isSpecialColor(colorScheme)) {
        return colorScheme;
      }

      if (
        useGradient === false ||
        (useGradient === undefined && colorScheme.length === 9)
      ) {
        if (alpha === false) {
          return colorScheme.length === 9
            ? colorScheme.slice(0, 7)
            : colorScheme;
        }
        return colorScheme;
      }

      const cleanHex =
        colorScheme.length === 9 ? colorScheme.slice(0, 7) : colorScheme;

      if (alpha === undefined || alpha) {
        return addAlpha(
          cleanHex,
          getOpacity(
            opacityValue ?? value,
            cutoffValue,
            extremeValue,
            minOpacity,
            maxOpacity,
          ),
        );
      }
      return colorScheme;
    }
    // If useGradient is explicitly false, return solid color
    if (useGradient === false || useGradient === undefined) {
      if (alpha === false) {
        return rgbaToHex({ ...colorScheme, a: 1 });
      }
      return rgbaToHex(colorScheme);
    }

    const baseHexColor = rgbaToHex({ ...colorScheme, a: 1 });
    // Otherwise apply gradient (default behavior for backward compatibility)
    if (alpha === undefined || alpha) {
      return addAlpha(
        baseHexColor,
        getOpacity(
          opacityValue ?? value,
          cutoffValue,
          extremeValue,
          minOpacity,
          maxOpacity,
        ),
      );
    }
    return baseHexColor;
  };
};

export const getRowColorFunction = (
  config: ConditionalFormattingConfig,
  data: DataRecord[],
  alpha?: boolean,
): ((row: DataRecord) => string | undefined) => {
  const { additionalCondition, conditionJoin, colorScheme } = config;
  const buildMatcher = (
    condition: FormattingCondition,
    bounds: Pick<
      ConditionalFormattingConfig,
      | 'minBound'
      | 'maxBound'
      | 'centerValue'
      | 'boundUnit'
      | 'percentDenominator'
    >,
  ) => {
    const column = condition.column!;
    const colorFunction = getColorFunction(
      {
        column,
        operator: condition.operator,
        targetValue: condition.targetValue,
        targetValueLeft: condition.targetValueLeft,
        targetValueRight: condition.targetValueRight,
        colorScheme,
        useGradient: false,
        ...bounds,
      },
      data.map(row => row[column] as number),
      alpha,
    );
    return (row: DataRecord) => {
      const value = row[column];
      if (value === undefined) return undefined;
      return colorFunction(value as number | string | boolean | null);
    };
  };

  // The first condition keeps its bounds and the second has none of its own
  const matchFirst = buildMatcher(config, {
    minBound: config.minBound,
    maxBound: config.maxBound,
    centerValue: config.centerValue,
    boundUnit: config.boundUnit,
    percentDenominator: config.percentDenominator,
  });
  const matchSecond = buildMatcher(additionalCondition!, {});

  return (row: DataRecord) => {
    const first = matchFirst(row);
    if (conditionJoin === ConditionJoin.Or) {
      return first ?? matchSecond(row);
    }
    return first !== undefined && matchSecond(row) !== undefined
      ? first
      : undefined;
  };
};

type GetColorFormatters = (
  columnConfig: ConditionalFormattingConfig[] | undefined,
  data: DataRecord[],
  theme?: Record<string, any>,
  alpha?: boolean,
  disablePercentBounds?: boolean,
) => ColorFormatters;

export const getColorFormatters: MemoizedFn<GetColorFormatters> = memoizeOne(
  (
    columnConfig: ConditionalFormattingConfig[] | undefined,
    data: DataRecord[],
    theme?: Record<string, any>,
    alpha?: boolean,
    disablePercentBounds = false,
  ) =>
    columnConfig?.reduce(
      (acc: ColorFormatters, config: ConditionalFormattingConfig) => {
        const colorFunctionConfig =
          disablePercentBounds && config.boundUnit === BoundUnit.Percent
            ? {
                ...config,
                boundUnit: BoundUnit.Value,
                minBound: undefined,
                maxBound: undefined,
                centerValue: undefined,
              }
            : config;
        let resolvedColorScheme = config.colorScheme;
        if (
          theme &&
          typeof config.colorScheme === 'string' &&
          config.colorScheme.startsWith('color') &&
          theme[config.colorScheme]
        ) {
          resolvedColorScheme = theme[config.colorScheme] as string;
        }

        // A rule without a color (e.g. an icon-only rule) has nothing to paint.
        if (config.colorScheme !== undefined && isConditionComplete(config)) {
          const column = config.column!;
          // A rule that reads its cell as a magnitude has to see the same
          // numbers the cell renderer compares. Handing it the raw string
          // leaves the percentage bounds without a column to measure against
          // — every value is filtered out as non-numeric, so the rule falls
          // back to automatic bounds and paints a different gradient than the
          // same data delivered as numbers.
          // The bounds domain has to hold the same magnitudes the renderer
          // compares. A cell the rule reads numerically but whose text is not a
          // number ("N/A") has no magnitude, and leaving its raw text in the
          // domain turns the automatic min/max into NaN — which drops every
          // finite row from the range instead of only the unreadable one.
          const columnValues = comparesNumerically(config)
            ? data
                .map(row => parseNumericValue(row[column]))
                .filter((value): value is number => value !== undefined)
            : data.map(row => row[column] as number);
          const formatter: ColorFormatters[number] = {
            column,
            toAllRow: config.toAllRow,
            toTextColor: config.toTextColor,
            columnFormatting: config.columnFormatting,
            objectFormatting: config.objectFormatting,
            operator: config.operator,
            targetValue: config.targetValue,
            getColorFromValue: getColorFunction(
              { ...colorFunctionConfig, colorScheme: resolvedColorScheme },
              columnValues,
              alpha,
            ),
          };
          if (isConditionComplete(config.additionalCondition)) {
            formatter.getColorFromRow = getRowColorFunction(
              { ...colorFunctionConfig, colorScheme: resolvedColorScheme },
              data,
              alpha,
            );
            formatter.getColorFromValue = () => undefined;
          }
          acc.push(formatter);
        }
        return acc;
      },
      [],
    ) ?? [],
);

type BasicColorStyleTheme = {
  colorSuccess: string;
  colorError: string;
  colorFill: string;
};

// Strength of the time-comparison cell tint. A translucent overlay of the
// theme's success / error color stays close to the old light-mode look and
// lightens (rather than darkens) the cell on a dark surface.
const BASIC_COLOR_BACKGROUND_ALPHA = 0.3;

/**
 * Arrow and background for a time-comparison ("basic" color formatter) cell
 * in the table charts. The background comes from the theme so it follows
 * light and dark mode. `arrowColor` stays a ColorSchemeEnum value; renderers
 * map it to `colorSuccess` / `colorError`.
 */
export const getBasicColorStyle = (
  percentDifferenceNum: number,
  colorOption: ColorSchemeEnum,
  theme: BasicColorStyleTheme,
): { arrow: string; arrowColor: string; backgroundColor: string } => {
  if (percentDifferenceNum === 0) {
    return {
      arrow: '',
      arrowColor: '',
      backgroundColor: theme.colorFill,
    };
  }
  const isPositive = percentDifferenceNum > 0;
  // With the Red scheme ("reverse colors"), an increase is bad.
  const isGood =
    colorOption === ColorSchemeEnum.Green ? isPositive : !isPositive;
  return {
    arrow: isPositive ? '↑' : '↓',
    arrowColor: isGood ? ColorSchemeEnum.Green : ColorSchemeEnum.Red,
    backgroundColor: colord(isGood ? theme.colorSuccess : theme.colorError)
      .alpha(BASIC_COLOR_BACKGROUND_ALPHA)
      .toRgbString(),
  };
};

export const getReadableTextColor = (
  backgroundColor: string | undefined,
  surfaceColor: string,
): string | undefined => {
  if (!backgroundColor) {
    return undefined;
  }

  const background = parseColor(backgroundColor);
  const surface = parseColor(surfaceColor);

  if (!background.isValid() || !surface.isValid()) {
    return undefined;
  }

  const { r: bgR, g: bgG, b: bgB, a: bgAlpha } = background.toRgb();
  const { r: surfaceR, g: surfaceG, b: surfaceB } = surface.toRgb();
  const alpha = bgAlpha;

  const compositeColor = colord({
    r: bgR * alpha + surfaceR * (1 - alpha),
    g: bgG * alpha + surfaceG * (1 - alpha),
    b: bgB * alpha + surfaceB * (1 - alpha),
  });

  const [black, white] = READABLE_TEXT_COLORS.map(rgb => colord(rgb));
  return (
    compositeColor.contrast(black) >= compositeColor.contrast(white)
      ? black
      : white
  ).toRgbString();
};

export const getNormalizedTextColor = (
  color: string | undefined,
): string | undefined => {
  if (!color) {
    return undefined;
  }

  const parsedColor = parseColor(color);
  if (!parsedColor.isValid()) {
    return color;
  }

  return parsedColor.alpha(1).toRgbString();
};

export const getTextColorForBackground = (
  result: ResolvedColorFormatterResult,
  surfaceColor: string,
): string | undefined =>
  getNormalizedTextColor(result.color) ??
  getReadableTextColor(result.backgroundColor, surfaceColor);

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
  styled,
  useTheme,
  type SupersetTheme,
} from '@apache-superset/core/theme';
import { colord, extend } from 'colord';
import namesPlugin from 'colord/plugins/names';
import {
  ColorFormatters,
  ColorSchemeEnum,
  comparesNumerically,
  parseNumericValue,
} from '@superset-ui/chart-controls';
import { DataRecord, forceHexAlpha } from '@superset-ui/core';
import { CustomCellRendererProps } from '@superset-ui/core/components/ThemedAgGridReact';
import { BasicColorFormatterType, InputColumn, ValueRange } from '../types';
import getRowBasicColorFormatter from '../utils/getRowBasicColorFormatter';
import { getRuleSourceValue } from '../utils/mainComparison';

const StyledTotalCell = styled.div`
  ${() => `
    font-weight: bold;
  `}
`;

// `align` originates from the chart's stored column_config
// (col.config.horizontalAlign), which can be set to an arbitrary string via
// a direct chart-params API write. Emotion compiles interpolated strings as
// CSS source, so the value must be clamped to a closed set of keywords
// before it reaches the stylesheet — never interpolated raw.
const ALLOWED_ALIGN_VALUES = new Set(['left', 'right', 'center']);

const safeAlign = (align?: string) =>
  align && ALLOWED_ALIGN_VALUES.has(align) ? align : 'left';

const CellContainer = styled.div<{ backgroundColor?: string; align?: string }>`
  display: flex;
  background-color: ${({ backgroundColor }) =>
    backgroundColor || 'transparent'};
  justify-content: ${({ align }) => safeAlign(align)};
`;

const ArrowContainer = styled.div<{ arrowColor?: string }>`
  margin-right: 10px;
  color: ${({ arrowColor }) => arrowColor || 'inherit'};
`;

const Bar = styled.div<{
  offset: number;
  percentage: number;
  background: string;
}>`
  position: absolute;
  left: ${({ offset }) => `${offset}%`};
  top: 0;
  height: 100%;
  width: ${({ percentage }) => `${percentage}%`};
  background-color: ${({ background }) => background};
  z-index: 1;
`;

/**
 * Cell background width calculation for horizontal bar chart
 */
function cellWidth({
  value,
  valueRange,
  alignPositiveNegative,
}: {
  value: number;
  valueRange: [number, number];
  alignPositiveNegative: boolean;
}) {
  const [minValue, maxValue] = valueRange;
  if (alignPositiveNegative) {
    const perc = Math.abs(Math.round((value / maxValue) * 100));
    return perc;
  }
  const posExtent = Math.abs(Math.max(maxValue, 0));
  const negExtent = Math.abs(Math.min(minValue, 0));
  const tot = posExtent + negExtent;
  const perc2 = Math.round((Math.abs(value) / tot) * 100);
  return perc2;
}

/**
 * Cell left margin (offset) calculation for horizontal bar chart elements
 * when alignPositiveNegative is not set
 */
function cellOffset({
  value,
  valueRange,
  alignPositiveNegative,
}: {
  value: number;
  valueRange: [number, number];
  alignPositiveNegative: boolean;
}) {
  if (alignPositiveNegative) {
    return 0;
  }
  const [minValue, maxValue] = valueRange;
  const posExtent = Math.abs(Math.max(maxValue, 0));
  const negExtent = Math.abs(Math.min(minValue, 0));
  const tot = posExtent + negExtent;
  return Math.round((Math.min(negExtent + value, negExtent) / tot) * 100);
}

// Theme tokens may be named CSS colors
extend([namesPlugin]);

// 0x50 / 0xff, the tint the `${color}50` hex suffix gave
const CELL_BAR_ALPHA = 0x50 / 0xff;

/**
 * Cell background color calculation for horizontal bar chart
 */
function cellBackground({
  value,
  colorPositiveNegative = false,
  theme,
}: {
  value: number;
  colorPositiveNegative: boolean;
  theme: SupersetTheme;
}) {
  if (!colorPositiveNegative) {
    return 'transparent'; // Use transparent background when colorPositiveNegative is false
  }

  // Same theme colors and tint as the classic table chart's bars. colord
  // accepts any CSS color token, where a hex alpha suffix needs a 6-digit hex.
  return colord(value < 0 ? theme.colorError : theme.colorSuccess)
    .alpha(CELL_BAR_ALPHA)
    .toRgbString();
}

/**
 * The color a "Cell bars" conditional-formatting rule paints this cell with,
 * or undefined when no rule matches it. Later rules win, as they do for
 * background and text color rules.
 */
function cellBarRuleColor(
  formatters: ColorFormatters | undefined,
  value: unknown,
  row: DataRecord | undefined,
) {
  let color: string | undefined;
  formatters?.forEach(formatter => {
    let result: string | undefined;
    if (formatter.getColorFromRow) {
      result = row ? formatter.getColorFromRow(row) : undefined;
    } else {
      // A rule whose formatting target is another column reads its own
      // (source) column's value from the row.
      let valueToFormat = formatter.columnFormatting
        ? getRuleSourceValue(row, formatter.column)
        : value;
      if (comparesNumerically(formatter)) {
        valueToFormat = parseNumericValue(valueToFormat) ?? valueToFormat;
      }
      result =
        valueToFormat || valueToFormat === 0
          ? formatter.getColorFromValue(valueToFormat as number)
          : undefined;
    }
    if (result) color = result;
  });
  return color;
}

/**
 * Map a time-comparison arrow color (a ColorSchemeEnum value) to the theme's
 * success / error color, so it reads in both light and dark mode.
 */
function themeArrowColor(arrowColor: string | undefined, theme: SupersetTheme) {
  if (arrowColor === ColorSchemeEnum.Green) {
    return theme.colorSuccess;
  }
  if (arrowColor === ColorSchemeEnum.Red) {
    return theme.colorError;
  }
  return '';
}

export const NumericCellRenderer = (
  params: CustomCellRendererProps & {
    allowRenderHtml: boolean;
    columns: InputColumn[];
    hasBasicColorFormatters: boolean | undefined;
    col: InputColumn;
    basicColorFormatters: {
      [Key: string]: BasicColorFormatterType;
    }[];
    valueRange: ValueRange;
    cellBarFormatters?: ColorFormatters;
    cellBarValueRange?: ValueRange;
    alignPositiveNegative: boolean;
    colorPositiveNegative: boolean;
  },
) => {
  const {
    value,
    valueFormatted,
    node,
    hasBasicColorFormatters,
    col,
    basicColorFormatters,
    valueRange,
    cellBarFormatters,
    cellBarValueRange,
    alignPositiveNegative,
    colorPositiveNegative,
  } = params;
  const theme = useTheme();

  if (node?.rowPinned === 'bottom') {
    return <StyledTotalCell>{valueFormatted ?? value}</StyledTotalCell>;
  }

  let arrow = '';
  let arrowColor = '';
  if (hasBasicColorFormatters && col?.metricName) {
    const rowFormatter = getRowBasicColorFormatter(
      node,
      node?.rowIndex,
      basicColorFormatters,
    )?.[col.metricName];
    arrow = rowFormatter?.mainArrow ?? '';
    arrowColor = themeArrowColor(rowFormatter?.arrowColor, theme);
  }

  const alignment =
    col?.config?.horizontalAlign || (col?.isNumeric ? 'right' : 'left');

  // A "Cell bars" rule is decided per cell: it can match some cells of a
  // column and not others. A matching cell with no numeric reading (null,
  // or text such as "N/A") has no magnitude, so it draws no bar.
  if (cellBarFormatters?.length && cellBarValueRange) {
    const ruleColor = cellBarRuleColor(cellBarFormatters, value, node?.data);
    const numericValue = parseNumericValue(value);
    if (ruleColor && numericValue !== undefined) {
      return (
        <div>
          <Bar
            offset={cellOffset({
              value: numericValue,
              valueRange: cellBarValueRange,
              alignPositiveNegative,
            })}
            percentage={cellWidth({
              value: numericValue,
              valueRange: cellBarValueRange,
              alignPositiveNegative,
            })}
            background={forceHexAlpha(ruleColor)}
          />
          {arrow ? (
            <CellContainer align={alignment}>
              <ArrowContainer arrowColor={arrowColor}>{arrow}</ArrowContainer>
              <div>{valueFormatted ?? value}</div>
            </CellContainer>
          ) : (
            (valueFormatted ?? value)
          )}
        </div>
      );
    }
  }

  if (!valueRange) {
    return (
      <CellContainer align={alignment}>
        {arrow && (
          <ArrowContainer arrowColor={arrowColor}>{arrow}</ArrowContainer>
        )}
        <div>{valueFormatted ?? value}</div>
      </CellContainer>
    );
  }

  const CellWidth = cellWidth({
    value: value as number,
    valueRange,
    alignPositiveNegative,
  });
  const CellOffset = cellOffset({
    value: value as number,
    valueRange,
    alignPositiveNegative,
  });
  const background = cellBackground({
    value: value as number,
    colorPositiveNegative,
    theme,
  });

  return (
    <div>
      <Bar offset={CellOffset} percentage={CellWidth} background={background} />
      {valueFormatted ?? value}
    </div>
  );
};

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
  CategoricalColorNamespace,
  getColumnLabel,
  getMetricLabel,
  getNumberFormatter,
  getTimeFormatter,
  NumberFormats,
  ValueFormatter,
  getValueFormatter,
  tooltipHtml,
} from '@superset-ui/core';
import { t } from '@apache-superset/core/translation';
import { Comparator } from '@superset-ui/chart-controls';
import type { TreemapSeriesNodeItemOption } from 'echarts/types/src/chart/treemap/TreemapSeries';
import type { EChartsCoreOption } from 'echarts/core';
import type { TreemapSeriesOption } from 'echarts/charts';
import {
  DEFAULT_FORM_DATA as DEFAULT_TREEMAP_FORM_DATA,
  EchartsTreemapChartProps,
  EchartsTreemapColorConvention,
  EchartsTreemapFormData,
  EchartsTreemapHighlightOperator,
  EchartsTreemapHighlightTarget,
  EchartsTreemapLabelType,
  TreemapSeriesCallbackDataParams,
  TreemapTransformedProps,
} from './types';
import { formatSeriesName, getColtypesMapping } from '../utils/series';
import {
  COLOR_SATURATION,
  BORDER_WIDTH,
  GAP_WIDTH,
  LABEL_FONTSIZE,
  extractTreePathInfo,
} from './constants';
import { OpacityEnum } from '../constants';
import { getDefaultTooltip } from '../utils/tooltip';
import { Refs } from '../types';
import { treeBuilder, TreeNode } from '../utils/treeBuilder';
import {
  HIGHLIGHT_BORDER_COLOR,
  HIGHLIGHT_BORDER_WIDTH,
  NEUTRAL_COLOR,
  formatSigned,
  getConventionColors,
  getDivergingColor,
  normalizeColorRange,
} from './colorUtils';

/** Height reserved under the treemap for the color legend. */
const COLOR_LEGEND_HEIGHT = 24;

/**
 * Treemap node with the value of the color metric attached, so that the
 * label and tooltip formatters can read it back from `params.data`.
 */
type TreemapNodeItem = TreemapSeriesNodeItemOption & {
  secondaryValue?: number;
  /** Size-weighted average of the color metric over the leaves below. */
  groupAverage?: number;
};

function getColorValue(
  params: TreemapSeriesCallbackDataParams,
): number | undefined {
  const data = params.data as TreemapNodeItem | undefined;
  return typeof data?.secondaryValue === 'number'
    ? data.secondaryValue
    : undefined;
}

function getGroupAverage(
  params: TreemapSeriesCallbackDataParams,
): number | undefined {
  const data = params.data as TreemapNodeItem | undefined;
  return typeof data?.groupAverage === 'number' ? data.groupAverage : undefined;
}

/**
 * Size-weighted average of the color metric over all leaves under a node:
 * sum(size * color) / sum(size). Undefined when the size sum is 0.
 * The summed `secondaryValue` of a group node is not used, because a sum
 * has no meaning for ratio metrics such as a price change.
 */
export function getWeightedAverage(treeNode: TreeNode): number | undefined {
  let sizeSum = 0;
  let weightedSum = 0;
  const visit = (node: TreeNode) => {
    if (node.children?.length) {
      node.children.forEach(visit);
      return;
    }
    if (Number.isFinite(node.value) && Number.isFinite(node.secondaryValue)) {
      sizeSum += node.value;
      weightedSum += node.value * node.secondaryValue;
    }
  };
  visit(treeNode);
  return sizeSum === 0 ? undefined : weightedSum / sizeSum;
}

/**
 * Group average with a sign and two decimals (e.g. "+0.60", "-2.39"),
 * independent of the number format used for the cell labels.
 */
export function formatGroupAverage(average: number): string {
  return formatSigned(getNumberFormatter('.2f'), average);
}

/** Group header with the weighted average, e.g. "Semiconductor  +2.45". */
export function formatGroupHeader(name: string, average: number): string {
  return `${name}  ${formatGroupAverage(average)}`;
}

/**
 * Threshold of the highlight condition as a number, or undefined when it is
 * empty or not a number (then nothing is highlighted).
 */
export function parseHighlightThreshold(
  threshold: number | string | null | undefined,
): number | undefined {
  if (threshold === null || threshold === undefined || threshold === '') {
    return undefined;
  }
  const value = Number(threshold);
  return Number.isFinite(value) ? value : undefined;
}

/** Whether a value matches the highlight condition `value <operator> threshold`. */
export function matchesHighlightCondition(
  value: number | undefined,
  operator: EchartsTreemapHighlightOperator | undefined,
  threshold: number,
): boolean {
  if (value === undefined || !Number.isFinite(value)) {
    return false;
  }
  switch (operator) {
    case Comparator.GreaterThan:
      return value > threshold;
    case Comparator.GreaterOrEqual:
      return value >= threshold;
    case Comparator.LessThan:
      return value < threshold;
    case Comparator.LessOrEqual:
      return value <= threshold;
    case Comparator.Equal:
      return value === threshold;
    default:
      return false;
  }
}

/**
 * % change from a previous value: (current - previous) / previous * 100.
 * NaN when either value is missing or the previous value is 0; such cells
 * get the neutral color and no color value in labels and tooltips.
 */
export function getPercentChange(current: unknown, previous: unknown): number {
  if (
    typeof current !== 'number' ||
    typeof previous !== 'number' ||
    previous === 0
  ) {
    return NaN;
  }
  return ((current - previous) / previous) * 100;
}

/**
 * Fills a label template.
 * Variables: {name} (cell name), {size} (size metric), {color} (color
 * metric, empty when there is none). `\n` means a new line.
 */
export function formatLabelTemplate(
  template: string,
  values: { name: string; size: string; color: string },
): string {
  const items: Record<string, string> = {
    '{name}': values.name,
    '{size}': values.size,
    '{color}': values.color,
    '\\n': '\n',
  };
  return Object.entries(items).reduce(
    (acc, [key, value]) => acc.replaceAll(key, value),
    template,
  );
}

export function formatLabel({
  params,
  labelType,
  numberFormatter,
  labelTemplate,
  colorFormatter,
}: {
  params: TreemapSeriesCallbackDataParams;
  labelType: EchartsTreemapLabelType;
  numberFormatter: ValueFormatter;
  labelTemplate?: string | null;
  colorFormatter?: ValueFormatter;
}): string {
  const { name = '', value } = params;
  const formattedValue = numberFormatter(value as number);

  switch (labelType) {
    case EchartsTreemapLabelType.Key:
      return name;
    case EchartsTreemapLabelType.Value:
      return formattedValue;
    case EchartsTreemapLabelType.KeyValue:
      return `${name}: ${formattedValue}`;
    case EchartsTreemapLabelType.Template: {
      if (!labelTemplate) {
        return name;
      }
      const colorValue = getColorValue(params);
      return formatLabelTemplate(labelTemplate, {
        name,
        size: formattedValue,
        color:
          colorValue === undefined
            ? ''
            : formatSigned(colorFormatter ?? numberFormatter, colorValue),
      });
    }
    default:
      return name;
  }
}

export function formatTooltip({
  params,
  numberFormatter,
  colorMetricLabel,
  colorFormatter,
}: {
  params: TreemapSeriesCallbackDataParams;
  numberFormatter: ValueFormatter;
  colorMetricLabel?: string;
  colorFormatter?: ValueFormatter;
}): string {
  const { value, treePathInfo = [] } = params;
  const formattedValue = numberFormatter(value as number);
  const { metricLabel, treePath } = extractTreePathInfo(treePathInfo);
  const percentFormatter = getNumberFormatter(NumberFormats.PERCENT_2_POINT);

  let formattedPercent = '';
  // the last item is current node, here we should find the parent node
  const currentNode = treePathInfo[treePathInfo.length - 1];
  const parentNode = treePathInfo[treePathInfo.length - 2];
  if (parentNode) {
    const percent: number = parentNode.value
      ? (currentNode.value as number) / (parentNode.value as number)
      : 0;
    formattedPercent = percentFormatter(percent);
  }
  const row = [metricLabel, formattedValue];
  if (formattedPercent) {
    row.push(formattedPercent);
  }
  const rows = [row];
  const colorValue = getColorValue(params);
  if (colorMetricLabel && colorValue !== undefined) {
    rows.push([
      colorMetricLabel,
      formatSigned(colorFormatter ?? numberFormatter, colorValue),
    ]);
  }
  const groupAverage = getGroupAverage(params);
  if (colorMetricLabel && groupAverage !== undefined) {
    rows.push([
      `${colorMetricLabel} (${t('weighted average')})`,
      formatGroupAverage(groupAverage),
    ]);
  }
  return tooltipHtml(rows, treePath.join(' ▸ '));
}

export default function transformProps(
  chartProps: EchartsTreemapChartProps,
): TreemapTransformedProps {
  const {
    formData,
    height,
    queriesData,
    width,
    hooks,
    filterState,
    theme,
    inContextMenu,
    emitCrossFilters,
    datasource,
  } = chartProps;
  const { data = [], detected_currency: detectedCurrency } = queriesData[0];
  const {
    columnFormats = {},
    currencyFormats = {},
    currencyCodeColumn,
  } = datasource;
  const { setDataMask = () => {}, onContextMenu } = hooks;
  const coltypeMapping = getColtypesMapping(queriesData[0]);
  const BORDER_COLOR = theme.colorBgBase;

  const {
    colorScheme,
    groupby = [],
    metric = '',
    labelType,
    labelPosition,
    numberFormat,
    currencyFormat,
    dateFormat,
    showLabels,
    showUpperLabels,
    dashboardId,
    sliceId,
    secondaryMetric,
    colorRange,
    colorConvention = EchartsTreemapColorConvention.Kr,
    labelTemplate,
    showGroupAverage,
    highlightCondition,
    highlightOperator,
    highlightThreshold,
    timeCompare,
  }: EchartsTreemapFormData = {
    ...DEFAULT_TREEMAP_FORM_DATA,
    ...formData,
  };
  const refs: Refs = {};
  const colorFn = CategoricalColorNamespace.getScale(colorScheme as string);
  const numberFormatter = getValueFormatter(
    metric,
    currencyFormats,
    columnFormats,
    numberFormat,
    currencyFormat,
    undefined,
    data,
    currencyCodeColumn,
    detectedCurrency,
  );

  // Color metric: when set, leaf color follows its value (diverging around 0)
  // instead of the categorical color of its name.
  const useColorMetric = Boolean(secondaryMetric);
  const colorMetricName = secondaryMetric
    ? getMetricLabel(secondaryMetric)
    : undefined;
  // Time comparison: the color value becomes the % change of the color
  // metric from the shifted time range (`<metric>__<time shift>` column).
  const timeShift = useColorMetric && timeCompare ? timeCompare : undefined;
  const colorMetricLabel =
    colorMetricName && timeShift
      ? `${colorMetricName} (${t('%% change vs %s', timeShift)})`
      : colorMetricName;
  const range = normalizeColorRange(colorRange);
  const colorFormatter = getNumberFormatter(numberFormat);

  const formatter = (params: TreemapSeriesCallbackDataParams) =>
    formatLabel({
      params,
      numberFormatter,
      labelType,
      labelTemplate,
      colorFormatter,
    });

  // Group average header: only meaningful with a color metric.
  const showAverage = useColorMetric && Boolean(showGroupAverage);
  const upperLabelFormatter = showAverage
    ? (params: TreemapSeriesCallbackDataParams) => {
        const average = getGroupAverage(params);
        return average === undefined
          ? formatter(params)
          : formatGroupHeader(params.name ?? '', average);
      }
    : formatter;

  // Highlight condition: only with a color metric, and only on leaf cells.
  const threshold = parseHighlightThreshold(highlightThreshold);
  const highlightTarget =
    useColorMetric && threshold !== undefined ? highlightCondition : undefined;
  const isHighlighted = (treeNode: TreeNode) => {
    if (!highlightTarget || treeNode.children?.length) {
      return false;
    }
    const value =
      highlightTarget === EchartsTreemapHighlightTarget.Size
        ? treeNode.value
        : treeNode.secondaryValue;
    return matchesHighlightCondition(value, highlightOperator, threshold!);
  };

  const columnsLabelMap = new Map<string, string[]>();
  const metricLabel = getMetricLabel(metric);
  const groupbyLabels = groupby.map(getColumnLabel);
  const treeData = timeShift
    ? treeBuilder(
        data.map(row => ({
          ...row,
          [colorMetricName!]: getPercentChange(
            row[colorMetricName!],
            row[`${colorMetricName}__${timeShift}`],
          ),
        })),
        groupbyLabels,
        metricLabel,
        colorMetricName,
      )
    : treeBuilder(data, groupbyLabels, metricLabel, colorMetricName);
  const labelProps = {
    color: theme.colorText,
  };
  // Group cells: a light background like a header, so the group name
  // (dark text) and the value-colored leaves stand out.
  const GROUP_BG_COLOR = theme.colorFillSecondary;
  const getNodeColor = (treeNode: TreeNode, name: string) => {
    if (!useColorMetric) {
      return colorFn(name, sliceId);
    }
    // Parent (group) cells get a neutral background so the leaf colors
    // stand out; their summed value has no meaning for ratio metrics.
    return treeNode.children?.length
      ? GROUP_BG_COLOR
      : getDivergingColor(treeNode.secondaryValue, range, colorConvention);
  };
  const traverse = (treeNodes: TreeNode[], path: string[]): TreemapNodeItem[] =>
    treeNodes.map(treeNode => {
      const { name: nodeName, value, groupBy } = treeNode;
      const name = formatSeriesName(nodeName, {
        timeFormatter: getTimeFormatter(dateFormat),
        ...(coltypeMapping[groupBy] && {
          coltype: coltypeMapping[groupBy],
        }),
      });
      const newPath = path.concat(name);
      const highlighted = isHighlighted(treeNode);
      let item: TreemapNodeItem = {
        name,
        value,
        // colorSaturation would shift the value-based colors, so it is only
        // used with categorical colors.
        ...(!useColorMetric && { colorSaturation: COLOR_SATURATION }),
        itemStyle: {
          borderColor: highlighted ? HIGHLIGHT_BORDER_COLOR : BORDER_COLOR,
          color: getNodeColor(treeNode, name),
          borderWidth: highlighted ? HIGHLIGHT_BORDER_WIDTH : BORDER_WIDTH,
          gapWidth: GAP_WIDTH,
        },
        ...(useColorMetric &&
          !treeNode.children?.length && {
            // NaN (no previous value in a time comparison) shows no value
            ...(Number.isFinite(treeNode.secondaryValue) && {
              secondaryValue: treeNode.secondaryValue,
            }),
            // white text reads well on the saturated value colors
            label: { color: theme.colorWhite },
          }),
      };
      if (treeNode.children?.length) {
        const groupAverage = showAverage
          ? getWeightedAverage(treeNode)
          : undefined;
        item = {
          ...item,
          ...(groupAverage !== undefined && { groupAverage }),
          children: traverse(treeNode.children, newPath),
        };
      } else {
        const joinedName = newPath.join(',');
        // map(joined_name: [columnLabel_1, columnLabel_2, ...])
        columnsLabelMap.set(joinedName, newPath);
        if (
          filterState.selectedValues &&
          !filterState.selectedValues.includes(joinedName)
        ) {
          item = {
            ...item,
            itemStyle: {
              colorAlpha: OpacityEnum.SemiTransparent,
              color: theme.colorText,
              borderColor: theme.colorBgBase,
              borderWidth: 2,
            },
            label: {
              ...labelProps,
            },
          };
        }
      }
      return item;
    });

  const transformedData: TreemapSeriesNodeItemOption[] = [
    {
      name: metricLabel,
      ...(!useColorMetric && { colorSaturation: COLOR_SATURATION }),
      itemStyle: {
        borderColor: BORDER_COLOR,
        color: useColorMetric
          ? GROUP_BG_COLOR
          : colorFn(`${metricLabel}`, sliceId),
        borderWidth: BORDER_WIDTH,
        gapWidth: GAP_WIDTH,
      },
      upperLabel: {
        show: false,
      },
      children: traverse(treeData, []),
    },
  ];

  // set a default color when metric values are 0 over all.
  const levels = [
    {
      upperLabel: {
        show: false,
      },
      label: {
        show: false,
      },
      itemStyle: {
        color: theme.colorPrimary,
      },
    },
  ];

  const series: TreemapSeriesOption[] = [
    {
      type: 'treemap',
      width: '100%',
      // leave room for the color legend at the bottom
      ...(useColorMetric
        ? { top: 0, bottom: COLOR_LEGEND_HEIGHT }
        : { height: '100%' }),
      nodeClick: undefined,
      roam: !dashboardId,
      breadcrumb: {
        show: false,
        emptyItemWidth: 25,
      },
      emphasis: {
        label: {
          ...labelProps,
          show: true,
        },
      },
      levels,
      label: {
        ...labelProps,
        show: showLabels,
        position: labelPosition,
        formatter,
        fontSize: LABEL_FONTSIZE,
      },
      upperLabel: {
        ...labelProps,
        show: showUpperLabels,
        formatter: upperLabelFormatter,
        textBorderColor: 'transparent',
        fontSize: LABEL_FONTSIZE,
      },
      data: transformedData,
    },
  ];

  // Color legend: decrease color -> neutral -> increase color, with the
  // color range as end labels.
  const { increase, decrease } = getConventionColors(colorConvention);
  const legendLabelStyle = {
    fill: theme.colorText,
    fontSize: LABEL_FONTSIZE,
    verticalAlign: 'middle',
  };
  const graphic = useColorMetric
    ? [
        {
          type: 'group',
          right: 8,
          bottom: 4,
          children: [
            {
              type: 'text',
              x: 0,
              y: 8,
              style: {
                ...legendLabelStyle,
                text: `${colorMetricLabel}  ${formatSigned(colorFormatter, -range)}`,
                align: 'right',
              },
            },
            {
              type: 'rect',
              x: 6,
              y: 3,
              shape: { width: 120, height: 10, r: 3 },
              style: {
                fill: {
                  type: 'linear',
                  x: 0,
                  y: 0,
                  x2: 1,
                  y2: 0,
                  colorStops: [
                    { offset: 0, color: decrease },
                    { offset: 0.5, color: NEUTRAL_COLOR },
                    { offset: 1, color: increase },
                  ],
                },
              },
            },
            {
              type: 'text',
              x: 132,
              y: 8,
              style: {
                ...legendLabelStyle,
                text: formatSigned(colorFormatter, range),
                align: 'left',
              },
            },
          ],
        },
      ]
    : undefined;

  const echartOptions: EChartsCoreOption = {
    tooltip: {
      ...getDefaultTooltip(refs),
      show: !inContextMenu,
      trigger: 'item',
      formatter: (params: any) =>
        formatTooltip({
          params,
          numberFormatter,
          colorMetricLabel,
          colorFormatter,
        }),
    },
    series,
    ...(graphic && { graphic }),
  };
  return {
    formData,
    width,
    height,
    echartOptions,
    setDataMask,
    emitCrossFilters,
    labelMap: Object.fromEntries(columnsLabelMap),
    groupby,
    selectedValues: filterState.selectedValues || [],
    onContextMenu,
    refs,
    coltypeMapping,
  };
}

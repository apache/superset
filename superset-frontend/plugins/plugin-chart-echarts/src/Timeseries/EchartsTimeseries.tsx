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
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import {
  DTTM_ALIAS,
  BinaryQueryObjectFilterClause,
  AxisType,
  type TimeGranularity,
  getTimeFormatter,
  getColumnLabel,
  getNumberFormatter,
  LegendState,
  WithLegend,
  ensureIsArray,
  createTimeRangeFromGranularity,
  VizType,
} from '@superset-ui/core';
import { styled, useTheme } from '@apache-superset/core/theme';
import { GenericDataType } from '@apache-superset/core/common';
import { logging } from '@apache-superset/core/utils';
import type {
  ECElementEvent,
  ViewRootGroup,
} from 'echarts/types/src/util/types';
import type {
  EChartsType,
  XAxisComponentOption,
  YAxisComponentOption,
} from 'echarts';
import type GridModel from 'echarts/types/src/coord/cartesian/GridModel';
import type GlobalModel from 'echarts/types/src/model/Global';
import type ComponentModel from 'echarts/types/src/model/Component';
import {
  EchartsHandler,
  EventHandlers,
  LegendOrientation,
  LegendType,
} from '../types';
import Echart from '../components/Echart';
import ChartLegendControls, {
  getMinimumChartLegendControlsWidth,
  LEGEND_CONTROLS_GAP,
  LEGEND_CONTROLS_INSET,
  LEGEND_CONTROLS_LEGEND_TOP,
  LEGEND_CONTROLS_VERTICAL_GAP,
  LEGEND_CONTROLS_VERTICAL_OFFSET,
  LEGEND_ITEM_ROW_HEIGHT,
  useChartLegendControlsWidth,
} from '../components/ChartLegendControls';
import {
  getTimeseriesLegendMaxWidth,
  getViableTimeseriesEchartOptions,
  resolveTimeseriesGridOffset,
} from './transformers';
import {
  rebaseSeriesData,
  snapToNearestX,
  SeriesDataPoint,
} from './percentChange';
import {
  OrientationType,
  TimeseriesChartTransformedProps,
  TimeseriesCustomLegend,
} from './types';
import {
  applyHighlightOpacity,
  formatSeriesName,
  measureTextWidth,
} from '../utils/series';
import {
  getCategoryAxisValues,
  getTemporalBucketDrillByFilter,
  getTimeAxisDrillByValue,
  parseTemporalValue,
} from '../utils/xAxisDrillByFilter';
import { useLegendEventHandlers } from '../utils/legendEventHandlers';
import {
  applyAnnotationLabelLayout,
  bindAnnotationLabelLayout,
} from '../utils/annotationLayout';
import { ExtraControls } from '../components/ExtraControls';
import TimeseriesLegend from './TimeseriesLegend';
import {
  DEFAULT_HIGHLIGHT_FORM_DATA,
  TIMESERIES_CONSTANTS,
  X_AXIS_CROSS_FILTER_SOURCE,
} from '../constants';

const TIMER_DURATION = 300;
const MAX_CUSTOM_LEGEND_HEIGHT = 160;
const MAX_CUSTOM_LEGEND_HEIGHT_RATIO = 0.3;
const MIN_TIMESERIES_PLOT_HEIGHT = 80;

function getGridRect(chart: EChartsType) {
  try {
    const model = (
      chart as unknown as { getModel: () => GlobalModel }
    ).getModel();
    const grid = model.getComponent('grid', 0) as GridModel | undefined;
    return grid?.coordinateSystem?.getRect();
  } catch {
    // The grid may not be available during initialization or disposal.
    return undefined;
  }
}

function fitAxisTitle(
  axis: XAxisComponentOption | YAxisComponentOption,
  maxWidth: number,
) {
  return {
    ...axis,
    nameTruncate: { ...axis.nameTruncate, maxWidth },
    tooltip: { ...axis.tooltip, show: true },
  };
}

const ScrollLegendControlsOverlay = styled.div<{
  controlBottomOffset: number;
  controlTopOffset: number;
  controlRightOffset: number;
  orientation: LegendOrientation;
}>`
  ${({
    controlBottomOffset,
    controlRightOffset,
    controlTopOffset,
    orientation,
  }) => {
    const positions = {
      [LegendOrientation.Top]: `right: ${
        controlRightOffset + LEGEND_CONTROLS_INSET
      }px; top: ${controlTopOffset}px;`,
      [LegendOrientation.Bottom]: `right: ${LEGEND_CONTROLS_INSET}px; bottom: -4px;`,
      [LegendOrientation.Left]: `left: ${LEGEND_CONTROLS_INSET}px; bottom: ${
        controlBottomOffset
      }px;`,
      [LegendOrientation.Right]: `right: ${LEGEND_CONTROLS_INSET}px; top: ${controlTopOffset}px;`,
    };
    return `
      position: absolute;
      ${positions[orientation]}
      width: max-content;
      z-index: 2;
    `;
  }}
`;

// A point clamped to a Y-axis bound keeps its plotted coordinates on `value`
// and its source number on `originalValue`. Readers that need coordinates
// accept either the plain tuple or the wrapped shape.
const getPointTuple = (data: unknown): SeriesDataPoint | undefined => {
  if (Array.isArray(data)) {
    return data as SeriesDataPoint;
  }
  if (data && typeof data === 'object' && 'value' in data) {
    const { value } = data as { value?: unknown };
    if (Array.isArray(value)) {
      return value as SeriesDataPoint;
    }
  }
  return undefined;
};

// Bound the legend after accounting for the fixed ECharts grid reservations,
// leaving enough coordinate space for the plot itself to remain usable.
export const getTimeseriesLegendMaxHeight = (
  chartBodyHeight: number,
  grid: TimeseriesCustomLegend['grid'],
) =>
  Math.min(
    MAX_CUSTOM_LEGEND_HEIGHT,
    Math.floor(Math.max(chartBodyHeight, 0) * MAX_CUSTOM_LEGEND_HEIGHT_RATIO),
    Math.max(
      Math.floor(
        chartBodyHeight -
          resolveTimeseriesGridOffset(grid.top, chartBodyHeight) -
          resolveTimeseriesGridOffset(grid.bottom, chartBodyHeight) -
          MIN_TIMESERIES_PLOT_HEIGHT,
      ),
      0,
    ),
  );

const getTimestampFromTimeAxisValue = (value: string | number) => {
  if (typeof value === 'number') {
    return Number.isFinite(value) ? value : undefined;
  }
  const timestamp = Date.parse(value);
  if (Number.isNaN(timestamp)) {
    logging.warn('Unable to parse time axis value for cross-filtering', value);
  }
  return Number.isNaN(timestamp) ? undefined : timestamp;
};

// Day, month, and year ranges end at 23:59:59.999, so adding 1ms lands on a
// whole-second next bucket boundary. The formatter intentionally emits seconds.
const formatDateTime = (date: Date) =>
  `${[
    date.getUTCFullYear(),
    String(date.getUTCMonth() + 1).padStart(2, '0'),
    String(date.getUTCDate()).padStart(2, '0'),
  ].join('-')}T${[
    String(date.getUTCHours()).padStart(2, '0'),
    String(date.getUTCMinutes()).padStart(2, '0'),
    String(date.getUTCSeconds()).padStart(2, '0'),
  ].join(':')}`;

// Percent-change draggable baseline handle geometry, in pixels.
const BASELINE_HANDLE_WIDTH = 8;
const BASELINE_HANDLE_HALF_WIDTH = BASELINE_HANDLE_WIDTH / 2;
const BASELINE_HANDLE_STRIPE_X = 3;
const BASELINE_HANDLE_STRIPE_WIDTH = 2;

export default function EchartsTimeseries({
  formData,
  height,
  customLegend,
  width,
  echartOptions,
  groupby,
  labelMap,
  selectedValues,
  setDataMask,
  setControlValue,
  legendData = [],
  onContextMenu,
  onLegendStateChanged,
  onFocusedSeries,
  xValueFormatter,
  xAxis,
  resolvedTimeGrain,
  refs,
  emitCrossFilters,
  coltypeMapping,
  onLegendScroll,
}: TimeseriesChartTransformedProps) {
  const xAxisColumn = xAxis.column ?? xAxis.label;
  const { stack } = formData;
  const theme = useTheme();
  const echartRef = useRef<EchartsHandler | null>(null);
  const dispatchLegendAction = useCallback(
    (action: { name?: string; seriesName?: string; type: string }) => {
      echartRef.current?.getEchartInstance()?.dispatchAction(action);
    },
    [],
  );
  const showHighlightLegend = formData.showHighlightLegend ?? false;
  const deselectedSeries = useMemo<string[]>(
    () =>
      Array.isArray(formData.highlightDeselectedSeries)
        ? formData.highlightDeselectedSeries.filter(
            (name: unknown): name is string => typeof name === 'string',
          )
        : [],
    [formData.highlightDeselectedSeries],
  );
  const deselectedOpacity =
    typeof formData.highlightOpacity === 'number'
      ? formData.highlightOpacity
      : (DEFAULT_HIGHLIGHT_FORM_DATA.highlightOpacity ?? 1);
  const showHighlight =
    (formData.vizType === VizType.Line ||
      formData.vizType === VizType.Scatter) &&
    formData.showSelectorLegend !== false &&
    showHighlightLegend;
  const [highlightMode, setHighlightMode] = useState(false);
  const toggleHighlightMode = useCallback(
    () => setHighlightMode(enabled => !enabled),
    [],
  );
  const highlightActive = showHighlight && highlightMode;
  // eslint-disable-next-line no-param-reassign
  refs.echartRef = echartRef;
  const clickTimer = useRef<ReturnType<typeof setTimeout>>();

  // Draggable percent-change baseline: when the rebase view is active, a
  // vertical line is drawn on the plot; dragging it re-indexes every series
  // to the hovered point via the composable rebase, entirely client-side.
  const rebaseEnabled = Boolean(
    (formData as { rebasePercentChange?: boolean }).rebasePercentChange,
  );
  // Preserve the dragged point across resizes and legend changes.
  const baselineXRef = useRef<number | string | null>(null);
  // A full setOption clears both the graphic and the rebased series, even
  // when only the fitted title widths changed or the legend remounted Echart.
  const restoreBaseline = useCallback(() => {
    const chart = echartRef.current?.getEchartInstance?.();
    if (!chart) return undefined;

    // Always rebase from the original series in the props.
    const { series } = echartOptions as { series?: { data?: unknown[] }[] };
    const baseSeries = (series ?? []).map(s =>
      Array.isArray(s.data)
        ? s.data
            .map(getPointTuple)
            .filter((point): point is SeriesDataPoint => point !== undefined)
        : [],
    );
    // Preserve the axis' native x type: numeric for time/value axes,
    // string for category axes (coercing categories with Number() would
    // turn them into NaN and break snapping/positioning below).
    const xs = Array.from(new Set(baseSeries.flat().map(([x]) => x)));
    if (xs.length === 0) return undefined;
    if (typeof xs[0] === 'number') {
      (xs as number[]).sort((a, b) => a - b);
    }
    let baselineX =
      baselineXRef.current !== null && xs.includes(baselineXRef.current)
        ? baselineXRef.current
        : xs[0];
    baselineXRef.current = baselineX;
    // Coalesces drag updates to at most one setOption per animation
    // frame; rebasing every series on every raw pointer-move event
    // can stutter on large charts.
    let dragFrame: ReturnType<typeof requestAnimationFrame> | null = null;

    const applyBaseline = (newX: number | string) => {
      baselineX = newX;
      baselineXRef.current = newX;
      chart.setOption({
        series: baseSeries.map(data => ({
          data: rebaseSeriesData(data, newX),
        })),
      });
    };

    const drawHandle = () => {
      // Cap the handle to the plot area so it doesn't run through the
      // legend above or the axis labels below.
      const rect = getGridRect(chart);
      const gridRect = {
        top: rect?.y ?? 0,
        height: rect?.height ?? chart.getHeight(),
      };
      let px: number;
      try {
        [px] = [chart.convertToPixel({ xAxisIndex: 0 }, baselineX) as number];
      } catch {
        return;
      }
      chart.setOption({
        graphic: [
          {
            id: 'percent-change-baseline',
            // only group elements support children in the graphic API
            type: 'group',
            x: px - BASELINE_HANDLE_HALF_WIDTH,
            y: gridRect.top,
            cursor: 'ew-resize',
            draggable: true,
            z: 100,
            ondrag(this: { x: number; y: number }) {
              this.y = gridRect.top;
              const dataX = chart.convertFromPixel(
                { xAxisIndex: 0 },
                this.x + BASELINE_HANDLE_HALF_WIDTH,
              ) as number | string;
              if (dragFrame !== null) return;
              dragFrame = requestAnimationFrame(() => {
                dragFrame = null;
                const snapped = snapToNearestX(xs, dataX);
                if (snapped !== undefined && snapped !== baselineX) {
                  applyBaseline(snapped);
                }
              });
            },
            ondragend: () => drawHandle(),
            children: [
              {
                type: 'rect',
                shape: {
                  x: 0,
                  y: 0,
                  width: BASELINE_HANDLE_WIDTH,
                  height: gridRect.height,
                },
                style: { fill: theme.colorFillSecondary },
              },
              {
                type: 'rect',
                shape: {
                  x: BASELINE_HANDLE_STRIPE_X,
                  y: 0,
                  width: BASELINE_HANDLE_STRIPE_WIDTH,
                  height: gridRect.height,
                },
                style: { fill: theme.colorTextSecondary },
              },
            ],
          },
        ],
      });
    };
    if (baselineX !== xs[0]) {
      applyBaseline(baselineX);
    }
    drawHandle();

    return () => {
      if (dragFrame !== null) {
        cancelAnimationFrame(dragFrame);
      }
    };
  }, [echartOptions, theme]);
  const extraControlRef = useRef<HTMLDivElement>(null);
  const [extraControlHeight, setExtraControlHeight] = useState(0);
  useEffect(() => {
    const element = extraControlRef.current;
    if (!element) {
      setExtraControlHeight(0);
      return;
    }

    const updateHeight = () => {
      setExtraControlHeight(element.offsetHeight || 0);
    };

    updateHeight();

    if (typeof ResizeObserver === 'function') {
      const resizeObserver = new ResizeObserver(() => {
        updateHeight();
      });
      resizeObserver.observe(element);
      return () => {
        resizeObserver.disconnect();
      };
    }

    window.addEventListener('resize', updateHeight);
    return () => {
      window.removeEventListener('resize', updateHeight);
    };
  }, [formData.showExtraControls]);

  const hasDimensions = ensureIsArray(groupby).length > 0;

  const getModelInfo = (target: ViewRootGroup, globalModel: GlobalModel) => {
    let el = target;
    let model: ComponentModel | null = null;
    while (el) {
      // eslint-disable-next-line no-underscore-dangle
      const modelInfo = el.__ecComponentInfo;
      if (modelInfo != null) {
        model = globalModel.getComponent(modelInfo.mainType, modelInfo.index);
        break;
      }
      el = el.parent;
    }
    return model;
  };

  const getCrossFilterDataMask = useCallback(
    (value: string) => {
      const selected: string[] = Object.values(selectedValues);
      let values: string[];
      if (selected.includes(value)) {
        values = selected.filter(v => v !== value);
      } else {
        values = [value];
      }
      const groupbyValues = values.map(value => labelMap[value]);
      return {
        dataMask: {
          extraFormData: {
            filters:
              values.length === 0
                ? []
                : groupby.map((col, idx) => {
                    const val = groupbyValues.map(v => {
                      const metricsCount = v.length - groupby.length;
                      return v[metricsCount + idx];
                    });
                    if (val.every(vv => vv == null))
                      return {
                        col,
                        op: 'IS NULL' as const,
                      };
                    return {
                      col,
                      op: 'IN' as const,
                      val: val as (string | number | boolean)[],
                    };
                  }),
          },
          filterState: {
            label: groupbyValues.length ? groupbyValues : undefined,
            value: groupbyValues.length ? groupbyValues : null,
            selectedValues: values.length ? values : null,
          },
        },
        isCurrentValueSelected: selected.includes(value),
      };
    },
    [groupby, labelMap, selectedValues],
  );

  // Cross-filter using X-axis value when no dimensions are set (issue #25334)
  const getXAxisCrossFilterDataMask = useCallback(
    (xAxisValue: string | number) => {
      const stringValue = String(xAxisValue);
      const selected: string[] = Object.values(selectedValues);
      let values: string[];
      if (selected.includes(stringValue)) {
        values = selected.filter(v => v !== stringValue);
      } else {
        values = [stringValue];
      }
      return {
        dataMask: {
          extraFormData: {
            filters:
              values.length === 0
                ? []
                : [
                    {
                      col: xAxisColumn,
                      op: 'IN' as const,
                      val: values,
                    },
                  ],
          },
          filterState: {
            label: values.length ? values : undefined,
            value: values.length ? values : null,
            selectedValues: values.length ? values : null,
            ...(values.length && {
              crossFilterSource: X_AXIS_CROSS_FILTER_SOURCE,
            }),
          },
        },
        isCurrentValueSelected: selected.includes(stringValue),
      };
    },
    [selectedValues, xAxisColumn],
  );

  const getTimeAxisCrossFilterDataMask = useCallback(
    (clickedTimestamp: number) => {
      const filterColumn =
        xAxisColumn === DTTM_ALIAS ? formData.granularitySqla : xAxisColumn;
      const grain = resolvedTimeGrain as TimeGranularity | undefined;

      if (!filterColumn || !grain) {
        return {
          dataMask: {
            extraFormData: {
              filters: [],
            },
            filterState: {
              label: undefined,
              value: null,
              selectedValues: null,
            },
          },
          isCurrentValueSelected: false,
        };
      }

      const [start, inclusiveEnd] = createTimeRangeFromGranularity(
        new Date(clickedTimestamp),
        grain,
        false,
      );
      const exclusiveEnd = new Date(inclusiveEnd.getTime() + 1);
      const timeRange = `${formatDateTime(start)} : ${formatDateTime(exclusiveEnd)}`;
      const selected: string[] = Object.values(selectedValues);
      const isCurrentValueSelected = selected.includes(timeRange);
      const values = isCurrentValueSelected ? [] : [timeRange];

      return {
        dataMask: {
          extraFormData: {
            filters:
              values.length === 0
                ? []
                : [
                    {
                      col: filterColumn,
                      op: 'TEMPORAL_RANGE' as const,
                      val: timeRange,
                    },
                  ],
            // The backend rewrites every TEMPORAL_RANGE filter's value with the
            // query's time_range, so without this override target charts would
            // keep their own saved range and ignore the clicked bucket.
            ...(values.length ? { time_range: timeRange } : {}),
          },
          filterState: {
            label: values.length ? values : undefined,
            value: values.length ? values : null,
            selectedValues: values.length ? values : null,
            ...(values.length && {
              crossFilterSource: X_AXIS_CROSS_FILTER_SOURCE,
            }),
          },
        },
        isCurrentValueSelected,
      };
    },
    [formData.granularitySqla, resolvedTimeGrain, selectedValues, xAxisColumn],
  );

  const handleChange = useCallback(
    (value: string) => {
      if (!emitCrossFilters) {
        return;
      }
      setDataMask(getCrossFilterDataMask(value).dataMask);
    },
    [emitCrossFilters, setDataMask, getCrossFilterDataMask],
  );

  // Handle cross-filter using X-axis value when no dimensions (issue #25334)
  const handleXAxisChange = useCallback(
    (xAxisValue: string | number) => {
      if (!emitCrossFilters) {
        return;
      }
      setDataMask(getXAxisCrossFilterDataMask(xAxisValue).dataMask);
    },
    [emitCrossFilters, setDataMask, getXAxisCrossFilterDataMask],
  );

  const handleTimeAxisChange = useCallback(
    (clickedTimestamp: number) => {
      if (!emitCrossFilters) {
        return;
      }
      setDataMask(getTimeAxisCrossFilterDataMask(clickedTimestamp).dataMask);
    },
    [emitCrossFilters, setDataMask, getTimeAxisCrossFilterDataMask],
  );

  // Determine if X-axis can be used for cross-filtering (categorical axis without dimensions)
  const canCrossFilterByXAxis =
    !hasDimensions &&
    (xAxis.type === AxisType.Category || xAxis.type === AxisType.Time);
  // Axis labels always map to an x-axis value, so they can cross-filter by it
  // even when dimensions are set
  const canCrossFilterByXAxisLabel =
    xAxis.type === AxisType.Category || xAxis.type === AxisType.Time;
  const xAxisValueIndex =
    formData.orientation === OrientationType.Horizontal ? 1 : 0;
  const getXAxisValue = useCallback(
    (data: unknown, name: unknown) => {
      const point = getPointTuple(data);
      if (point) {
        const categoryAxisValue = point[xAxisValueIndex];
        if (
          typeof categoryAxisValue === 'string' ||
          typeof categoryAxisValue === 'number'
        ) {
          return categoryAxisValue;
        }
      }
      if (typeof name === 'string' || typeof name === 'number') {
        return name;
      }
      return undefined;
    },
    [xAxisValueIndex],
  );

  const legendEventHandlers = useLegendEventHandlers(
    onLegendStateChanged,
    onLegendScroll,
  );

  const eventHandlers: EventHandlers = {
    ...legendEventHandlers,
    click: props => {
      // Allow cross-filter by dimensions OR by categorical X-axis (issue #25334)
      if (!hasDimensions && !canCrossFilterByXAxis) {
        return;
      }
      if (clickTimer.current) {
        clearTimeout(clickTimer.current);
      }
      // Ensure that double-click events do not trigger single click event. So we put it in the timer.
      clickTimer.current = setTimeout(() => {
        if (hasDimensions) {
          // Cross-filter by dimension (original behavior). Axis label clicks
          // are handled by handleXAxisLabelClick.
          if (props.componentType === 'series') {
            handleChange(props.seriesName);
          }
        } else if (
          canCrossFilterByXAxis &&
          xAxis.type === AxisType.Category &&
          props.componentType === 'series'
        ) {
          // Cross-filter by X-axis value when no dimensions (issue #25334)
          const categoryAxisValue = getXAxisValue(props.data, props.name);
          if (categoryAxisValue !== undefined) {
            handleXAxisChange(categoryAxisValue);
          }
        } else if (
          canCrossFilterByXAxis &&
          xAxis.type === AxisType.Time &&
          props.componentType === 'series'
        ) {
          const timeAxisValue = getXAxisValue(props.data, props.name);
          if (timeAxisValue !== undefined) {
            const timestamp = getTimestampFromTimeAxisValue(timeAxisValue);
            if (timestamp !== undefined) {
              handleTimeAxisChange(timestamp);
            }
          }
        }
      }, TIMER_DURATION);
    },
    mouseout: () => {
      onFocusedSeries(null);
    },
    mouseover: params => {
      onFocusedSeries(params.seriesName);
    },
    contextmenu: async eventParams => {
      // Axis labels carry no series, so the dimension-based filters below
      // cannot be built from them
      if (hasDimensions && eventParams.componentType !== 'series') {
        return;
      }
      if (onContextMenu) {
        eventParams.event.stop();
        const { data, seriesName } = eventParams;
        const drillToDetailFilters: BinaryQueryObjectFilterClause[] = [];
        const drillByFilters: BinaryQueryObjectFilterClause[] = [];
        const pointerEvent = eventParams.event.event;
        const groupBy = ensureIsArray(formData.groupby);
        const seriesParts = labelMap[seriesName] ?? [];
        // a series tuple leads with its metric (or `<metric>, <offset>`)
        // part whenever more than one metric is pivoted, so only its trailing
        // dimension values map onto the groupby columns
        const values = [
          ...(eventParams.name ? [eventParams.name] : []),
          ...(groupBy.length
            ? seriesParts.slice(
                Math.max(0, seriesParts.length - groupBy.length),
              )
            : seriesParts),
        ];
        if (data && xAxis.type === AxisType.Time) {
          const timeAxisValue = getXAxisValue(data, eventParams.name);
          if (timeAxisValue !== undefined) {
            drillToDetailFilters.push({
              col:
                // if the xAxis is '__timestamp', granularity_sqla will be the column of filter
                xAxisColumn === DTTM_ALIAS
                  ? formData.granularitySqla
                  : xAxisColumn,
              grain: resolvedTimeGrain,
              op: '==',
              val: timeAxisValue,
              formattedVal: xValueFormatter(timeAxisValue),
            });
          }
        }
        [
          ...(xAxis.type === AxisType.Category && data ? [xAxisColumn] : []),
          ...groupBy,
        ].forEach((dimension, i) =>
          drillToDetailFilters.push({
            col: dimension,
            op: '==',
            val: values[i],
            formattedVal: String(values[i]),
          }),
        );
        groupBy.forEach((dimension, i) => {
          const dimensionValues = labelMap[seriesName] ?? [];

          // Skip the metric values at the beginning and get the actual dimension value
          // If we have multiple metrics, they come first, then the dimension values
          const metricsCount = dimensionValues.length - groupBy.length;
          const val = dimensionValues[metricsCount + i];

          drillByFilters.push({
            col: dimension,
            op: '==',
            val,
            formattedVal: formatSeriesName(val, {
              timeFormatter: getTimeFormatter(formData.dateFormat),
              numberFormatter: getNumberFormatter(formData.numberFormat),
              coltype: coltypeMapping?.[getColumnLabel(dimension)],
            }),
          });
        });

        // Filters for the clicked x-axis value, so Drill By can subset the
        // drilled data to the clicked bar/point rather than only the series
        const xAxisFilters: BinaryQueryObjectFilterClause[] = [];
        const xAxisCol =
          // if the xAxis is '__timestamp', granularity_sqla will be the column of filter
          xAxisColumn === DTTM_ALIAS
            ? (formData.extraFormData?.granularity_sqla ??
              formData.granularitySqla)
            : xAxisColumn;
        const isTemporalCategory =
          xAxis.type === AxisType.Category &&
          coltypeMapping?.[getColumnLabel(xAxisColumn)] ===
            GenericDataType.Temporal;
        if ((xAxis.type === AxisType.Time || isTemporalCategory) && xAxisCol) {
          // A markerless line/area event identifies the series but no point.
          // Snap its pixel coordinate to an actual bucket in that series.
          const series = ensureIsArray(echartOptions.series)[
            eventParams.seriesIndex
          ];
          const xValue = getTimeAxisDrillByValue(
            data ??
              (isTemporalCategory && eventParams.name
                ? eventParams.name
                : undefined),
            series,
            data
              ? undefined
              : echartRef.current
                  ?.getEchartInstance()
                  ?.convertFromPixel({ seriesIndex: eventParams.seriesIndex }, [
                    eventParams.event.offsetX,
                    eventParams.event.offsetY,
                  ]),
            xAxisValueIndex,
            isTemporalCategory,
            isTemporalCategory && data === undefined
              ? getCategoryAxisValues(
                  echartRef.current?.getEchartInstance(),
                  xAxisValueIndex,
                )
              : undefined,
          );
          const xAxisFilter = getTemporalBucketDrillByFilter(
            // Persist a real column for legacy charts: Explore populates
            // x_axis on edit, so '__timestamp' would stop resolving there.
            xAxisCol,
            xValue,
            resolvedTimeGrain,
            isTemporalCategory
              ? getTimeFormatter(
                  undefined,
                  resolvedTimeGrain,
                )(parseTemporalValue(xValue))
              : String(xValueFormatter(xValue as number)),
          );
          if (
            xAxisFilter &&
            (data !== undefined ||
              (isTemporalCategory && eventParams.name) ||
              xAxisFilter.grain)
          ) {
            xAxisFilters.push(xAxisFilter);
          }
        } else if (xAxis.type === AxisType.Category && xAxisCol) {
          const categoryAxisValue = getXAxisValue(data, eventParams.name);
          if (categoryAxisValue !== undefined) {
            const xAxisFilter = {
              col: xAxisCol,
              op: '==' as const,
              val: categoryAxisValue,
              formattedVal: String(categoryAxisValue),
            };
            xAxisFilters.push(xAxisFilter);
          }
        }

        // Provide cross-filter for dimensions OR categorical X-axis (issue #25334)
        let crossFilter;
        if (hasDimensions) {
          crossFilter = getCrossFilterDataMask(seriesName);
        } else if (
          canCrossFilterByXAxis &&
          xAxis.type === AxisType.Category &&
          eventParams.componentType === 'series'
        ) {
          const categoryAxisValue = getXAxisValue(data, eventParams.name);
          if (categoryAxisValue !== undefined) {
            crossFilter = getXAxisCrossFilterDataMask(categoryAxisValue);
          }
        } else if (
          canCrossFilterByXAxis &&
          xAxis.type === AxisType.Time &&
          eventParams.componentType === 'series'
        ) {
          const timeAxisValue = getXAxisValue(data, eventParams.name);
          if (timeAxisValue !== undefined) {
            const timestamp = getTimestampFromTimeAxisValue(timeAxisValue);
            if (timestamp !== undefined) {
              crossFilter = getTimeAxisCrossFilterDataMask(timestamp);
            }
          }
        }

        onContextMenu(pointerEvent.clientX, pointerEvent.clientY, {
          drillToDetail: drillToDetailFilters,
          drillBy: {
            filters: drillByFilters,
            groupbyFieldName: 'groupby',
            ...(xAxisFilters.length > 0 && { xAxisFilters }),
          },
          crossFilter,
        });
      }
    },
  };

  const handleXAxisLabelClick = useCallback(
    (event: ECElementEvent) => {
      const { value } = event;
      if (
        canCrossFilterByXAxisLabel &&
        event.targetType === 'axisLabel' &&
        (typeof value === 'string' || typeof value === 'number')
      ) {
        if (xAxis.type === AxisType.Time) {
          const timestamp = getTimestampFromTimeAxisValue(value);
          if (timestamp !== undefined) {
            handleTimeAxisChange(timestamp);
          }
        } else {
          handleXAxisChange(value);
        }
      }
    },
    [
      canCrossFilterByXAxisLabel,
      handleTimeAxisChange,
      handleXAxisChange,
      xAxis.type,
    ],
  );

  const renderedXAxis =
    formData.orientation === OrientationType.Horizontal ? 'yAxis' : 'xAxis';

  const queryEventHandlers = useMemo(
    () => [
      {
        name: 'click',
        query: renderedXAxis,
        handler: handleXAxisLabelClick,
      },
    ],
    [renderedXAxis, handleXAxisLabelClick],
  );

  const zrEventHandlers: EventHandlers = {
    dblclick: params => {
      // clear single click timer
      if (clickTimer.current) {
        clearTimeout(clickTimer.current);
      }
      const pointInPixel = [params.offsetX, params.offsetY];
      const echartInstance = echartRef.current?.getEchartInstance();
      if (echartInstance?.containPixel('grid', pointInPixel)) {
        // do not trigger if click unstacked chart's blank area
        if (!stack && params.target?.type === 'ec-polygon') return;
        // @ts-expect-error
        const globalModel = echartInstance.getModel();
        const model = getModelInfo(params.target, globalModel);
        if (model) {
          const { name } = model;
          const legendState: LegendState = legendData.reduce(
            (previous, datum) => ({
              ...previous,
              [datum]: datum === name,
            }),
            {},
          );
          onLegendStateChanged?.(legendState);
        }
      }
    },
  };

  const chartBodyHeight = Math.max(height - extraControlHeight, 0);
  const isVerticalLegend =
    customLegend?.orientation === LegendOrientation.Left ||
    customLegend?.orientation === LegendOrientation.Right;

  const customLegendMaxHeight = customLegend
    ? isVerticalLegend
      ? chartBodyHeight
      : getTimeseriesLegendMaxHeight(chartBodyHeight, customLegend.grid)
    : 0;
  const customLegendMaxWidth =
    customLegend && isVerticalLegend
      ? getTimeseriesLegendMaxWidth(width)
      : undefined;
  const shouldRenderCustomLegend =
    customLegend !== undefined &&
    (isVerticalLegend
      ? customLegendMaxWidth !== undefined && customLegendMaxWidth > 0
      : chartBodyHeight > TIMESERIES_CONSTANTS.compactChartHeight &&
        customLegendMaxHeight > 0);
  const shouldRenderScrollLegendControls =
    !customLegend &&
    height > TIMESERIES_CONSTANTS.compactChartHeight &&
    (formData.showLegend ?? true) &&
    (formData.legendType ?? LegendType.Scroll) === LegendType.Scroll &&
    !(formData.colorByPrimaryAxis && ensureIsArray(groupby).length === 0);
  const showSelectorControls = formData.showSelectorLegend !== false;
  const hasLegendControls = showSelectorControls || showHighlight;
  const legendOrientation = formData.legendOrientation ?? LegendOrientation.Top;
  // On a constrained grid wide ticks can move the Y axis (and its
  // title) to the right. Keep the selector row below the title.
  const yAxis = Array.isArray(echartOptions.yAxis)
    ? undefined
    : (echartOptions.yAxis as YAxisComponentOption | undefined);
  const bottomAxis = Array.isArray(echartOptions.xAxis)
    ? undefined
    : (echartOptions.xAxis as XAxisComponentOption | undefined);
  const topAxis = yAxis?.nameLocation === 'end' ? yAxis : undefined;
  const [titleWidths, setTitleWidths] = useState<{ x?: number; y?: number }>(
    {},
  );
  const titleFrame = useRef<number>();
  useLayoutEffect(() => () => {
    if (titleFrame.current !== undefined) {
      cancelAnimationFrame(titleFrame.current);
      titleFrame.current = undefined;
    }
  });
  const fitSideTitles = isVerticalLegend && renderedXAxis === 'xAxis';
  if (customLegend) {
    // WithLegend takes space from the canvas and containLabel shifts the
    // axes for tick labels. Only redraw if a title's available width changes.
    const labelWidth = (axis?: XAxisComponentOption | YAxisComponentOption) =>
      axis?.name
        ? Math.min(
            measureTextWidth(axis.name, theme),
            axis.nameTruncate?.maxWidth ?? Infinity,
          )
        : 0;
    const xWidth = labelWidth(bottomAxis);
    const yWidth = labelWidth(topAxis);
    const fitTitles = () => {
      const chart = echartRef.current?.getEchartInstance();
      if (!chart) return;
      const rect = getGridRect(chart);
      if (!rect) return;
      // X is centered over the plot. Long top Y titles start at the Y axis.
      const center = rect.x + rect.width / 2;
      const width = chart.getWidth();
      const xRoom = Math.max(
        1,
        Math.floor(2 * Math.min(center, width - center)),
      );
      const yRoom = Math.max(1, Math.floor(width - rect.x));
      const x = xWidth > xRoom ? xRoom : undefined;
      const y = yWidth > yRoom ? yRoom : undefined;
      if (x !== titleWidths.x || y !== titleWidths.y) setTitleWidths({ x, y });
    };
    eventHandlers.rendered = () => {
      if (!fitSideTitles || (!xWidth && !yWidth)) return;
      if (!rebaseEnabled && !formData.zoomable) {
        fitTitles();
        return;
      }
      // Rebased series and a restored zoom range can both change tick widths.
      // Only measure the final grid once those updates have settled.
      if (titleFrame.current === undefined) {
        titleFrame.current = requestAnimationFrame(() => {
          titleFrame.current = undefined;
          fitTitles();
        });
      }
    };
  }
  const rightHeaderHeight = formData.zoomable
    ? TIMESERIES_CONSTANTS.legendRightTopOffset
    : yAxis?.name && yAxis.nameLocation === 'end' && yAxis.axisLabel?.width
      ? TIMESERIES_CONSTANTS.yAxisLabelTopOffset
      : 0;
  const legendControlsTopOffset =
    rightHeaderHeight &&
    hasLegendControls &&
    legendOrientation === LegendOrientation.Right
      ? rightHeaderHeight + LEGEND_CONTROLS_VERTICAL_GAP
      : 0;
  const legendControlsRightOffset =
    formData.zoomable &&
    hasLegendControls &&
    legendOrientation === LegendOrientation.Top
      ? TIMESERIES_CONSTANTS.legendTopRightOffset
      : 0;
  const nativeLegendOption = Array.isArray(echartOptions.legend)
    ? echartOptions.legend[0]
    : echartOptions.legend;
  const leftLegendHeight = Math.min(
    (nativeLegendOption?.data?.length ?? 0) * LEGEND_ITEM_ROW_HEIGHT,
    Math.max(chartBodyHeight - 40, 0),
  );
  const { ref: scrollLegendControlsRef, width: scrollLegendControlsWidth } =
    useChartLegendControlsWidth(
      shouldRenderScrollLegendControls,
      `${showSelectorControls}:${showHighlight}`,
    );
  const legendControlsWidth = Math.max(
    scrollLegendControlsWidth,
    getMinimumChartLegendControlsWidth(showSelectorControls, showHighlight),
  );
  const legendControlsReservedWidth =
    legendControlsWidth +
    LEGEND_CONTROLS_INSET +
    LEGEND_CONTROLS_GAP +
    legendControlsRightOffset;
  const scrollLegendWidth = Math.max(width - legendControlsReservedWidth, 0);
  const chartEchartOptions = useMemo(() => {
    const options = getViableTimeseriesEchartOptions(
      echartOptions,
      chartBodyHeight,
      formData.zoomable,
    );
    // The right selector can be wider than the legend itself.
    const titleRoom = Math.max(
      0,
      scrollLegendWidth - TIMESERIES_CONSTANTS.gridOffsetLeft,
    );
    const optionsWithLegendPadding =
      shouldRenderScrollLegendControls &&
      hasLegendControls &&
      options.legend &&
      !Array.isArray(options.legend)
        ? {
            ...options,
            ...(legendOrientation === LegendOrientation.Right &&
              yAxis?.nameLocation === 'end' &&
              yAxis.nameTruncate?.maxWidth !== undefined &&
              yAxis.nameTruncate.maxWidth > titleRoom && {
                yAxis: {
                  ...yAxis,
                  nameTruncate: {
                    ...yAxis.nameTruncate,
                    maxWidth: titleRoom,
                  },
                },
              }),
            legend: {
              ...options.legend,
              ...(formData.legendOrientation === LegendOrientation.Bottom
                ? {
                    bottom: LEGEND_CONTROLS_VERTICAL_OFFSET,
                    left: 0,
                    right: legendControlsReservedWidth,
                    width: scrollLegendWidth,
                  }
                : formData.legendOrientation === LegendOrientation.Left
                  ? { bottom: 0, height: leftLegendHeight }
                  : formData.legendOrientation === LegendOrientation.Right
                    ? {
                        top:
                          LEGEND_CONTROLS_LEGEND_TOP + legendControlsTopOffset,
                      }
                    : {
                        top: LEGEND_CONTROLS_VERTICAL_OFFSET,
                        left: 0,
                        right: legendControlsReservedWidth,
                        width: scrollLegendWidth,
                      }),
            },
          }
        : options;
    if (!Array.isArray(optionsWithLegendPadding.series)) {
      return optionsWithLegendPadding;
    }

    if (
      !highlightActive ||
      deselectedSeries.length === 0 ||
      deselectedOpacity === 1
    ) {
      return optionsWithLegendPadding;
    }
    const deselected = new Set(deselectedSeries);
    const keptSeriesNames = optionsWithLegendPadding.series
      .map(series => (series as { name?: unknown })?.name)
      .filter(
        (name): name is string =>
          typeof name === 'string' && !deselected.has(name),
      );
    return {
      ...optionsWithLegendPadding,
      series: applyHighlightOpacity(
        optionsWithLegendPadding.series,
        keptSeriesNames,
        deselectedOpacity,
      ),
    };
  }, [
    chartBodyHeight,
    echartOptions,
    formData.zoomable,
    legendOrientation,
    yAxis,
    legendControlsTopOffset,
    highlightActive,
    leftLegendHeight,
    deselectedOpacity,
    deselectedSeries,
    scrollLegendControlsWidth,
    legendControlsWidth,
    legendControlsReservedWidth,
    scrollLegendWidth,
    width,
    shouldRenderScrollLegendControls,
    formData.showSelectorLegend,
  ]);
  const handleOptionsApplied = useCallback(() => {
    const cleanupBaseline = rebaseEnabled ? restoreBaseline() : undefined;
    const cleanupAnnotations = bindAnnotationLabelLayout(
      echartRef.current?.getEchartInstance?.(),
      chartEchartOptions,
    );
    return () => {
      cleanupBaseline?.();
      cleanupAnnotations?.();
    };
  }, [rebaseEnabled, restoreBaseline, chartEchartOptions]);

  useEffect(() => {
    const chart = echartRef.current?.getEchartInstance?.();
    if (chart) {
      applyAnnotationLabelLayout(chart, chartEchartOptions);
    }
  }, [chartEchartOptions, width, height]);

  const renderEchart = ({
    chartHeight,
    chartWidth,
  }: {
    chartHeight: number;
    chartWidth: number;
  }) => (
    <Echart
      ref={echartRef}
      refs={refs}
      height={chartHeight}
      width={chartWidth}
      echartOptions={
        fitSideTitles && (titleWidths.x || titleWidths.y)
          ? {
              ...chartEchartOptions,
              ...(bottomAxis &&
                titleWidths.x && {
                  xAxis: fitAxisTitle(bottomAxis, titleWidths.x),
                }),
              ...(topAxis &&
                titleWidths.y && {
                  yAxis: fitAxisTitle(topAxis, titleWidths.y),
                }),
            }
          : chartEchartOptions
      }
      onOptionsApplied={handleOptionsApplied}
      eventHandlers={eventHandlers}
      queryEventHandlers={queryEventHandlers}
      zrEventHandlers={zrEventHandlers}
      selectedValues={selectedValues}
      vizType={formData.vizType}
    />
  );

  return (
    <>
      <div ref={extraControlRef}>
        <ExtraControls formData={formData} setControlValue={setControlValue} />
      </div>
      {customLegend && shouldRenderCustomLegend ? (
        <WithLegend
          height={chartBodyHeight}
          position={customLegend.orientation}
          width={width}
          renderLegend={() => (
            <TimeseriesLegend
              {...customLegend}
              highlightMode={highlightActive}
              maxHeight={customLegendMaxHeight}
              maxWidth={customLegendMaxWidth}
              onAll={() => dispatchLegendAction({ type: 'legendAllSelect' })}
              onHover={name =>
                dispatchLegendAction({
                  seriesName: name ?? undefined,
                  type: name === null ? 'downplay' : 'highlight',
                })
              }
              onHighlightToggle={toggleHighlightMode}
              onInverse={() =>
                dispatchLegendAction({ type: 'legendInverseSelect' })
              }
              onToggle={name =>
                dispatchLegendAction({ name, type: 'legendToggleSelect' })
              }
              showHighlight={showHighlight}
            />
          )}
          renderChart={({ height: chartHeight, width: chartWidth }) =>
            renderEchart({ chartHeight, chartWidth })
          }
        />
      ) : shouldRenderScrollLegendControls ? (
        <div style={{ position: 'relative', height: chartBodyHeight, width }}>
          <ScrollLegendControlsOverlay
            data-test="scroll-legend-controls"
            ref={scrollLegendControlsRef}
            controlBottomOffset={
              formData.legendOrientation === LegendOrientation.Left
                ? leftLegendHeight + LEGEND_CONTROLS_VERTICAL_GAP
                : 0
            }
            controlTopOffset={legendControlsTopOffset}
            controlRightOffset={legendControlsRightOffset}
            orientation={legendOrientation}
          >
            <ChartLegendControls
              highlightMode={highlightActive}
              orientation={formData.legendOrientation ?? LegendOrientation.Top}
              onAll={() => dispatchLegendAction({ type: 'legendAllSelect' })}
              onHighlightToggle={toggleHighlightMode}
              onInverse={() =>
                dispatchLegendAction({ type: 'legendInverseSelect' })
              }
              overlay
              showHighlight={showHighlight}
              showSelectors={showSelectorControls}
            />
          </ScrollLegendControlsOverlay>
          {renderEchart({ chartHeight: chartBodyHeight, chartWidth: width })}
        </div>
      ) : (
        renderEchart({ chartHeight: chartBodyHeight, chartWidth: width })
      )}
    </>
  );
}

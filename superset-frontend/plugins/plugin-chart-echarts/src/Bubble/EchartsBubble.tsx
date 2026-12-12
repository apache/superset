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
import { useCallback, useMemo, useRef, useState } from 'react';
import {
  ContextMenuFilters,
  DataRecordValue,
  getColumnLabel,
  getNumberFormatter,
  getTimeFormatter,
  QueryFormColumn,
  QueryObjectFilterClause,
  WithLegend,
} from '@superset-ui/core';
import { styled } from '@apache-superset/core/theme';
import { BubbleChartTransformedProps } from './types';
import Echart from '../components/Echart';
import {
  EchartsHandler,
  EventHandlers,
  LegendOrientation,
  LegendType,
} from '../types';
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
import { useLegendEventHandlers } from '../utils/legendEventHandlers';
import { applyHighlightOpacity, formatSeriesName } from '../utils/series';
import {
  getSelectedCrossFilterKeys,
  toJsonSafeFilterValue,
} from '../utils/crossFilter';
import {
  BubbleDatum,
  ENTITY_INDEX,
  getBubbleCrossFilterDataMask,
  isBubbleDatum,
  SERIES_INDEX,
} from './crossFilter';
import { DEFAULT_HIGHLIGHT_FORM_DATA } from '../constants';
import TimeseriesLegend from '../Timeseries/TimeseriesLegend';

const ScrollLegendControlsOverlay = styled.div<{
  controlBottomOffset: number;
  orientation: LegendOrientation;
}>`
  ${({ controlBottomOffset, orientation }) => {
    const positions = {
      [LegendOrientation.Top]: `right: ${LEGEND_CONTROLS_INSET}px; top: 0;`,
      [LegendOrientation.Bottom]: `right: ${LEGEND_CONTROLS_INSET}px; bottom: -4px;`,
      [LegendOrientation.Left]: `left: ${LEGEND_CONTROLS_INSET}px; bottom: ${
        controlBottomOffset
      }px;`,
      [LegendOrientation.Right]: `right: ${LEGEND_CONTROLS_INSET}px; top: 0;`,
    };
    return `
      position: absolute;
      ${positions[orientation]}
      width: max-content;
      z-index: 2;
    `;
  }}
`;

const noop = () => {};

type BubbleEvent = {
  componentType?: string;
  data?: unknown;
  event?: { stop: () => void; event: PointerEvent };
};

function buildDrillFilters(
  entity: QueryFormColumn,
  series: QueryFormColumn | undefined,
  datum: BubbleDatum,
  dateFormat: string | undefined,
  coltypeMapping: BubbleChartTransformedProps['coltypeMapping'],
): QueryObjectFilterClause[] {
  const columns: Array<{ col: QueryFormColumn; value: DataRecordValue }> = [
    { col: entity, value: datum[ENTITY_INDEX] },
  ];
  if (series) {
    columns.push({ col: series, value: datum[SERIES_INDEX] });
  }
  const timeFormatter = getTimeFormatter(dateFormat);
  const numberFormatter = getNumberFormatter();
  return columns.map(({ col, value }) => {
    const formattedVal = formatSeriesName(value, {
      timeFormatter,
      numberFormatter,
      coltype: coltypeMapping?.[getColumnLabel(col)],
    });
    if (value == null) {
      return { col, op: 'IS NULL' as const, formattedVal };
    }
    return {
      col,
      op: '==' as const,
      val: toJsonSafeFilterValue(value),
      formattedVal,
    };
  });
}

export default function EchartsBubble(props: BubbleChartTransformedProps) {
  const {
    height,
    width,
    echartOptions,
    refs,
    formData,
    customLegend,
    emitCrossFilters,
    filterState,
    setDataMask = noop,
    onContextMenu,
    coltypeMapping,
    onLegendStateChanged,
    onLegendScroll,
  } = props;
  const { entity, series, dateFormat } = formData;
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
    formData.showSelectorLegend !== false &&
    (formData.showHighlightLegend ?? false);
  const [highlightMode, setHighlightMode] = useState(false);
  const toggleHighlightMode = useCallback(
    () => setHighlightMode(enabled => !enabled),
    [],
  );
  const highlightActive = showHighlight && highlightMode;
  const echartRef = useRef<EchartsHandler | null>(null);
  refs.echartRef = echartRef;
  const dispatchLegendAction = useCallback(
    (action: { name?: string; seriesName?: string; type: string }) => {
      echartRef.current?.getEchartInstance()?.dispatchAction(action);
    },
    [],
  );
  const shouldRenderScrollLegendControls =
    !customLegend &&
    height > 80 &&
    formData.showLegend !== false &&
    (formData.legendType ?? LegendType.Scroll) === LegendType.Scroll &&
    [
      LegendOrientation.Top,
      LegendOrientation.Bottom,
      LegendOrientation.Left,
      LegendOrientation.Right,
    ].includes(formData.legendOrientation ?? LegendOrientation.Top);
  const showSelectorControls = formData.showSelectorLegend !== false;
  const hasLegendControls = showSelectorControls || showHighlight;
  const nativeLegendOption = Array.isArray(echartOptions.legend)
    ? echartOptions.legend[0]
    : echartOptions.legend;
  const leftLegendHeight = Math.min(
    (nativeLegendOption?.data?.length ?? 0) * LEGEND_ITEM_ROW_HEIGHT,
    Math.max(height - 40, 0),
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
    legendControlsWidth + LEGEND_CONTROLS_INSET + LEGEND_CONTROLS_GAP;
  const scrollLegendWidth = Math.max(width - legendControlsReservedWidth, 0);
  const chartEchartOptions = useMemo(() => {
    const optionsWithLegendPadding =
      shouldRenderScrollLegendControls &&
      hasLegendControls &&
      echartOptions.legend &&
      !Array.isArray(echartOptions.legend)
        ? {
            ...echartOptions,
            legend: {
              ...echartOptions.legend,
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
                        top: LEGEND_CONTROLS_LEGEND_TOP,
                      }
                    : {
                        top: LEGEND_CONTROLS_VERTICAL_OFFSET,
                        left: 0,
                        right: legendControlsReservedWidth,
                        width: scrollLegendWidth,
                      }),
            },
          }
        : echartOptions;
    if (
      !highlightActive ||
      deselectedSeries.length === 0 ||
      deselectedOpacity === 1 ||
      !Array.isArray(optionsWithLegendPadding.series)
    ) {
      return optionsWithLegendPadding;
    }

    const deselected = new Set(deselectedSeries);
    const keptSeriesNames = optionsWithLegendPadding.series
      .map(seriesOption => (seriesOption as { name?: unknown })?.name)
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
    deselectedOpacity,
    deselectedSeries,
    echartOptions,
    highlightActive,
    leftLegendHeight,
    hasLegendControls,
    scrollLegendControlsWidth,
    legendControlsWidth,
    legendControlsReservedWidth,
    scrollLegendWidth,
    width,
    shouldRenderScrollLegendControls,
  ]);

  const crossFilterHandlers: EventHandlers = useMemo(() => {
    const selectedKeys = getSelectedCrossFilterKeys(
      filterState?.selectedValues,
    );
    const seriesColumn = series || undefined;

    const crossFilterFor = (datum: BubbleDatum) =>
      getBubbleCrossFilterDataMask({
        entity,
        series: seriesColumn,
        datum,
        selectedKeys,
        coltypeMapping,
        dateFormat,
      });

    return {
      click: (event: BubbleEvent) => {
        if (!emitCrossFilters || !isBubbleDatum(event.data)) {
          return;
        }
        const { dataMask } = crossFilterFor(event.data);
        setDataMask(dataMask);
      },
      contextmenu: (event: BubbleEvent) => {
        if (!onContextMenu || !isBubbleDatum(event.data)) {
          return;
        }
        event.event?.stop();
        const pointerEvent = event.event?.event;
        if (!pointerEvent) {
          return;
        }
        // The context menu types only binary operators. IS NULL is unary, and
        // both drill paths forward `op` to the query unchanged.
        const drillFilters = buildDrillFilters(
          entity,
          seriesColumn,
          event.data,
          dateFormat,
          coltypeMapping,
        ) as NonNullable<ContextMenuFilters['drillToDetail']>;
        onContextMenu(pointerEvent.clientX, pointerEvent.clientY, {
          drillToDetail: drillFilters,
          crossFilter: crossFilterFor(event.data),
          drillBy: {
            filters: drillFilters,
            groupbyFieldName: 'entity',
          },
        });
      },
    };
  }, [
    coltypeMapping,
    dateFormat,
    emitCrossFilters,
    entity,
    filterState?.selectedValues,
    onContextMenu,
    series,
    setDataMask,
  ]);

  const legendEventHandlers = useLegendEventHandlers(
    onLegendStateChanged,
    onLegendScroll,
  );
  const eventHandlers = {
    ...legendEventHandlers,
    ...crossFilterHandlers,
  };
  const renderChart = (chartHeight: number, chartWidth: number) => (
    <Echart
      ref={echartRef}
      height={chartHeight}
      width={chartWidth}
      echartOptions={chartEchartOptions}
      eventHandlers={eventHandlers}
      refs={refs}
      vizType={formData.vizType}
    />
  );

  if (!customLegend) {
    if (shouldRenderScrollLegendControls) {
      return (
        <div style={{ position: 'relative', height, width }}>
          <ScrollLegendControlsOverlay
            ref={scrollLegendControlsRef}
            controlBottomOffset={
              formData.legendOrientation === LegendOrientation.Left
                ? leftLegendHeight + LEGEND_CONTROLS_VERTICAL_GAP
                : 0
            }
            orientation={formData.legendOrientation ?? LegendOrientation.Top}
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
          {renderChart(height, width)}
        </div>
      );
    }
    return renderChart(height, width);
  }

  const isVerticalLegend =
    customLegend.orientation === LegendOrientation.Left ||
    customLegend.orientation === LegendOrientation.Right;
  const maxHeight = isVerticalLegend
    ? height
    : Math.min(160, Math.floor(Math.max(height, 0) * 0.3));
  const maxWidth = isVerticalLegend
    ? Math.floor(Math.max(width, 0) * 0.4)
    : undefined;
  const shouldRenderCustomLegend =
    customLegend.items.length > 0 &&
    (isVerticalLegend ? maxWidth !== undefined && maxWidth > 0 : maxHeight > 0);

  if (!shouldRenderCustomLegend) {
    return renderChart(height, width);
  }

  return (
    <WithLegend
      height={height}
      position={customLegend.orientation}
      width={width}
      renderLegend={() => (
        <TimeseriesLegend
          {...customLegend}
          highlightMode={highlightActive}
          maxHeight={maxHeight}
          maxWidth={maxWidth}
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
        renderChart(chartHeight, chartWidth)
      }
    />
  );
}

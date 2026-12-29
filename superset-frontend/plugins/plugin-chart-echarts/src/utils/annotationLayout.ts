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
import type { EChartsCoreOption, EChartsType } from 'echarts';
import type GridModel from 'echarts/types/src/coord/cartesian/GridModel';
import type GlobalModel from 'echarts/types/src/model/Global';

const EVENT_SERIES_PREFIX = 'Event - ';
const INTERVAL_SERIES_PREFIX = 'Interval - ';
const BASE_DISTANCE = 5;
const DEFAULT_FONT_SIZE = 12;
const DEFAULT_PADDING: [number, number] = [3, 6];
const LINE_HEIGHT_RATIO = 1.25;
const APPROX_CHAR_WIDTH_RATIO = 0.62;
const LANE_GAP_PX = 4;

type AxisDatum = {
  name?: string;
  xAxis?: string | number;
  yAxis?: string | number;
  label?: Record<string, unknown>;
  emphasis?: Record<string, unknown>;
};

type AnnotationLabelOption = {
  show?: boolean;
  fontSize?: number;
  padding?: number | number[];
};

type AnnotationSeriesOption = {
  id?: string;
  markLine?: {
    label?: AnnotationLabelOption;
    data?: AxisDatum[];
  };
  markArea?: {
    label?: AnnotationLabelOption;
    data?: [AxisDatum, AxisDatum][];
  };
};

type GridRect = {
  x: number;
  y: number;
  width: number;
  height: number;
};

function isGridRect(value: unknown): value is GridRect {
  return (
    typeof value === 'object' &&
    value !== null &&
    'x' in value &&
    'y' in value &&
    'width' in value &&
    'height' in value &&
    typeof value.x === 'number' &&
    Number.isFinite(value.x) &&
    typeof value.y === 'number' &&
    Number.isFinite(value.y) &&
    typeof value.width === 'number' &&
    Number.isFinite(value.width) &&
    typeof value.height === 'number' &&
    Number.isFinite(value.height)
  );
}

export interface AnnotationLabelItem {
  kind: 'event' | 'interval';
  seriesId: string;
  dataIndex: number;
  text: string;
  /** Primary pixel anchor: event line X (vertical) or Y (horizontal). */
  anchorPx: number;
  /** Secondary pixel anchor for intervals: end X (vertical) or Y (horizontal). */
  endPx?: number;
  fontSize?: number;
  padding?: [number, number];
  /** Optional explicit box dimensions for deterministic layout testing. */
  width?: number;
  height?: number;
}

export interface AnnotationLabelPlacement {
  kind: 'event' | 'interval';
  seriesId: string;
  dataIndex: number;
  lane: number;
  /** Distance/offset in pixels along the stacking axis. */
  offset: number;
}

const lastAppliedLayoutKey = new WeakMap<EChartsType, string>();

function normalizePadding(padding?: number | number[]): [number, number] {
  if (typeof padding === 'number') {
    return [padding, padding];
  }
  if (Array.isArray(padding)) {
    const vertical = padding[0] ?? DEFAULT_PADDING[0];
    const horizontal = padding[1] ?? vertical;
    return [vertical, horizontal];
  }
  return DEFAULT_PADDING;
}

function measureLineWidth(text: string, fontSize: number): number {
  if (typeof document !== 'undefined') {
    const context = document.createElement('canvas').getContext('2d');
    if (context) {
      context.font = `bold ${fontSize}px sans-serif`;
      const measured = context.measureText(text).width;
      if (Number.isFinite(measured) && measured > 0) {
        return measured;
      }
    }
  }
  return text.length * fontSize * APPROX_CHAR_WIDTH_RATIO;
}

function measureLabelBox(item: AnnotationLabelItem): {
  width: number;
  height: number;
} {
  if (item.width !== undefined && item.height !== undefined) {
    return { width: item.width, height: item.height };
  }
  const fontSize = item.fontSize ?? DEFAULT_FONT_SIZE;
  const [padY, padX] = item.padding ?? DEFAULT_PADDING;
  const lines = (item.text || '').split('\n');
  const maxLineWidth = lines.reduce(
    (max, line) => Math.max(max, measureLineWidth(line, fontSize)),
    0,
  );
  const lineHeight = Math.ceil(fontSize * LINE_HEIGHT_RATIO);
  return {
    width: item.width ?? Math.ceil(maxLineWidth) + padX * 2,
    height: item.height ?? lines.length * lineHeight + padY * 2,
  };
}

function normalizeZero(value: number): number {
  return value === 0 ? 0 : value;
}

/**
 * Converts a right-edge-relative lane offset into a horizontal `markArea`
 * `label.offset[0]` shift relative to the grid center. When the label fits
 * inside `gridWidth - 2 * BASE_DISTANCE`, the shift is clamped to keep the
 * full span within `[gridLeft + BASE_DISTANCE, gridRight - BASE_DISTANCE]`.
 * When `labelWidth > gridWidth - 2 * BASE_DISTANCE`, preventing clipping is
 * mathematically impossible; the label right edge is anchored at
 * `gridRight - BASE_DISTANCE` to stay consistent with `markLine`.
 */
function getHorizontalMarkAreaOffsetX(
  offset: number,
  labelWidth: number,
  gridWidth: number | undefined,
): number {
  if (gridWidth === undefined || !Number.isFinite(gridWidth)) {
    return normalizeZero(-(offset - BASE_DISTANCE));
  }
  const maxDx = gridWidth / 2 - labelWidth / 2 - BASE_DISTANCE;
  const availableWidth = gridWidth - 2 * BASE_DISTANCE;
  if (availableWidth <= 0 || labelWidth > availableWidth) {
    // Label exceeds the padded grid width so left-edge clipping cannot be
    // avoided; anchor the right edge consistently with markLine.
    return normalizeZero(maxDx);
  }
  const minDx = BASE_DISTANCE + labelWidth / 2 - gridWidth / 2;
  const rawDx = gridWidth / 2 - offset - labelWidth / 2;
  return normalizeZero(Math.min(Math.max(rawDx, minDx), maxDx));
}

function getLabelSpan(
  item: AnnotationLabelItem,
  box: { width: number; height: number },
  isHorizontal: boolean,
): [number, number] {
  if (isHorizontal) {
    // Both insideEndBottom (markLine) and insideTop (markArea) align their
    // top edge at anchorPx + BASE_DISTANCE on horizontal charts.
    const top =
      item.kind === 'interval' && item.endPx !== undefined
        ? Math.min(item.anchorPx, item.endPx) + BASE_DISTANCE
        : item.anchorPx + BASE_DISTANCE;
    return [top, top + box.height];
  }
  if (item.kind === 'interval' && item.endPx !== undefined) {
    const center = (item.anchorPx + item.endPx) / 2;
    return [center - box.width / 2, center + box.width / 2];
  }
  // Vertical markLine insideEndBottom right-aligns to anchorPx - BASE_DISTANCE.
  const right = item.anchorPx - BASE_DISTANCE;
  return [right - box.width, right];
}

function spansOverlap(
  a: [number, number],
  b: [number, number],
  gap: number,
): boolean {
  return a[0] < b[1] + gap && b[0] < a[1] + gap;
}

function getLaneOverlap(
  occupied: [number, number][],
  span: [number, number],
): number {
  return occupied.reduce((total, occ) => {
    const overlap = Math.min(occ[1], span[1]) - Math.max(occ[0], span[0]);
    return overlap > 0 ? total + overlap : total;
  }, 0);
}

/**
 * Greedily packs visible Event and Interval annotation labels into bounded
 * lanes using measured label dimensions and pixel anchors. Reuses the lowest
 * non-overlapping lane first; when no additional in-bounds lane fits,
 * collision-free placement is impossible, so it reuses the in-bounds lane
 * with the least overlap instead of clipping past `maxExtent`.
 */
export function computeAnnotationLabelPlacements(
  items: AnnotationLabelItem[],
  options: { isHorizontal?: boolean; maxExtent?: number } = {},
): AnnotationLabelPlacement[] {
  const { isHorizontal = false, maxExtent } = options;
  if (items.length === 0) {
    return [];
  }

  const measured = items.map(item => {
    const box = measureLabelBox(item);
    const span = getLabelSpan(item, box, isHorizontal);
    return { item, box, span };
  });

  // Place interval labels first so they stay anchored near the top edge,
  // then order deterministically along the collision axis.
  measured.sort((a, b) => {
    if (a.item.kind !== b.item.kind) {
      return a.item.kind === 'interval' ? -1 : 1;
    }
    return (
      a.span[0] - b.span[0] ||
      a.span[1] - b.span[1] ||
      a.item.seriesId.localeCompare(b.item.seriesId) ||
      a.item.dataIndex - b.item.dataIndex
    );
  });

  const lanes: { occupied: [number, number][]; maxSize: number }[] = [];
  const assigned: {
    item: AnnotationLabelItem;
    lane: number;
    size: number;
  }[] = [];

  measured.forEach(({ item, box, span }) => {
    const size = isHorizontal ? box.width : box.height;
    let laneIndex = lanes.findIndex(lane =>
      lane.occupied.every(occ => !spansOverlap(occ, span, LANE_GAP_PX)),
    );
    if (laneIndex === -1) {
      const nextOffset = lanes.reduce(
        (acc, lane) => acc + lane.maxSize + LANE_GAP_PX,
        BASE_DISTANCE,
      );
      const canAddLane =
        maxExtent === undefined ||
        !Number.isFinite(maxExtent) ||
        lanes.length === 0 ||
        nextOffset + size <= maxExtent - BASE_DISTANCE;

      if (canAddLane) {
        laneIndex = lanes.length;
        lanes.push({ occupied: [], maxSize: 0 });
      } else {
        // No additional in-bounds row fits, so collision-free placement is
        // mathematically impossible here; reuse the in-bounds lane with the
        // least overlap instead of adding unbounded rows that clip off-plot
        // or collapse onto a single clamped edge.
        let bestOverlap = Infinity;
        let bestCount = Infinity;
        lanes.forEach((lane, idx) => {
          const overlap = getLaneOverlap(lane.occupied, span);
          if (
            overlap < bestOverlap ||
            (overlap === bestOverlap && lane.occupied.length < bestCount)
          ) {
            bestOverlap = overlap;
            bestCount = lane.occupied.length;
            laneIndex = idx;
          }
        });
      }
    }
    lanes[laneIndex].occupied.push(span);
    lanes[laneIndex].maxSize = Math.max(lanes[laneIndex].maxSize, size);
    assigned.push({ item, lane: laneIndex, size });
  });

  const laneOffsets: number[] = [];
  let cursor = BASE_DISTANCE;
  lanes.forEach(lane => {
    laneOffsets.push(cursor);
    cursor += lane.maxSize + LANE_GAP_PX;
  });

  return assigned.map(({ item, lane, size }) => {
    let offset = laneOffsets[lane];
    if (maxExtent !== undefined && Number.isFinite(maxExtent)) {
      const maxOffset = Math.max(BASE_DISTANCE, maxExtent - size - BASE_DISTANCE);
      offset = Math.min(offset, maxOffset);
    }
    return {
      kind: item.kind,
      seriesId: item.seriesId,
      dataIndex: item.dataIndex,
      lane,
      offset,
    };
  });
}

function getGridRect(chart: EChartsType): GridRect | undefined {
  try {
    const model = (
      chart as unknown as { getModel?: () => GlobalModel }
    ).getModel?.();
    const grid = model?.getComponent('grid', 0) as GridModel | undefined;
    const rect: unknown = grid?.coordinateSystem?.getRect();
    return isGridRect(rect) ? rect : undefined;
  } catch {
    return undefined;
  }
}

function toPixel(
  chart: EChartsType,
  axisKey: 'xAxisIndex' | 'yAxisIndex',
  value: string | number | undefined,
): number | undefined {
  if (value === undefined || typeof chart.convertToPixel !== 'function') {
    return undefined;
  }
  try {
    const pixel = chart.convertToPixel({ [axisKey]: 0 }, value);
    return typeof pixel === 'number' && Number.isFinite(pixel)
      ? pixel
      : undefined;
  } catch {
    return undefined;
  }
}

function withLabelDistance(
  datum: AxisDatum,
  prop: 'distance' | 'offset',
  value: number | [number, number],
): AxisDatum {
  const prevEmphasis = datum.emphasis ?? {};
  const prevEmphasisLabel =
    (prevEmphasis.label as Record<string, unknown> | undefined) ?? {};
  return {
    ...datum,
    label: {
      ...(datum.label ?? {}),
      [prop]: value,
    },
    emphasis: {
      ...prevEmphasis,
      label: {
        ...prevEmphasisLabel,
        [prop]: value,
      },
    },
  };
}

/**
 * Computes and applies non-overlapping label positions for visible Event
 * (`markLine`) and Interval (`markArea`) annotation series using public
 * ECharts pixel-conversion APIs.
 */
export function applyAnnotationLabelLayout(
  chart: EChartsType,
  echartOptions: EChartsCoreOption,
  { force = false }: { force?: boolean } = {},
): void {
  if (
    !chart ||
    typeof chart.setOption !== 'function' ||
    typeof chart.convertToPixel !== 'function'
  ) {
    return;
  }

  const seriesList = Array.isArray(echartOptions.series)
    ? (echartOptions.series as AnnotationSeriesOption[])
    : [];

  const annotationSeries = seriesList.filter(
    series =>
      (series.id?.startsWith(EVENT_SERIES_PREFIX) &&
        series.markLine?.label?.show === true &&
        Array.isArray(series.markLine.data) &&
        series.markLine.data.length > 0) ||
      (series.id?.startsWith(INTERVAL_SERIES_PREFIX) &&
        series.markArea?.label?.show === true &&
        Array.isArray(series.markArea.data) &&
        series.markArea.data.length > 0),
  );

  if (annotationSeries.length === 0) {
    lastAppliedLayoutKey.delete(chart);
    return;
  }

  const gridRect = getGridRect(chart);
  const items: AnnotationLabelItem[] = [];
  let isHorizontal = false;

  annotationSeries.forEach(series => {
    const seriesId = series.id as string;
    if (series.markLine?.data && series.markLine.label?.show) {
      const { fontSize, padding } = series.markLine.label;
      series.markLine.data.forEach((datum, dataIndex) => {
        const horizontal = datum.yAxis !== undefined;
        if (horizontal) isHorizontal = true;
        const anchorPx = toPixel(
          chart,
          horizontal ? 'yAxisIndex' : 'xAxisIndex',
          horizontal ? datum.yAxis : datum.xAxis,
        );
        if (anchorPx === undefined) return;
        if (gridRect) {
          const min = horizontal ? gridRect.y : gridRect.x;
          const max = min + (horizontal ? gridRect.height : gridRect.width);
          if (anchorPx < min || anchorPx > max) return;
        }
        items.push({
          kind: 'event',
          seriesId,
          dataIndex,
          text: datum.name ?? '',
          anchorPx,
          fontSize,
          padding: normalizePadding(padding),
        });
      });
    } else if (series.markArea?.data && series.markArea.label?.show) {
      const { fontSize, padding } = series.markArea.label;
      series.markArea.data.forEach((pair, dataIndex) => {
        const [start, end] = pair;
        const horizontal = start.yAxis !== undefined;
        if (horizontal) isHorizontal = true;
        const axisKey = horizontal ? 'yAxisIndex' : 'xAxisIndex';
        const rawStartPx = toPixel(
          chart,
          axisKey,
          horizontal ? start.yAxis : start.xAxis,
        );
        const rawEndPx = toPixel(
          chart,
          axisKey,
          horizontal ? end.yAxis : end.xAxis,
        );
        if (rawStartPx === undefined || rawEndPx === undefined) return;
        let anchorPx = Math.min(rawStartPx, rawEndPx);
        let endPx = Math.max(rawStartPx, rawEndPx);
        if (gridRect) {
          const min = horizontal ? gridRect.y : gridRect.x;
          const max = min + (horizontal ? gridRect.height : gridRect.width);
          if (endPx < min || anchorPx > max) return;
          anchorPx = Math.max(anchorPx, min);
          endPx = Math.min(endPx, max);
        }
        items.push({
          kind: 'interval',
          seriesId,
          dataIndex,
          text: start.name ?? '',
          anchorPx,
          endPx,
          fontSize,
          padding: normalizePadding(padding),
        });
      });
    }
  });

  if (items.length === 0) {
    lastAppliedLayoutKey.delete(chart);
    return;
  }

  const maxExtent = gridRect
    ? isHorizontal
      ? gridRect.width
      : gridRect.height
    : undefined;
  const placements = computeAnnotationLabelPlacements(items, {
    isHorizontal,
    maxExtent,
  });

  const offsetsBySeries = new Map<string, Map<number, number>>();
  placements.forEach(placement => {
    let map = offsetsBySeries.get(placement.seriesId);
    if (!map) {
      map = new Map();
      offsetsBySeries.set(placement.seriesId, map);
    }
    map.set(placement.dataIndex, placement.offset);
  });

  const intervalWidthsBySeries = new Map<string, Map<number, number>>();
  const intervalOffsetsXBySeries = new Map<string, Map<number, number>>();
  if (isHorizontal) {
    items.forEach(item => {
      if (item.kind !== 'interval') return;
      let widthMap = intervalWidthsBySeries.get(item.seriesId);
      if (!widthMap) {
        widthMap = new Map();
        intervalWidthsBySeries.set(item.seriesId, widthMap);
      }
      const labelWidth = measureLabelBox(item).width;
      widthMap.set(item.dataIndex, labelWidth);

      const offset = offsetsBySeries.get(item.seriesId)?.get(item.dataIndex);
      if (offset === undefined) return;
      let offsetXMap = intervalOffsetsXBySeries.get(item.seriesId);
      if (!offsetXMap) {
        offsetXMap = new Map();
        intervalOffsetsXBySeries.set(item.seriesId, offsetXMap);
      }
      offsetXMap.set(
        item.dataIndex,
        getHorizontalMarkAreaOffsetX(offset, labelWidth, gridRect?.width),
      );
    });
  }

  const keyParts = placements
    .map(p => {
      if (isHorizontal && p.kind === 'interval') {
        const labelWidth =
          intervalWidthsBySeries.get(p.seriesId)?.get(p.dataIndex) ?? 0;
        const offsetX =
          intervalOffsetsXBySeries.get(p.seriesId)?.get(p.dataIndex) ?? 0;
        return `${p.kind}:${p.seriesId}:${p.dataIndex}:${p.offset}:w=${labelWidth}:dx=${offsetX}`;
      }
      return `${p.kind}:${p.seriesId}:${p.dataIndex}:${p.offset}`;
    })
    .sort();
  if (isHorizontal) {
    keyParts.push(`gridWidth:${gridRect?.width ?? 'none'}`);
  }
  const placementKey = keyParts.join('|');

  if (!force && lastAppliedLayoutKey.get(chart) === placementKey) {
    return;
  }
  lastAppliedLayoutKey.set(chart, placementKey);

  const patches: Record<string, unknown>[] = [];
  annotationSeries.forEach(series => {
    const seriesId = series.id as string;
    const offsets = offsetsBySeries.get(seriesId);
    if (!offsets) return;

    if (series.markLine?.data) {
      patches.push({
        id: seriesId,
        markLine: {
          data: series.markLine.data.map((datum, index) => {
            const offset = offsets.get(index);
            if (offset === undefined) return datum;
            const distance: [number, number] = isHorizontal
              ? [offset, BASE_DISTANCE]
              : [BASE_DISTANCE, offset];
            return withLabelDistance(datum, 'distance', distance);
          }),
        },
      });
    } else if (series.markArea?.data) {
      patches.push({
        id: seriesId,
        markArea: {
          data: series.markArea.data.map(([start, end], index) => {
            const offset = offsets.get(index);
            if (offset === undefined) return [start, end];
            if (isHorizontal) {
              const offsetX =
                intervalOffsetsXBySeries.get(seriesId)?.get(index) ?? 0;
              return [withLabelDistance(start, 'offset', [offsetX, 0]), end];
            }
            return [withLabelDistance(start, 'distance', offset), end];
          }),
        },
      });
    }
  });

  if (patches.length > 0) {
    chart.setOption({ series: patches }, { notMerge: false });
  }
}

/**
 * Applies annotation label layout immediately and re-applies on `datazoom`,
 * returning a cleanup callback for `Echart`'s `onOptionsApplied` lifecycle.
 */
export function bindAnnotationLabelLayout(
  chart: EChartsType | undefined,
  echartOptions: EChartsCoreOption,
): (() => void) | undefined {
  if (!chart) {
    return undefined;
  }
  applyAnnotationLabelLayout(chart, echartOptions, { force: true });
  const handleDataZoom = () => {
    applyAnnotationLabelLayout(chart, echartOptions);
  };
  chart.on?.('datazoom', handleDataZoom);
  return () => {
    if (!chart.isDisposed?.()) {
      chart.off?.('datazoom', handleDataZoom);
    }
  };
}

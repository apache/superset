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
import { ArcLayer } from '@deck.gl/layers';
import { getMetricLabel, JsonObject, QueryFormData } from '@superset-ui/core';
import { COLOR_SCHEME_TYPES } from '../../utilities/utils';
import { PRIMARY_COLOR } from '../../utilities/controls';
import { commonLayerProps } from '../common';
import { GetLayerType, createCategoricalDeckGLComponent } from '../../factory';
import { Point } from '../../types';
import TooltipRow from '../../TooltipRow';
import {
  createTooltipContent,
  CommonTooltipRows,
} from '../../utilities/tooltipUtils';
import { HIGHLIGHT_COLOR_ARRAY, TRANSPARENT_COLOR_ARRAY } from '../../utils';

interface ArcDataItem {
  width?: number;
  widthRatio?: number;
  sourceColor?: number[];
  targetColor?: number[];
  color?: number[];
  sourcePosition: number[];
  targetPosition: number[];
  [key: string]: unknown;
}

export function getPoints(data: JsonObject[]) {
  const points: Point[] = [];
  data.forEach(d => {
    points.push(d.sourcePosition);
    points.push(d.targetPosition);
  });

  return points;
}

const DEFAULT_ARC_WIDTH = 3;
const DEFAULT_MIN_ARC_WIDTH = 1;
const DEFAULT_MAX_ARC_WIDTH = 10;

function toWidth(value: unknown, fallback: number): number {
  if (value === null || value === undefined || value === '') return fallback;
  const width = Number(value);
  return Number.isFinite(width) && width >= 0 ? width : fallback;
}

/**
 * Width accessor for the arcs. With a width metric, each arc's `widthRatio`
 * (its value scaled to 0..1 over the full result in transformProps) maps
 * linearly onto the Minimum/Maximum Width controls, and arcs with no value use
 * the minimum. Without a width metric every arc uses the fixed Stroke Width.
 */
export function getArcWidth(
  formData: QueryFormData,
): number | ((d: ArcDataItem) => number) {
  if (!formData.width_metric) {
    return Number(formData.stroke_width) || DEFAULT_ARC_WIDTH;
  }
  const minWidth = toWidth(formData.min_width, DEFAULT_MIN_ARC_WIDTH);
  const maxWidth = Math.max(
    minWidth,
    toWidth(formData.max_width, DEFAULT_MAX_ARC_WIDTH),
  );
  return (d: ArcDataItem) =>
    d.widthRatio === undefined
      ? minWidth
      : minWidth + d.widthRatio * (maxWidth - minWidth);
}

function setTooltipContent(formData: QueryFormData) {
  const widthMetricLabel = formData.width_metric
    ? getMetricLabel(formData.width_metric)
    : undefined;
  const defaultTooltipGenerator = (o: JsonObject) => (
    <div className="deckgl-tooltip">
      {CommonTooltipRows.arcPositions(o)}
      {CommonTooltipRows.category(o)}
      {widthMetricLabel && o.object?.width !== undefined && (
        <TooltipRow
          label={`${widthMetricLabel}: `}
          value={`${o.object.width}`}
        />
      )}
    </div>
  );

  return createTooltipContent(formData, defaultTooltipGenerator);
}

export const getLayer: GetLayerType<ArcLayer> = function ({
  formData,
  payload,
  setTooltip,
  filterState,
  setDataMask,
  onContextMenu,
  emitCrossFilters,
}) {
  const fd = formData;
  const data = payload.data.features;
  // Fall back to the control-panel defaults when the color pickers are absent.
  // Sub-slices rendered inside deck.gl Multiple Layers arrive as raw saved form
  // data without control-default hydration, and some saved charts (e.g. the Arc
  // example) never persisted target_color_picker, which would otherwise crash
  // the color accessors on `undefined`.
  const sc = fd.color_picker ?? PRIMARY_COLOR;
  const tc = fd.target_color_picker ?? PRIMARY_COLOR;

  const colorSchemeType = fd.color_scheme_type;

  return new ArcLayer({
    data,
    getSourceColor: (d: ArcDataItem): [number, number, number, number] => {
      if (colorSchemeType === COLOR_SCHEME_TYPES.fixed_color) {
        return [sc.r, sc.g, sc.b, 255 * sc.a];
      }
      return (d.sourceColor || d.color || [sc.r, sc.g, sc.b, 255 * sc.a]) as [
        number,
        number,
        number,
        number,
      ];
    },
    getTargetColor: (d: ArcDataItem): [number, number, number, number] => {
      if (colorSchemeType === COLOR_SCHEME_TYPES.fixed_color) {
        return [tc.r, tc.g, tc.b, 255 * tc.a];
      }
      return (d.targetColor || d.color || [tc.r, tc.g, tc.b, 255 * tc.a]) as [
        number,
        number,
        number,
        number,
      ];
    },
    id: `path-layer-${fd.slice_id}` as const,
    getWidth: getArcWidth(fd),
    ...commonLayerProps({
      formData: fd,
      setTooltip,
      setTooltipContent: setTooltipContent(fd),
      onContextMenu,
      setDataMask,
      filterState,
      emitCrossFilters,
    }),
    opacity: filterState?.value ? 0.1 : 1,
  });
};

export const getHighlightLayer: GetLayerType<ArcLayer> = function ({
  formData,
  payload,
  filterState,
}) {
  const fd = formData;
  const data = payload.data.features;

  const getColor = (d: {
    sourcePosition: [number, number];
    targetPosition: [number, number];
  }) => {
    const sourcePosition = filterState?.value[0];
    const targetPosition = filterState?.value[1];

    if (
      sourcePosition &&
      targetPosition &&
      d.sourcePosition[0] === sourcePosition[0] &&
      d.sourcePosition[1] === sourcePosition[1] &&
      d.targetPosition[0] === targetPosition[0] &&
      d.targetPosition[1] === targetPosition[1]
    ) {
      return HIGHLIGHT_COLOR_ARRAY;
    }

    return TRANSPARENT_COLOR_ARRAY;
  };

  return new ArcLayer({
    data,
    getSourceColor: getColor,
    getTargetColor: getColor,
    id: `path-hihglight-layer-${fd.slice_id}` as const,
    getWidth: getArcWidth(fd),
  });
};

export default createCategoricalDeckGLComponent(
  getLayer,
  getPoints,
  getHighlightLayer,
);

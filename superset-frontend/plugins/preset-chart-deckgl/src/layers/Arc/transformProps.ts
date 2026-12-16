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
import { ChartProps, getMetricLabel } from '@superset-ui/core';
import { processSpatialData, DataRecord } from '../spatialUtils';
import {
  createBaseTransformResult,
  getRecordsFromQuery,
  addPropertiesToFeature,
} from '../transformUtils';
import { DeckArcFormData } from './buildQuery';
import { NULL_CATEGORY_KEY } from '../../utils';

interface ArcPoint {
  sourcePosition: [number, number];
  targetPosition: [number, number];
  cat_color?: string;
  width?: number;
  __timestamp?: number;
  extraProps?: Record<string, unknown>;
  [key: string]: unknown;
}

function processArcData(
  records: DataRecord[],
  startSpatial: DeckArcFormData['start_spatial'],
  endSpatial: DeckArcFormData['end_spatial'],
  dimension?: string,
  widthMetricLabel?: string,
): ArcPoint[] {
  if (!startSpatial || !endSpatial || !records.length) {
    return [];
  }

  const startFeatures = processSpatialData(records, startSpatial);
  const endFeatures = processSpatialData(records, endSpatial);
  const excludeKeys = new Set(
    ['__timestamp', dimension].filter((key): key is string => key != null),
  );

  return records
    .map((record, index) => {
      const startFeature = startFeatures[index];
      const endFeature = endFeatures[index];

      if (!startFeature || !endFeature) {
        return null;
      }

      let arcPoint: ArcPoint = {
        sourcePosition: startFeature.position,
        targetPosition: endFeature.position,
        extraProps: {},
      };

      // eslint-disable-next-line no-underscore-dangle
      if (record.__timestamp != null) {
        // eslint-disable-next-line no-underscore-dangle
        arcPoint.__timestamp = Number(record.__timestamp);
      }

      arcPoint = addPropertiesToFeature(arcPoint, record, excludeKeys);

      // Assigned after the property copy so a column named `cat_color` cannot
      // overwrite the selected dimension's category.
      if (dimension) {
        arcPoint.cat_color =
          record[dimension] != null
            ? String(record[dimension])
            : NULL_CATEGORY_KEY;
      }
      if (widthMetricLabel) {
        const raw = record[widthMetricLabel];
        // NULL metric values leave the arc at the minimum width. Always assign,
        // so a source column named `width` copied above cannot stand in for it.
        const width = raw == null || raw === '' ? NaN : Number(raw);
        arcPoint.width = Number.isFinite(width) ? width : undefined;
      }
      return arcPoint;
    })
    .filter((point): point is ArcPoint => point !== null);
}

/**
 * Adds each arc's `widthRatio`: its width metric value scaled to 0..1 over the
 * full result. Computing this here rather than in the layer keeps widths stable
 * when legend categories are toggled off, since the layer only receives the
 * visible arcs. Arcs with a NULL value get no ratio (drawn at the minimum
 * width), and when every value is equal each arc gets 1 (the maximum width).
 */
export function addWidthRatios<T extends { width?: number }>(
  points: T[],
): (T & { widthRatio?: number })[] {
  // A single pass instead of spreading into Math.min/max, which throws a
  // RangeError once the result set exceeds the engine's argument limit.
  let min = Infinity;
  let max = -Infinity;
  points.forEach(({ width }) => {
    if (width === undefined) return;
    if (width < min) min = width;
    if (width > max) max = width;
  });
  const range = max - min;
  return points.map(point => {
    // Always assign, so a source column named `widthRatio` cannot stand in.
    let widthRatio: number | undefined;
    if (point.width !== undefined) {
      widthRatio = range > 0 ? (point.width - min) / range : 1;
    }
    return { ...point, widthRatio };
  });
}

export default function transformProps(chartProps: ChartProps) {
  const { rawFormData: formData } = chartProps;
  const { start_spatial, end_spatial, dimension, width_metric } =
    formData as DeckArcFormData;

  const records = getRecordsFromQuery(chartProps.queriesData);
  const arcs = processArcData(
    records,
    start_spatial,
    end_spatial,
    dimension,
    width_metric ? getMetricLabel(width_metric) : undefined,
  );
  const features = width_metric ? addWidthRatios(arcs) : arcs;

  return createBaseTransformResult(chartProps, features);
}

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
import { ScatterplotLayer } from '@deck.gl/layers';
import { t } from '@apache-superset/core/translation';
import { JsonObject, QueryFormData } from '@superset-ui/core';
import { isPointInBonds } from '../../utilities/utils';
import { commonLayerProps } from '../common';
import { createCategoricalDeckGLComponent, GetLayerType } from '../../factory';
import { createTooltipContent } from '../../utilities/tooltipUtils';
import TooltipRow from '../../TooltipRow';
import { unitToRadius } from '../../utils/geo';
import { HIGHLIGHT_COLOR_ARRAY, formatNullCategory } from '../../utils';
import { isMetricValue, extractMetricKey } from '../utils/metricUtils';

// Radius of a point that has no size of its own
const DEFAULT_POINT_RADIUS = 10;

function getPointRadius(formData: QueryFormData, size?: number | null) {
  // The unit conversion turns a missing size into 0, so check for one first
  const radius = size == null ? null : unitToRadius(formData.point_unit, size);
  // 0 is a real size, so only a missing or invalid one gets the default
  const pointRadius =
    radius == null || Number.isNaN(radius) ? DEFAULT_POINT_RADIUS : radius;
  return formData.multiplier ? pointRadius * formData.multiplier : pointRadius;
}

function getMetricLabel(metric: any) {
  if (typeof metric === 'string') {
    return metric;
  }
  if (metric?.label) {
    return metric.label;
  }
  if (metric?.verbose_name) {
    return metric.verbose_name;
  }
  return metric?.value || 'Metric';
}

function setTooltipContent(
  formData: QueryFormData,
  verboseMap?: Record<string, string>,
) {
  const defaultTooltipGenerator = (o: JsonObject) => {
    // Only show metric info if point_radius_fixed is metric-based
    let metricKey = null;
    if (isMetricValue(formData.point_radius_fixed)) {
      metricKey = extractMetricKey(formData.point_radius_fixed?.value);
    }

    // Normalize metricKey for verboseMap lookup
    const lookupKey = typeof metricKey === 'string' ? metricKey : null;
    const label = lookupKey
      ? verboseMap?.[lookupKey] || getMetricLabel(lookupKey)
      : null;

    return (
      <div className="deckgl-tooltip">
        <TooltipRow
          label={`${t('Longitude and Latitude')}: `}
          value={`${o.object?.position?.[0]}, ${o.object?.position?.[1]}`}
        />
        {o.object?.cat_color && (
          <TooltipRow
            label={`${t('Category')}: `}
            value={formatNullCategory(`${o.object?.cat_color}`)}
          />
        )}
        {o.object?.metric != null && label && (
          <TooltipRow label={`${label}: `} value={`${o.object?.metric}`} />
        )}
      </div>
    );
  };

  return createTooltipContent(formData, defaultTooltipGenerator);
}

interface ScatterDataItem {
  color: number[];
  radius: number;
  position: number[];
  [key: string]: unknown;
}

export function getPoints(data: JsonObject[]) {
  return data.map(d => d.position);
}

export const getLayer: GetLayerType<ScatterplotLayer> = function ({
  formData,
  payload,
  setTooltip,
  setDataMask,
  filterState,
  onContextMenu,
  datasource,
  emitCrossFilters,
}) {
  const fd = formData;
  const dataWithRadius = payload.data.features.map((d: JsonObject) => {
    const radius = getPointRadius(fd, d.radius);
    if (d.color) {
      return { ...d, radius };
    }
    const c = fd.color_picker || { r: 0, g: 0, b: 0, a: 1 };
    const color = [c.r, c.g, c.b, c.a * 255];

    return { ...d, radius, color };
  });

  return new ScatterplotLayer({
    id: `scatter-layer-${fd.slice_id}` as const,
    data: dataWithRadius,
    fp64: true,
    getFillColor: (d: ScatterDataItem): [number, number, number, number] =>
      d.color as [number, number, number, number],
    getRadius: (d: ScatterDataItem): number => d.radius,
    // Without a minimum, a point with a value of 0 would not be drawn at all
    radiusMinPixels: Number(fd.min_radius) || 1,
    radiusMaxPixels: Number(fd.max_radius) || undefined,
    stroked: false,
    ...commonLayerProps({
      formData: fd,
      setTooltip,
      setTooltipContent: setTooltipContent(fd, datasource?.verboseMap),
      setDataMask,
      filterState,
      onContextMenu,
      emitCrossFilters,
    }),
    opacity: filterState?.value ? 0.3 : 1,
  });
};

export const getHighlightLayer: GetLayerType<ScatterplotLayer> = function ({
  formData,
  payload,
  filterState,
}) {
  const fd = formData;
  const dataWithRadius = payload.data.features.map((d: JsonObject) => {
    const radius = getPointRadius(fd, d.radius);

    return { ...d, radius };
  });

  const dataInside = dataWithRadius.filter((d: JsonObject) =>
    isPointInBonds(d.position, filterState?.value),
  );

  return new ScatterplotLayer({
    id: `scatter-highlight-layer-${fd.slice_id}` as const,
    data: dataInside,
    fp64: true,
    getFillColor: () => HIGHLIGHT_COLOR_ARRAY,
    getRadius: (d: any) => d.radius,
    radiusMinPixels: Number(fd.min_radius) || 1,
    radiusMaxPixels: Number(fd.max_radius) || undefined,
    stroked: false,
  });
};

export default createCategoricalDeckGLComponent(
  getLayer,
  getPoints,
  getHighlightLayer,
);

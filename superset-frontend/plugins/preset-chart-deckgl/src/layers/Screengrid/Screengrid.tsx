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

import { ScreenGridLayer } from '@deck.gl/aggregation-layers';
import { Color, Layer } from '@deck.gl/core';
import { t } from '@apache-superset/core/translation';
import {
  JsonObject,
  QueryFormData,
  CategoricalColorNamespace,
} from '@superset-ui/core';
import { styled } from '@apache-superset/core/theme';
import {
  COLOR_SCHEME_TYPES,
  ColorSchemeType,
  isPointInBonds,
} from '../../utilities/utils';
import { commonLayerProps, getColorRange } from '../common';
import TooltipRow from '../../TooltipRow';
import { GetLayerType, createDeckGLComponent } from '../../factory';
import { HIGHLIGHT_COLOR_ARRAY, TRANSPARENT_COLOR_ARRAY } from '../../utils';
import {
  createTooltipContent,
  CommonTooltipRows,
} from '../../utilities/tooltipUtils';

const MoreRecordsIndicator = styled.div`
  margin-top: ${({ theme }) => theme.sizeUnit}px;
  font-size: ${({ theme }) => theme.fontSizeSM}px;
  color: ${({ theme }) => theme.colorTextSecondary};
`;

// deck.gl samples the color range between texel centers, so a two-color range
// clamps the lowest and highest quarter of the scale. Enough steps make the
// opacity ramp linear over the whole scale.
const FIXED_COLOR_STEPS = 64;

// Keeps the lightest cells visible: a cell with a negative weight, or a small
// one next to an outlier, still responds to hover, so it must not be
// transparent.
const FIXED_COLOR_MIN_OPACITY = 0.1;

const getOpacityRamp = ([r, g, b, a = 255]: Color): Color[] =>
  Array.from({ length: FIXED_COLOR_STEPS }, (_, step) => [
    r,
    g,
    b,
    Math.round(
      a *
        (FIXED_COLOR_MIN_OPACITY +
          ((1 - FIXED_COLOR_MIN_OPACITY) * step) / (FIXED_COLOR_STEPS - 1)),
    ),
  ]);

/**
 * Colors cells from zero to the highest cell weight. By default the domain
 * starts at the lowest cell weight, which would hide the lightest cells, and is
 * empty when every cell has the same weight. The highest weight is only known
 * after the aggregation, so it cannot be passed as a `colorDomain` prop.
 */
export class ZeroBasedScreenGridLayer<
  DataT = unknown,
  ExtraProps extends object = object,
> extends ScreenGridLayer<DataT, ExtraProps> {
  static layerName = 'ZeroBasedScreenGridLayer';

  renderLayers() {
    const cellLayer = super.renderLayers() as Layer<{
      colorDomain: () => [number, number];
    }>;
    const { aggregator } = this.state;
    return cellLayer.clone({
      colorDomain: () => {
        const [, max] = aggregator.getResultDomain(0);
        // An empty or reversed domain can't be sampled
        return [0, max > 0 ? max : 1];
      },
    });
  }
}

export function getPoints(data: JsonObject[]) {
  return data.map(d => d.position);
}

function defaultTooltipGenerator(o: JsonObject, formData: QueryFormData) {
  const metricLabel = formData.size?.label || formData.size?.value || 'Weight';
  const points = o.points || [];
  const pointCount = points.length || 0;

  return (
    <div className="deckgl-tooltip">
      {CommonTooltipRows.centroid(o)}
      <TooltipRow
        // eslint-disable-next-line prefer-template
        label={t('Longitude and Latitude') + ': '}
        value={`${o?.coordinate?.[0]}, ${o?.coordinate?.[1]}`}
      />
      <TooltipRow
        // eslint-disable-next-line prefer-template
        label={t('Weight') + ': '}
        value={`${o.object?.value}`}
      />
      <TooltipRow
        label={`${metricLabel}: `}
        value={`${o.object?.cellWeight}`}
      />
      <TooltipRow
        label={`${t('Points')}: `}
        value={`${pointCount} ${t('records')}`}
      />
      {points.length > 0 && points.length <= 3 && (
        <div style={{ marginTop: 8, fontSize: '12px' }}>
          <strong>{t('Records')}:</strong>
          {points.slice(0, 3).map((point: JsonObject, index: number) => (
            <div key={index} style={{ marginTop: 4, paddingLeft: '8px' }}>
              {Object.entries(point).map(([key, value]) =>
                key !== 'position' &&
                key !== 'weight' &&
                key !== '__timestamp' &&
                key !== 'points' ? (
                  <span key={key} style={{ marginRight: '8px' }}>
                    <strong>{key}:</strong> {String(value)}
                  </span>
                ) : null,
              )}
            </div>
          ))}
        </div>
      )}
      {points.length > 3 && (
        <MoreRecordsIndicator>
          {t('... and %s more records', points.length - 3)}
        </MoreRecordsIndicator>
      )}
    </div>
  );
}

export const getLayer: GetLayerType<ScreenGridLayer> = function ({
  formData,
  setDataMask,
  filterState,
  onContextMenu,
  payload,
  setTooltip,
  emitCrossFilters,
}) {
  const fd = formData;
  const appliedScheme = fd.color_scheme;
  const colorScale = CategoricalColorNamespace.getScale(appliedScheme);
  const data = payload.data.features;

  const colorSchemeType = fd.color_scheme_type as ColorSchemeType & 'default';
  const colorRange = getColorRange({
    defaultBreakpointsColor: fd.default_breakpoint_color,
    colorBreakpoints: fd.color_breakpoints,
    fixedColor: fd.color_picker,
    colorSchemeType,
    colorScale,
  });

  // The weight of a cell drives the opacity of the fixed color. Charts saved
  // before `color_scheme_type` existed have no value for it, and
  // `getColorRange` gives those the fixed color too.
  const isFixedColor =
    !colorSchemeType || colorSchemeType === COLOR_SCHEME_TYPES.fixed_color;
  const fixedColorRange =
    isFixedColor && colorRange?.length
      ? getOpacityRamp(colorRange[0])
      : undefined;

  const aggFunc = (d: JsonObject) => d.weight || 0;

  const defaultScreenGridColorRange = [
    [255, 255, 178],
    [254, 217, 118],
    [254, 178, 76],
    [253, 141, 60],
    [240, 59, 32],
    [189, 0, 38],
  ] as Color[];

  const cellSize = fd.grid_size || 50;
  const cellToPointsMap = new Map();

  data.forEach((point: JsonObject) => {
    const { position } = point;
    if (position) {
      const cellX = Math.floor(position[0] / (cellSize * 0.01));
      const cellY = Math.floor(position[1] / (cellSize * 0.01));
      const cellKey = `${cellX},${cellY}`;

      if (!cellToPointsMap.has(cellKey)) {
        cellToPointsMap.set(cellKey, []);
      }
      cellToPointsMap.get(cellKey).push(point);
    }
  });

  const tooltipContent = createTooltipContent(fd, (o: JsonObject) =>
    defaultTooltipGenerator(o, fd),
  );

  const customOnHover = (info: JsonObject) => {
    if (info.picked) {
      const cellCenter = info.coordinate;
      const cellX = Math.floor(cellCenter[0] / (cellSize * 0.01));
      const cellY = Math.floor(cellCenter[1] / (cellSize * 0.01));
      const cellKey = `${cellX},${cellY}`;

      const pointsInCell = cellToPointsMap.get(cellKey) || [];
      const enhancedInfo = {
        ...info,
        object: {
          ...info.object,
          points: pointsInCell,
        },
      };

      setTooltip({
        content: tooltipContent(enhancedInfo),
        x: info.x,
        y: info.y,
      });
    } else {
      setTooltip(null);
    }
    return true;
  };

  const GridLayer = fixedColorRange
    ? ZeroBasedScreenGridLayer
    : ScreenGridLayer;

  return new GridLayer({
    id: `screengrid-layer-${fd.slice_id}` as const,
    data,
    cellSizePixels: fd.grid_size,
    colorDomain:
      colorSchemeType === COLOR_SCHEME_TYPES.color_breakpoints && colorRange
        ? [0, colorRange.length]
        : undefined,
    colorRange:
      colorSchemeType === 'default'
        ? defaultScreenGridColorRange
        : (fixedColorRange ?? colorRange),
    outline: false,
    ...commonLayerProps({
      formData: fd,
      setDataMask,
      setTooltip,
      setTooltipContent: tooltipContent,
      filterState,
      onContextMenu,
      emitCrossFilters,
    }),
    getWeight: aggFunc,
    colorScaleType:
      colorSchemeType === 'default' || fixedColorRange ? 'linear' : 'quantize',
    onHover: customOnHover,
    pickable: true,
    opacity: filterState?.value ? 0.3 : 1,
  });
};

const getHighlightLayer: GetLayerType<ScreenGridLayer> = function ({
  formData,
  filterState,
  payload,
}) {
  const data = payload.data.features;

  const dataInside = data.filter((d: JsonObject) =>
    isPointInBonds(d.position, filterState?.value),
  );

  const aggFunc = (d: JsonObject) => d.weight || 0;

  return new ScreenGridLayer({
    id: `screengrid-highlight-layer-${formData.slice_id}` as const,
    data: dataInside,
    cellSizePixels: formData.grid_size,
    colorDomain: [0, 1],
    colorRange: [TRANSPARENT_COLOR_ARRAY, HIGHLIGHT_COLOR_ARRAY],
    outline: false,
    getWeight: aggFunc,
    colorScaleType: 'quantize',
  });
};

export default createDeckGLComponent(getLayer, getPoints, getHighlightLayer);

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
import { JsonObject } from '@superset-ui/core';
import { render, screen } from '@testing-library/react';
import '@testing-library/jest-dom';
import { GetLayerTypeParams } from '../../factory';
import { getHighlightLayer, getLayer } from './Scatter';

// maplibre-gl 6 is ESM-only, so jest can't resolve it; DeckGLContainer.tsx
// (pulled in via factory.tsx) calls setWorkerUrl() on it at import time.
jest.mock('maplibre-gl', () => ({ setWorkerUrl: jest.fn() }), {
  virtual: true,
});

test('default tooltip shows N/A, not <NULL>, for the null category sentinel', () => {
  const setTooltip = jest.fn();
  const layer = getLayer({
    formData: { slice_id: 1 },
    payload: { data: { features: [] } },
    setTooltip,
    setDataMask: () => {},
    onContextMenu: () => {},
    filterState: {},
    datasource: {},
    onSelect: () => {},
    emitCrossFilters: false,
  } as any);

  (layer.props as any).onHover({
    picked: true,
    x: 1,
    y: 2,
    object: { position: [1, 2], cat_color: '<NULL>' },
  });

  const [[{ content }]] = setTooltip.mock.calls;
  render(content);
  expect(screen.getByText('N/A')).toBeInTheDocument();
  expect(screen.queryByText('<NULL>')).not.toBeInTheDocument();
});

const layerParams: GetLayerTypeParams = {
  formData: {
    datasource: '1__table',
    viz_type: 'deck_scatter',
    slice_id: 1,
    point_radius_fixed: { type: 'metric', value: 'sum__sales' },
    point_unit: 'square_m',
    multiplier: 2,
  },
  payload: { data: { features: [] } },
  setTooltip: jest.fn(),
  // Covers every point below, so the highlight layer keeps them all
  filterState: {
    value: [
      [-10, -10],
      [10, 10],
    ],
  },
};

const layers: [string, typeof getLayer][] = [
  ['map', getLayer],
  ['highlight', getHighlightLayer],
];

const getRadii = (createLayer: typeof getLayer, features: JsonObject[]) => {
  const layer = createLayer({
    ...layerParams,
    payload: { data: { features } },
  });
  return (layer.props.data as JsonObject[]).map(({ radius }) => radius);
};

test.each(layers)(
  '%s layer draws a metric value of 0 smaller than any other value',
  (_, createLayer) => {
    const [zero, five] = getRadii(createLayer, [
      { position: [0, 0], radius: 0 },
      { position: [1, 1], radius: 5 },
    ]);
    const { radiusMinPixels } = createLayer({
      ...layerParams,
      formData: { ...layerParams.formData, min_radius: 0 },
    }).props;

    expect(zero).toBe(0);
    expect(five).toBeGreaterThan(0);
    // The 0 stays visible, even with a minimum radius of 0
    expect(radiusMinPixels).toBe(1);
  },
);

test.each(layers)(
  '%s layer gives points without a valid size the default radius',
  (_, createLayer) => {
    const radii = getRadii(createLayer, [
      { position: [0, 0] },
      { position: [1, 1], radius: -5 },
      { position: [2, 2], radius: null },
    ]);

    expect(radii).toEqual([20, 20, 20]);
  },
);

test('default tooltip shows the metric when its value is 0', () => {
  const setTooltip = jest.fn();
  const { onHover } = getLayer({ ...layerParams, setTooltip })
    .props as unknown as { onHover: (info: JsonObject) => void };

  onHover({
    picked: true,
    x: 1,
    y: 2,
    object: { position: [1, 2], radius: 0, metric: 0 },
  });

  const [[{ content }]] = setTooltip.mock.calls;
  const { container } = render(content);
  expect(container).toHaveTextContent('sum__sales: 0');
});

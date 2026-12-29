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
import { getLayer, ZeroBasedScreenGridLayer } from './Screengrid';

jest.mock('../../factory', () => ({
  createDeckGLComponent: jest.fn(() => () => null),
}));

const createLayer = (formData = {}) =>
  getLayer({
    formData: {
      datasource: '1__table',
      viz_type: 'deck_screengrid',
      slice_id: 1,
      grid_size: 20,
      color_picker: { r: 10, g: 20, b: 30, a: 0.5 },
      ...formData,
    },
    payload: { data: { features: [{ position: [0, 0], weight: 1 }] } },
    onContextMenu: jest.fn(),
    filterState: undefined,
    setDataMask: jest.fn(),
    setTooltip: jest.fn(),
    emitCrossFilters: false,
  }) as ScreenGridLayer;

test.each([
  ['fixed_color', { color_scheme_type: 'fixed_color' }],
  ['no color scheme type', {}],
])('%s maps the cell weight to the opacity of the color', (_, formData) => {
  const layer = createLayer(formData);
  const { colorRange, colorScaleType } = layer.props;

  expect(layer).toBeInstanceOf(ZeroBasedScreenGridLayer);
  expect(colorScaleType).toBe('linear');
  expect(colorRange).toHaveLength(64);
  expect(colorRange[0]).toEqual([10, 20, 30, 13]);
  expect(colorRange[21]).toEqual([10, 20, 30, 51]);
  expect(colorRange[63]).toEqual([10, 20, 30, 128]);
});

test('the default color scheme keeps the deck.gl layer and palette', () => {
  const layer = createLayer({ color_scheme_type: 'default' });

  expect(layer).not.toBeInstanceOf(ZeroBasedScreenGridLayer);
  expect(layer.props.colorScaleType).toBe('linear');
  expect(layer.props.colorRange).toHaveLength(6);
});

test('a categorical palette keeps the deck.gl layer and its own colors', () => {
  const layer = createLayer({
    color_scheme_type: 'categorical_palette',
    color_scheme: 'supersetColors',
  });

  expect(layer).not.toBeInstanceOf(ZeroBasedScreenGridLayer);
  expect(layer.props.colorScaleType).toBe('quantize');
});

test.each([
  [
    [40, 100],
    [0, 100],
  ],
  [
    [0, 0],
    [0, 1],
  ],
  [
    [-5, -1],
    [0, 1],
  ],
])('ZeroBasedScreenGridLayer maps the weights %j to %j', (weights, domain) => {
  const clone = jest.fn();
  const renderLayers = jest
    .spyOn(ScreenGridLayer.prototype, 'renderLayers')
    .mockReturnValue({ clone } as unknown as ReturnType<
      ScreenGridLayer['renderLayers']
    >);
  const layer = new ZeroBasedScreenGridLayer({ id: 'grid', data: [] });
  layer.state = {
    aggregator: { getResultDomain: () => weights },
  } as unknown as typeof layer.state;

  layer.renderLayers();

  expect(clone.mock.calls[0][0].colorDomain()).toEqual(domain);
  renderLayers.mockRestore();
});

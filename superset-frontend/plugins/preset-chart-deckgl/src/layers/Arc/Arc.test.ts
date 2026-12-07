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
import { COLOR_SCHEME_TYPES } from '../../utilities/utils';
import { getLayer } from './Arc';

// maplibre-gl 6 is ESM-only, so jest can't resolve it; DeckGLContainer.tsx
// (pulled in via factory.tsx) calls setWorkerUrl() on it at import time.
jest.mock('maplibre-gl', () => ({ setWorkerUrl: jest.fn() }), {
  virtual: true,
});

const baseArgs = {
  payload: { data: { features: [] } },
  setTooltip: () => {},
  setDataMask: () => {},
  onContextMenu: () => {},
  filterState: {},
  datasource: {},
  onSelect: () => {},
  emitCrossFilters: false,
} as any;

const sampleDatum = {} as any;

// The deck.gl Accessor type allows a plain color constant in addition to a
// per-datum function, so TS can't infer these are callable from the layer
// props alone; the test data always configures a function accessor.
type ColorAccessor = (datum: unknown) => number[];

test('falls back to the default color when target_color_picker is missing', () => {
  // Sub-slices in deck.gl Multiple Layers arrive without control-default
  // hydration, and the Arc example never saved target_color_picker; the color
  // accessors must not crash on the missing color.
  const formData = {
    color_scheme_type: COLOR_SCHEME_TYPES.fixed_color,
    color_picker: { r: 10, g: 20, b: 30, a: 1 },
    // target_color_picker intentionally omitted
  } as any;

  const layer = getLayer({ ...baseArgs, formData });

  expect(
    (layer.props.getSourceColor as unknown as ColorAccessor)(sampleDatum),
  ).toEqual([10, 20, 30, 255]);
  // Missing target color resolves to PRIMARY_COLOR { r:0, g:122, b:135, a:1 }
  expect(
    (layer.props.getTargetColor as unknown as ColorAccessor)(sampleDatum),
  ).toEqual([0, 122, 135, 255]);
});

test('uses the configured source and target colors when both are present', () => {
  const formData = {
    color_scheme_type: COLOR_SCHEME_TYPES.fixed_color,
    color_picker: { r: 10, g: 20, b: 30, a: 1 },
    target_color_picker: { r: 40, g: 50, b: 60, a: 1 },
  } as any;

  const layer = getLayer({ ...baseArgs, formData });

  expect(
    (layer.props.getSourceColor as unknown as ColorAccessor)(sampleDatum),
  ).toEqual([10, 20, 30, 255]);
  expect(
    (layer.props.getTargetColor as unknown as ColorAccessor)(sampleDatum),
  ).toEqual([40, 50, 60, 255]);
});

test('uses the fixed stroke width without a width metric', () => {
  const layer = getLayer({ ...baseArgs, formData: { stroke_width: 4 } as any });
  expect(layer.props.getWidth).toBe(4);
});

test('scales arc widths by the width metric up to the stroke width', () => {
  const features = [
    { sourcePosition: [0, 0], targetPosition: [1, 1], width: 10 },
    { sourcePosition: [0, 0], targetPosition: [2, 2], width: 20 },
    { sourcePosition: [0, 0], targetPosition: [3, 3], width: 30 },
  ];
  const layer = getLayer({
    ...baseArgs,
    payload: { data: { features } },
    formData: { width_metric: 'count', stroke_width: 9 } as any,
  });
  const getWidth = layer.props.getWidth as unknown as (d: unknown) => number;
  expect(features.map(getWidth)).toEqual([1, 5, 9]);
});

test('scales arc widths on result sets too large to spread into Math.min', () => {
  const features = Array.from({ length: 500_000 }, (_, i) => ({
    sourcePosition: [0, 0],
    targetPosition: [1, 1],
    width: i,
  }));
  const layer = getLayer({
    ...baseArgs,
    payload: { data: { features } },
    formData: { width_metric: 'count', stroke_width: 9 } as any,
  });
  const getWidth = layer.props.getWidth as unknown as (d: unknown) => number;
  expect(getWidth(features[0])).toBe(1);
  expect(getWidth(features[features.length - 1])).toBe(9);
});

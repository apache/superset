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
import { QueryFormData } from '@superset-ui/core';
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

type WidthAccessor = (datum: unknown) => number;

const arcFeature = (widthRatio?: number) => ({
  sourcePosition: [0, 0],
  targetPosition: [1, 1],
  widthRatio,
});

test('uses the fixed stroke width without a width metric', () => {
  const layer = getLayer({
    ...baseArgs,
    formData: { stroke_width: 4 } as unknown as QueryFormData,
  });
  expect(layer.props.getWidth).toBe(4);
});

test('defaults to a 3px stroke without a width metric or stroke width', () => {
  const layer = getLayer({
    ...baseArgs,
    formData: {} as unknown as QueryFormData,
  });
  expect(layer.props.getWidth).toBe(3);
});

test('maps width ratios onto the minimum and maximum width', () => {
  const features = [arcFeature(0), arcFeature(0.5), arcFeature(1)];
  const layer = getLayer({
    ...baseArgs,
    payload: { data: { features } },
    formData: {
      width_metric: 'count',
      min_width: 2,
      max_width: 12,
      // Stroke Width is hidden with a width metric and no longer caps it.
      stroke_width: 1,
    } as unknown as QueryFormData,
  });
  const getWidth = layer.props.getWidth as unknown as WidthAccessor;
  expect(features.map(getWidth)).toEqual([2, 7, 12]);
});

test('defaults the width range to 1-10 and draws arcs with no value at the minimum', () => {
  const features = [arcFeature(undefined), arcFeature(1)];
  const layer = getLayer({
    ...baseArgs,
    payload: { data: { features } },
    formData: { width_metric: 'count' } as unknown as QueryFormData,
  });
  const getWidth = layer.props.getWidth as unknown as WidthAccessor;
  expect(features.map(getWidth)).toEqual([1, 10]);
});

test('keeps arc widths stable when only some arcs are passed to the layer', () => {
  // The categorical container drops arcs from disabled legend categories
  // before building the layer; ratios come from the full result, so the
  // remaining arcs keep their widths.
  const formData = {
    width_metric: 'count',
    min_width: 1,
    max_width: 9,
  } as unknown as QueryFormData;
  const all = [arcFeature(0), arcFeature(0.5), arcFeature(1)];
  const visible = all.slice(0, 2);
  const getAll = getLayer({
    ...baseArgs,
    payload: { data: { features: all } },
    formData,
  }).props.getWidth as unknown as WidthAccessor;
  const getVisible = getLayer({
    ...baseArgs,
    payload: { data: { features: visible } },
    formData,
  }).props.getWidth as unknown as WidthAccessor;
  expect(visible.map(getVisible)).toEqual(visible.map(getAll));
});

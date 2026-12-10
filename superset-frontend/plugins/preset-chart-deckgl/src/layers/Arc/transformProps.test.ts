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

import { ChartProps, DatasourceType } from '@superset-ui/core';
import transformProps, { addWidthRatios } from './transformProps';
import { NULL_CATEGORY_KEY } from '../../utils';

interface ArcFeature {
  sourcePosition: [number, number];
  targetPosition: [number, number];
  cat_color?: string;
  extraProps?: Record<string, unknown>;
}

jest.mock('../spatialUtils', () => ({
  ...jest.requireActual('../spatialUtils'),
  getMapboxApiKey: jest.fn(() => 'mock-mapbox-key'),
}));

const mockChartProps: Partial<ChartProps> = {
  rawFormData: {
    start_spatial: {
      type: 'latlong',
      latCol: 'START_LAT',
      lonCol: 'START_LON',
    },
    end_spatial: {
      type: 'latlong',
      latCol: 'END_LAT',
      lonCol: 'END_LON',
    },
    viewport: {},
  },
  queriesData: [
    {
      data: [
        {
          START_LAT: 37.8,
          START_LON: -122.4,
          END_LAT: 37.9,
          END_LON: -122.3,
          category: 'A',
        },
        {
          START_LAT: 38.0,
          START_LON: -122.2,
          END_LAT: 38.1,
          END_LON: -122.1,
          category: 'B',
        },
      ],
    },
  ],
  datasource: {
    type: DatasourceType.Table,
    id: 1,
    name: 'test_datasource',
    columns: [],
    metrics: [],
  },
  height: 400,
  width: 600,
  hooks: {},
  filterState: {},
  emitCrossFilters: false,
};

test('Arc transformProps should set cat_color from dimension column', () => {
  const props = {
    ...mockChartProps,
    rawFormData: {
      ...mockChartProps.rawFormData,
      dimension: 'category',
    },
  };

  const result = transformProps(props as ChartProps);
  const features = result.payload.data.features as ArcFeature[];

  expect(features).toHaveLength(2);
  expect(features[0]?.cat_color).toBe('A');
  expect(features[1]?.cat_color).toBe('B');
});

test('Arc transformProps should fall back to NULL_CATEGORY_KEY for empty dimension values', () => {
  const props = {
    ...mockChartProps,
    rawFormData: {
      ...mockChartProps.rawFormData,
      dimension: 'category',
    },
    queriesData: [
      {
        data: [
          {
            START_LAT: 37.8,
            START_LON: -122.4,
            END_LAT: 37.9,
            END_LON: -122.3,
            category: 'A',
          },
          {
            START_LAT: 38.0,
            START_LON: -122.2,
            END_LAT: 38.1,
            END_LON: -122.1,
            category: null,
          },
          {
            START_LAT: 38.2,
            START_LON: -122.0,
            END_LAT: 38.3,
            END_LON: -121.9,
            category: undefined,
          },
        ],
      },
    ],
  };

  const result = transformProps(props as ChartProps);
  const features = result.payload.data.features as ArcFeature[];

  expect(features).toHaveLength(3);
  expect(features[0]?.cat_color).toBe('A');
  expect(features[1]?.cat_color).toBe(NULL_CATEGORY_KEY);
  expect(features[2]?.cat_color).toBe(NULL_CATEGORY_KEY);
});

test('Arc transformProps should not set cat_color when no dimension is configured', () => {
  const result = transformProps(mockChartProps as ChartProps);
  const features = result.payload.data.features as ArcFeature[];

  expect(features).toHaveLength(2);
  expect(features[0]?.cat_color).toBeUndefined();
  expect(features[1]?.cat_color).toBeUndefined();
});

test('Arc transformProps should not let a source column named cat_color override the dimension fallback', () => {
  const props = {
    ...mockChartProps,
    rawFormData: {
      ...mockChartProps.rawFormData,
      dimension: 'category',
    },
    queriesData: [
      {
        data: [
          {
            START_LAT: 37.8,
            START_LON: -122.4,
            END_LAT: 37.9,
            END_LON: -122.3,
            category: null,
            cat_color: 'unrelated',
          },
        ],
      },
    ],
  };

  const result = transformProps(props as ChartProps);
  const features = result.payload.data.features as ArcFeature[];

  expect(features).toHaveLength(1);
  expect(features[0]?.cat_color).toBe(NULL_CATEGORY_KEY);
});

test('Arc transformProps should set width from the width metric', () => {
  const props = {
    ...mockChartProps,
    rawFormData: { ...mockChartProps.rawFormData, width_metric: 'count' },
    queriesData: [
      {
        data: [
          { START_LAT: 1, START_LON: 2, END_LAT: 3, END_LON: 4, count: 7 },
          { START_LAT: 5, START_LON: 6, END_LAT: 7, END_LON: 8, count: null },
        ],
      },
    ],
  };
  const result = transformProps(props as ChartProps);
  const features = result.payload.data.features as (ArcFeature & {
    width?: number;
    widthRatio?: number;
  })[];
  expect(features[0]?.width).toBe(7);
  expect(features[0]?.widthRatio).toBe(1);
  expect(features[1]?.width).toBeUndefined();
  expect(features[1]?.widthRatio).toBeUndefined();
});

test('Arc transformProps should not take the width from a column named width when the metric is NULL', () => {
  const props = {
    ...mockChartProps,
    rawFormData: { ...mockChartProps.rawFormData, width_metric: 'count' },
    queriesData: [
      {
        data: [
          {
            START_LAT: 1,
            START_LON: 2,
            END_LAT: 3,
            END_LON: 4,
            count: null,
            width: 99,
          },
        ],
      },
    ],
  };
  const result = transformProps(props as ChartProps);
  const features = result.payload.data.features as (ArcFeature & {
    width?: number;
  })[];
  expect(features[0]?.width).toBeUndefined();
});

test('Arc transformProps should scale width ratios over the full result', () => {
  const props = {
    ...mockChartProps,
    rawFormData: {
      ...mockChartProps.rawFormData,
      width_metric: 'count',
      dimension: 'category',
    },
    queriesData: [
      {
        data: [
          {
            START_LAT: 1,
            START_LON: 2,
            END_LAT: 3,
            END_LON: 4,
            category: 'A',
            count: 10,
          },
          {
            START_LAT: 5,
            START_LON: 6,
            END_LAT: 7,
            END_LON: 8,
            category: 'B',
            count: 20,
          },
          {
            START_LAT: 9,
            START_LON: 10,
            END_LAT: 11,
            END_LON: 12,
            category: 'C',
            count: 30,
            widthRatio: 99,
          },
        ],
      },
    ],
  };
  const result = transformProps(props as ChartProps);
  const features = result.payload.data.features as (ArcFeature & {
    widthRatio?: number;
  })[];
  expect(features.map(f => f.widthRatio)).toEqual([0, 0.5, 1]);
});

test('Arc transformProps should not add width ratios without a width metric', () => {
  const result = transformProps(mockChartProps as ChartProps);
  const features = result.payload.data.features as (ArcFeature & {
    widthRatio?: number;
  })[];
  expect(features.every(f => !('widthRatio' in f))).toBe(true);
});

test('addWidthRatios gives every arc the full ratio when all values are equal', () => {
  expect(
    addWidthRatios([{ width: 5 }, { width: 5 }, { width: undefined }]).map(
      p => p.widthRatio,
    ),
  ).toEqual([1, 1, undefined]);
});

test('addWidthRatios leaves the ratio unset when every value is NULL', () => {
  expect(
    addWidthRatios([{ width: undefined }, { width: undefined }]).map(
      p => p.widthRatio,
    ),
  ).toEqual([undefined, undefined]);
});

test('addWidthRatios handles result sets too large to spread into Math.min', () => {
  const points = Array.from({ length: 500_000 }, (_, i) => ({ width: i }));
  const ratios = addWidthRatios(points);
  expect(ratios[0]?.widthRatio).toBe(0);
  expect(ratios[ratios.length - 1]?.widthRatio).toBe(1);
});

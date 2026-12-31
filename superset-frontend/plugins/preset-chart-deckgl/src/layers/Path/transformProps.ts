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
import { ChartProps, DTTM_ALIAS, getMetricLabel } from '@superset-ui/core';
import { DataRecord } from '../spatialUtils';
import {
  createBaseTransformResult,
  getRecordsFromQuery,
  getMetricLabelFromFormData,
  parseMetricValue,
  addPropertiesToFeature,
} from '../transformUtils';
import { DeckPathFormData } from './buildQuery';
import { isFixedValue, getFixedValue } from '../utils/metricUtils';
import { NULL_CATEGORY_KEY } from '../../utils';

declare global {
  interface Window {
    polyline?: {
      decode: (data: string) => [number, number][];
    };
    geohash?: {
      decode: (data: string) => { longitude: number; latitude: number };
    };
  }
}

const LAYER_PROPS = ['path', 'timestamp', 'metric', 'width', 'extraProps'];

interface PathFeature {
  path: [number, number][];
  metric?: number;
  timestamp?: unknown;
  width?: number;
  cat_color?: string;
  extraProps?: Record<string, unknown>;
  [key: string]: unknown;
}

const decoders = {
  json: (data: string): [number, number][] => {
    try {
      const parsed = JSON.parse(data);
      return Array.isArray(parsed) ? parsed : [];
    } catch (error) {
      return [];
    }
  },
  polyline: (data: string): [number, number][] => {
    try {
      if (typeof window !== 'undefined' && window.polyline) {
        return window.polyline.decode(data);
      }
      return [];
    } catch (error) {
      return [];
    }
  },
  geohash: (data: string): [number, number][] => {
    try {
      if (typeof window !== 'undefined' && window.geohash) {
        const decoded = window.geohash.decode(data);
        return [[decoded.longitude, decoded.latitude]];
      }
      return [];
    } catch (error) {
      return [];
    }
  },
};

function processPathData(
  records: DataRecord[],
  lineColumn: string,
  lineType: 'polyline' | 'json' | 'geohash' = 'json',
  reverseLongLat: boolean = false,
  metricLabel?: string,
  widthMetricLabel?: string,
  fixedWidthValue?: number | string | null,
  categoryColumn?: string,
): PathFeature[] {
  if (!records.length || !lineColumn) {
    return [];
  }

  const decoder = decoders[lineType] || decoders.json;
  const excludeKeys = new Set(
    [
      lineType !== 'geohash' ? lineColumn : undefined,
      DTTM_ALIAS,
      metricLabel,
      widthMetricLabel,
      categoryColumn,
    ].filter(Boolean) as string[],
  );

  return records.map(record => {
    const lineData = record[lineColumn];
    let path: [number, number][] = [];

    if (lineData) {
      path = decoder(String(lineData));
      if (reverseLongLat && path.length > 0) {
        path = path.map(([lng, lat]) => [lat, lng]);
      }
    }

    let feature: PathFeature = {
      path,
      timestamp: record[DTTM_ALIAS],
      // Tooltips look metrics up by their label, which excludeKeys leaves out
      extraProps: {
        ...(metricLabel && { [metricLabel]: record[metricLabel] }),
        ...(widthMetricLabel && {
          [widthMetricLabel]: record[widthMetricLabel],
        }),
      },
    };

    if (metricLabel && record[metricLabel] != null) {
      const metricValue = parseMetricValue(record[metricLabel]);
      if (metricValue !== undefined) {
        feature.metric = metricValue;
      }
    }
    // Set width from metric or fixed value
    if (fixedWidthValue != null) {
      // Use fixed width
      const parsedFixedWidth = parseMetricValue(fixedWidthValue);
      if (parsedFixedWidth !== undefined) {
        feature.width = parsedFixedWidth;
      }
    } else if (widthMetricLabel && record[widthMetricLabel] != null) {
      // Use metric value for width
      const widthValue = parseMetricValue(record[widthMetricLabel]);
      if (widthValue !== undefined) {
        feature.width = widthValue;
      }
    }

    feature = addPropertiesToFeature(feature, record, excludeKeys, LAYER_PROPS);

    // Assigned after the property copy so a column named `cat_color` cannot
    // overwrite the selected dimension's category.
    if (categoryColumn) {
      feature.cat_color =
        record[categoryColumn] != null
          ? String(record[categoryColumn])
          : NULL_CATEGORY_KEY;
    }
    return feature;
  });
}

export default function transformProps(chartProps: ChartProps) {
  const { rawFormData: formData } = chartProps;
  const {
    line_column,
    line_type = 'json',
    metric,
    line_width,
    dimension,
    reverse_long_lat = false,
    breakpoint_metric,
  } = formData as DeckPathFormData;

  // Check so legacy values still work
  const fixedWidthValue =
    typeof line_width === 'number'
      ? line_width
      : isFixedValue(line_width)
        ? getFixedValue(line_width)
        : undefined;

  const widthMetricLabel = getMetricLabelFromFormData(line_width);

  const breakpointMetricLabel = breakpoint_metric
    ? getMetricLabel(breakpoint_metric)
    : undefined;
  const baseMetricLabel = getMetricLabelFromFormData(metric);
  const metricLabel = breakpointMetricLabel || baseMetricLabel;

  // ensure all metric labels are included
  const metricLabels = [
    ...(metricLabel ? [metricLabel] : []),
    ...(widthMetricLabel && widthMetricLabel !== metricLabel
      ? [widthMetricLabel]
      : []),
  ];

  const records = getRecordsFromQuery(chartProps.queriesData);
  const features = processPathData(
    records,
    line_column || '',
    line_type,
    reverse_long_lat,
    metricLabel,
    widthMetricLabel,
    fixedWidthValue,
    dimension,
  ).reverse();

  return createBaseTransformResult(chartProps, features, metricLabels);
}

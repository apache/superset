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

import { t } from '@apache-superset/core/translation';
import { JsonObject, QueryFormData } from '@superset-ui/core';
import { useMemo, memo } from 'react';
import { HandlebarsRenderer } from './HandlebarsRenderer';
import TooltipRow from '../TooltipRow';
import { createDefaultTemplateWithLimits } from './multiValueUtils';
import { NULL_CATEGORY_KEY, formatNullCategory } from '../utils';

const MemoizedHandlebarsRenderer = memo(HandlebarsRenderer);

export const CommonTooltipRows = {
  position: (o: JsonObject, position?: [number, number]) => (
    <TooltipRow
      label={`${t('Longitude and Latitude')}: `}
      value={`${position?.[0] || o.object?.position?.[0]}, ${position?.[1] || o.object?.position?.[1]}`}
    />
  ),

  arcPositions: (o: JsonObject) => (
    <>
      <TooltipRow
        label={t('Start (Longitude, Latitude): ')}
        value={`${o.object?.sourcePosition?.[0]}, ${o.object?.sourcePosition?.[1]}`}
      />
      <TooltipRow
        label={t('End (Longitude, Latitude): ')}
        value={`${o.object?.targetPosition?.[0]}, ${o.object?.targetPosition?.[1]}`}
      />
    </>
  ),

  centroid: (o: JsonObject) => (
    <TooltipRow
      label={t('Centroid (Longitude and Latitude): ')}
      value={`(${o.coordinate?.[0]}, ${o.coordinate?.[1]})`}
    />
  ),

  category: (o: JsonObject) =>
    o.object?.cat_color ? (
      <TooltipRow
        label={`${t('Category')}: `}
        value={formatNullCategory(`${o.object.cat_color}`)}
      />
    ) : null,

  metric: (
    o: JsonObject,
    formData: QueryFormData,
    verboseMap?: Record<string, string>,
  ) => {
    const metricConfig =
      formData.point_radius_fixed || formData.size || formData.metric;
    if (!metricConfig) return null;

    const label =
      verboseMap?.[metricConfig.value] ||
      metricConfig?.value ||
      metricConfig?.label ||
      'Metric';
    return o.object?.metric ? (
      <TooltipRow label={`${label}: `} value={`${o.object.metric}`} />
    ) : null;
  },
};

function extractValue(
  o: JsonObject,
  fieldName: string,
  checkPoints = true,
): any {
  // Tooltip fields can come from transformed feature props, extraProps, or
  // metric maps depending on chart path, so check all canonical containers.
  let value =
    [
      o.object?.[fieldName],
      o.object?.extraProps?.[fieldName],
      o.object?.metrics?.[fieldName],
      o.object?.properties?.[fieldName],
      o.object?.data?.[fieldName],
    ].find(v => v !== undefined && v !== null && v !== '') ?? '';

  if (value === '' && checkPoints && Array.isArray(o.object?.points)) {
    const allVals = o.object.points
      .map((pt: any) => pt[fieldName])
      .filter((v: any) => v !== undefined && v !== null);
    if (allVals.length > 0) {
      [value] = allVals;
      return { value, allValues: allVals };
    }
  }

  return { value, allValues: [] };
}

/**
 * Reads a metric by its label. A layer can reuse that name for a value it
 * computes: Path scales `width` and Scatter scales `radius`. So the metric's
 * own entry in extraProps wins, even when it is empty.
 */
function extractMetricValue(
  o: JsonObject,
  metricLabel: string,
  checkPoints = true,
): ReturnType<typeof extractValue> {
  const extraProps = o.object?.extraProps ?? {};
  return Object.prototype.hasOwnProperty.call(extraProps, metricLabel)
    ? { value: extraProps[metricLabel] ?? '', allValues: [] }
    : extractValue(o, metricLabel, checkPoints);
}

function formatValue(value: any): string {
  if (value === '') return '';

  if (
    typeof value === 'string' &&
    value.match(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}/)
  ) {
    return new Date(value).toLocaleString();
  }

  return `${value}`;
}

function buildFieldBasedTooltipItems(
  o: JsonObject,
  formData: QueryFormData,
): JSX.Element[] {
  const tooltipItems: JSX.Element[] = [];

  formData.tooltip_contents.forEach((item: any, index: number) => {
    let label = '';
    let fieldName = '';

    if (typeof item === 'string') {
      label = item;
      fieldName = item;
    } else if (item.item_type === 'column') {
      label = item.verbose_name || item.column_name || item.label;
      fieldName = item.column_name;
    } else if (item.item_type === 'metric') {
      label = item.verbose_name || item.metric_name || item.label;
      fieldName = item.metric_name || item.label;
    }

    if (!label || !fieldName) return;

    const extracted =
      item.item_type === 'metric'
        ? extractMetricValue(o, fieldName)
        : extractValue(o, fieldName);
    let { value } = extracted;

    if (
      formData.viz_type === 'deck_screengrid' &&
      extracted.allValues.length > 0
    ) {
      value = extracted.allValues.join(', ');
    }

    // we use an empty string as sentinel for "missing value"
    // but want to keep other falsy values like '0'
    if (value !== '') {
      const formattedValue =
        value === NULL_CATEGORY_KEY
          ? formatNullCategory(value)
          : formatValue(value);
      tooltipItems.push(
        <TooltipRow
          key={`tooltip-${index}`}
          label={`${label}: `}
          value={formattedValue}
        />,
      );
    }
  });

  // For example, in geojson polygon charts, users can only pick columns as tooltip_contents.
  // We still include the configured metric, so hover also shows the aggregation value.
  // formData.metric represents one configured metric; but depending on its type,
  // it might be represented differently:
  // 1. String metric (legacy/simple)
  //    sum__value
  // 2. Select option style object
  //    { label: SUM(value), value: sum__value }
  // 3. Adhoc metric style object
  //    { label: ..., value: ... (optional), expressionType: ..., ... }
  const metricAliasCandidates: string[] = [];
  if (typeof formData.metric === 'string') {
    metricAliasCandidates.push(formData.metric);
  } else if (formData.metric) {
    const metric = formData.metric as { label?: string; value?: string };
    if (metric.label) metricAliasCandidates.push(metric.label);
    if (metric.value) metricAliasCandidates.push(metric.value);
  }
  const foundMetricAlias = metricAliasCandidates[0] || '';

  const hasSelectedMetricItem = formData.tooltip_contents.some(
    (item: string | { item_type?: string }) =>
      (item && typeof item === 'object' && item.item_type === 'metric') ||
      (typeof item === 'string' && metricAliasCandidates.includes(item)),
  );

  if (!hasSelectedMetricItem && foundMetricAlias) {
    const { value } = extractMetricValue(o, foundMetricAlias, false);
    const metricValue = value === '' ? (o.object?.metric ?? '') : value;
    if (metricValue !== '') {
      tooltipItems.push(
        <TooltipRow
          key="tooltip-configured-metric"
          label={`${foundMetricAlias}: `}
          value={formatValue(metricValue)}
        />,
      );
    }
  }

  return tooltipItems;
}

function createScreenGridData(
  o: JsonObject,
  fieldName: string,
  extractResult: { value: any; allValues: any[] },
): Record<string, any> {
  const result: Record<string, any> = {};

  if (extractResult.allValues.length > 0) {
    result[fieldName] = extractResult.allValues;
    result[`${fieldName}s`] = extractResult.allValues.join(', ');
    result[`${fieldName}_count`] = extractResult.allValues.length;
  } else {
    const count = o.object?.count || 0;
    const value = o.object?.value || 0;
    const aggregatedValue = `Aggregated: ${count} points, total value: ${value}`;
    result[fieldName] = aggregatedValue;
    result[`${fieldName}_aggregated`] = aggregatedValue;
  }

  return result;
}

function processTooltipContentItem(
  item: any,
  o: JsonObject,
  formData: QueryFormData,
): Record<string, any> {
  let fieldName = '';

  if (typeof item === 'string') {
    fieldName = item;
  } else if (item?.item_type === 'column') {
    fieldName = item.column_name;
  } else if (item?.item_type === 'metric') {
    fieldName = item.metric_name || item.label;
  }

  if (!fieldName) return {};

  const isMetric = item?.item_type === 'metric';
  const extractResult = isMetric
    ? extractMetricValue(o, fieldName)
    : extractValue(o, fieldName);
  const { value } = extractResult;

  if (formData.viz_type === 'deck_screengrid' && !value) {
    return createScreenGridData(o, fieldName, extractResult);
  }

  if (extractResult.allValues.length > 0) {
    return {
      [fieldName]: extractResult.allValues,
      [`${fieldName}s`]: extractResult.allValues.join(', '),
      [`${fieldName}_count`]: extractResult.allValues.length,
    };
  }

  // The template data starts as a copy of the layer's props, so an empty metric
  // has to replace a prop of the same name.
  if (value !== '' || (isMetric && o.object?.[fieldName] != null)) {
    return { [fieldName]: value };
  }

  return {};
}

export function createHandlebarsTooltipData(
  o: JsonObject,
  formData: QueryFormData,
): Record<string, any> {
  const initialData: Record<string, any> = {
    ...o.object,
    coordinate: o.coordinate,
    index: o.index,
    picked: o.picked,
    title: formData.viz_type || 'Chart',
    coordinateString: o.coordinate
      ? `${o.coordinate[0]}, ${o.coordinate[1]}`
      : '',
    positionString: o.object?.position
      ? `${o.object.position[0]}, ${o.object.position[1]}`
      : '',
    threshold: o.object?.contour?.threshold,
    contourThreshold: o.object?.contour?.threshold,
    nearbyPoints: o.object?.nearbyPoints,
    totalPoints: o.object?.totalPoints,
  };

  let data = { ...initialData };

  if (
    formData.viz_type === 'deck_heatmap' ||
    formData.viz_type === 'deck_contour'
  ) {
    if (o.object?.position) {
      data = {
        ...data,
        LON: o.object.position[0],
        LAT: o.object.position[1],
      };
    }
    if (o.coordinate) {
      data = {
        ...data,
        LON: o.coordinate[0],
        LAT: o.coordinate[1],
      };
    }

    if (!o.object && formData.viz_type === 'deck_heatmap') {
      data = {
        ...data,
        aggregated: true,
        note: 'Aggregated cell - individual point data not available',
      };
    }
  }

  if (formData.tooltip_contents && formData.tooltip_contents.length > 0) {
    const tooltipData = formData.tooltip_contents.reduce(
      (acc: any, item: any) => {
        const itemData = processTooltipContentItem(item, o, formData);
        return { ...acc, ...itemData };
      },
      {},
    );

    data = { ...data, ...tooltipData };
  }

  // Applied after the tooltip-contents merge so a configured `cat_color` item
  // cannot reintroduce the raw null sentinel.
  if (data.cat_color === NULL_CATEGORY_KEY) {
    data = { ...data, cat_color: formatNullCategory(data.cat_color) };
  }

  return data;
}

export function generateEnhancedDefaultTemplate(
  tooltipContents: any[],
  formData: QueryFormData,
): string {
  return createDefaultTemplateWithLimits(tooltipContents, formData);
}

export function useTooltipContent(
  formData: QueryFormData,
  defaultTooltipGenerator: (o: JsonObject) => JSX.Element,
) {
  const tooltipContentGenerator = useMemo(
    () => (o: JsonObject) => {
      if (
        formData.tooltip_template?.trim() &&
        !formData.tooltip_template.includes(
          'Drop columns/metrics in "Tooltip contents" above',
        )
      ) {
        const tooltipData = createHandlebarsTooltipData(o, formData);
        return (
          <div className="deckgl-tooltip" data-tooltip-type="custom">
            <MemoizedHandlebarsRenderer
              templateSource={formData.tooltip_template}
              data={tooltipData}
            />
          </div>
        );
      }

      if (formData.tooltip_contents && formData.tooltip_contents.length > 0) {
        const tooltipItems = buildFieldBasedTooltipItems(o, formData);
        return <div className="deckgl-tooltip">{tooltipItems}</div>;
      }

      return defaultTooltipGenerator(o);
    },
    [
      formData.tooltip_template,
      formData.tooltip_contents,
      formData.viz_type,
      defaultTooltipGenerator,
    ],
  );

  return tooltipContentGenerator;
}

export function createTooltipContent(
  formData: QueryFormData,
  defaultTooltipGenerator: (o: JsonObject) => JSX.Element | null,
) {
  return (o: JsonObject) => {
    if (
      formData.tooltip_template?.trim() &&
      !formData.tooltip_template.includes(
        'Drop columns/metrics in "Tooltip contents" above',
      )
    ) {
      const tooltipData = createHandlebarsTooltipData(o, formData);
      return (
        <div className="deckgl-tooltip" data-tooltip-type="custom">
          <MemoizedHandlebarsRenderer
            templateSource={formData.tooltip_template}
            data={tooltipData}
          />
        </div>
      );
    }

    if (formData.tooltip_contents && formData.tooltip_contents.length > 0) {
      const tooltipItems = buildFieldBasedTooltipItems(o, formData);
      return <div className="deckgl-tooltip">{tooltipItems}</div>;
    }

    return defaultTooltipGenerator(o);
  };
}

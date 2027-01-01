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

import type { EChartsCoreOption } from 'echarts/core';
import type { CustomEChartOptions } from './eChartOptionsSchema';

type PlainObject = Record<string, unknown>;

function isPlainObject(value: unknown): value is PlainObject {
  return (
    typeof value === 'object' &&
    value !== null &&
    !Array.isArray(value) &&
    Object.prototype.toString.call(value) === '[object Object]'
  );
}

/**
 * Returns the custom options to merge into one generated series, which keeps
 * its own name, id and existing markLine.
 */
function getSeriesOverrides(
  series: PlainObject,
  custom: PlainObject,
): CustomEChartOptions {
  const { name: _name, id: _id, ...shared } = custom;
  // Chart-generated markLines carry their own data and styling.
  const { markLine: _markLine, ...withoutMarkLine } = shared;
  return (
    series.markLine === undefined ? shared : withoutMarkLine
  ) as CustomEChartOptions;
}

/**
 * Deep merges custom EChart options into base options.
 * Arrays are replaced entirely, objects are merged recursively.
 * A `series` object is merged into every series, as theme overrides do,
 * except that each series keeps its own name, id and existing markLine.
 * Entries of a `series` array are merged the same way, but only into the series
 * with the same name. Entries that match no series are ignored.
 *
 * @param baseOptions - The base ECharts options object
 * @param customOptions - Custom options to merge (from safeParseEChartOptions)
 * @returns Merged ECharts options
 */
export function mergeCustomEChartOptions<T extends EChartsCoreOption>(
  baseOptions: T,
  customOptions: CustomEChartOptions | undefined,
): T & Partial<CustomEChartOptions> {
  type MergedResult = T & Partial<CustomEChartOptions>;

  if (!customOptions) {
    return baseOptions as MergedResult;
  }

  const result = { ...baseOptions } as MergedResult;

  for (const key of Object.keys(customOptions) as Array<
    keyof typeof customOptions
  >) {
    const customValue = customOptions[key];
    const baseValue = result[key as keyof T];

    if (customValue === undefined) {
      continue;
    }

    if (isPlainObject(customValue) && isPlainObject(baseValue)) {
      // Recursively merge nested objects
      (result as PlainObject)[key] = mergeCustomEChartOptions(
        baseValue as EChartsCoreOption,
        customValue as CustomEChartOptions,
      );
    } else if (
      key === 'series' &&
      isPlainObject(customValue) &&
      Array.isArray(baseValue)
    ) {
      // Apply a single series object to every series, except the fields
      // that identify an individual series
      (result as PlainObject)[key] = baseValue.map(series =>
        isPlainObject(series)
          ? mergeCustomEChartOptions(
              series as EChartsCoreOption,
              getSeriesOverrides(series, customValue),
            )
          : series,
      );
    } else if (
      key === 'series' &&
      Array.isArray(customValue) &&
      Array.isArray(baseValue)
    ) {
      // Several generated series can share a name, such as a forecast's trend
      // and confidence band, so an entry applies to all of them
      const entries = (customValue as unknown[]).filter(
        (entry): entry is PlainObject =>
          isPlainObject(entry) && entry.name !== undefined,
      );
      (result as PlainObject)[key] = baseValue.map(series =>
        isPlainObject(series)
          ? entries
              .filter(entry => entry.name === series.name)
              .reduce<EChartsCoreOption>(
                (merged, entry) =>
                  mergeCustomEChartOptions(
                    merged,
                    getSeriesOverrides(series, entry),
                  ),
                series,
              )
          : series,
      );
    } else {
      // Replace arrays and primitive values directly
      (result as PlainObject)[key] = customValue;
    }
  }

  return result;
}

export default mergeCustomEChartOptions;

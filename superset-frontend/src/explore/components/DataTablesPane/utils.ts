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
import { useEffect } from 'react';
import { ensureIsArray, addLabelMapToVerboseMap } from '@superset-ui/core';
import { QueryResultInterface, ResultTypes } from './types';

/**
 * A mixed chart can be reconfigured to return fewer result panes than before
 * (e.g. dropping a query), which removes the corresponding results tab. If the
 * selected tab was one of those, the active key goes stale and the data panel
 * renders blank until the user reselects a valid tab. Returns the first
 * results tab to fall back to in that case, otherwise undefined.
 */
export const getStaleResultsTabFallback = (
  activeTabKey: string,
  resultsTabKeys: string[],
): string | undefined =>
  activeTabKey.startsWith(ResultTypes.Results) &&
  !resultsTabKeys.includes(activeTabKey)
    ? ResultTypes.Results
    : undefined;

/**
 * Switches the active tab back to the first results tab when it goes stale,
 * per `getStaleResultsTabFallback`.
 */
export const useStaleResultsTabFallback = (
  activeTabKey: string,
  tabKeys: string[],
  setActiveTabKey: (key: string) => void,
) => {
  const fallback = getStaleResultsTabFallback(activeTabKey, tabKeys);

  useEffect(() => {
    if (fallback) {
      setActiveTabKey(fallback);
    }
  }, [fallback, setActiveTabKey]);
};

/**
 * A query result as returned by the chart data API, whose rows are keyed by
 * column name and which may carry the backend `label_map`.
 */
export interface TableDataWithLabelMap extends Omit<
  QueryResultInterface,
  'data'
> {
  data: ReadonlyArray<object>;
  label_map?: Record<string, string[]>;
}

/**
 * Transforms the table data by applying formatting logic, such as renaming columns based on a label map.
 *
 * @param responseArray - An array of query result interfaces possibly containing a label_map.
 * @returns An array of query result interfaces with updated colnames and data.
 */
export const transformTableData = (
  responseArray: ReadonlyArray<TableDataWithLabelMap>,
): QueryResultInterface[] =>
  responseArray.map(response => {
    const labelMap = response.label_map || {};
    /**
     * Inverts the label map to create a verbose map.
     *
     * For example if labelMap is { "Sales": ["total_sales"], "Profit": ["total_profit"] },
     * the verboseMap will be { "total_sales": "Sales", "total_profit": "Profit" }
     */
    const verboseMap = Object.entries(labelMap).reduce<Record<string, string>>(
      (acc, [key, value]) => {
        const parts = ensureIsArray(value);
        if (parts.length === 1) {
          acc[parts[0]] = key;
        }
        return acc;
      },
      {},
    );

    const updatedVerboseMap = addLabelMapToVerboseMap(labelMap, verboseMap);

    return {
      ...response,
      // Updates the response's colnames and data using the verbose map.
      colnames: response.colnames.map(
        colname => updatedVerboseMap[colname] || colname,
      ),
      /**
       * Maps through each row of data and updates the keys using the verbose map.
       * For example, if a row is { "total_sales": 100, "total_profit": 20 },
       * it will be transformed to { "total_sales": 100, "total_profit": 20, "Sales": 100, "Profit": 20 }
       */
      data: response.data.map(row =>
        Object.entries(row).reduce<Record<string, unknown>>(
          (acc, [key, value]) => {
            acc[key] = value;
            acc[updatedVerboseMap[key] || key] = value;
            return acc;
          },
          {},
        ),
      ) as unknown as QueryResultInterface['data'],
    };
  });

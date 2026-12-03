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

import { useEffect, useMemo, useState } from 'react';
import { SupersetClient } from '../../..';
import { getMatrixifyConfig, MatrixifyFormData } from '../../types/matrixify';

export type MatrixifyAllowedValuesStatus = 'success' | 'loading' | 'error';

export interface MatrixifyAllowedValuesState {
  status: MatrixifyAllowedValuesStatus;
  /**
   * Map of dimension column name -> set of string-normalized values the
   * current viewer is allowed to see (RLS applied by the backend).
   */
  allowedByColumn: Record<string, Set<string>>;
}

export interface MatrixifyAllowedValuesFormData extends MatrixifyFormData {
  /** ``${id}__${type}`` identifier the datasource column-values endpoint is keyed by */
  datasource?: string;
  /** Saved chart id; lets viewers without a dataset grant resolve through the chart */
  slice_id?: number;
  /** Dashboard the chart renders on; extends chart access to its listed viewers */
  dashboardId?: number;
}

interface AllowedValuesSource {
  datasource?: string;
  sliceId?: number;
  dashboardId?: number;
}

/**
 * A resolution tagged with the request it belongs to, so a result fetched for a
 * previous datasource/axis is never mistaken for the current one.
 */
interface ResolvedAllowedValues extends MatrixifyAllowedValuesState {
  key: string;
}

const NO_ALLOWED_VALUES: Record<string, Set<string>> = {};
const NO_DIMENSIONS_KEY = '[]';

/**
 * Collect the distinct dimension columns referenced by the matrixify axes.
 */
function getDimensionColumns(formData: MatrixifyFormData): string[] {
  const config = getMatrixifyConfig(formData);
  if (!config) {
    return [];
  }
  const columns = new Set<string>();
  [config.rows, config.columns].forEach(axis => {
    if (axis.mode === 'dimensions' && axis.dimension?.dimension) {
      columns.add(axis.dimension.dimension);
    }
  });
  return Array.from(columns);
}

async function getValues(
  endpoint: string,
  signal: AbortSignal,
): Promise<unknown[]> {
  const { json } = await SupersetClient.get({ endpoint, signal });
  return json?.result || [];
}

/**
 * Fetch the distinct values the viewer is permitted to see for a column, with
 * the viewer's row-level security applied server-side.
 *
 * A saved chart resolves through its own ``matrixify_values`` endpoint, which
 * gates on access to the chart (so dashboard viewers and embedded guests, who
 * hold no dataset grant of their own, get an answer). The datasource
 * ``column/<col>/values/`` endpoint is the fallback for unsaved charts and for
 * an axis changed in explore but not yet saved, where the chart endpoint
 * refuses the column; it requires the datasource-level permission the chart
 * author holds.
 */
async function fetchAllowedValues(
  { datasource, sliceId, dashboardId }: AllowedValuesSource,
  column: string,
  signal: AbortSignal,
): Promise<unknown[]> {
  const encodedColumn = encodeURIComponent(column);
  if (sliceId) {
    const query = dashboardId ? `?dashboard_id=${dashboardId}` : '';
    try {
      return await getValues(
        `/api/v1/chart/${sliceId}/matrixify_values/${encodedColumn}/${query}`,
        signal,
      );
    } catch (error) {
      if (!datasource || signal.aborted) {
        throw error;
      }
    }
  }
  if (!datasource) {
    throw new Error(
      'Matrixify allow-list has no datasource or chart to resolve',
    );
  }
  const [id, type] = String(datasource).split('__');
  return getValues(
    `/api/v1/datasource/${type}/${id}/column/${encodedColumn}/values/`,
    signal,
  );
}

/**
 * Resolve, per render, which dimension values the current viewer is allowed to
 * see. Matrixify axis values are frozen into ``formData`` at design time, so
 * without this the grid would be built from the chart author's RLS context and
 * leak values (as subplot headers + empty cells) to restricted viewers. The
 * renderer intersects the stored values against the returned allow-list.
 *
 * Fails closed: while loading the grid must not render, and on error the
 * allow-list is treated as empty rather than falling back to the unfiltered
 * (leaking) list.
 */
export function useMatrixifyAllowedValues(
  formData: MatrixifyAllowedValuesFormData,
): MatrixifyAllowedValuesState {
  const { datasource, slice_id: sliceId, dashboardId } = formData;
  // Serialize the dimension columns to a primitive key. ``formData`` is a fresh
  // object on most renders, so the effect must depend on this stable string
  // rather than the (always-new) array, otherwise it would refetch in a loop.
  const columnsKey = useMemo(
    () => JSON.stringify([...getDimensionColumns(formData)].sort()),
    [formData],
  );
  // Identifies the resolution this render requires; state tagged with any other
  // key describes a datasource/chart/axis the viewer is no longer looking at.
  const fetchKey = `${datasource ?? ''}|${sliceId ?? ''}|${dashboardId ?? ''}|${columnsKey}`;

  const [resolved, setResolved] = useState<ResolvedAllowedValues | null>(null);

  useEffect(() => {
    const dimensionColumns: string[] = JSON.parse(columnsKey);
    // Whatever this effect resolves is void once its inputs change, including
    // a detour through metrics-only and back to the same axis, which would
    // otherwise find a stale resolution under a matching key.
    const invalidate = () => setResolved(null);

    // Metrics-only matrixify has no dimension axes: nothing to resolve.
    if (dimensionColumns.length === 0) {
      return invalidate;
    }

    if (!datasource && !sliceId) {
      setResolved({
        key: fetchKey,
        status: 'error',
        allowedByColumn: NO_ALLOWED_VALUES,
      });
      return invalidate;
    }

    const controller = new AbortController();
    const source: AllowedValuesSource = { datasource, sliceId, dashboardId };

    (async () => {
      try {
        const results = await Promise.all(
          dimensionColumns.map(column =>
            fetchAllowedValues(source, column, controller.signal).then(
              values => [column, values] as const,
            ),
          ),
        );
        if (controller.signal.aborted) {
          return;
        }
        const allowedByColumn: Record<string, Set<string>> = {};
        results.forEach(([column, values]) => {
          allowedByColumn[column] = new Set(values.map(value => String(value)));
        });
        setResolved({ key: fetchKey, status: 'success', allowedByColumn });
      } catch {
        if (!controller.signal.aborted) {
          setResolved({
            key: fetchKey,
            status: 'error',
            allowedByColumn: NO_ALLOWED_VALUES,
          });
        }
      }
    })();

    return () => {
      controller.abort();
      invalidate();
    };
  }, [datasource, sliceId, dashboardId, columnsKey, fetchKey]);

  return useMemo<MatrixifyAllowedValuesState>(() => {
    if (columnsKey === NO_DIMENSIONS_KEY) {
      return { status: 'success', allowedByColumn: NO_ALLOWED_VALUES };
    }
    // Derive the status from the key rather than from a state reset inside the
    // effect: when the axis or datasource changes, the render that observes the
    // new key must already report loading, or the grid would be built once from
    // the previous allow-list (missing the new column, so unfiltered).
    if (resolved?.key !== fetchKey) {
      return { status: 'loading', allowedByColumn: NO_ALLOWED_VALUES };
    }
    return {
      status: resolved.status,
      allowedByColumn: resolved.allowedByColumn,
    };
  }, [columnsKey, fetchKey, resolved]);
}

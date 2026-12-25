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
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
} from 'react';
import type { CanvasRendererProps, FilterValue } from 'src/core/canvas/types';
import { t } from '@apache-superset/core/translation';
import { getClientErrorObject } from '@superset-ui/core';
import { LOG_ACTIONS_CANVAS_ERROR } from 'src/logger/LogUtils';
import {
  DataBinding,
  datasourceOf,
  fetchPlacementData,
  PlacementData,
  runtimeFilters,
} from './echarts/chartData';
import { useCanvasLogger } from './useCanvasLogger';

/** The draft a canvas page shows, if any; its placements read from it. */
export const CanvasDraftContext = createContext<string | undefined>(undefined);
/** The version a canvas page previews, if any; its placements read from it. */
export const CanvasVersionContext = createContext<string | undefined>(
  undefined,
);

/** Rows, types and field metadata share one request lifetime. */
export interface WidgetRows extends PlacementData {
  loading: boolean;
  error?: string;
  /** The server refused the query for the viewer's access. */
  forbidden?: boolean;
  /** The binding's dataset as `<id>__table`, for opening it elsewhere. */
  datasource?: string;
  /** Runs the query again, as after a failure. */
  retry?: () => void;
}

/** The column the server groups by the grain: the first non-empty dimension. */
function grainedColumn(binding: DataBinding | undefined) {
  const column = binding?.dimensions?.find(Boolean);
  return binding?.timeGrain && column
    ? { column, grain: binding.timeGrain }
    : undefined;
}

/** Restrict the shared normalizer to server responses and fixed transport errors. */
function canNormalizeError(
  error: unknown,
): error is Parameters<typeof getClientErrorObject>[0] {
  if (error instanceof Response) return !error.bodyUsed;
  return (
    (error instanceof TypeError && error.message === 'Failed to fetch') ||
    Boolean(
      error &&
      typeof error === 'object' &&
      'statusText' in error &&
      error.statusText === 'timeout' &&
      'timeout' in error &&
      typeof error.timeout === 'number',
    )
  );
}

/**
 * The values that narrow a widget's data: those of the filters and of the
 * cross-filter sources whose scope includes it.
 */
export const dataFilters = ({
  filters,
  crossFilters,
}: Pick<CanvasRendererProps, 'filters' | 'crossFilters'>): FilterValue[] => [
  ...filters,
  ...crossFilters,
];

/**
 * A placement's rows, queried on the server from its stored `dataBinding`,
 * narrowed by the filter values that reach it and refetched on refresh. A
 * widget without a binding gets none.
 */
export function useWidgetRows(
  {
    canvasId,
    nodeId,
    props,
  }: Pick<CanvasRendererProps, 'canvasId' | 'nodeId' | 'props'>,
  filters: FilterValue[],
  refreshKey: number,
): WidgetRows {
  const draftToken = useContext(CanvasDraftContext);
  const versionUuid = useContext(CanvasVersionContext);
  const log = useCanvasLogger(canvasId, {
    isDraft: Boolean(draftToken),
    versionUuid,
  });
  const binding = props?.dataBinding as DataBinding | undefined;
  const datasource = datasourceOf(binding);
  const bound = Boolean(datasource);
  const selected = runtimeFilters(filters);
  // The binding is in the key so an edit refetches; the server reads it from
  // the stored definition.
  const key = JSON.stringify([
    canvasId,
    nodeId,
    binding ?? null,
    selected,
    draftToken ?? null,
    versionUuid ?? null,
  ]);
  const [attempt, setAttempt] = useState(0);
  const [state, setState] = useState<{ key: string; value: WidgetRows }>({
    key,
    value: { rows: [], loading: bound },
  });

  useEffect(() => {
    if (!bound) {
      setState({ key, value: { rows: [], loading: false } });
      return undefined;
    }
    let cancelled = false;
    // Refresh the same request in place; a new binding/context starts empty.
    setState(previous => ({
      key,
      value: {
        ...(previous.key === key ? previous.value : { rows: [] }),
        loading: true,
      },
    }));
    fetchPlacementData({
      canvasId,
      placementId: nodeId,
      draftToken,
      versionUuid,
      filters: selected,
      grained: grainedColumn(binding),
    })
      .then(data => {
        if (!cancelled) {
          setState({ key, value: { ...data, loading: false } });
        }
      })
      .catch(async (e: unknown) => {
        if (cancelled) return;
        let message = t("The widget's query failed");
        let status: number | undefined;
        let errorType: string | undefined;
        try {
          // Unwrap HTTP failures without allowing arbitrary message/statusText
          // fallbacks, including the normalizer's consumed-Response fallback.
          const input =
            e && typeof e === 'object' && 'response' in e ? e.response : e;
          if (canNormalizeError(input)) {
            const clientError = await getClientErrorObject(input);
            if (clientError.error) message = clientError.error;
            ({ status } = clientError);
            errorType = clientError.errors?.[0]?.error_type;
          }
        } catch {
          // A malformed transport error must not expose the raw exception.
        }
        if (!cancelled) {
          setState({
            key,
            value: {
              rows: [],
              loading: false,
              error: message,
              forbidden: status === 403,
            },
          });
          // The backend counts these too, but only the client knows which
          // placement was on screen. The message is deliberately not sent.
          log(LOG_ACTIONS_CANVAS_ERROR, {
            scope: 'widget_data',
            placement_id: nodeId,
            status,
            error_type: errorType,
            has_err: true,
          });
        }
      });
    return () => {
      cancelled = true;
    };
    // The key stands in for the binding and filters, recreated every render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [canvasId, log, nodeId, key, refreshKey, attempt]);
  const retry = useCallback(() => setAttempt(count => count + 1), []);

  // Stable between renders, so callers can depend on it in effects.
  return useMemo(
    () => ({
      ...(state.key === key ? state.value : { rows: [], loading: bound }),
      datasource,
      retry,
    }),
    [state, key, bound, datasource, retry],
  );
}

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

import type { canvas } from '@apache-superset/core';
import { GenericDataType } from '@apache-superset/core/common';
import {
  type DataBinding,
  fetchPlacementData,
  grainedColumn,
  type RuntimeFilterValue,
} from './echarts/chartData';
import type { CanvasLogger } from './useCanvasLogger';

export const protocol = 'superset.widget-bridge/1';

interface Session {
  canvasId: number;
  placementId: string;
  widgetId: string;
  draftToken?: string;
  versionUuid?: string;
  bindings: Record<string, DataBinding>;
  emitsFilter: boolean;
  log: CanvasLogger;
  resize: (height: number) => void;
  offerLink: (path: string) => void;
  publish: (value: canvas.WidgetFilter | undefined) => void;
  filters: () => RuntimeFilterValue[];
}

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function isFilter(value: unknown): value is canvas.WidgetFilter {
  if (
    !record(value) ||
    Object.keys(value).length !== 3 ||
    typeof value.datasetId !== 'number' ||
    !Number.isSafeInteger(value.datasetId) ||
    value.datasetId <= 0 ||
    typeof value.column !== 'string' ||
    !value.column ||
    value.column.length > 255
  )
    return false;
  if (Array.isArray(value.values)) {
    return (
      value.values.length <= 100 &&
      value.values.every(
        item => typeof item === 'string' && item.length <= 1024,
      )
    );
  }
  return (
    typeof value.timeRange === 'string' &&
    value.timeRange.length > 0 &&
    value.timeRange.length <= 255
  );
}

async function readData(
  session: Session,
  name: string,
): ReturnType<canvas.WidgetBridgeV1['data']> {
  const { canvasId, placementId, widgetId, draftToken, versionUuid } = session;
  const { rows, coltypes = {} } = await fetchPlacementData({
    canvasId,
    placementId,
    draftToken,
    versionUuid,
    namedBinding: { widgetId, name },
    grained: grainedColumn(session.bindings[name]),
    filters: session.filters(),
  });
  const names = Object.keys(rows[0] ?? coltypes);
  return {
    columns: names.map(column => ({
      name: column,
      type: GenericDataType[coltypes[column]] ?? 'Unknown',
    })),
    rowCount: rows.length,
    rows: rows.map(row => names.map(column => row[column])),
  };
}

/** The port is private to one document. Never reply via the navigable WindowProxy. */
export function serveBridge(port: MessagePort, session: Session) {
  let windowStart = performance.now();
  let calls = 0;
  let inFlight = 0;

  port.onmessage = async ({ data }: MessageEvent<unknown>) => {
    if (!record(data) || !Number.isSafeInteger(data.id)) return;
    const { id, method, value } = data;
    const fail = (code: string) =>
      port.postMessage({ type: 'result', id, error: { code } });
    if (performance.now() - windowStart >= 10000) {
      windowStart = performance.now();
      calls = 0;
    }
    calls += 1;
    if (calls > 30) {
      fail('rate_limited');
      return;
    }
    const { bindings, placementId, widgetId } = session;
    if (
      Object.keys(data).length !== 3 ||
      (method !== 'data' &&
        method !== 'filter' &&
        method !== 'resize' &&
        method !== 'openInternal')
    ) {
      fail('invalid_request');
      return;
    }
    session.log('canvas_sandbox_call', {
      placement_id: placementId,
      widget_id: widgetId,
      method,
    });
    let result: unknown;
    switch (method) {
      case 'data': {
        if (
          typeof value !== 'string' ||
          !Object.prototype.hasOwnProperty.call(bindings, value)
        ) {
          fail('unknown_binding');
          return;
        }
        if (inFlight >= 4) {
          fail('rate_limited');
          return;
        }
        inFlight += 1;
        const filters = session.filters();
        try {
          result = await readData(session, value);
          if (session.filters() !== filters) {
            fail('filters_changed');
            return;
          }
        } catch {
          fail('query_failed');
          return;
        } finally {
          inFlight -= 1;
        }
        break;
      }
      case 'filter':
        if (!session.emitsFilter || (value !== null && !isFilter(value))) {
          fail('invalid_filter');
          return;
        }
        session.publish(value ?? undefined);
        break;
      case 'resize':
        if (
          typeof value !== 'number' ||
          !Number.isSafeInteger(value) ||
          value < 1 ||
          value > 4096
        ) {
          fail('invalid_height');
          return;
        }
        session.resize(value);
        break;
      case 'openInternal':
        if (
          typeof value !== 'string' ||
          !/^\/(canvas|superset\/dashboard)\/[1-9]\d{0,15}\/$/.test(value)
        ) {
          fail('invalid_path');
          return;
        }
        session.offerLink(value);
        break;
      default:
        return;
    }
    port.postMessage({ type: 'result', id, value: result });
  };
}

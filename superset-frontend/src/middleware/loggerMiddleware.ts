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
/* eslint-disable camelcase */
/* eslint prefer-const: 2 */
import { nanoid } from 'nanoid';
import { SupersetClient } from '@superset-ui/core';
import type { Middleware, Dispatch, Action } from 'redux';

import { safeStringify } from '../utils/safeStringify';
import { LOG_EVENT } from '../logger/actions';
import {
  LOG_EVENT_TYPE_TIMING,
  LOG_ACTIONS_SPA_NAVIGATION,
} from '../logger/LogUtils';
import DebouncedMessageQueue from '../utils/DebouncedMessageQueue';
import { canvas } from '../core/canvas';
import { ensureAppRoot } from '../utils/navigationUtils';
import {
  useDashboardInfoStore,
  useDashboardLayoutStore,
} from '../dashboard/stores';
import type { QueryEditor } from '../SqlLab/types';

type LogEventSource =
  | 'dashboard'
  | 'embedded_dashboard'
  | 'explore'
  | 'sqlLab'
  | 'slice'
  | 'canvas';

interface LogEventData {
  source?: LogEventSource;
  source_id?: string | number;
  dashboard_id?: number;
  slice_id?: number;
  canvas_id?: number;
  db_id?: number;
  schema?: string;
  impression_id?: string;
  version?: string;
  ts?: number;
  event_name?: string;
  event_type?: 'timing' | 'user';
  trigger_event?: string | number;
  event_id?: string;
  visibility?: DocumentVisibilityState;
  target_id?: string;
  target_name?: string;
  path?: string;
  [key: string]: unknown;
}

interface LogEventAction extends Action<typeof LOG_EVENT> {
  type: typeof LOG_EVENT;
  payload: {
    eventName: string;
    eventData?: LogEventData;
  };
}

interface ExploreState {
  slice?: {
    slice_id?: number;
  };
}

interface SqlLabState {
  queryEditors: QueryEditor[];
  tabHistory: string[];
}

// dashboardInfo and dashboardLayout live in Zustand (read via their stores
// below); only these slices remain in the Redux store.
interface LoggerRootState {
  explore?: ExploreState;
  impressionId?: string;
  sqlLab?: SqlLabState;
}

interface LoggerStore {
  getState: () => LoggerRootState;
  dispatch: Dispatch;
}

const LOG_ENDPOINT = '/log/?explode=events';

const sendBeacon = (events: LogEventData[]): void => {
  if (events.length <= 0) {
    return;
  }

  let endpoint = LOG_ENDPOINT;
  const [firstEvent] = events;
  const { source, source_id } = firstEvent;
  // backend logs treat these request params as first-class citizens
  if (source === 'dashboard' || source === 'embedded_dashboard') {
    endpoint += `&dashboard_id=${source_id}`;
  } else if (source === 'slice') {
    endpoint += `&slice_id=${source_id}`;
  } else if (source === 'canvas') {
    endpoint += `&canvas_id=${source_id}`;
  }

  if (navigator.sendBeacon) {
    const formData = new FormData();
    formData.append('events', safeStringify(events));
    if (SupersetClient.getGuestToken()) {
      // if we have a guest token, we need to send it for auth via the form
      formData.append('guest_token', SupersetClient.getGuestToken() as string);
    }
    navigator.sendBeacon(ensureAppRoot(endpoint), formData);
  } else {
    SupersetClient.post({
      endpoint,
      postPayload: { events },
      parseMethod: null,
    });
  }
};

// beacon API has data size limit = 2^16.
// assume avg each log entry has 2^6 characters
const MAX_EVENTS_PER_REQUEST = 1024;
const logMessageQueue = new DebouncedMessageQueue<LogEventData>({
  callback: sendBeacon,
  sizeThreshold: MAX_EVENTS_PER_REQUEST,
  delayThreshold: 1000,
});

// Embedded dashboards are served from `/dashboard/:idOrSlug/embedded/` and
// `/embedded/:uuid/`. Matching these specific shapes avoids false positives
// for regular dashboards (e.g. a dashboard whose slug is "embedded").
const EMBEDDED_ROUTE_REGEX =
  /\/dashboard\/[^/]+\/embedded(?:[/?#]|$)|\/embedded\/[^/]+\/?/;

let lastEventId: string | number = 0;

const loggerMiddleware: Middleware<
  Record<string, never>,
  LoggerRootState,
  Dispatch
> =
  (store: LoggerStore) =>
  (next: Dispatch) =>
  (action: Action): LogEventData | ReturnType<Dispatch> => {
    let navPath: string | undefined;

    if ((action as LogEventAction).type !== LOG_EVENT) {
      return next(action);
    }

    const logAction = action as LogEventAction;
    const { explore, impressionId, sqlLab } = store.getState();
    const { dashboardInfo } = useDashboardInfoStore.getState();
    const { layout } = useDashboardLayoutStore.getState();
    let logMetadata: LogEventData = {
      impression_id: impressionId,
      version: 'v2',
    };
    const { eventName } = logAction.payload;
    let eventData: LogEventData = logAction.payload.eventData || {};

    if (eventName === LOG_ACTIONS_SPA_NAVIGATION) {
      navPath = eventData.path;
    }
    const path = navPath || window?.location?.href;

    // Match the actual embedded route patterns (`/dashboard/:idOrSlug/embedded/`
    // and `/embedded/:uuid/`) rather than any URL containing "/embedded/", which
    // would misclassify a regular dashboard whose slug is "embedded".
    const isEmbedded = EMBEDDED_ROUTE_REGEX.test(path ?? '');
    // The canvas page keeps `activeCanvas` current and clears it on the way
    // out, so reading it attributes every event raised while a canvas is open
    // -- including the `load_chart` and `render_chart` events that shared chart
    // components raise inside one, which otherwise carry no source at all.
    // Imported from the module rather than the `src/core` barrel: the barrel
    // reaches modules that import the store, which applies this middleware.
    const activeCanvas = canvas.getActiveCanvas();
    if (activeCanvas) {
      logMetadata = {
        source: 'canvas',
        source_id: activeCanvas.id,
        canvas_id: activeCanvas.id,
        ...logMetadata,
      };
    } else if (
      dashboardInfo?.id &&
      (path?.includes('/dashboard/') || isEmbedded)
    ) {
      logMetadata = {
        source: isEmbedded ? 'embedded_dashboard' : 'dashboard',
        source_id: dashboardInfo.id,
        dashboard_id: dashboardInfo.id,
        ...logMetadata,
      };
    } else if (explore?.slice) {
      logMetadata = {
        source: 'explore',
        source_id: explore.slice ? explore.slice.slice_id : 0,
        ...(explore.slice.slice_id && { slice_id: explore.slice.slice_id }),
        ...logMetadata,
      };
    } else if (path?.includes('/sqllab/')) {
      const editor = sqlLab?.queryEditors.find(
        ({ id }) => id === sqlLab.tabHistory.slice(-1)[0],
      );
      logMetadata = {
        source: 'sqlLab',
        source_id: editor?.id,
        db_id: editor?.dbId,
        schema: editor?.schema,
      };
    }

    eventData = {
      ...logMetadata,
      ts: new Date().getTime(),
      event_name: eventName,
      ...eventData,
    };
    if (LOG_EVENT_TYPE_TIMING.has(eventName)) {
      eventData = {
        ...eventData,
        event_type: 'timing',
        trigger_event: lastEventId,
      };
    } else {
      lastEventId = nanoid();
      eventData = {
        ...eventData,
        event_type: 'user',
        event_id: lastEventId,
        visibility: document.visibilityState,
      };
    }

    if (eventData.target_id && layout?.[eventData.target_id]) {
      const { meta } = layout[eventData.target_id];
      // chart name or tab/header text
      eventData.target_name = meta.chartId ? meta.sliceName : meta.text;
    }

    logMessageQueue.append(eventData);
    return eventData;
  };

export default loggerMiddleware;

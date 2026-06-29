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
import { useEffect, useRef } from 'react';

import { useSelector } from 'react-redux';
import { useAppDispatch } from 'src/SqlLab/hooks/useAppDispatch';
import { QueryEditor, SqlLabRootState } from 'src/SqlLab/types';
import { ExplorePageState } from 'src/explore/types';
import { RootState } from 'src/dashboard/types';
import { useDashboardInfoStore } from 'src/dashboard/stores';
import { reRunQuery } from 'src/SqlLab/actions/sqlLab';
import { retryExploreQuery } from 'src/explore/actions/timeRangeLimitsActions';
import { onRefresh } from 'src/dashboard/actions/dashboardState';
import { UNSAVED_CHART_ID } from 'src/explore/constants';
import { api } from 'src/hooks/apiResources/queryApi';
import { t } from '@apache-superset/core/translation';
import { QueryResponse } from '@superset-ui/core';

import type { ErrorMessageComponentProps } from './types';
import { ErrorAlert } from './ErrorAlert';

const OAUTH_CHANNEL_NAME = 'oauth';
const OAUTH_STORAGE_EVENT_KEY = 'oauth2_auth_complete';

// A speculative retry can unmount the error while loading. Keep its completion
// listener alive until a replacement error can retry, or the flow expires.
interface PendingRetry {
  tabId: string;
  tabIds: Set<string>;
  completedTabId?: string;
  notify?: () => void;
  dispose: () => void;
}
const pendingRetries = new Map<string, PendingRetry>();

/** Retain issued flow IDs and completion signals across a speculative retry. */
function rememberRetry(key: string, tabId: string): void {
  const previous = pendingRetries.get(key);
  const tabIds = previous?.tabIds ?? new Set<string>();
  const completedTabId = previous?.completedTabId;
  tabIds.add(tabId);
  previous?.dispose();
  let channel: BroadcastChannel | undefined;
  let pending: PendingRetry;
  let expiry: ReturnType<typeof setTimeout>;
  const complete = (completedTabId?: string) => {
    if (completedTabId && tabIds.has(completedTabId)) {
      pending.completedTabId = completedTabId;
      pending.notify?.();
    }
  };
  const storage = (event: StorageEvent) => {
    if (event.key === OAUTH_STORAGE_EVENT_KEY && event.newValue) {
      try {
        complete((JSON.parse(event.newValue) as { tabId?: string }).tabId);
      } catch {
        // Ignore malformed completion messages.
      }
    }
  };
  pending = {
    tabId,
    tabIds,
    completedTabId,
    dispose: () => {
      clearTimeout(expiry);
      channel?.close();
      window.removeEventListener('storage', storage);
      // A stale holder must not drop a newer entry that replaced this one.
      if (pendingRetries.get(key) === pending) {
        pendingRetries.delete(key);
      }
    },
  };
  // Bound listener retention when a retry succeeds or the operation is abandoned.
  expiry = setTimeout(() => pending.dispose(), 5 * 60 * 1000);
  pendingRetries.set(key, pending);
  window.addEventListener('storage', storage);
  try {
    if (typeof BroadcastChannel !== 'undefined') {
      channel = new BroadcastChannel(OAUTH_CHANNEL_NAME);
      channel.onmessage = event => complete(event.data?.tabId);
    }
  } catch {
    // The storage listener also works when BroadcastChannel is restricted.
  }
}

interface OAuth2RedirectExtra {
  url: string;
  tab_id: string;
  redirect_uri?: string;
}

/*
 * The OAuth2 tab can only signal completion over same-origin channels. If the
 * callback is served from another origin (e.g. `DATABASE_OAUTH2_REDIRECT_URI`
 * points at a canonical hostname while the user browses an alias), no signal
 * will ever reach this tab.
 */
const isCrossOriginCallback = (redirectUri?: string): boolean => {
  if (!redirectUri) {
    return false;
  }
  try {
    return (
      new URL(redirectUri, window.location.href).origin !==
      window.location.origin
    );
  } catch {
    return false;
  }
};

/*
 * Component for starting OAuth2 dance.
 *
 * When a user without credentials tries to access a database that supports OAuth2, the
 * backend will raise an exception with the custom error `OAUTH2_REDIRECT`. This will
 * cause the frontend to display this component, which informs the user that they need
 * to authenticate in order to access the data.
 *
 * The component has a URL that is used to start the OAuth2 dance for the given
 * database. When the user clicks the link a new browser tab will open, where they can
 * authorize Superset to access the data. Once authorization is successful the user will
 * be redirected back to Superset, and their personal access token is stored, so it can
 * be used in subsequent connections. If a refresh token is also present in the response,
 * it will also be stored.
 *
 * After the token has been stored, the opened tab will broadcast a message to the
 * original tab and close itself. This component, running on the original tab, listens
 * for same-origin BroadcastChannel and storage notifications and re-runs the query
 * for the user once it receives the success message — be it in SQL Lab, Explore, or
 * a dashboard. Both tabs share a "tab ID" (a UUID generated by the backend) which is
 * echoed back so the original tab only reacts to its own OAuth2 flow.
 *
 * When the callback lives on a different origin those channels can't deliver the
 * message, so instead the query is re-run once the user comes back to this tab
 * after following the authorization link.
 */
export function OAuth2RedirectMessage({
  error,
  source,
  closable,
  errorMitigationFunction,
  oauth2RetryKey,
}: ErrorMessageComponentProps<OAuth2RedirectExtra>) {
  const { extra, level } = error;

  // state needed for re-running the SQL Lab query
  const queries = useSelector<
    SqlLabRootState,
    Record<string, QueryResponse & { inLocalStorage?: boolean }>
  >(state => state.sqlLab.queries);
  const queryEditors = useSelector<SqlLabRootState, QueryEditor[]>(
    state => state.sqlLab.queryEditors,
  );
  const tabHistory = useSelector<SqlLabRootState, string[]>(
    state => state.sqlLab.tabHistory,
  );
  const qe = queryEditors.find(
    qe => qe.id === tabHistory[tabHistory.length - 1],
  );
  const query = qe?.latestQueryId ? queries[qe.latestQueryId] : null;

  // state needed for triggering the chart in Explore
  const chartId = useSelector<ExplorePageState, number>(
    state =>
      state.explore?.slice?.slice_id ??
      state.explore?.form_data?.slice_id ??
      UNSAVED_CHART_ID,
  );

  // state needed for refreshing dashboard
  const chartList = useSelector<RootState, string[]>(state =>
    Object.keys(state.charts),
  );
  const dashboardId = useDashboardInfoStore(s => s.dashboardInfo?.id);

  // Scoped callers supply a stable key across loading/error remounts. The
  // built-in CRUD retry invalidates the same metadata tags for every caller.
  const retryKey = JSON.stringify([
    source,
    oauth2RetryKey ??
      (source === 'sqllab'
        ? qe?.id
        : source === 'explore'
          ? chartId
          : source === 'dashboard'
            ? dashboardId
            : 'metadata'),
  ]);
  const dispatch = useAppDispatch();
  const lastHandledTabIdRef = useRef<string>();
  // Set when the user follows the authorization link, so the cross-origin
  // fallback only reacts to a return from that flow.
  const awaitingReturnRef = useRef(false);
  const crossOriginCallback = isCrossOriginCallback(extra.redirect_uri);

  // `chartList` is rebuilt from `Object.keys` on every store update; keeping
  // the listener state in a ref avoids tearing down/recreating the
  // BroadcastChannel on each render and the race window that comes with it.
  const latestStateRef = useRef({
    source,
    query,
    chartId,
    chartList,
    dashboardId,
    errorMitigationFunction,
  });
  latestStateRef.current = {
    source,
    query,
    chartId,
    chartList,
    dashboardId,
    errorMitigationFunction,
  };

  useEffect(() => {
    // Guard against duplicate dispatches across confirmed completion signals.
    let handled = false;
    // Re-runs the failed operation; returns false if state isn't ready yet.
    const rerun = (): boolean => {
      const {
        source: src,
        query: q,
        chartId: cId,
        chartList: cList,
        dashboardId: dId,
        errorMitigationFunction: mitigate,
      } = latestStateRef.current;
      if (mitigate) {
        mitigate();
      } else if (src === 'sqllab' && q) {
        dispatch(reRunQuery(q));
      } else if (src === 'explore') {
        dispatch(retryExploreQuery(cId));
      } else if (src === 'dashboard') {
        dispatch(onRefresh(cList.map(Number), true, 0, dId));
      } else if (src === 'crud') {
        dispatch(
          api.util.invalidateTags([
            { type: 'Schemas', id: 'LIST' },
            { type: 'Catalogs', id: 'LIST' },
            'Tables',
            'TableMetadatas',
          ]),
        );
      } else {
        return false;
      }
      return true;
    };

    let pending = pendingRetries.get(retryKey);
    const handleOAuthComplete = (tabId?: string) => {
      // The original prompt may still be mounted while a speculative retry is
      // running (or after success). Only a replacement error proves it needs a retry.
      if (
        pending?.tabId === extra.tab_id &&
        tabId &&
        pending.tabIds.has(tabId)
      ) {
        pending.completedTabId = tabId;
        return;
      }
      if (
        (tabId !== extra.tab_id &&
          (!tabId ||
            !pending?.tabIds.has(tabId) ||
            pendingRetries.get(retryKey) !== pending)) ||
        !tabId ||
        tabId === lastHandledTabIdRef.current ||
        handled
      ) {
        return;
      }
      if (rerun()) {
        handled = true;
        lastHandledTabIdRef.current = tabId;
        awaitingReturnRef.current = false;
        pending?.dispose();
      }
    };
    const retryPending = () => handleOAuthComplete(pending?.completedTabId);
    if (pending) {
      pending.notify = retryPending;
      if (pending.completedTabId) {
        retryPending();
      }
    }

    // `BroadcastChannel` may exist on `window` but throw at construction time
    // in restricted contexts; fall back to the storage listener if so.
    let channel: BroadcastChannel | null = null;
    if (typeof BroadcastChannel !== 'undefined') {
      try {
        channel = new BroadcastChannel(OAUTH_CHANNEL_NAME);
        channel.onmessage = event => {
          handleOAuthComplete(event.data?.tabId);
        };
      } catch {
        channel = null;
      }
    }

    const handleStorage = (event: StorageEvent) => {
      if (event.key !== OAUTH_STORAGE_EVENT_KEY || !event.newValue) {
        return;
      }

      try {
        const message = JSON.parse(event.newValue) as { tabId?: string };
        handleOAuthComplete(message.tabId);
      } catch {
        // ignore malformed storage payloads
      }
    };

    window.addEventListener('storage', handleStorage);

    // Cross-origin callback: re-run once the user returns to this tab after
    // following the authorization link. Leaving is detected by the tab being
    // hidden (new tab) or losing focus (separate window).
    let leftAfterClick = false;
    const handleLeave = () => {
      if (awaitingReturnRef.current) {
        leftAfterClick = true;
      }
    };
    const handleReturn = () => {
      if (
        !leftAfterClick ||
        !awaitingReturnRef.current ||
        document.visibilityState === 'hidden'
      ) {
        return;
      }
      // Returning is only a speculative retry: authorization may still be in
      // progress. Do not consume a later confirmed completion notification.
      if (!handled && lastHandledTabIdRef.current !== extra.tab_id) {
        rememberRetry(retryKey, extra.tab_id);
        pending = pendingRetries.get(retryKey);
        if (pending) {
          pending.notify = retryPending;
        }
        if (!rerun()) {
          pendingRetries.get(retryKey)?.dispose();
          return;
        }
      }
      awaitingReturnRef.current = false;
      leftAfterClick = false;
    };
    const handleVisibilityChange = () => {
      if (document.visibilityState === 'hidden') {
        handleLeave();
      } else {
        handleReturn();
      }
    };
    if (crossOriginCallback) {
      window.addEventListener('blur', handleLeave);
      window.addEventListener('focus', handleReturn);
      document.addEventListener('visibilitychange', handleVisibilityChange);
    }

    return () => {
      if (pending?.notify === retryPending) {
        pending.notify = undefined;
      }
      window.removeEventListener('storage', handleStorage);
      window.removeEventListener('blur', handleLeave);
      window.removeEventListener('focus', handleReturn);
      document.removeEventListener('visibilitychange', handleVisibilityChange);
      channel?.close();
    };
  }, [extra.tab_id, crossOriginCallback, dispatch, retryKey]);

  const body = (
    <p>
      {t(
        'This database uses OAuth2 for authentication. Please click the link above to grant Apache Superset permission to access the data. Your personal access token will be stored encrypted and used only for queries run by you.',
      )}
    </p>
  );
  const subtitle = (
    <>
      {t('You need to')}{' '}
      <a
        href={extra.url}
        target="_blank"
        rel="noreferrer"
        onClick={() => {
          awaitingReturnRef.current = true;
        }}
      >
        {t('provide authorization')}
      </a>{' '}
      {t('in order to run this operation.')}
    </>
  );

  return (
    <ErrorAlert
      errorType={t('Authorization needed')}
      message={subtitle}
      type={level}
      description={body}
      descriptionPre={false}
      closable={closable}
    />
  );
}

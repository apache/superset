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
import { matchPath, useHistory } from 'react-router-dom';
import { useSelector } from 'react-redux';
import { URL_PARAMS } from 'src/constants';
import { RoutePaths } from 'src/views/routePaths';
import { navigateWithState } from 'src/utils/navigationUtils';
import { TAB_TYPE } from 'src/dashboard/util/componentTypes';
import type { RootState } from 'src/dashboard/types';
import {
  buildActiveTabsParam,
  setReadableSearchParam,
  TAB_ENTRY_SEPARATOR,
} from 'src/dashboard/util/tabUrlNames';

/**
 * Parses the `active_tabs` URL param into a list of entries, each a tab ID or
 * a path of tab URL names.
 */
export function parseActiveTabsParam(value: string | null): string[] {
  return (value ?? '')
    .split(TAB_ENTRY_SEPARATOR)
    .map(tabId => tabId.trim())
    .filter(Boolean);
}

/**
 * Keeps the `active_tabs` URL param in line with the dashboard's active tabs,
 * so that a link to the dashboard opens on the same tabs. The param names the
 * tabs on screen by their URL names, e.g. `regions/emea`. Follows the redux
 * state rather than tab clicks so that tabs restored from a permalink or from
 * the URL itself are reflected as well.
 *
 * @param enabled Whether the dashboard has been hydrated
 */
export default function useSyncActiveTabsToUrl(enabled: boolean): void {
  const history = useHistory();
  const activeTabs = useSelector(
    (state: RootState) => state.dashboardState.activeTabs,
  );
  const layout = useSelector(
    (state: RootState) => state.dashboardLayout?.present ?? {},
  );
  const editMode = useSelector(
    (state: RootState) => state.dashboardState.editMode,
  );

  const reconciledHash = useRef<string>(undefined);

  useEffect(() => {
    // The pathname check avoids racing with navigation to Explore
    if (
      !enabled ||
      editMode ||
      matchPath(history.location.pathname, {
        path: [RoutePaths.DASHBOARD_LIST, RoutePaths.DASHBOARD],
        exact: true,
      })?.path !== RoutePaths.DASHBOARD
    ) {
      return;
    }

    // `navigateWithState` updates the address bar without the router, so after
    // an in-session save the router can hold a stale location (e.g. an old
    // slug, or the query dropped by the save). Native hash links also bypass
    // the router. In those cases the address bar is the source of truth and is
    // written directly, so the navigation is neither undone nor left unsynced.
    // The router decodes its pathname, so compare against the decoded address
    // bar to keep non-ASCII slugs from reading as a divergence.
    let addressBarPath = window.location.pathname;
    try {
      addressBarPath = decodeURI(addressBarPath);
    } catch {
      // malformed escapes: compare the raw path
    }
    const diverged =
      addressBarPath !==
        history.createHref({ pathname: history.location.pathname }) ||
      window.location.search !== history.location.search ||
      window.location.hash !== history.location.hash;
    const location = diverged ? window.location : history.location;

    // A deep link hash outranks `active_tabs` on load, so it is dropped once
    // the selected tabs no longer include a tab the hash targets. The tabs are
    // resolved from the layout, as a tab click replaces `directPathToChild`.
    // Only a hash that was first reconciled with the selected tabs can go
    // stale, so the initial hydration, where `Tabs` has yet to switch to the
    // hash's tab, never clears it.
    const hashId = location.hash.slice(1);
    const hashTabsActive = [...(layout[hashId]?.parents ?? []), hashId].every(
      id => layout[id]?.type !== TAB_TYPE || activeTabs?.includes(id),
    );
    if (hashId && hashTabsActive) {
      reconciledHash.current = hashId;
    }
    const hashIsStale =
      Boolean(hashId) && reconciledHash.current === hashId && !hashTabsActive;

    const current = new URLSearchParams(location.search).get(
      URL_PARAMS.activeTabs.name,
    );
    const next = buildActiveTabsParam(layout, activeTabs);
    // Links that name the tabs by ID or by a previous URL name are rewritten
    // to the current URL names as well.
    if (current === next) {
      return;
    }

    const search = setReadableSearchParam(
      location.search,
      URL_PARAMS.activeTabs.name,
      next,
    );
    const hash = hashIsStale ? '' : location.hash;
    if (diverged) {
      navigateWithState(
        `${window.location.pathname}${search ? `?${search}` : ''}${hash}`,
        window.history.state ?? {},
        { replace: true },
      );
    } else {
      history.replace({ ...history.location, search, hash });
    }
  }, [activeTabs, editMode, enabled, history, layout]);
}

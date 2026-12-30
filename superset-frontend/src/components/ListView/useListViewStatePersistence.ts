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
import { useEffect, useLayoutEffect, useState } from 'react';
import { useHistory, useLocation } from 'react-router-dom';
import rison from 'rison';
import type { ListViewFilter } from './types';

/** The query params ListView keeps its state in (see useListViewState). */
export const LIST_VIEW_STATE_PARAMS = [
  'filters',
  'pageIndex',
  'sortColumn',
  'sortOrder',
  'viewMode',
] as const;

const STORAGE_PREFIX = 'listview_state:';

/**
 * Router location state for a link that should open a list page fresh rather
 * than with the state saved for it, e.g. "View All" or the list a newly
 * created item should appear in: `history.push(url, SKIP_LIST_VIEW_STATE_RESTORE)`.
 */
export const SKIP_LIST_VIEW_STATE_RESTORE = {
  skipListViewStateRestore: true,
} as const;

function skipsRestore(state: unknown): boolean {
  return (
    !!state &&
    typeof state === 'object' &&
    (state as Record<string, unknown>).skipListViewStateRestore === true
  );
}

type ListViewStateParams = Partial<
  Record<(typeof LIST_VIEW_STATE_PARAMS)[number], string>
>;

/**
 * Storage key for one list page and one user. Returns undefined (no
 * persistence) when there is no logged-in user to scope it to.
 */
export function getListViewStateKey(
  resource: string,
  userId?: number,
): string | undefined {
  return userId === undefined ? undefined : `${resource}:${userId}`;
}

function pickListParams(search: string): ListViewStateParams {
  const parsed = new URLSearchParams(search);
  const picked: ListViewStateParams = {};
  LIST_VIEW_STATE_PARAMS.forEach(name => {
    const value = parsed.get(name);
    if (value !== null) {
      picked[name] = value;
    }
  });
  return picked;
}

/**
 * Append saved params to a search string the way the app's QueryParamProvider
 * writes them (query-string with `encode: false`), so restored URLs look the
 * same as ones the list wrote itself. Values get the same `%`, `&`, `+` and `#`
 * escaping that RisonParam applies (see utils.ts).
 */
function appendParams(search: string, params: ListViewStateParams): string {
  const parts = Object.entries(params).map(
    ([name, value]) =>
      `${name}=${value
        .replace(/%/g, '%25')
        .replace(/&/g, '%26')
        .replace(/\+/g, '%2B')
        .replace(/#/g, '%23')}`,
  );
  const base = search.replace(/^\?/, '');
  return [base, ...parts].filter(Boolean).join('&');
}

/**
 * Read saved state, dropping anything malformed and any filter that the list
 * no longer offers, so a restored list never applies a filter the user can't
 * see or clear.
 */
function readSavedParams(
  storageKey: string,
  filters: ListViewFilter[],
): ListViewStateParams | undefined {
  let stored: unknown;
  try {
    stored = JSON.parse(
      window.sessionStorage.getItem(`${STORAGE_PREFIX}${storageKey}`) || 'null',
    );
  } catch {
    return undefined;
  }
  if (!stored || typeof stored !== 'object' || Array.isArray(stored)) {
    return undefined;
  }
  const saved = stored as Record<string, unknown>;
  const params: ListViewStateParams = {};

  const { pageIndex, sortColumn, sortOrder, viewMode } = saved;
  if (typeof pageIndex === 'string' && /^\d+$/.test(pageIndex)) {
    params.pageIndex = pageIndex;
  }
  if (typeof sortColumn === 'string' && sortColumn) {
    params.sortColumn = sortColumn;
  }
  if (sortOrder === 'asc' || sortOrder === 'desc') {
    params.sortOrder = sortOrder;
  }
  if (viewMode === 'card' || viewMode === 'table') {
    params.viewMode = viewMode;
  }
  if (typeof saved.filters === 'string') {
    try {
      const decoded: unknown = rison.decode(saved.filters);
      if (decoded && typeof decoded === 'object' && !Array.isArray(decoded)) {
        const known = new Set(filters.map(f => f.urlDisplay || f.id));
        const kept = Object.fromEntries(
          Object.entries(decoded).filter(([id]) => known.has(id)),
        );
        if (Object.keys(kept).length) {
          params.filters = rison.encode(kept);
        }
      }
    } catch {
      // Unreadable filters are skipped; the rest of the state still applies.
    }
  }
  return Object.keys(params).length ? params : undefined;
}

function writeSavedParams(storageKey: string, params: ListViewStateParams) {
  try {
    window.sessionStorage.setItem(
      `${STORAGE_PREFIX}${storageKey}`,
      JSON.stringify(params),
    );
  } catch {
    // Storage can be unavailable (privacy settings, quota); the list still
    // works, it just won't be remembered.
  }
}

/**
 * Remembers a list page's ListView state (filters, sort, page, view mode) for
 * the browser tab's session, and restores it when the page is opened without
 * any list state in its URL, e.g. from the top menu.
 *
 * The URL stays the source of truth: state is copied from it after every
 * change, and restored into it with `history.replace` before the list mounts,
 * so the first fetch uses the restored state, Back/Forward keep working, and
 * any link that carries its own list params (shared links, tag links) wins.
 * A link can also opt out with SKIP_LIST_VIEW_STATE_RESTORE.
 *
 * Returns true while a restore is pending; the caller should render nothing
 * until it's done.
 */
export default function useListViewStatePersistence(
  storageKey: string | undefined,
  filters: ListViewFilter[] = [],
): boolean {
  const history = useHistory();
  const location = useLocation();

  const [restoreSearch] = useState<string | undefined>(() => {
    if (!storageKey || skipsRestore(location.state)) return undefined;
    const current = new URLSearchParams(location.search);
    if (LIST_VIEW_STATE_PARAMS.some(name => current.has(name))) {
      return undefined;
    }
    const saved = readSavedParams(storageKey, filters);
    return saved ? appendParams(location.search, saved) : undefined;
  });
  const [restoring, setRestoring] = useState(restoreSearch !== undefined);

  useLayoutEffect(() => {
    if (restoring) {
      history.replace({ ...location, search: `?${restoreSearch}` });
      setRestoring(false);
    }
    // Runs once, on mount, when there is something to restore.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (!storageKey || restoring) return;
    const params = pickListParams(location.search);
    // A visit without list params (before ListView writes its own) has
    // nothing new to remember; don't let it wipe the saved state.
    if (Object.keys(params).length) {
      writeSavedParams(storageKey, params);
    }
  }, [storageKey, restoring, location.search]);

  return restoring;
}

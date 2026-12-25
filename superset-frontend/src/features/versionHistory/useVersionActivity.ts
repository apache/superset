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
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useSelector } from 'react-redux';
import { getClientErrorObject } from '@superset-ui/core';
import { useAppDispatch } from 'src/views/store';
import { fetchActivity, type FetchActivityResult } from './api';
import {
  selectVersionActivityStaleCount,
  selectVersionActivityStaleUuid,
  versionEtagLoaded,
  type VersionHistoryRootState,
} from './reducer';
import { buildTimeline, mergeActivityPages } from './grouping';
import type {
  ActivityInclude,
  ActivityRecord,
  SaveGroup,
  TimelineEntry,
  VersionedEntityType,
} from './types';

const PAGE_SIZE = 25;
// Pagination counts raw records but the timeline groups and dedupes
// them, so one fetched page can yield zero new visible rows (e.g. a
// single save fanning out into dozens of records). "Load more" chases
// pages until something new becomes visible, capped per click.
const MAX_CHAINED_PAGES = 8;

export interface UseVersionActivityResult {
  records: ActivityRecord[];
  timeline: TimelineEntry[];
  /**
   * The entity's newest self save, fetched by a dedicated one-record probe
   * on every reset. The visible timeline cannot be trusted for this: it is
   * server-filtered by the search term (its first group is merely the newest
   * match), scoped by the include filter, and its first page can be filled
   * entirely by newer related records — any of which would mislabel the
   * "Current" version or drop it.
   */
  newestGroup: SaveGroup | null;
  /**
   * Whether the dedicated newest-self probe identified the live version.
   * Restore must fail closed while this is loading or unavailable; the
   * visible timeline may be filtered and cannot safely stand in for it.
   */
  currentVersionStatus: 'loading' | 'known' | 'unavailable' | 'empty';
  /**
   * Whether the first page has loaded since the last reset. While false, any
   * rows still shown predate the reset and may be missing a newer save, so
   * Restore must not be offered on them. A failed "Load more" doesn't change
   * it: the rows already loaded are still good.
   */
  isListCurrent: boolean;
  count: number;
  isLoading: boolean;
  error: string | null;
  hasMore: boolean;
  /**
   * True when the server clipped the history at its fetch ceiling: `count`
   * is a floor, and records older than the last page exist but cannot be
   * paged to. The panel says so rather than presenting the clipped history
   * as complete.
   */
  truncated: boolean;
  loadMore: () => void;
  refresh: () => void;
}

export function useVersionActivity(
  entityType: VersionedEntityType,
  uuid: string | undefined,
  include: ActivityInclude,
  // Free-text search runs server-side over the full history (not just the
  // loaded pages). Pass the already-debounced term; an empty/whitespace
  // value omits the filter.
  q = '',
): UseVersionActivityResult {
  const dispatch = useAppDispatch();
  const [records, setRecords] = useState<ActivityRecord[]>([]);
  const [newestGroup, setNewestGroup] = useState<SaveGroup | null>(null);
  const [currentVersionStatus, setCurrentVersionStatus] =
    useState<UseVersionActivityResult['currentVersionStatus']>('loading');
  const [isListCurrent, setIsListCurrent] = useState(false);
  const [count, setCount] = useState(0);
  const [truncated, setTruncated] = useState(false);
  const [page, setPage] = useState(0);
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Monotonic id so stale responses from a previous uuid/include are dropped.
  const fetchIdRef = useRef(0);
  // The newest-self probe gets its own staleness counter: loadMore bumps
  // fetchIdRef, and a click landing between a reset's page-0 response and
  // its probe's response would otherwise discard the probe permanently —
  // leaving the newest save untagged. Only a newer reset, a uuid clear or
  // unmount supersedes a probe.
  const probeIdRef = useRef(0);
  // Mirror of `records` so the chained loadMore loop can see the merged
  // result immediately. Kept in lock-step with setRecords by applyRecords —
  // never write either one directly.
  const recordsRef = useRef<ActivityRecord[]>([]);
  const applyRecords = useCallback((next: ActivityRecord[]) => {
    recordsRef.current = next;
    setRecords(next);
  }, []);

  // The cached newest group describes one entity's history; a different
  // entity must not inherit it. Neither may its ETag: drop it until this
  // entity's probe lands. Filter and search resets keep it, since they
  // write nothing and the validator already held stays a safe precondition.
  useEffect(() => {
    setNewestGroup(null);
    setCurrentVersionStatus(uuid ? 'loading' : 'empty');
    if (uuid) {
      dispatch(versionEtagLoaded(uuid, undefined));
    }
  }, [dispatch, entityType, uuid]);

  // Responses landing after unmount must not write: the ETag lives in the
  // global store, so another entity's restore would read it.
  useEffect(
    () => () => {
      fetchIdRef.current += 1;
      probeIdRef.current += 1;
    },
    [],
  );

  const fetchPage = useCallback(
    async (pageToLoad: number, reset: boolean) => {
      // Bump before the guard: clearing the uuid must invalidate any
      // in-flight response so it cannot land afterwards.
      fetchIdRef.current += 1;
      const fetchId = fetchIdRef.current;
      // Invalidate in-flight probes here, not when this reset's own probe
      // starts: a uuid switch runs a new fetchPage immediately, and the old
      // entity's probe resolving before the new page-0 response would
      // otherwise pass its id check and write the previous entity's newest
      // save into newestGroup.
      probeIdRef.current += 1;
      if (!uuid) {
        // The invalidated in-flight request can no longer clear the
        // spinner from its own finally block; clear it here.
        setIsLoading(false);
        return;
      }
      // The probe's ETag is the live version the panel shows as current,
      // which a restore sends as If-Match. It is stored only once this
      // reset's list has loaded too: with the list missing, a restore from
      // the rows (or the preview) already on screen has to keep the older
      // ETag, which can only 412 if a save has landed since.
      let probe: FetchActivityResult | undefined;
      let listLoaded = false;
      const storeEtag = () => {
        if (probe && listLoaded) {
          dispatch(versionEtagLoaded(uuid, probe.etag));
        }
      };
      if (reset) {
        const probeId = probeIdRef.current;
        // A reset can follow a save or restore, so the previous newest group
        // is no longer authoritative. The probe is independent of the visible
        // timeline request: either request can fail without suppressing the
        // other's result.
        setNewestGroup(null);
        setCurrentVersionStatus('loading');
        setIsListCurrent(false);
        fetchActivity(entityType, uuid, {
          include: 'self',
          page: 0,
          pageSize: 1,
        })
          .then(response => {
            if (probeId !== probeIdRef.current) {
              return;
            }
            const group = buildTimeline(response.result).find(
              entry => entry.type === 'group',
            ) as SaveGroup | undefined;
            setNewestGroup(group ?? null);
            setCurrentVersionStatus(group ? 'known' : 'empty');
            probe = response;
            storeEtag();
          })
          .catch(() => {
            if (probeId !== probeIdRef.current) {
              return;
            }
            setNewestGroup(null);
            setCurrentVersionStatus('unavailable');
          });
      }
      setIsLoading(true);
      setError(null);
      try {
        const response = await fetchActivity(entityType, uuid, {
          include,
          page: pageToLoad,
          pageSize: PAGE_SIZE,
          q,
        });
        if (fetchId !== fetchIdRef.current) {
          return;
        }
        setCount(response.count);
        setTruncated(!!response.truncated);
        setPage(pageToLoad);
        const next = reset
          ? response.result
          : mergeActivityPages(recordsRef.current, response.result);
        applyRecords(next);
        if (reset) {
          setIsListCurrent(true);
          listLoaded = true;
          storeEtag();
        }
      } catch (response) {
        if (fetchId !== fetchIdRef.current) {
          return;
        }
        const { error: clientError, message } = await getClientErrorObject(
          response as Parameters<typeof getClientErrorObject>[0],
        );
        setError(clientError || message || null);
      } finally {
        if (fetchId === fetchIdRef.current) {
          setIsLoading(false);
        }
      }
    },
    [dispatch, entityType, uuid, include, q],
  );

  useEffect(() => {
    applyRecords([]);
    setCount(0);
    setTruncated(false);
    setPage(0);
    fetchPage(0, true);
  }, [applyRecords, fetchPage]);

  const loadMore = useCallback(async () => {
    if (!uuid) {
      return;
    }
    if (!isListCurrent) {
      // The rows on screen predate a reload that didn't land. Paging on from
      // them would leave out whatever was saved since, so reload instead.
      fetchPage(0, true);
      return;
    }
    fetchIdRef.current += 1;
    const fetchId = fetchIdRef.current;
    setIsLoading(true);
    setError(null);
    try {
      let merged = recordsRef.current;
      const visibleBefore = buildTimeline(merged).length;
      let nextPage = page;
      let total = count;
      for (let chained = 0; chained < MAX_CHAINED_PAGES; chained += 1) {
        nextPage += 1;
        // Pages must be fetched sequentially: each iteration decides
        // whether to continue based on the merged visible yield so far.
        // eslint-disable-next-line no-await-in-loop
        const response = await fetchActivity(entityType, uuid, {
          include,
          page: nextPage,
          pageSize: PAGE_SIZE,
          q,
        });
        if (fetchId !== fetchIdRef.current) {
          return;
        }
        total = response.count;
        setTruncated(!!response.truncated);
        merged = mergeActivityPages(merged, response.result);
        const exhausted = (nextPage + 1) * PAGE_SIZE >= total;
        if (buildTimeline(merged).length > visibleBefore || exhausted) {
          break;
        }
      }
      setCount(total);
      setPage(nextPage);
      applyRecords(merged);
    } catch (response) {
      if (fetchId !== fetchIdRef.current) {
        return;
      }
      const { error: clientError, message } = await getClientErrorObject(
        response as Parameters<typeof getClientErrorObject>[0],
      );
      setError(clientError || message || null);
    } finally {
      if (fetchId === fetchIdRef.current) {
        setIsLoading(false);
      }
    }
  }, [
    applyRecords,
    count,
    entityType,
    fetchPage,
    include,
    isListCurrent,
    page,
    q,
    uuid,
  ]);

  // A refresh follows a write (save, restore, or a 412 restore). The
  // validator held stays until the new probe and list replace it: if it is
  // outdated, a restore sent with it can only 412. Dropping it would let a
  // restore made while either is in flight, or after one fails, go out
  // without If-Match and overwrite the save a 412 just reported.
  const refresh = useCallback(() => {
    fetchPage(0, true);
  }, [fetchPage]);

  // A restore from this entity's history came back 412: reload so the
  // "Current version" label and the ETag a retry sends are current. The
  // 412's own ETag is never adopted, or a blind retry would overwrite.
  const staleCount = useSelector<VersionHistoryRootState, number>(
    selectVersionActivityStaleCount,
  );
  const staleUuid = useSelector<VersionHistoryRootState, string | null>(
    selectVersionActivityStaleUuid,
  );
  const lastStaleCountRef = useRef(staleCount);
  useEffect(() => {
    if (staleCount === lastStaleCountRef.current) {
      return;
    }
    lastStaleCountRef.current = staleCount;
    if (uuid && staleUuid === uuid) {
      refresh();
    }
  }, [refresh, staleCount, staleUuid, uuid]);

  const timeline = useMemo(() => buildTimeline(records), [records]);

  return {
    records,
    timeline,
    newestGroup,
    currentVersionStatus,
    isListCurrent,
    count,
    isLoading,
    error,
    // Compare fetched pages (not deduplicated record count) against the
    // server total, so cross-page duplicates can't strand a dead
    // "Load more" button.
    hasMore: (page + 1) * PAGE_SIZE < count,
    truncated,
    loadMore,
    refresh,
  };
}

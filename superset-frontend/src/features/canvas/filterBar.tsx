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
  useRef,
  useState,
} from 'react';

/** What a filter inside a manual bar lets the bar do to it. */
export interface StagedFilter {
  /** Publish the filter's current value to the widgets in its scope. */
  apply: () => void;
  /** Empty the filter and publish that. */
  reset: () => void;
}

/**
 * A manual `filter.bar`'s view of its filters: which ones hold a value that
 * is not published yet, and how to apply or clear them all. Absent outside a
 * manual bar, where every filter publishes as it changes.
 */
export interface FilterBarApi {
  register: (nodeId: string, filter: StagedFilter) => () => void;
  setDirty: (nodeId: string, dirty: boolean) => void;
}

export const FilterBarContext = createContext<FilterBarApi | undefined>(
  undefined,
);

/** The bar side: the registry of its filters and the dirty set. */
export function useFilterBar(manual: boolean) {
  const filters = useRef(new Map<string, StagedFilter>());
  const [dirty, setDirtyIds] = useState<ReadonlySet<string>>(new Set());
  const api = useMemo<FilterBarApi | undefined>(
    () =>
      manual
        ? {
            register: (nodeId, filter) => {
              filters.current.set(nodeId, filter);
              return () => {
                filters.current.delete(nodeId);
                setDirtyIds(previous => {
                  if (!previous.has(nodeId)) return previous;
                  const next = new Set(previous);
                  next.delete(nodeId);
                  return next;
                });
              };
            },
            setDirty: (nodeId, isDirty) =>
              setDirtyIds(previous => {
                if (previous.has(nodeId) === isDirty) return previous;
                const next = new Set(previous);
                if (isDirty) next.add(nodeId);
                else next.delete(nodeId);
                return next;
              }),
          }
        : undefined,
    [manual],
  );
  const apply = useCallback(() => {
    filters.current.forEach(filter => filter.apply());
    setDirtyIds(new Set());
  }, []);
  const clearAll = useCallback(() => {
    filters.current.forEach(filter => filter.reset());
    setDirtyIds(new Set());
  }, []);
  return { api, dirty: dirty.size > 0, apply, clearAll };
}

/**
 * The filter side. Call `publish` whenever the filter's value changes. In a
 * manual bar the first value (the default) is published at once, as a
 * dashboard applies its defaults when it opens, and later values wait for
 * the bar's Apply; `reset` is what the bar's Clear all calls.
 */
export function useFilterPublisher(
  nodeId: string,
  setFilterValue: (value: unknown) => void,
  reset: () => void,
): (value: unknown) => void {
  const bar = useContext(FilterBarContext);
  const published = useRef<unknown>(undefined);
  const pending = useRef<unknown>(undefined);
  const first = useRef(true);

  const send = useCallback(
    (value: unknown) => {
      published.current = value;
      pending.current = value;
      setFilterValue(value);
    },
    [setFilterValue],
  );

  useEffect(() => {
    if (!bar) return undefined;
    return bar.register(nodeId, {
      apply: () => send(pending.current),
      reset: () => {
        reset();
        send(null);
      },
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [bar, nodeId]);

  return useCallback(
    (value: unknown) => {
      if (!bar || first.current) {
        first.current = false;
        send(value);
        return;
      }
      pending.current = value;
      bar.setDirty(
        nodeId,
        JSON.stringify(value ?? null) !==
          JSON.stringify(published.current ?? null),
      );
    },
    [bar, nodeId, send],
  );
}

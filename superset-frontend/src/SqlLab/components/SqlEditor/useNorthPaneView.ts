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
import { useEffect, useRef, useState } from 'react';
import type { QueryEditor } from 'src/SqlLab/types';
import { useAppDispatch } from 'src/SqlLab/hooks/useAppDispatch';
import useEffectEvent from 'src/hooks/useEffectEvent';
import { queryEditorSetNorthPaneView } from 'src/SqlLab/actions/sqlLab';
import { ViewLocations } from 'src/core/viewLocations';
import { useViews } from 'src/core/views';
import {
  NORTH_PANE_VIEW_KEY,
  northPaneStorageId as resolveNorthPaneStorageId,
  readNorthPaneStorage,
  writeNorthPaneStorage,
} from 'src/SqlLab/utils/northPaneStorage';

/**
 * Tracks which view (if any) a tab's north pane should render.
 *
 * The view lives on the tab's own query editor state, which is saved with the
 * tab state, so it follows the tab to another browser. A tab created through
 * the extension API carries it from the start; a tab loaded from the backend
 * gets it once its state is fetched, which can be after this mounts.
 *
 * A per-tab localStorage entry is kept in sync as well: it covers tabs saved
 * before the view was part of the tab state, and carries a change to other
 * windows of the same browser through the `storage` event.
 */
export default function useNorthPaneView(queryEditor: QueryEditor) {
  // Re-renders when an extension registers a northPane view after async load.
  const northPaneViews = useViews(ViewLocations.sqllab.northPane) || [];

  const dispatch = useAppDispatch();
  const northPaneStorageId = resolveNorthPaneStorageId(queryEditor);
  const savedViewId = queryEditor.northPaneViewId;

  const [northPaneViewId, setNorthPaneViewId] = useState<string | null>(
    () =>
      savedViewId ??
      readNorthPaneStorage(NORTH_PANE_VIEW_KEY(northPaneStorageId)),
  );

  // Follows a view that reaches the query editor after mount. Only a change
  // is followed: on mount the initial value above already accounts for it,
  // and an editor without one must not clear a view known from localStorage.
  const savedViewIdRef = useRef(savedViewId);
  useEffect(() => {
    if (savedViewIdRef.current !== savedViewId) {
      savedViewIdRef.current = savedViewId;
      if (savedViewId) {
        setNorthPaneViewId(savedViewId);
      }
    }
  }, [savedViewId]);

  // A view known only to this browser is put on the query editor so it is
  // saved with the tab state. Not before the editor has loaded: its state is
  // still being fetched, and what arrives is what to keep.
  // Runs when the editor loads; later changes come through the handlers.
  const saveViewIdToEditor = useEffectEvent((viewId: string | null) => {
    savedViewIdRef.current = viewId ?? undefined;
    dispatch(queryEditorSetNorthPaneView(queryEditor, viewId));
  });
  const saveLocalViewId = useEffectEvent(() => {
    if (!savedViewIdRef.current && northPaneViewId) {
      saveViewIdToEditor(northPaneViewId);
    }
  });
  useEffect(() => {
    if (queryEditor.loaded) {
      saveLocalViewId();
    }
  }, [queryEditor.loaded, saveLocalViewId]);

  // Tracks the storage id last written so that, when a tab syncs to the
  // backend and `tabViewId` arrives, the entry under the old id-keyed key is
  // removed rather than left orphaned in localStorage.
  const northPaneStorageIdRef = useRef(northPaneStorageId);

  useEffect(() => {
    if (northPaneStorageIdRef.current !== northPaneStorageId) {
      writeNorthPaneStorage(
        NORTH_PANE_VIEW_KEY(northPaneStorageIdRef.current),
        null,
      );
      northPaneStorageIdRef.current = northPaneStorageId;
    }
    writeNorthPaneStorage(
      NORTH_PANE_VIEW_KEY(northPaneStorageId),
      northPaneViewId,
    );
  }, [northPaneStorageId, northPaneViewId]);

  useEffect(() => {
    const handler = (e: StorageEvent) => {
      if (e.key === NORTH_PANE_VIEW_KEY(northPaneStorageId)) {
        const viewId = e.newValue || null;
        setNorthPaneViewId(viewId);
        // The tab state is saved whole, so a query editor left on the old
        // view would put it back the next time this window saves the tab.
        saveViewIdToEditor(viewId);
      }
    };
    window.addEventListener('storage', handler);
    return () => window.removeEventListener('storage', handler);
  }, [northPaneStorageId, saveViewIdToEditor]);

  return { northPaneViewId, northPaneViews };
}

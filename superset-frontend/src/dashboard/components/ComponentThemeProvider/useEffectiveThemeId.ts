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
import { useCallback, useSyncExternalStore } from 'react';
import { useSelector } from 'react-redux';
import type {
  DashboardLayout,
  LayoutItem,
  RootState,
} from 'src/dashboard/types';
import { DASHBOARD_ROOT_ID } from 'src/dashboard/util/constants';
import { previewThemeStore } from './previewThemeStore';

/**
 * Optional lookup for transient (not yet saved) theme selections. Returns
 * `undefined` when no preview is active for `layoutId`, otherwise the
 * previewed value (`null` previews a cleared override).
 */
export type ThemePreviewLookup = (
  layoutId: string,
) => number | null | undefined;

/**
 * Walks up the dashboard layout tree from `layoutId` and returns the first
 * `themeId` it finds, or `null` if no ancestor sets one.
 *
 * Inheritance order (closest wins):
 *   Chart/Markdown -> Row/Column -> Tab -> Dashboard root -> (null = inherit
 *   from dashboard CRUD theme or instance theme, applied by CrudThemeProvider
 *   higher in the tree).
 *
 * A missing or `null` `themeId` on a node both mean "no override here": the
 * walk continues to the parent. When `getPreview` is supplied, a preview
 * registered for a node takes the place of that node's saved `themeId`, so
 * previewing a theme on a container also previews it for every descendant
 * that inherits from it.
 */
export function pickEffectiveThemeId(
  layoutId: string | undefined,
  layout: DashboardLayout,
  getPreview?: ThemePreviewLookup,
): number | null {
  if (!layoutId || !layout) return null;
  let cursorId: string | undefined = layoutId;
  // Defensive cap — dashboards shouldn't nest deeper than this, and the cap
  // protects against malformed `parents` arrays causing infinite loops.
  let hops = 0;
  while (cursorId && cursorId !== DASHBOARD_ROOT_ID && hops < 32) {
    const node: LayoutItem | undefined = layout[cursorId];
    if (!node) return null;
    const preview = getPreview?.(cursorId);
    const themeId = preview === undefined ? node.meta?.themeId : preview;
    if (typeof themeId === 'number') return themeId;
    cursorId = node.parents?.[node.parents.length - 1];
    hops += 1;
  }
  return null;
}

/**
 * Redux hook variant of `pickEffectiveThemeId`. The selector returns a
 * primitive, so consumers only re-render when the resolved id changes.
 *
 * Previews registered by `ThemeSelectorModal` via `previewThemeStore` win
 * over saved values for the previewed node, and propagate to descendants
 * that inherit from it, without committing anything to Redux.
 */
export function useEffectiveThemeId(
  layoutId: string | undefined,
): number | null {
  const previewVersion = useSyncExternalStore(
    previewThemeStore.subscribe,
    previewThemeStore.getVersion,
    previewThemeStore.getVersion,
  );
  const selector = useCallback(
    (state: RootState) =>
      pickEffectiveThemeId(
        layoutId,
        state.dashboardLayout?.present,
        previewThemeStore.get,
      ),
    // `previewVersion` forces a fresh selector (and so a re-resolve) whenever
    // any preview changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [layoutId, previewVersion],
  );
  return useSelector<RootState, number | null>(selector);
}

/**
 * The theme id saved on `layoutId` itself (not inherited, not previewed), or
 * `null` when the component has no override of its own.
 */
export function useOwnThemeId(layoutId: string | undefined): number | null {
  return useSelector<RootState, number | null>(state => {
    if (!layoutId) return null;
    const themeId = state.dashboardLayout?.present?.[layoutId]?.meta?.themeId;
    return typeof themeId === 'number' ? themeId : null;
  });
}

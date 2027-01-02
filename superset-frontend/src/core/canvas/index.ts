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

/**
 * @fileoverview Host implementation of the `canvas` extension namespace:
 * widget renderers by type, the canvas the user has open and the widgets on
 * it.
 */

import { ComponentType, useSyncExternalStore } from 'react';
import { cloneDeep, isEqual } from 'lodash-es';
import type { canvas as canvasApi } from '@apache-superset/core';
import { logging } from '@apache-superset/core/utils';
import { Disposable } from '../models';
import { createValueEventEmitter, setRegistration } from '../utils';
import type { CanvasRendererProps } from './types';

type WidgetRenderer = ComponentType<CanvasRendererProps>;

const renderers = new Map<string, { component: WidgetRenderer }>();
const listeners = new Set<() => void>();
let version = 0;

const notify = () => {
  version += 1;
  listeners.forEach(listener => listener());
};

/**
 * Registers a renderer. Typed with the host's full props so the built-in
 * renderers can register here too; an extension's renderer, typed with the
 * core subset, is assignable to it.
 */
export const registerWidgetRenderer = (
  widgetType: string,
  component: WidgetRenderer,
): Disposable => {
  if (renderers.has(widgetType)) {
    logging.warn(
      `Widget renderer "${widgetType}" is already registered. Overwriting the existing renderer.`,
    );
  }
  const remove = setRegistration(renderers, widgetType, { component }, notify);
  notify();
  return new Disposable(() => {
    if (remove()) notify();
  });
};

export const getWidgetRenderer = (
  widgetType: string,
): WidgetRenderer | undefined => renderers.get(widgetType)?.component;

/** Re-renders the caller when widget renderers are registered or removed. */
export const useWidgetRenderers = (): typeof getWidgetRenderer => {
  useSyncExternalStore(
    listener => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    () => version,
  );
  return getWidgetRenderer;
};

const activeCanvas = createValueEventEmitter<
  canvasApi.ActiveCanvas | undefined
>(undefined);

// Undefined while the draft is pending, so this also tells pending apart.
const draftRevision = (draft: canvasApi.ActiveCanvasDraft | undefined) =>
  draft?.pending === false ? draft.revision : undefined;

const sameActiveCanvas = (
  a: canvasApi.ActiveCanvas | undefined,
  b: canvasApi.ActiveCanvas | undefined,
): boolean =>
  a?.id === b?.id &&
  a?.title === b?.title &&
  a?.revision === b?.revision &&
  a?.draft?.token === b?.draft?.token &&
  draftRevision(a?.draft) === draftRevision(b?.draft) &&
  a?.previewedVersion?.uuid === b?.previewedVersion?.uuid &&
  a?.previewedVersion?.number === b?.previewedVersion?.number;

/** Called by the canvas page as the user opens, updates or leaves a canvas. */
export const setActiveCanvas = (value: canvasApi.ActiveCanvas | undefined) => {
  if (sameActiveCanvas(activeCanvas.getCurrent(), value)) return;
  activeCanvas.fire(value);
};

/** The menu on each widget; see `canvas.WIDGET_MENU_LOCATION`. */
export const WIDGET_MENU_LOCATION = 'canvas.widget';

const NO_WIDGETS: readonly canvasApi.Widget[] = Object.freeze([]);
const widgets =
  createValueEventEmitter<readonly canvasApi.Widget[]>(NO_WIDGETS);

/**
 * Freezes `value` and everything it reaches. Typed arrays and other
 * `ArrayBuffer` views are left as they are, since `Object.freeze` throws on
 * one with elements. Each object is frozen before its values are visited, and
 * frozen ones are skipped, so a value that refers back to itself terminates.
 */
const deepFreeze = <T>(value: T): T => {
  if (
    typeof value === 'object' &&
    value !== null &&
    !ArrayBuffer.isView(value) &&
    !Object.isFrozen(value)
  ) {
    Object.freeze(value);
    Object.values(value).forEach(deepFreeze);
  }
  return value;
};

/**
 * Called by the canvas grid with the widgets it draws, as they change, and by
 * the canvas page with none once the canvas is left or draws no grid. Each is
 * copied and frozen all the way down: extensions read them, and the grid's
 * own objects would otherwise be theirs to change.
 */
export const setWidgets = (value: readonly canvasApi.Widget[]) => {
  // A definition refetch rebuilds equal widgets; extensions hear only changes.
  if (isEqual(widgets.getCurrent(), value)) return;
  widgets.fire(value.length === 0 ? NO_WIDGETS : deepFreeze(cloneDeep(value)));
};

const getWidget: typeof canvasApi.getWidget = nodeId =>
  widgets.getCurrent().find(widget => widget.nodeId === nodeId);

export const canvas: typeof canvasApi = {
  WIDGET_MENU_LOCATION,
  registerWidgetRenderer,
  getActiveCanvas: activeCanvas.getCurrent,
  onDidChangeActiveCanvas: activeCanvas.subscribe,
  getWidgets: widgets.getCurrent,
  getWidget,
  onDidChangeWidgets: widgets.subscribe,
};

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
import { dashboard as dashboardApi } from '@apache-superset/core';
import { store } from 'src/views/store';
import { Disposable } from '../models';
import { trackSubscription } from '../utils';

/**
 * The host side of the `dashboard` namespace.
 *
 * `hasUnsavedChanges` and its event read the store. `save` cannot: the Save
 * button's save is a callback built inside the dashboard header, not an
 * action this module could dispatch, so the header lends it while mounted --
 * the same arrangement SQL Lab uses for editor handles.
 */

/** The save the dashboard header is currently offering, if one is mounted. */
let saveHandle: (() => void) | undefined;

/**
 * Lets the dashboard header lend its save to the namespace.
 *
 * Disposing withdraws the handle only if it is still the registered one: the
 * header re-registers when its callback identity changes, and React cleans
 * up the previous registration *after* the new one is made.
 *
 * @param handle The header's own save.
 * @returns A Disposable that withdraws this handle.
 */
export const registerDashboardSaveHandle = (handle: () => void): Disposable => {
  saveHandle = handle;
  return new Disposable(() => {
    if (saveHandle === handle) {
      saveHandle = undefined;
    }
  });
};

const unsavedChanges = (): boolean =>
  !!store.getState().dashboardState?.hasUnsavedChanges;

const hasUnsavedChanges: typeof dashboardApi.hasUnsavedChanges = () =>
  unsavedChanges();

/**
 * Subscribes to the store, not to the action that sets the flag: editing,
 * saving, hydration and a persistent refresh frequency all write
 * `hasUnsavedChanges`, so watching one action type would miss transitions.
 */
const onDidChangeUnsavedChanges: typeof dashboardApi.onDidChangeUnsavedChanges =
  (listener, thisArgs?: any) => {
    const boundListener = thisArgs ? listener.bind(thisArgs) : listener;
    let previous = unsavedChanges();
    const unsubscribe = store.subscribe(() => {
      const current = unsavedChanges();
      if (current !== previous) {
        previous = current;
        boundListener(current);
      }
    });
    trackSubscription(unsubscribe);
    return new Disposable(unsubscribe);
  };

const save: typeof dashboardApi.save = async () => {
  saveHandle?.();
};

export const dashboard: typeof dashboardApi = {
  hasUnsavedChanges,
  onDidChangeUnsavedChanges,
  save,
};

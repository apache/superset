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
import { useCallback, useState } from 'react';
import { t } from '@apache-superset/core/translation';
import { getClientErrorObject, SupersetClient } from '@superset-ui/core';
import { useToasts } from 'src/components/MessageToasts/withToasts';
import {
  LOG_ACTIONS_CANVAS_DRAFT_END,
  LOG_ACTIONS_CANVAS_ERROR,
} from 'src/logger/LogUtils';
import { DRAFT_TOKEN_HEADER } from './useCanvasDefinition';
import { useCanvasLogger } from './useCanvasLogger';
import { isCanvasChanged } from './draftRebase';
import type { DraftSaveNotes } from './types';

export interface DraftActions {
  /** Replay the draft onto the canvas, making it everyone's. */
  publish: () => Promise<void>;
  /** Throw the draft away. */
  discard: () => Promise<void>;
  /** Whether either is running. */
  busy: boolean;
  /**
   * What the widgets the draft would save want the editor to read first.
   * Empty when there are none or they can't be read: notes inform a save,
   * they never stand in its way.
   */
  saveNotes?: () => Promise<DraftSaveNotes[]>;
}

/**
 * Publishing and discarding a draft.
 *
 * Both end the draft, so both report `busy` while they run: a commit names a
 * revision and then deletes the draft, and a change accepted after it read
 * that revision is replayed by nothing while the publish still says it
 * worked.
 */
export function useDraftActions(
  token: string | undefined,
  revision: number,
  onClosed: () => void,
  onBusyChange?: (busy: boolean) => void,
  canvasId?: number,
  /**
   * A publish was refused because the canvas was published since the draft
   * started. Left to this rather than reported, so the draft can be carried
   * onto the new canvas instead of stranding its changes.
   */
  onCanvasChanged?: () => Promise<unknown> | void,
): DraftActions {
  const { addSuccessToast, addDangerToast } = useToasts();
  const [busy, setBusy] = useState(false);
  const log = useCanvasLogger(canvasId, { isDraft: true });

  const run = useCallback(
    async (
      action: () => Promise<unknown>,
      done: string,
      outcome: 'commit' | 'discard',
    ) => {
      setBusy(true);
      onBusyChange?.(true);
      try {
        await action();
        addSuccessToast(done);
        // The close of the draft funnel. An abandoned draft is the absence of
        // this event, which is why the outcome is a field rather than two
        // separate names.
        log(LOG_ACTIONS_CANVAS_DRAFT_END, { outcome, revision });
        onClosed();
      } catch (response) {
        const error = await getClientErrorObject(response);
        log(LOG_ACTIONS_CANVAS_ERROR, {
          scope: 'draft',
          outcome,
          status: error.status,
          has_err: true,
        });
        if (outcome === 'commit' && onCanvasChanged && isCanvasChanged(error)) {
          // Busy until the rebase answers, or an edit races it.
          await onCanvasChanged();
          return;
        }
        // The server's wording is the API's, which agents read too.
        addDangerToast(
          (error.status === 409 &&
            outcome === 'commit' &&
            // A stale draft revision is the draft moving on, not the canvas:
            // the server's wording says to reload, which keeps the changes.
            (error as { error_type?: string }).error_type !==
              'DraftRevisionConflict' &&
            t(
              "This canvas changed while you were editing, so your changes couldn't be saved.",
            )) ||
            (error.status === 404 &&
              t(
                'These changes are no longer available. They were saved, discarded or expired elsewhere.',
              )) ||
            error.message ||
            error.error ||
            t('Something went wrong'),
        );
      } finally {
        setBusy(false);
        onBusyChange?.(false);
      }
    },
    [
      addSuccessToast,
      addDangerToast,
      log,
      onClosed,
      onBusyChange,
      revision,
      onCanvasChanged,
    ],
  );

  const headers = { [DRAFT_TOKEN_HEADER]: token ?? '' };

  const publish = useCallback(
    () =>
      run(
        () =>
          SupersetClient.post({
            endpoint: '/api/v1/canvas/draft/commit',
            headers,
            jsonPayload: { revision },
          }),
        t('Changes saved'),
        'commit',
      ),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [run, revision, token],
  );

  const discard = useCallback(
    () =>
      run(
        () =>
          SupersetClient.delete({ endpoint: '/api/v1/canvas/draft', headers }),
        t('Changes discarded'),
        'discard',
      ),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [run, token],
  );

  // Busy while it reads, as a publish is: a change made meanwhile would
  // leave the publish that follows naming a revision the draft has passed.
  const saveNotes = useCallback(async (): Promise<DraftSaveNotes[]> => {
    setBusy(true);
    onBusyChange?.(true);
    try {
      const { json } = await SupersetClient.get({
        endpoint: '/api/v1/canvas/draft/notes',
        headers,
      });
      return Array.isArray(json?.result) ? json.result : [];
    } catch {
      return [];
    } finally {
      setBusy(false);
      onBusyChange?.(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [onBusyChange, token]);

  return { publish, discard, busy, saveNotes };
}

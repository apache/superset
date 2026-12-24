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
import { t } from '@apache-superset/core/translation';

/** An operation a rebase left out because it no longer applies. */
export interface DroppedOperation {
  op?: string;
  nodeId?: string;
  title?: string | null;
  reason?: string;
}

/**
 * Whether a 409 says the canvas, or a widget the draft changed, was published
 * since the draft started: either is answered by a rebase, which carries what
 * still applies and lists the rest.
 */
export const isCanvasChanged = (error: object): boolean => {
  const { canvasChanged, error_type: errorType } = error as {
    canvasChanged?: unknown;
    error_type?: unknown;
  };
  return canvasChanged === true || errorType === 'WidgetRevisionConflict';
};

export const REBASED = () =>
  t(
    'The canvas changed since this draft started, so your changes were reapplied to the latest version. Review them, then save.',
  );

/** The carry could not be checked, so every change is back and unvetted. */
export const UNCHECKED = () =>
  t(
    'The canvas was replaced since this draft started, so all your changes were reapplied to it without checking what they overwrite. Review them, then save.',
  );

const OP_NAMES: Record<string, () => string> = {
  add: () => t('a new widget'),
  remove: () => t('a removal'),
  edit: () => t('an edit'),
  place: () => t('a move'),
  move: () => t('a move'),
  resize: () => t('a resize'),
};

/** What to tell the user about the changes a rebase left out, if any. */
export function droppedMessage(
  dropped: DroppedOperation[] | undefined,
): string | undefined {
  if (!dropped?.length) return undefined;
  // One name per change, so the count and the list agree.
  const names = dropped
    .map(
      entry =>
        entry.title ||
        (entry.op && OP_NAMES[entry.op]?.()) ||
        entry.nodeId ||
        entry.op ||
        '?',
    )
    .join(', ');
  return t(
    '%s change(s) no longer apply to the latest canvas and were left out: %s',
    dropped.length,
    names,
  );
}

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

import { useCallback, useEffect, useRef, useState } from 'react';
import { t } from '@apache-superset/core/translation';
import { v4 as uuidv4 } from 'uuid';
import type { PrintSettings } from 'src/features/canvas/printing/types';
import {
  generateCanvasPdf,
  canvasPrintError,
  CanvasPrintError,
} from 'src/features/canvas/printing/printApi';
import type { GeneratedCanvasPdf } from 'src/features/canvas/printing/printApi';

import type { CanvasPrintSession } from './types';
export type { CanvasPrintSession } from './types';

interface PreviewResult extends GeneratedCanvasPdf {
  objectUrl: string;
  settings: PrintSettings;
}

export const CANVAS_PDF_CLIENT_TIMEOUT_MS = 300000;

/** Defaults belong to a preview session, never to the active Canvas document. */
export function defaultPrintSettings(sourceRowUnitPx: number): PrintSettings {
  return {
    paper: 'A4',
    orientation: 'portrait',
    marginsMm: { top: 25.4, right: 25.4, bottom: 25.4, left: 25.4 },
    sourceRowUnitPx,
  };
}

/** Own requests and object URLs for one immutable Canvas/filter snapshot. */
export default function useCanvasPrintPreview(session: CanvasPrintSession) {
  const [result, setResult] = useState<PreviewResult>();
  const [generating, setGenerating] = useState(false);
  const [error, setError] = useState<string>();
  const [failure, setFailure] = useState<CanvasPrintError>();
  const requestId = useRef(0);
  const controller = useRef<AbortController>();
  const objectUrl = useRef<string>();
  const snapshotId = useRef<string>();

  const generate = useCallback(
    async (settings: PrintSettings) => {
      requestId.current += 1;
      const id = requestId.current;
      controller.current?.abort();
      const pending = new AbortController();
      controller.current = pending;
      setGenerating(true);
      setError(undefined);
      setFailure(undefined);
      const referenceId = uuidv4();
      let timer: ReturnType<typeof setTimeout> | undefined;
      const timeout = new Promise<never>((_resolve, reject) => {
        pending.signal.addEventListener(
          'abort',
          () => reject(new Error('PDF request aborted')),
          { once: true },
        );
        timer = setTimeout(() => {
          reject(
            new CanvasPrintError(
              canvasPrintError({ status: 504 }).message,
              504,
              referenceId,
            ),
          );
          pending.abort();
        }, CANVAS_PDF_CLIENT_TIMEOUT_MS);
      });
      try {
        const pdf = await Promise.race([
          generateCanvasPdf(
            {
              canvasId: session.canvasId,
              revision: session.revision,
              snapshotId: snapshotId.current,
              values: session.values,
              settings,
            },
            pending.signal,
            referenceId,
          ),
          timeout,
        ]);
        if (id !== requestId.current || pending.signal.aborted) return;
        snapshotId.current = pdf.snapshotId;
        const url = URL.createObjectURL(pdf.blob);
        const previousUrl = objectUrl.current;
        objectUrl.current = url;
        setResult({ ...pdf, objectUrl: url, settings });
        if (previousUrl) URL.revokeObjectURL(previousUrl);
      } catch (failure) {
        if (id === requestId.current) {
          const detail = canvasPrintError(failure);
          setFailure(
            new CanvasPrintError(
              detail.message,
              detail.status,
              detail.referenceId ?? referenceId,
              detail.blocks,
            ),
          );
          setError(
            failure instanceof Error && failure.message.startsWith('[print]')
              ? t('The page settings do not leave a valid printable area.')
              : canvasPrintError(failure).message,
          );
        }
      } finally {
        clearTimeout(timer);
        if (id === requestId.current) setGenerating(false);
      }
    },
    [session],
  );

  useEffect(() => {
    generate(defaultPrintSettings(session.sourceRowUnitPx));
    return () => {
      requestId.current += 1;
      controller.current?.abort();
      if (objectUrl.current) URL.revokeObjectURL(objectUrl.current);
      objectUrl.current = undefined;
    };
  }, [generate, session.sourceRowUnitPx]);

  return { result, generating, error, failure, generate };
}

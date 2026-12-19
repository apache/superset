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

import { SupersetClient } from '@superset-ui/core';
import { t } from '@apache-superset/core/translation';
import { getFilenameFromResponse } from 'src/utils/export';
import type { CanvasPdfRequest, PrintDocument } from './types';

export interface GeneratedCanvasPdf {
  blob: Blob;
  previewUrl: string;
  filename: string;
  snapshotId: string;
}

export interface CanvasBlockFailure {
  nodeId: string;
  reason: 'render_failed' | 'not_ready';
}

/** An export failure with a safe message, without server HTML or stack traces. */
export class CanvasPrintError extends Error {
  constructor(
    message: string,
    public readonly status?: number,
    public readonly referenceId?: string,
    public readonly blocks: CanvasBlockFailure[] = [],
  ) {
    super(message);
    this.name = 'CanvasPrintError';
  }
}

/** Convert HTTP, proxy and network failures into messages suitable for the UI. */
export function canvasPrintError(error: unknown): CanvasPrintError {
  if (error instanceof CanvasPrintError) return error;
  const status =
    typeof error === 'object' &&
    error !== null &&
    'status' in error &&
    typeof error.status === 'number'
      ? error.status
      : undefined;
  const messages: Record<number, string> = {
    400: t('The PDF export configuration is invalid.'),
    401: t('Your session has expired. Sign in again to export.'),
    403: t('You do not have permission to export this Canvas.'),
    404: t('PDF export or its temporary snapshot is unavailable or expired.'),
    413: t('This Canvas is too large to export.'),
    422: t('The print document could not be rendered. Check its widgets.'),
    429: t('The PDF renderer is busy. Please try again later.'),
    503: t('PDF generation is unavailable. Contact your administrator.'),
    504: t(
      'PDF generation timed out. Retry to try again, or close this preview. A smaller document may help.',
    ),
  };
  return new CanvasPrintError(
    (status && messages[status]) ||
      t('Unable to generate the PDF. Please try again.'),
    status,
  );
}

/** Pause polling without keeping a closed preview alive. */
function waitForPoll(signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    const onAbort = () => {
      clearTimeout(timer);
      reject(new DOMException('Aborted', 'AbortError'));
    };
    const timer = setTimeout(() => {
      signal?.removeEventListener('abort', onAbort);
      resolve();
    }, 750);
    if (signal?.aborted) onAbort();
    else signal?.addEventListener('abort', onAbort, { once: true });
  });
}

/** Queue, poll, then retrieve bytes once; preview and download share this Blob. */
export async function generateCanvasPdf(
  request: CanvasPdfRequest,
  signal?: AbortSignal,
  referenceId?: string,
): Promise<GeneratedCanvasPdf> {
  try {
    const submitted = await SupersetClient.post({
      endpoint: '/api/v1/canvas_print/pdf',
      jsonPayload: request,
      signal,
      fetchRetryOptions: { retries: 0 },
    });
    const jobId: unknown = submitted.json.job_id;
    const snapshotId: unknown = submitted.json.snapshot_id;
    if (
      typeof snapshotId !== 'string' ||
      typeof jobId !== 'string' ||
      !/^[0-9a-f-]{36}$/i.test(jobId)
    )
      throw new CanvasPrintError(t('Invalid PDF job response.'));
    const deadline = Date.now() + 300000;
    while (true) {
      if (signal?.aborted) throw new DOMException('Aborted', 'AbortError');
      if (Date.now() >= deadline)
        throw new CanvasPrintError(t('PDF generation timed out.'), 504, jobId);
      const { json } = await SupersetClient.get({
        endpoint: `/api/v1/canvas_print/jobs/${jobId}`,
        signal,
        fetchRetryOptions: { retries: 0 },
      });
      if (json.status === 'failed') {
        const blocks: CanvasBlockFailure[] = Array.isArray(json.blocks)
          ? json.blocks.slice(0, 50).flatMap((block: unknown) => {
              if (!block || typeof block !== 'object') return [];
              const { node_id, reason } = block as Record<string, unknown>;
              return typeof node_id === 'string' &&
                (reason === 'not_ready' || reason === 'render_failed')
                ? [{ nodeId: node_id, reason }]
                : [];
            })
          : [];
        const status =
          typeof json.error_status === 'number' ? json.error_status : undefined;
        throw new CanvasPrintError(
          canvasPrintError({ status }).message,
          status,
          jobId,
          blocks,
        );
      }
      if (json.status === 'ready') break;
      await waitForPoll(signal);
    }
    const response = await SupersetClient.get({
      endpoint: `/api/v1/canvas_print/jobs/${jobId}/result`,
      signal,
      parseMethod: 'raw',
      fetchRetryOptions: { retries: 0 },
    });
    if (
      !response.ok ||
      response.headers.get('Content-Type')?.split(';')[0] !== 'application/pdf'
    )
      throw new CanvasPrintError(t('The server did not return a PDF.'));
    const blob = await response.blob();
    const signature = new Uint8Array(await blob.slice(0, 5).arrayBuffer());
    if (String.fromCharCode(...signature) !== '%PDF-')
      throw new CanvasPrintError(t('The server returned an invalid PDF.'));
    return {
      blob,
      // Preserve the application root and keep the iframe on the API origin.
      previewUrl: response.url,
      snapshotId,
      filename: getFilenameFromResponse(response, 'Canvas report.pdf'),
    };
  } catch (error) {
    if (signal?.aborted) throw error;
    const failure = canvasPrintError(error);
    throw new CanvasPrintError(
      failure.message,
      failure.status,
      failure.referenceId ?? referenceId,
      failure.blocks,
    );
  }
}

/** Retrieve frozen configuration through the owner-authorized endpoint. */
export async function getCanvasPrintSnapshot(
  key: string,
  signal?: AbortSignal,
): Promise<PrintDocument> {
  const { json } = await SupersetClient.get({
    endpoint: `/api/v1/canvas_print/snapshot/${encodeURIComponent(key)}`,
    signal,
    fetchRetryOptions: { retries: 0 },
  });
  return json.result as PrintDocument;
}

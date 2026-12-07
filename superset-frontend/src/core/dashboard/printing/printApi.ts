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
import { PRINT_CONTRACT_VERSION } from './types';
import type { CanvasPdfRequest } from './types';

export interface GeneratedCanvasPdf {
  blob: Blob;
  filename: string;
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

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value);

/** Generate once; the returned bytes are used for both preview and download. */
export async function generateCanvasPdf(
  request: CanvasPdfRequest,
  signal?: AbortSignal,
  referenceId?: string,
): Promise<GeneratedCanvasPdf> {
  try {
    const response = await SupersetClient.post({
      endpoint: '/api/v1/canvas_print/pdf',
      jsonPayload: request,
      headers: {
        Accept: 'application/pdf',
        ...(referenceId ? { 'X-Canvas-Print-Reference': referenceId } : {}),
      },
      parseMethod: 'raw',
      fetchRetryOptions: { retries: 0 },
      // Rendering has its own operator-configured server deadline.
      timeout: 0,
      signal,
    });
    if (!response.ok) throw response;
    if (
      response.headers
        .get('Content-Type')
        ?.split(';')[0]
        .trim()
        .toLowerCase() !== 'application/pdf'
    ) {
      throw new CanvasPrintError(
        t('The server did not return a PDF. Your session may have expired.'),
      );
    }
    const blob = await response.blob();
    const signature = new Uint8Array(await blob.slice(0, 5).arrayBuffer());
    if (String.fromCharCode(...signature) !== '%PDF-') {
      throw new CanvasPrintError(
        t('The server returned an empty or invalid PDF.'),
      );
    }
    return {
      blob,
      filename: getFilenameFromResponse(response, 'Canvas report.pdf'),
    };
  } catch (error) {
    if (signal?.aborted) throw error;
    const failure = canvasPrintError(error);
    let blocks: CanvasBlockFailure[] = [];
    let serverReference = referenceId;
    if (error instanceof Response) {
      try {
        const body: unknown = await error.json();
        if (isRecord(body)) {
          if (
            typeof body.reference_id === 'string' &&
            /^[0-9a-f-]{36}$/i.test(body.reference_id)
          )
            serverReference = body.reference_id;
          if (Array.isArray(body.blocks))
            blocks = body.blocks
              .slice(0, 50)
              .filter(isRecord)
              .flatMap(block =>
                typeof block.node_id === 'string' &&
                (block.reason === 'render_failed' ||
                  block.reason === 'not_ready')
                  ? [{ nodeId: block.node_id, reason: block.reason }]
                  : [],
              );
        }
      } catch {
        /* Proxy responses may not contain JSON. */
      }
    }
    throw new CanvasPrintError(
      failure.message,
      failure.status,
      serverReference,
      blocks,
    );
  }
}

const positive = (value: unknown): value is number =>
  typeof value === 'number' && Number.isFinite(value) && value > 0;

/** Check the envelope; widget-specific validation belongs to the print view. */
function isCanvasPdfRequest(value: unknown): value is CanvasPdfRequest {
  if (!isRecord(value)) return false;
  const { snapshot, layout } = value;
  if (!isRecord(snapshot) || !isRecord(layout)) return false;
  const { area } = layout;
  return (
    snapshot.version === PRINT_CONTRACT_VERSION &&
    layout.version === PRINT_CONTRACT_VERSION &&
    typeof snapshot.rootId === 'string' &&
    isRecord(snapshot.nodes) &&
    Object.prototype.hasOwnProperty.call(snapshot.nodes, snapshot.rootId) &&
    isRecord(snapshot.nodes[snapshot.rootId]) &&
    Array.isArray(snapshot.filters) &&
    Array.isArray(layout.rows) &&
    typeof layout.gapPx === 'number' &&
    Number.isFinite(layout.gapPx) &&
    layout.gapPx >= 0 &&
    isRecord(area) &&
    positive(area.pageWidthPx) &&
    positive(area.pageHeightPx) &&
    positive(area.contentWidthPx) &&
    positive(area.contentHeightPx) &&
    isRecord(area.marginsPx) &&
    Object.entries(area.marginsPx).length === 4 &&
    Object.entries(area.marginsPx).every(([side, margin]) => {
      if (!['top', 'right', 'bottom', 'left'].includes(side)) return false;
      return (
        typeof margin === 'number' && Number.isFinite(margin) && margin >= 0
      );
    })
  );
}

/** Retrieve the owner-scoped, short-lived payload used by the render browser. */
export async function getCanvasPrintSnapshot(
  key: string,
  signal?: AbortSignal,
): Promise<CanvasPdfRequest> {
  try {
    const { json } = await SupersetClient.get({
      endpoint: `/api/v1/canvas_print/snapshot/${encodeURIComponent(key)}`,
      signal,
      fetchRetryOptions: { retries: 0 },
    });
    const payload: unknown = json.result;
    if (!isCanvasPdfRequest(payload)) {
      throw new CanvasPrintError(
        t('The print snapshot is invalid or uses an unsupported version.'),
      );
    }
    return payload;
  } catch (error) {
    if (signal?.aborted) throw error;
    throw canvasPrintError(error);
  }
}

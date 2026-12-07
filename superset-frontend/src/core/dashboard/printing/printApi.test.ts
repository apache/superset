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
import DashboardProvider from '../DashboardProvider';
import { captureCanvasSnapshot } from './captureCanvasSnapshot';
import { transformPrintLayout } from './transformPrintLayout';
import {
  canvasPrintError,
  generateCanvasPdf,
  getCanvasPrintSnapshot,
} from './printApi';
import type { CanvasPdfRequest } from './types';

let request: CanvasPdfRequest;

beforeEach(() => {
  const provider = DashboardProvider.getInstance();
  provider.reset();
  const snapshot = captureCanvasSnapshot(provider);
  request = {
    snapshot,
    layout: transformPrintLayout(snapshot, {
      paper: 'A4',
      orientation: 'portrait',
      marginsMm: { top: 10, right: 10, bottom: 10, left: 10 },
    }),
    title: 'Report',
  };
});

afterEach(() => jest.restoreAllMocks());

function pdfResponse(
  content = '%PDF-1.7\nfixture',
  type = 'application/pdf',
): Response {
  return new Response(content, {
    headers: {
      'Content-Type': type,
      'Content-Disposition': 'attachment; filename="Report.pdf"',
    },
  });
}

test('posts JSON without retries and returns the exact PDF Blob and filename', async () => {
  const response = pdfResponse();
  const blob = await response.blob();
  response.blob = async () => blob;
  const post = jest.spyOn(SupersetClient, 'post').mockResolvedValue(response);
  const signal = new AbortController().signal;
  const result = await generateCanvasPdf(request, signal);
  expect(post).toHaveBeenCalledWith(
    expect.objectContaining({
      endpoint: '/api/v1/canvas_print/pdf',
      jsonPayload: request,
      parseMethod: 'raw',
      signal,
      fetchRetryOptions: { retries: 0 },
    }),
  );
  expect(result.blob).toBe(blob);
  expect(result.filename).toBe('Report.pdf');
});

test.each([
  ['', 'application/pdf'],
  ['<html>Login</html>', 'text/html'],
  ['not a PDF', 'application/pdf'],
])('rejects invalid successful output %s', async (body, type) => {
  jest.spyOn(SupersetClient, 'post').mockResolvedValue(pdfResponse(body, type));
  await expect(generateCanvasPdf(request)).rejects.toThrow();
});

test.each([400, 401, 403, 404, 413, 422, 429, 503, 504])(
  'preserves HTTP status %s without displaying raw server content',
  async status => {
    jest
      .spyOn(SupersetClient, 'post')
      .mockRejectedValue({ status, text: '<html>Private traceback</html>' });
    await expect(generateCanvasPdf(request)).rejects.toMatchObject({
      status,
      message: canvasPrintError({ status }).message,
    });
  },
);

test('uses a fallback filename for missing or malformed attachment headers', async () => {
  const response = pdfResponse();
  response.headers.set('Content-Disposition', 'malformed');
  jest.spyOn(SupersetClient, 'post').mockResolvedValue(response);
  expect((await generateCanvasPdf(request)).filename).toBe('Canvas report.pdf');
});

test('snapshot retrieval unwraps the result envelope', async () => {
  jest
    .spyOn(SupersetClient, 'get')
    .mockResolvedValue({ json: { result: request }, response: new Response() });
  expect(await getCanvasPrintSnapshot('key')).toBe(request);
});

test('reads safe block diagnostics and reference ID without exposing raw server messages', async () => {
  const reference = '12345678-1234-1234-1234-123456789abc';
  jest.spyOn(SupersetClient, 'post').mockRejectedValue(
    new Response(
      JSON.stringify({
        message: 'private SQL traceback',
        reference_id: reference,
        blocks: [{ node_id: 'chart-1', reason: 'render_failed' }],
      }),
      { status: 422 },
    ),
  );
  await expect(generateCanvasPdf(request)).rejects.toMatchObject({
    referenceId: reference,
    blocks: [{ nodeId: 'chart-1', reason: 'render_failed' }],
    message: canvasPrintError({ status: 422 }).message,
  });
});

test.each([null, {}, { snapshot: { version: 999 }, layout: {} }])(
  'rejects malformed snapshot %s',
  async payload => {
    jest.spyOn(SupersetClient, 'get').mockResolvedValue({
      json: { result: payload },
      response: new Response(),
    });
    await expect(getCanvasPrintSnapshot('key')).rejects.toThrow(
      'invalid or uses an unsupported version',
    );
  },
);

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
 * @fileoverview The serializable contract between snapshot capture, print
 * layout derivation, and whoever renders or ships the result (the print
 * view and the PDF endpoint).
 *
 * Everything here is plain JSON-compatible data. A `PrintLayout` refers to
 * widgets by node id only; the widget's type, props and style are read from
 * the `CanvasSnapshot` that always travels alongside it, so configuration
 * exists in exactly one place and cannot drift between the two.
 */

import { SupersetClient } from '@superset-ui/core';
import { generateCanvasPdf } from './printApi';
import type { CanvasPdfRequest } from './types';

const jobId = '00000000-0000-4000-8000-000000000001';
const request: CanvasPdfRequest = {
  canvasId: 5,
  revision: 2,
  values: { filter: {}, crossFilter: {}, customization: {} },
  settings: {
    paper: 'A4',
    orientation: 'portrait',
    marginsMm: { top: 10, right: 10, bottom: 10, left: 10 },
  },
};

afterEach(() => {
  jest.restoreAllMocks();
  jest.useRealTimers();
});

test('waits while a job is pending and fetches its PDF once', async () => {
  jest.useFakeTimers();
  jest.spyOn(SupersetClient, 'post').mockResolvedValue({
    response: new Response(),
    json: { job_id: jobId, snapshot_id: jobId },
  } as Awaited<ReturnType<typeof SupersetClient.post>>);
  const bytes = new Uint8Array([37, 80, 68, 70, 45]);
  const blob = { slice: () => ({ arrayBuffer: async () => bytes.buffer }) };
  const fetch = jest
    .spyOn(SupersetClient, 'get')
    .mockResolvedValueOnce({
      response: new Response(),
      json: { status: 'running' },
    } as Awaited<ReturnType<typeof SupersetClient.get>>)
    .mockResolvedValueOnce({
      response: new Response(),
      json: { status: 'ready' },
    } as Awaited<ReturnType<typeof SupersetClient.get>>)
    .mockResolvedValueOnce({
      ok: true,
      url: `https://example.org/analytics/api/v1/canvas_print/jobs/${jobId}/result`,
      headers: new Headers({ 'Content-Type': 'application/pdf' }),
      blob: async () => blob,
    } as unknown as Awaited<ReturnType<typeof SupersetClient.get>>);
  const pending = generateCanvasPdf(request);
  await jest.advanceTimersByTimeAsync(750);
  const result = await pending;
  expect(result.blob).toBe(blob);
  expect(result.previewUrl).toBe(
    `https://example.org/analytics/api/v1/canvas_print/jobs/${jobId}/result`,
  );
  expect(result.snapshotId).toBe(jobId);
  expect(fetch.mock.calls.map(([config]) => config.endpoint)).toEqual([
    `/api/v1/canvas_print/jobs/${jobId}`,
    `/api/v1/canvas_print/jobs/${jobId}`,
    `/api/v1/canvas_print/jobs/${jobId}/result`,
  ]);
});

test('a failed job reports diagnostics and never requests a PDF', async () => {
  jest.spyOn(SupersetClient, 'post').mockResolvedValue({
    response: new Response(),
    json: { job_id: jobId, snapshot_id: jobId },
  } as Awaited<ReturnType<typeof SupersetClient.post>>);
  const fetch = jest.spyOn(SupersetClient, 'get').mockResolvedValue({
    response: new Response(),
    json: {
      status: 'failed',
      error_status: 504,
      blocks: [{ node_id: 'chart', reason: 'not_ready' }],
    },
  } as Awaited<ReturnType<typeof SupersetClient.get>>);
  await expect(generateCanvasPdf(request)).rejects.toMatchObject({
    status: 504,
    referenceId: jobId,
    blocks: [{ nodeId: 'chart', reason: 'not_ready' }],
  });
  expect(fetch).toHaveBeenCalledTimes(1);
});

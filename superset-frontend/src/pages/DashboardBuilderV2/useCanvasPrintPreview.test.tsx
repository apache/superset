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

import { act, renderHook, waitFor } from '@testing-library/react';
import DashboardProvider from 'src/core/dashboard/DashboardProvider';
import { captureCanvasSnapshot } from 'src/core/dashboard/printing/captureCanvasSnapshot';
import { generateCanvasPdf } from 'src/core/dashboard/printing/printApi';
import type { GeneratedCanvasPdf } from 'src/core/dashboard/printing/printApi';
import useCanvasPrintPreview, {
  CANVAS_PDF_CLIENT_TIMEOUT_MS,
  defaultPrintSettings,
} from './useCanvasPrintPreview';

jest.mock('src/core/dashboard/printing/printApi', () => ({
  ...jest.requireActual('src/core/dashboard/printing/printApi'),
  generateCanvasPdf: jest.fn(),
}));
const generatePdf = jest.mocked(generateCanvasPdf);
const pdf = { blob: new Blob(['%PDF-fixture']), filename: 'report.pdf' };
const createUrl = jest.fn();
const revokeUrl = jest.fn();
const originalCreate = URL.createObjectURL;
const originalRevoke = URL.revokeObjectURL;

beforeEach(() => {
  generatePdf.mockReset();
  createUrl
    .mockReset()
    .mockReturnValueOnce('blob:first')
    .mockReturnValue('blob:second');
  revokeUrl.mockReset();
  URL.createObjectURL = createUrl;
  URL.revokeObjectURL = revokeUrl;
});

function session() {
  const provider = DashboardProvider.getInstance();
  provider.reset();
  return {
    snapshot: captureCanvasSnapshot(provider),
    title: 'Report',
    sourceRowUnitPx: 32,
  };
}

test('a stalled request times out with a reference ID and can be retried', async () => {
  jest.useFakeTimers();
  try {
    generatePdf
      .mockReturnValueOnce(new Promise(() => {}))
      .mockResolvedValue(pdf);
    const captured = session();
    const { result, unmount } = renderHook(() =>
      useCanvasPrintPreview(captured),
    );
    await act(async () => {
      jest.advanceTimersByTime(CANVAS_PDF_CLIENT_TIMEOUT_MS);
    });
    expect(result.current.generating).toBe(false);
    expect(result.current.error).toContain('timed out');
    expect(result.current.failure?.referenceId).toMatch(/^[0-9a-f-]{36}$/);
    expect(generatePdf.mock.calls[0][1]?.aborted).toBe(true);
    await act(async () => result.current.generate(defaultPrintSettings(32)));
    expect(result.current.error).toBeUndefined();
    expect(result.current.result?.blob).toBe(pdf.blob);
    unmount();
  } finally {
    jest.useRealTimers();
  }
});

afterEach(() => {
  URL.createObjectURL = originalCreate;
  URL.revokeObjectURL = originalRevoke;
});

function deferred() {
  let resolve!: (value: GeneratedCanvasPdf) => void;
  let reject!: (reason: Error) => void;
  const promise = new Promise<GeneratedCanvasPdf>((yes, no) => {
    resolve = yes;
    reject = no;
  });
  return { promise, resolve, reject };
}

test('reuses the snapshot, replaces the URL, and cleans up on close', async () => {
  generatePdf.mockResolvedValue(pdf);
  const captured = session();
  const { result, unmount } = renderHook(() => useCanvasPrintPreview(captured));
  await waitFor(() =>
    expect(result.current.result?.objectUrl).toBe('blob:first'),
  );
  await act(async () =>
    result.current.generate({
      ...defaultPrintSettings(32),
      orientation: 'landscape',
    }),
  );
  expect(generatePdf.mock.calls[0][0].snapshot).toBe(captured.snapshot);
  expect(generatePdf.mock.calls[1][0].snapshot).toBe(captured.snapshot);
  expect(revokeUrl).toHaveBeenCalledWith('blob:first');
  expect(result.current.result?.blob).toBe(pdf.blob);
  unmount();
  expect(revokeUrl).toHaveBeenCalledWith('blob:second');
});

test('a superseded success cannot replace a newer result or clear its loading state', async () => {
  const first = deferred();
  const second = deferred();
  generatePdf
    .mockReturnValueOnce(first.promise)
    .mockReturnValueOnce(second.promise);
  const captured = session();
  const { result } = renderHook(() => useCanvasPrintPreview(captured));
  let replacement: Promise<void>;
  act(() => {
    replacement = result.current.generate(defaultPrintSettings(32));
  });
  await act(async () => {
    first.resolve(pdf);
  });
  expect(result.current.generating).toBe(true);
  expect(createUrl).not.toHaveBeenCalled();
  await act(async () => {
    second.resolve(pdf);
    await replacement;
  });
  expect(result.current.result?.blob).toBe(pdf.blob);
});

test('a late failure cannot overwrite newer success', async () => {
  const first = deferred();
  generatePdf.mockReturnValueOnce(first.promise).mockResolvedValue(pdf);
  const captured = session();
  const { result } = renderHook(() => useCanvasPrintPreview(captured));
  await act(async () => result.current.generate(defaultPrintSettings(32)));
  await act(async () => {
    first.reject(new Error('old failure'));
  });
  expect(result.current.error).toBeUndefined();
  expect(result.current.result?.blob).toBe(pdf.blob);
});

test('close aborts and ignores results without creating a URL', async () => {
  const pending = deferred();
  generatePdf.mockReturnValue(pending.promise);
  const captured = session();
  const { unmount } = renderHook(() => useCanvasPrintPreview(captured));
  const signal = generatePdf.mock.calls[0][1];
  unmount();
  expect(signal?.aborted).toBe(true);
  await act(async () => {
    pending.resolve(pdf);
  });
  expect(createUrl).not.toHaveBeenCalled();
});

test('a failed regeneration keeps the old result and allows retry', async () => {
  generatePdf
    .mockResolvedValueOnce(pdf)
    .mockRejectedValueOnce({ status: 429 })
    .mockResolvedValue(pdf);
  const captured = session();
  const { result } = renderHook(() => useCanvasPrintPreview(captured));
  await waitFor(() => expect(result.current.result).toBeDefined());
  await act(async () => result.current.generate(defaultPrintSettings(32)));
  expect(result.current.error).toContain('busy');
  expect(result.current.result?.blob).toBe(pdf.blob);
  await act(async () => result.current.generate(defaultPrintSettings(32)));
  expect(result.current.error).toBeUndefined();
});

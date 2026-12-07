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

import { MemoryRouter, Route } from 'react-router-dom';
import { render, screen, waitFor } from 'spec/helpers/testing-library';
import { FeatureFlag } from '@superset-ui/core';
import DashboardProvider from 'src/core/dashboard/DashboardProvider';
import { captureCanvasSnapshot } from 'src/core/dashboard/printing/captureCanvasSnapshot';
import { transformPrintLayout } from 'src/core/dashboard/printing/transformPrintLayout';
import { getCanvasPrintSnapshot } from 'src/core/dashboard/printing/printApi';
import CanvasPrint from '.';

jest.mock('src/core/dashboard/printing/printApi', () => ({
  ...jest.requireActual('src/core/dashboard/printing/printApi'),
  getCanvasPrintSnapshot: jest.fn(),
}));
jest.mock('src/core/dashboard/printing/CanvasPrintView', () => ({
  __esModule: true,
  default: () => (
    <main className="canvas-print-document" data-print-status="ready">
      Printed content
    </main>
  ),
}));
const fetchSnapshot = jest.mocked(getCanvasPrintSnapshot);
const key = '12345678-1234-1234-1234-123456789abc';
const previousFlags = window.featureFlags;

beforeEach(() => {
  fetchSnapshot.mockReset();
  window.featureFlags = {
    ...previousFlags,
    [FeatureFlag.CanvasPdfExport]: true,
  };
});
afterEach(() => {
  window.featureFlags = previousFlags;
});

function renderPrint(snapshotKey = key) {
  return render(
    <MemoryRouter initialEntries={[`/dashboard/v2/print/${snapshotKey}/`]}>
      <Route path="/dashboard/v2/print/:key/">
        <CanvasPrint />
      </Route>
    </MemoryRouter>,
  );
}

test('loads the snapshot and replaces the loading marker with exactly one document', async () => {
  const provider = DashboardProvider.getInstance();
  provider.reset();
  const before = captureCanvasSnapshot(provider);
  const layout = transformPrintLayout(before, {
    paper: 'A4',
    orientation: 'portrait',
    marginsMm: { top: 10, right: 10, bottom: 10, left: 10 },
  });
  fetchSnapshot.mockResolvedValue({ snapshot: before, layout });
  const { container } = renderPrint();
  expect(
    container.querySelector('[data-print-status="loading"]'),
  ).toBeInTheDocument();
  await screen.findByText('Printed content');
  expect(container.querySelectorAll('.canvas-print-document')).toHaveLength(1);
  expect(captureCanvasSnapshot(provider)).toEqual(before);
});

test('snapshot failures signal failed rather than leaving the backend waiting', async () => {
  fetchSnapshot.mockRejectedValue({ status: 404 });
  const { container } = renderPrint();
  await screen.findByRole('alert');
  expect(
    container.querySelector('[data-print-status="failed"]'),
  ).toBeInTheDocument();
});

test('disabled export never retrieves the snapshot', () => {
  window.featureFlags[FeatureFlag.CanvasPdfExport] = false;
  renderPrint();
  expect(screen.getByRole('alert')).toHaveTextContent('disabled');
  expect(fetchSnapshot).not.toHaveBeenCalled();
});

test('invalid keys fail without a request', () => {
  renderPrint('invalid');
  expect(screen.getByRole('alert')).toHaveTextContent('invalid');
  expect(fetchSnapshot).not.toHaveBeenCalled();
});

test('unmount aborts an outstanding snapshot request', async () => {
  fetchSnapshot.mockReturnValue(new Promise(() => {}));
  const { unmount } = renderPrint();
  await waitFor(() => expect(fetchSnapshot).toHaveBeenCalled());
  const signal = fetchSnapshot.mock.calls[0][1];
  unmount();
  expect(signal?.aborted).toBe(true);
});

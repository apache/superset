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

import userEvent from '@testing-library/user-event';
import { render, screen, waitFor } from 'spec/helpers/testing-library';
import DashboardProvider from 'src/core/dashboard/DashboardProvider';
import { captureCanvasSnapshot } from 'src/core/dashboard/printing/captureCanvasSnapshot';
import { downloadBlob } from 'src/utils/export';
import { CanvasPrintError } from 'src/core/dashboard/printing/printApi';
import CanvasPrintPreview from './CanvasPrintPreview';
import useCanvasPrintPreview, {
  defaultPrintSettings,
} from './useCanvasPrintPreview';

jest.mock('./useCanvasPrintPreview', () => ({
  ...jest.requireActual('./useCanvasPrintPreview'),
  __esModule: true,
  default: jest.fn(),
}));
jest.mock('src/utils/export', () => ({ downloadBlob: jest.fn() }));
const usePreview = jest.mocked(useCanvasPrintPreview);
const generate = jest.fn();
const blob = new Blob(['%PDF-fixture']);
const settings = defaultPrintSettings(32);

beforeEach(() => {
  jest.clearAllMocks();
  usePreview.mockReturnValue({
    generating: false,
    error: undefined,
    failure: undefined,
    generate,
    result: {
      blob,
      filename: 'report.pdf',
      objectUrl: 'blob:fixture',
      settings,
    },
  });
});

function showPreview() {
  const provider = DashboardProvider.getInstance();
  provider.reset();
  return render(
    <CanvasPrintPreview
      session={{
        snapshot: captureCanvasSnapshot(provider),
        title: 'Report',
        sourceRowUnitPx: 32,
      }}
      onClose={jest.fn()}
    />,
  );
}

test('downloads exactly the preview Blob without generating another PDF', async () => {
  showPreview();
  await userEvent.click(screen.getByRole('button', { name: 'Download PDF' }));
  expect(downloadBlob).toHaveBeenCalledWith(blob, 'report.pdf');
  expect(generate).not.toHaveBeenCalled();
  expect(screen.getByTitle('Generated Canvas PDF preview')).toHaveAttribute(
    'src',
    'blob:fixture',
  );
});

test('Apply and Close are before the PDF viewer, not below its viewport', async () => {
  showPreview();
  const viewer = screen.getByTitle('Generated Canvas PDF preview');
  const apply = screen.getByRole('button', { name: 'Apply settings' });
  expect(
    apply.compareDocumentPosition(viewer) & Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
  await waitFor(() =>
    expect(
      screen.getAllByRole('button', { name: /^Close$/ }).at(-1),
    ).toBeVisible(),
  );
});

test('margin edits require Apply and do not automatically generate', async () => {
  showPreview();
  await userEvent.clear(
    screen.getByRole('spinbutton', { name: 'All margins (in)' }),
  );
  expect(screen.getByRole('button', { name: 'Download PDF' })).toBeDisabled();
  expect(screen.getByRole('button', { name: 'Apply settings' })).toBeDisabled();
  await userEvent.type(
    screen.getByRole('spinbutton', { name: 'All margins (in)' }),
    '0.5',
  );
  expect(generate).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole('button', { name: 'Apply settings' }));
  expect(generate).toHaveBeenCalledWith(
    expect.objectContaining({
      marginsMm: { top: 12.7, bottom: 12.7, left: 12.7, right: 12.7 },
    }),
  );
});

test('explains capture, query regeneration and preview retention on separate lines', () => {
  showPreview();
  const notice = screen.getByText(
    /Canvas content and filters are captured when this preview opens\./,
  );
  expect(notice).toHaveTextContent(
    'Applying PDF setting changes reruns data queries.',
  );
  expect(notice).toHaveTextContent(
    'Note: this generated preview is not saved, download the PDF to keep it.',
  );
  expect(notice.querySelectorAll('br')).toHaveLength(2);
});

test('generation errors leave the old PDF visible but disable download', () => {
  usePreview.mockReturnValue({
    generating: false,
    error: 'Renderer busy',
    failure: undefined,
    generate,
    result: {
      blob,
      filename: 'report.pdf',
      objectUrl: 'blob:fixture',
      settings,
    },
  });
  showPreview();
  expect(screen.getByRole('alert')).toHaveTextContent('Renderer busy');
  expect(screen.getByTitle('Generated Canvas PDF preview')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Download PDF' })).toBeDisabled();
});

test('changed settings show the prominent warning directly before the retained viewer', async () => {
  showPreview();
  await userEvent.clear(
    screen.getByRole('spinbutton', { name: 'All margins (in)' }),
  );
  const warning = screen.getByText(
    'This preview does not reflect setting changes yet! Downloading now would capture this old version; click apply settings to view and download the modified version.',
  );
  expect(warning.tagName).toBe('STRONG');
  expect(warning.closest('.ant-alert-warning')).toBeInTheDocument();
  expect(
    warning.compareDocumentPosition(
      screen.getByTitle('Generated Canvas PDF preview'),
    ) & Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
});

test('timeout offers Retry and Close and shows block diagnostics and reference ID below the error', async () => {
  usePreview.mockReturnValue({
    generating: false,
    error: 'PDF generation timed out.',
    failure: new CanvasPrintError(
      'PDF generation timed out.',
      504,
      'test-reference',
      [{ nodeId: 'slow-block', reason: 'not_ready' }],
    ),
    generate,
    result: undefined,
  });
  showPreview();
  expect(screen.getByRole('alert')).toHaveTextContent('timed out');
  expect(screen.getByText(/slow-block/)).toHaveTextContent('did not finish');
  expect(screen.getByText('Reference ID: test-reference')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Retry' })).toBeEnabled();
  await waitFor(() =>
    expect(
      screen.getAllByRole('button', { name: /^Close$/ }).at(-1),
    ).toBeEnabled(),
  );
  await userEvent.click(screen.getByRole('button', { name: 'Retry' }));
  expect(generate).toHaveBeenCalledWith(settings);
});

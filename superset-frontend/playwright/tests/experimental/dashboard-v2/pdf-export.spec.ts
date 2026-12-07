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

import { readFile } from 'fs/promises';
import { test, expect } from '@playwright/test';
import { DashboardV2Page } from '../../../pages/DashboardV2Page';

// This smoke test uses the real backend and requires Playwright/Chromium there.
test('downloads the PDF already shown in preview without generating again', async ({
  page,
}) => {
  test.setTimeout(120000);
  const dashboard = new DashboardV2Page(page);
  await dashboard.goto();
  const action = page.getByRole('button', { name: 'Print / Export PDF' });
  test.skip((await action.count()) === 0, 'Requires CANVAS_PDF_EXPORT');
  await dashboard.placeBlockByClick('markdown');
  await dashboard.applyPropsJson({
    content: '# Canvas PDF smoke test\n\nPrinted content.',
  });
  const pdfRequests: string[] = [];
  page.on('request', request => {
    if (
      request.method() === 'POST' &&
      request.url().includes('/api/v1/canvas_print/pdf')
    )
      pdfRequests.push(request.url());
  });
  const responsePromise = page.waitForResponse(
    response =>
      response.request().method() === 'POST' &&
      response.url().includes('/api/v1/canvas_print/pdf'),
    { timeout: 90000 },
  );
  await action.click();
  const response = await responsePromise;
  expect(response.ok()).toBe(true);
  const expected = await response.body();
  expect(expected.subarray(0, 5).toString()).toBe('%PDF-');
  await expect(page.getByTitle('Generated Canvas PDF preview')).toHaveAttribute(
    'src',
    /^blob:/,
  );
  const downloadButton = page.getByRole('button', { name: 'Download PDF' });
  await expect(downloadButton).toBeEnabled();
  const downloadPromise = page.waitForEvent('download');
  await downloadButton.click();
  const download = await downloadPromise;
  const path = await download.path();
  expect(path).not.toBeNull();
  expect(await readFile(path!)).toEqual(expected);
  expect(pdfRequests).toHaveLength(1);
  await page.getByRole('button', { name: 'Close', exact: true }).last().click();
  await expect(action).toBeVisible();
});

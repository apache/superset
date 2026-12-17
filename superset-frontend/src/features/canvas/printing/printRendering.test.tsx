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

import { visiblePrintColumns, waitForPrintImages } from './PrintWidget';

const data = [{ public: 'shown', hidden: 'excluded' }];

test('preserves visibility without falling back when every column is hidden', () => {
  expect(
    visiblePrintColumns(data, [
      { field: 'public' },
      { field: 'hidden', hide: true },
    ]),
  ).toEqual([{ field: 'public', label: 'public' }]);
  expect(visiblePrintColumns(data, [{ field: 'hidden', hide: true }])).toEqual(
    [],
  );
});

test('waits for delayed images before marking Markdown ready', async () => {
  const root = document.createElement('div');
  const image = document.createElement('img');
  Object.defineProperty(image, 'complete', { value: false });
  Object.defineProperty(image, 'naturalWidth', { value: 200 });
  root.appendChild(image);
  const ready = jest.fn();
  const waiting = waitForPrintImages(root).then(ready);
  await Promise.resolve();
  expect(ready).not.toHaveBeenCalled();
  image.dispatchEvent(new Event('load'));
  await waiting;
  expect(ready).toHaveBeenCalledTimes(1);
});

test('fails if a completed image could not be loaded', async () => {
  const root = document.createElement('div');
  const image = document.createElement('img');
  Object.defineProperty(image, 'complete', { value: true });
  root.appendChild(image);
  await expect(waitForPrintImages(root)).rejects.toThrow(
    'Image failed to load',
  );
});

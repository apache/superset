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
import fs from 'fs';
import path from 'path';
import { collectVizTypeImages } from './vizTypeImages';

const FRONTEND_ROOT = path.resolve(__dirname, '..', '..', '..');
const ROSE = 'plugins/plugin-chart-echarts/src/Rose/images';

const images = collectVizTypeImages(FRONTEND_ROOT);

test('reads a plugin thumbnail and gallery from its metadata', () => {
  expect(images.get('rose')).toEqual({
    vizType: 'rose',
    pluginFile: 'plugins/plugin-chart-echarts/src/Rose/index.ts',
    thumbnail: `${ROSE}/thumbnail.png`,
    thumbnailDark: `${ROSE}/thumbnail-dark.png`,
    gallery: [
      { url: `${ROSE}/example1.jpg`, urlDark: `${ROSE}/example1-dark.jpg` },
      { url: `${ROSE}/example2.jpg`, urlDark: `${ROSE}/example2-dark.jpg` },
    ],
  });
});

test('follows nested presets and relative plugin imports', () => {
  expect(images.get('deck_arc')?.thumbnail).toBe(
    'plugins/preset-chart-deckgl/src/layers/Arc/images/thumbnail.png',
  );
  expect(images.get('time_table')?.thumbnail).toBe(
    'src/visualizations/TimeTable/images/thumbnail.png',
  );
});

test('includes plugins registered behind a feature flag', () => {
  expect(images.get('ag-grid-table')?.thumbnail).toBe(
    'plugins/plugin-chart-ag-grid-table/src/images/thumbnail.png',
  );
});

test('every image it finds exists on disk', () => {
  const paths = [...images.values()].flatMap(entry => [
    entry.thumbnail,
    entry.thumbnailDark,
    ...entry.gallery.flatMap(item => [item.url, item.urlDark]),
  ]);
  const missing = paths.filter(
    (file): file is string =>
      !!file && !fs.existsSync(path.join(FRONTEND_ROOT, file)),
  );
  expect(missing).toEqual([]);
  expect(images.size).toBeGreaterThan(50);
});

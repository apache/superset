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
import os from 'os';
import path from 'path';
import { collectVizTypeImages } from './vizTypeImages';

const FRONTEND_ROOT = path.resolve(__dirname, '..', '..', '..');

const images = collectVizTypeImages(FRONTEND_ROOT);

test('finds a plugin registered directly in the main preset', () => {
  expect(images.get('rose')?.thumbnail).toBe(
    'plugins/plugin-chart-echarts/src/Rose/images/thumbnail.png',
  );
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

test('reads the thumbnails and gallery, resolving relative and aliased imports', () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'viz-type-images-'));
  const write = (file: string, content: string) => {
    fs.mkdirSync(path.dirname(path.join(root, file)), { recursive: true });
    fs.writeFileSync(path.join(root, file), content);
  };
  try {
    write(
      'packages/superset-ui-core/src/chart/types/VizType.ts',
      "export enum VizType { Foo = 'foo' }",
    );
    write(
      'src/visualizations/presets/MainPreset.ts',
      [
        "import { VizType } from '@superset-ui/core';",
        "import FooPlugin from '../Foo';",
        'new FooPlugin().configure({ key: VizType.Foo });',
      ].join('\n'),
    );
    write(
      'src/visualizations/Foo/index.ts',
      [
        "import thumbnail from 'src/visualizations/Foo/images/thumbnail.png';",
        "import thumbnailDark from './images/thumbnail-dark.png';",
        "import example1 from './images/example1.jpg';",
        "import example1Dark from './images/example1-dark.jpg';",
        "import example2 from './images/example2.jpg';",
        "import notAnImage from 'some-package';",
        'export default class FooPlugin {',
        '  metadata = {',
        '    thumbnail,',
        '    thumbnailDark,',
        '    exampleGallery: [',
        '      { url: example1, urlDark: example1Dark },',
        '      { url: example2, urlDark: notAnImage },',
        '    ],',
        '  };',
        '}',
      ].join('\n'),
    );
    [
      'thumbnail.png',
      'thumbnail-dark.png',
      'example1.jpg',
      'example1-dark.jpg',
      'example2.jpg',
    ].forEach(file => write(`src/visualizations/Foo/images/${file}`, ''));

    expect(collectVizTypeImages(root).get('foo')).toEqual({
      vizType: 'foo',
      pluginFile: 'src/visualizations/Foo/index.ts',
      thumbnail: 'src/visualizations/Foo/images/thumbnail.png',
      thumbnailDark: 'src/visualizations/Foo/images/thumbnail-dark.png',
      gallery: [
        {
          url: 'src/visualizations/Foo/images/example1.jpg',
          urlDark: 'src/visualizations/Foo/images/example1-dark.jpg',
        },
        { url: 'src/visualizations/Foo/images/example2.jpg' },
      ],
    });
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

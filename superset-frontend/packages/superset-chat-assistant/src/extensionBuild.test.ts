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

const webpackConfig = fs.readFileSync(
  path.resolve(__dirname, '../extension/frontend/webpack.config.js'),
  'utf8',
);

// The host loads remoteEntry from under the application root, so with
// Superset at `/analytics/` it comes from `/analytics/api/v1/extensions/...`.
// A publicPath fixed at `/api/v1/extensions/...` sends the chunk requests to
// the site root, and the extension fails with a ChunkLoadError.
test('the .supx build loads its chunks from where remoteEntry was loaded', () => {
  expect(webpackConfig).toMatch(/publicPath: 'auto',/);
  expect(webpackConfig).not.toContain('/api/v1/extensions/');
});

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
import { spawnSync } from 'child_process';
import fs from 'fs';
import os from 'os';
import path from 'path';

const FRONTEND_ROOT = path.resolve(__dirname, '../..');
const SCRIPT = path.join(FRONTEND_ROOT, 'scripts/check-custom-rules.js');
const TEMPLATE_SELECTOR =
  'export const find = (id: string) => `[data-test="${id}"]`;\n';
const QUERY_SELECTOR =
  'export const find = () => document.querySelector(\'[data-test="x"]\');\n';

const tempDirs: string[] = [];

function checkFile(parentDir: string, filename: string, source: string) {
  const dir = fs.mkdtempSync(path.join(parentDir, 'custom-rules-'));
  tempDirs.push(dir);
  const file = path.join(dir, filename);
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, source);
  const { status, stderr } = spawnSync(process.execPath, [SCRIPT, file], {
    cwd: FRONTEND_ROOT,
    encoding: 'utf8',
  });
  return { status, stderr };
}

afterEach(() => {
  tempDirs
    .splice(0)
    .forEach(dir => fs.rmSync(dir, { recursive: true, force: true }));
});

test.each([
  ['a template literal', TEMPLATE_SELECTOR],
  ['a DOM query', QUERY_SELECTOR],
])('flags a data-test selector in %s of app code', (_, source) => {
  const { status, stderr } = checkFile(os.tmpdir(), 'Widget.ts', source);

  expect(stderr).toContain('data-test attribute selector detected');
  expect(status).toBe(1);
});

test.each(['playwright', 'spec'])(
  'allows data-test selectors in test-support code under %s/',
  dir => {
    const { status, stderr } = checkFile(
      path.join(FRONTEND_ROOT, dir),
      'HomePage.ts',
      TEMPLATE_SELECTOR + QUERY_SELECTOR.replace('find', 'findOne'),
    );

    expect(stderr).toBe('');
    expect(status).toBe(0);
  },
);

test('allows data-test selectors in *.testHelpers files', () => {
  const { status, stderr } = checkFile(
    os.tmpdir(),
    'Widget.testHelpers.tsx',
    TEMPLATE_SELECTOR,
  );

  expect(stderr).toBe('');
  expect(status).toBe(0);
});

test('only skips playwright/ and spec/ at the frontend root', () => {
  const { status, stderr } = checkFile(
    os.tmpdir(),
    'playwright/HomePage.ts',
    TEMPLATE_SELECTOR,
  );

  expect(stderr).toContain('data-test attribute selector detected');
  expect(status).toBe(1);
});

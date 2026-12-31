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
import { spawnSync } from 'node:child_process';
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';

function runCustomRules(source: string) {
  const directory = mkdtempSync(path.join(tmpdir(), 'custom-rules-'));
  try {
    const file = path.join(directory, 'Example.tsx');
    writeFileSync(file, source);
    const result = spawnSync(
      process.execPath,
      [path.resolve(__dirname, '../../scripts/check-custom-rules.js'), file],
      { encoding: 'utf8' },
    );
    return { status: result.status, output: result.stdout + result.stderr };
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
}

test.each([
  ['a direct argument', "t('%s Error', name || t('DB engine'));"],
  ['a callback', "t('Uses %s', items.map(() => t('Item')));"],
  ['an object value', "t('Uses %(name)s', { name: t('Item') });"],
  ['a template literal', "t('Uses %s', `${t('Item')}!`);"],
  ['JSX', "tct('Read [link]', { link: <a>{t('Docs')}</a> });"],
])('reports a translation call nested in %s', (_, source) => {
  const { status, output } = runCustomRules(`\n${source}\n`);
  expect(status).toBe(1);
  expect(output).toContain('Example.tsx:2: t() inside the arguments of');
  expect(output).toContain('1 errors, 0 warnings');
});

test('names both functions when tn() is nested in t()', () => {
  const { status, output } = runCustomRules(
    "t('Linked to %s', tn('%s chart', '%s charts', count, count));",
  );
  expect(status).toBe(1);
  expect(output).toContain('tn() inside the arguments of t()');
});

test.each([
  [
    'an inner string assigned first',
    "const engine = name || t('DB engine'); t('%s Error', engine);",
  ],
  ['separate calls in one expression', "format(t('One'), t('Two'));"],
  ['calls in a template literal', "`${t('One')} ${t('Two')}`;"],
  ['a method that is also named t', "t('Uses %s', i18n.t('Item'));"],
])('accepts %s', (_, source) => {
  expect(runCustomRules(source)).toEqual({
    status: 0,
    output: expect.stringContaining('0 errors, 0 warnings'),
  });
});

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
import getCurrentStatement from './getCurrentStatement';

test.each([
  ['postgresql', "SELECT 'it''s; fine'"],
  ['postgresql', 'SELECT "a;b"'],
  ['postgresql', 'SELECT $$a;b$$, $tag$c;d$tag$'],
  ['postgresql', "SELECT E'it\\'s; fine'"],
  ['postgresql', 'SELECT $1, field$name'],
  ['mysql', 'SELECT 1--2'],
  ['postgresql', 'SELECT /* nested /* ; */ ; */ 1'],
  ['postgresql', "SELECT data #>> '{key}' -- ;\nFROM example"],
  ['bigquery', 'SELECT `a;b` # ;\nFROM example'],
  ['bigquery', "SELECT '''a';\nb'''"],
  ['bigquery', 'SELECT "a\\";b"'],
])('%s ignores delimiters inside %s', (backend, statement) => {
  const sql = `SELECT 0;\n${statement}; SELECT 2;`;
  expect(getCurrentStatement(sql, { line: 1, column: 0 }, backend)).toBe(
    `${statement};`,
  );
  const lines = sql.split('\n');
  expect(
    getCurrentStatement(
      sql,
      { line: lines.length - 1, column: lines[lines.length - 1].length - 1 },
      backend,
    ),
  ).toBe(' SELECT 2;');
});

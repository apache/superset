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
import type { editors } from '@apache-superset/core';

function skipQuotedText(
  sql: string,
  start: number,
  quote: string,
  backslash: boolean,
) {
  for (let i = start + quote.length; i < sql.length; i += 1) {
    if (backslash && sql[i] === '\\') {
      i += 1;
    } else if (sql.startsWith(quote, i)) {
      if (quote.length === 1 && sql[i + 1] === quote) {
        i += 1;
      } else {
        return i + quote.length;
      }
    }
  }
  return sql.length;
}

function skipBlockComment(sql: string, start: number, nested: boolean) {
  let depth = 1;
  for (let i = start + 2; i < sql.length; i += 1) {
    if (sql.startsWith('*/', i)) {
      depth -= 1;
      if (!depth) return i + 2;
      i += 1;
    } else if (nested && sql.startsWith('/*', i)) {
      depth += 1;
      i += 1;
    }
  }
  return sql.length;
}

/** The cursor's statement includes its closing semicolon, even with the cursor on it. */
export default function getCurrentStatement(
  sql: string,
  cursor: editors.Position,
  backend?: string,
): string | undefined {
  let offset = 0;
  for (let line = 0; line < cursor.line; line += 1) {
    const newline = sql.indexOf('\n', offset);
    if (newline === -1) return undefined;
    offset = newline + 1;
  }
  offset += cursor.column;

  const postgres = backend === 'postgresql';
  const bigquery = backend === 'bigquery';
  const mysql = backend === 'mysql';
  const dollarTag = /\$(?:[a-z_]\w*)?\$/iy;
  let start = 0;
  let hasSql = false;
  let i = 0;
  while (i < sql.length) {
    const char = sql[i];
    if (char === ';') {
      i += 1;
      if (i > offset) break;
      start = i;
      hasSql = false;
    } else if (
      (sql.startsWith('--', i) && (!mysql || /\s/.test(sql[i + 2]))) ||
      (char === '#' && (bigquery || mysql))
    ) {
      const newline = sql.indexOf('\n', i);
      i = newline === -1 ? sql.length : newline + 1;
    } else if (sql.startsWith('/*', i)) {
      i = skipBlockComment(sql, i, postgres);
    } else if (char === "'" || char === '"' || char === '`') {
      hasSql = true;
      const quote =
        bigquery && sql.startsWith(char.repeat(3), i) ? char.repeat(3) : char;
      const escapedString =
        postgres && char === "'" && /[eE]/.test(sql[i - 1] ?? '');
      i = skipQuotedText(sql, i, quote, bigquery || mysql || escapedString);
    } else if (postgres && char === '$' && !/[\w$]/.test(sql[i - 1] ?? '')) {
      hasSql = true;
      dollarTag.lastIndex = i;
      const tag = dollarTag.exec(sql)?.[0];
      if (tag) {
        const end = sql.indexOf(tag, i + tag.length);
        i = end === -1 ? sql.length : end + tag.length;
      } else {
        i += 1;
      }
    } else {
      if (!/\s/.test(char)) hasSql = true;
      i += 1;
    }
  }
  if (!hasSql) return undefined;
  return sql.slice(start, i).replace(/^(?:[ \t]*\r?\n)+/, '');
}

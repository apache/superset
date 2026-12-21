/*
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
import type { DataRecordValue } from '../query/types/QueryResponse';

/** Label shown for a SQL NULL category value. */
export const NULL_LABEL = '<NULL>';

/**
 * Format a category value for display, showing SQL NULL as `NULL_LABEL`.
 *
 * A non-null value whose text (with any JSON quoting removed) is the NULL
 * label itself is JSON-quoted, so a literal `<NULL>` string never shares a
 * label, legend entry or color with a real SQL NULL. Quoted forms are decoded
 * only to detect that collision; every other value keeps its own spelling.
 * Each level is trimmed because the categorical color scale trims its keys.
 */
export function formatNullableLabel(
  value: DataRecordValue | undefined,
): string {
  if (value == null) {
    return NULL_LABEL;
  }
  const label = String(value);
  let unquoted = label.trim();
  while (unquoted.startsWith('"')) {
    try {
      unquoted = String(JSON.parse(unquoted)).trim();
    } catch {
      break;
    }
  }
  return unquoted === NULL_LABEL ? JSON.stringify(label) : label;
}

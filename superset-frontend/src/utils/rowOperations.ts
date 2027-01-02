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
 * "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS
 * OF ANY KIND, either express or implied.  See the License for the
 * specific language governing permissions and limitations
 * under the License.
 */
type RowSource = {
  capabilities?: { operations?: unknown };
  supports_samples?: boolean;
  supports_drill_to_detail?: boolean;
};

/** A missing list preserves the source's legacy behavior. */
export function allowsDrillToDetail(source?: RowSource | null): boolean {
  const operations = source?.capabilities?.operations;
  return (
    source?.supports_drill_to_detail !== false &&
    (operations === undefined ||
      (Array.isArray(operations) && operations.includes('FILTERED_ROWS')))
  );
}

/** The Samples tab requests filtered detail through the shared samples route. */
export function allowsSamplesTab(source?: RowSource | null): boolean {
  // The planned bounded-sample request will let sample-only sources use this tab.
  const operations = source?.capabilities?.operations;
  return (
    source?.supports_samples !== false &&
    (operations === undefined ||
      (Array.isArray(operations) &&
        operations.includes('ROW_SAMPLE') &&
        allowsDrillToDetail(source)))
  );
}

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
import 'core-js/actual/json/parse';
import 'core-js/actual/json/raw-json';
import { FeatureFlag, isFeatureEnabled, JsonObject } from '@superset-ui/core';
import pretty from 'json-stringify-pretty-compact';

/** Keep unsafe number literals intact when copying JSON without interpreting it. */
export function parsePreservingNumbers(text: string): JsonObject {
  const { rawJSON } = JSON as JSON & { rawJSON: (source: string) => unknown };
  return JSON.parse(
    text,
    (_key, value: unknown, context?: { source?: string }) =>
      context?.source &&
      typeof value === 'number' &&
      Math.abs(value) > Number.MAX_SAFE_INTEGER
        ? rawJSON(context.source)
        : value,
  );
}

/** Only an unchecked policy needs lossless editing. Keep chart IDs and other fields numeric. */
export function parseDashboardMetadata(text: string): JsonObject {
  const metadata = JSON.parse(text);
  if (
    metadata?.auto_refresh_policy != null &&
    !isFeatureEnabled(FeatureFlag.AutoRefreshPolicy) &&
    /\d{16}|[eE]\+?\d{2}/.test(text)
  ) {
    metadata.auto_refresh_policy =
      parsePreservingNumbers(text).auto_refresh_policy;
  }
  return metadata;
}

/** The compact formatter expands long raw number literals as objects. */
export function stringifyDashboardMetadata(metadata: JsonObject): string {
  return metadata.auto_refresh_policy != null &&
    !isFeatureEnabled(FeatureFlag.AutoRefreshPolicy)
    ? JSON.stringify(metadata, null, 2)
    : pretty(metadata);
}

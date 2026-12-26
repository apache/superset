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
import { SupersetClient } from '@superset-ui/core';
import type { VersionMeta } from 'src/features/versionHistory/types';
import type { CanvasVersionSnapshot } from '../types';

const versionsEndpoint = (canvasUuid: string) =>
  `/api/v1/canvas/${encodeURIComponent(canvasUuid)}/versions/`;

export interface CanvasVersionList {
  /** Oldest first. */
  versions: VersionMeta[];
  /**
   * The canvas' live version when the list was read, from the `ETag`.
   * Replayed as `If-Match` on restore; absent with version capture off.
   */
  etag?: string;
}

/** A canvas' saves. Only its editors can read them. */
export async function fetchCanvasVersions(
  canvasUuid: string,
): Promise<CanvasVersionList> {
  const { json, response } = await SupersetClient.get({
    endpoint: versionsEndpoint(canvasUuid),
  });
  return {
    versions: json.result,
    etag: response.headers.get('ETag') ?? undefined,
  };
}

export async function fetchCanvasVersion(
  canvasUuid: string,
  versionUuid: string,
): Promise<CanvasVersionSnapshot> {
  const { json } = await SupersetClient.get({
    endpoint: `${versionsEndpoint(canvasUuid)}${encodeURIComponent(versionUuid)}/`,
  });
  return json.result;
}

export interface RestoreResult {
  revision: number;
  /** Placements left out because their widget is gone or not placeable. */
  skippedPlacements: string[];
}

/**
 * Restores a version. With `etag` the server refuses with 412 when the canvas
 * was saved after the history was read, instead of overwriting that save.
 */
export async function restoreCanvasVersion(
  canvasUuid: string,
  versionUuid: string,
  etag?: string,
): Promise<RestoreResult> {
  const { json } = await SupersetClient.post({
    endpoint: `${versionsEndpoint(canvasUuid)}${encodeURIComponent(versionUuid)}/restore`,
    ...(etag ? { headers: { 'If-Match': etag } } : {}),
  });
  return json.result;
}

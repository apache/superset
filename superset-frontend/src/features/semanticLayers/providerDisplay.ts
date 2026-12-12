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
import { getDatabaseImages } from 'src/views/CRUD/hooks';
import { assetUrl } from 'src/utils/assetUrl';
import { ensureAppRoot } from 'src/utils/navigationUtils';

/** A provider as `GET /api/v1/semantic_layer/types` describes it. */
export interface SemanticLayerType {
  id: string;
  name: string;
  description?: string | null;
  /** Short name the provider declares for compact UI such as picker tiles. */
  short_name?: string | null;
  /** The provider's logo path on this server, relative to the app root. */
  logo_url?: string | null;
}

export const FALLBACK_LOGO_PATH =
  '/static/assets/images/semantic_layers/semantic-layer.svg';

/** Extension types are namespaced, e.g. `extensions.<publisher>.<name>.<id>`. */
export const providerKey = (typeId: string) =>
  typeId.split('.').pop() || typeId;

/** The name tiles, headers and the default display name use. */
export const providerLabel = (type: SemanticLayerType) =>
  type.short_name?.trim() || type.name;

/**
 * A path on this server made only of plain URL characters. Browsers drop tabs
 * and newlines while parsing, so anything outside this set could turn a path
 * into a link to another host.
 */
const LOCAL_PATH = /^\/(?![/\\])[\w\-./?=%]*$/;

/**
 * The logo a tile shows. An operator's `DB_IMAGES` entry for the full provider
 * id wins, then one for the id's last segment, then the logo the provider
 * declares, then a neutral icon. Only paths on this server are used, so a
 * provider can't make the picker load a remote image.
 */
export function providerLogo(type: SemanticLayerType): string {
  const images = getDatabaseImages();
  const override = images?.[type.id] ?? images?.[providerKey(type.id)];
  if (override) return override;
  const logo = type.logo_url;
  if (logo && LOCAL_PATH.test(logo)) return ensureAppRoot(logo);
  return assetUrl(FALLBACK_LOGO_PATH);
}

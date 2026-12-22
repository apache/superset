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
import { isFeatureEnabled, FeatureFlag } from '@superset-ui/core';
import { t } from '@apache-superset/core/translation';
import { findPermission } from 'src/utils/findPermission';
import type { UserRoles } from 'src/types/bootstrapTypes';

const SEMANTIC_LAYERS_FLAG = 'SEMANTIC_LAYERS' as FeatureFlag;

/**
 * When the SEMANTIC_LAYERS feature flag is enabled the UI broadens
 * "dataset" → "datasource" and "database" → "data connection" so
 * that semantic views and semantic layers feel like first-class
 * citizens alongside traditional datasets and database connections.
 */
function sl<T>(legacy: T, semantic: T): T {
  return isFeatureEnabled(SEMANTIC_LAYERS_FLAG) ? semantic : legacy;
}

/**
 * Whether the user may connect semantic layers: the flag is on and they can
 * write semantic layers and read them (the provider list needs `can_read`).
 * The menu and the lists share it, so they agree on who sees "Connect data".
 */
export const canConnectSemanticLayers = (roles?: UserRoles | null) =>
  isFeatureEnabled(SEMANTIC_LAYERS_FLAG) &&
  findPermission('can_write', 'SemanticLayer', roles) &&
  findPermission('can_read', 'SemanticLayer', roles);

// ---------------------------------------------------------------------------
// "dataset" family
// ---------------------------------------------------------------------------

/** Capitalized singular: "Dataset" / "Datasource" */
export const datasetLabel = () => sl(t('Dataset'), t('Datasource'));

/** Lower-case singular: "dataset" / "datasource" */
export const datasetLabelLower = () => sl(t('dataset'), t('datasource'));

/** Capitalized plural: "Datasets" / "Datasources" */
export const datasetsLabel = () => sl(t('Datasets'), t('Datasources'));

/** Lower-case plural: "datasets" / "datasources" */
export const datasetsLabelLower = () => sl(t('datasets'), t('datasources'));

// ---------------------------------------------------------------------------
// "database" family
// ---------------------------------------------------------------------------

/** Capitalized singular: "Database" / "Data connection" */
export const databaseLabel = () => sl(t('Database'), t('Data connection'));

/** Lower-case singular: "database" / "data connection" */
export const databaseLabelLower = () => sl(t('database'), t('data connection'));

/** Capitalized plural: "Databases" / "Data connections" */
export const databasesLabel = () => sl(t('Databases'), t('Data connections'));

/** Lower-case plural: "databases" / "data connections" */
export const databasesLabelLower = () =>
  sl(t('databases'), t('data connections'));

// ---------------------------------------------------------------------------
// Per-datasource parent label
// ---------------------------------------------------------------------------

/**
 * Returns the label for the parent of a datasource: "database" for datasets,
 * "semantic layer" for semantic views. Pass the `kind` field from the
 * combined datasource list response.
 */
export const parentLabelLower = (kind?: string) =>
  kind === 'semantic_view' ? t('semantic layer') : t('database');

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
import { getExtensionsRegistry } from '@superset-ui/core';
import {
  accessTokenField,
  awsSecretAccessKeyField,
  databaseField,
  defaultCatalogField,
  defaultSchemaField,
  displayField,
  forceSSLField,
  hostField,
  httpPath,
  httpPathField,
  passwordField,
  portField,
  queryField,
  projectIdfield,
  usernameField,
} from './CommonParameters';
import { EmbeddedCredentialsField } from './EmbeddedCredentialsField';
import { OAuth2ClientField } from './OAuth2ClientField';
import { validatedInputField } from './ValidatedInputField';
import { EncryptedField } from './EncryptedField';
import { TableCatalog } from './TableCatalog';
import { DRUID_ENGINE, DRUID_FORM_FIELD_MAP } from './DruidParameters';
import { MSSQL_ENGINE, MSSQL_FORM_FIELD_MAP } from './MssqlParameters';
import { TRINO_ENGINE, TRINO_FORM_FIELD_MAP } from './TrinoParameters';
import SSHTunnelSwitch from '../SSHTunnelSwitch';

// Credentials first, then connection details and options. The display name
// follows these fields, then the SSH switch sits above its tunnel fields.
export const FormFieldOrder = [
  'username',
  'password',
  'access_token',
  'credentials_info',
  'service_account_info',
  'host',
  'port',
  // The account identifies the server, so it precedes the database.
  'account',
  'database',
  'materializedb_cluster',
  'default_catalog',
  'default_schema',
  'http_path',
  'http_path_field',
  'project_id',
  'catalog',
  'warehouse',
  'role',
  'aws_access_key_id',
  'aws_secret_access_key',
  'region_name',
  's3_staging_dir',
  'schema_name',
  'work_group',
  'query',
  'encryption',
  'oauth2_client_info',
  'embedded_credentials',
  'database_name',
  // The SSH tunnel fields render right after the form, so the switch is last.
  'ssh',
];

const extensionsRegistry = getExtensionsRegistry();

const SSHTunnelSwitchComponent =
  extensionsRegistry.get('ssh_tunnel.form.switch') ?? SSHTunnelSwitch;

export const FORM_FIELD_MAP = {
  host: hostField,
  http_path: httpPath,
  http_path_field: httpPathField,
  port: portField,
  database: databaseField,
  default_catalog: defaultCatalogField,
  default_schema: defaultSchemaField,
  username: usernameField,
  password: passwordField,
  oauth2_client_info: OAuth2ClientField,
  embedded_credentials: EmbeddedCredentialsField,
  access_token: accessTokenField,
  database_name: displayField,
  query: queryField,
  encryption: forceSSLField,
  credentials_info: EncryptedField,
  service_account_info: EncryptedField,
  catalog: TableCatalog,
  warehouse: validatedInputField,
  role: validatedInputField,
  account: validatedInputField,
  materializedb_cluster: validatedInputField,
  aws_access_key_id: validatedInputField,
  aws_secret_access_key: awsSecretAccessKeyField,
  region_name: validatedInputField,
  s3_staging_dir: validatedInputField,
  schema_name: validatedInputField,
  work_group: validatedInputField,
  ssh: SSHTunnelSwitchComponent,
  project_id: projectIdfield,
};

/**
 * Per-engine replacements for entries of ``FORM_FIELD_MAP``, keyed by the
 * engine name. Engines use these when a common field needs engine-specific
 * labels, placeholders or tooltips.
 */
export const ENGINE_FORM_FIELD_OVERRIDES: Record<
  string,
  Partial<typeof FORM_FIELD_MAP>
> = {
  [DRUID_ENGINE]: DRUID_FORM_FIELD_MAP,
  [MSSQL_ENGINE]: MSSQL_FORM_FIELD_MAP,
  [TRINO_ENGINE]: TRINO_FORM_FIELD_MAP,
};

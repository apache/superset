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
import { theme as themeApi } from '@apache-superset/core';
import {
  getCategoricalSchemeRegistry,
  type CategoricalScheme as HostCategoricalScheme,
} from '@superset-ui/core';
import type {
  CategoricalScheme,
  ColorSchemeGroup,
} from '@apache-superset/core/theme';

/**
 * Registry key under which @superset-ui/core aliases the default scheme. It
 * points at a scheme that is also registered under its own id, so it is not a
 * scheme name in its own right and is left out of the extension API.
 */
const DEFAULT_SCHEME_ALIAS = 'SUPERSET_DEFAULT';

/**
 * Copies a registered scheme into a plain contract object, so extensions
 * cannot mutate the host's palettes through the returned value.
 */
const toContractScheme = (
  scheme: HostCategoricalScheme,
  defaultId: string | undefined,
): CategoricalScheme => ({
  id: scheme.id,
  label: scheme.label,
  colors: [...scheme.colors],
  description: scheme.description,
  isDefault: scheme.id === defaultId,
  // Both enums carry the same string values; they are distinct nominal types
  // only because the contract package does not depend on @superset-ui/core.
  group: scheme.group as string | undefined as ColorSchemeGroup | undefined,
});

const getCategoricalSchemeNames: typeof themeApi.getCategoricalSchemeNames =
  () =>
    getCategoricalSchemeRegistry()
      .keys()
      .filter(name => name !== DEFAULT_SCHEME_ALIAS)
      .sort();

const getCategoricalSchemes: typeof themeApi.getCategoricalSchemes = () => {
  const registry = getCategoricalSchemeRegistry();
  // With no key, the registry resolves its default scheme.
  const defaultId = registry.get()?.id;
  return getCategoricalSchemeNames()
    .map(name => registry.get(name, true))
    .filter((scheme): scheme is HostCategoricalScheme => scheme != null)
    .map(scheme => toContractScheme(scheme, defaultId));
};

const getSchemeColors: typeof themeApi.getSchemeColors = schemeName => {
  if (schemeName === DEFAULT_SCHEME_ALIAS) return null;
  // `strict` disables the registry's fallback to the default scheme, so an
  // unknown name yields null rather than the default palette.
  const scheme = getCategoricalSchemeRegistry().get(schemeName, true);
  return scheme ? [...scheme.colors] : null;
};

/**
 * Host implementation of the @apache-superset/core/theme color API.
 * Spreads the contract namespace (types, enum, styling helpers) and supplies
 * the runtime implementations for the declare-only registry bridge functions.
 */
export const theme: typeof themeApi = {
  ...themeApi,
  getCategoricalSchemeNames,
  getCategoricalSchemes,
  getSchemeColors,
};

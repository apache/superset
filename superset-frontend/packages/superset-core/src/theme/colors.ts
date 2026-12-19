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

/**
 * Grouping/tier for a color scheme — controls how it appears in the
 * scheme picker UI (e.g. Featured palettes are shown first).
 *
 * Mirrors @superset-ui/core's ColorSchemeGroup; kept here so
 * palette configs have no dependency on @superset-ui/core.
 */
export enum ColorSchemeGroup {
  Custom = 'custom',
  Featured = 'featured',
  Other = 'other',
}

/** Plain object describing a categorical color scheme. */
export interface CategoricalScheme {
  /** Unique scheme name, as used in a chart's `color_scheme` form data. */
  id: string;
  /** Human-readable name shown in the scheme picker. */
  label?: string;
  /** Ordered list of CSS color strings. */
  colors: string[];
  description?: string;
  /** True for the scheme Superset applies when none is selected. */
  isDefault?: boolean;
  group?: ColorSchemeGroup;
}

/**
 * A sequential / diverging color scheme. The only difference from a
 * categorical scheme is the optional `isDiverging` flag.
 */
export interface SequentialScheme extends CategoricalScheme {
  isDiverging?: boolean;
}

/**
 * Returns the names of all registered categorical color schemes, sorted
 * alphabetically. The host app provides the implementation via
 * window.superset.theme.
 */
export declare function getCategoricalSchemeNames(): string[];

/**
 * Returns all registered categorical color schemes with their metadata,
 * sorted alphabetically by id. The returned objects are copies, so changing
 * them does not affect the host's palettes.
 * The host app provides the implementation via window.superset.theme.
 */
export declare function getCategoricalSchemes(): CategoricalScheme[];

/**
 * Returns a copy of the color array for a named categorical scheme, or null
 * if no scheme with that name is registered.
 * The host app provides the implementation via window.superset.theme.
 */
export declare function getSchemeColors(schemeName: string): string[] | null;

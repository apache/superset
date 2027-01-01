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

type GrainOption =
  | { id: string; kind: 'standard'; label: string; duration: string }
  | { id: string; kind: 'calendar'; label: string; nominal_duration?: string };

interface GrainField {
  grain_options?: GrainOption[] | null;
}

export interface SemanticDimensionSupport extends GrainField {
  grains: string[];
  allows_default_grain: boolean;
  omitted_grain: string;
  ungrained_filter: string;
}

export interface SemanticGrainState {
  datasource?: {
    type?: string;
    time_grain_sqla?: [string, string][];
    columns?: (GrainField & { column_name: string })[];
  } | null;
  controls?: Record<string, { value?: unknown }>;
  form_data?: {
    x_axis?: unknown;
    granularity_sqla?: unknown;
    viz_type?: string;
  };
  compatibility?: {
    status: string;
    dimensionSupport?: Record<string, SemanticDimensionSupport>;
  };
}

// Absence keeps legacy support; malformed data leaves choices unavailable.
const optionIds = (options: GrainField['grain_options']) => {
  if (options == null) return undefined;
  const ids = new Set<string>();
  if (!Array.isArray(options)) return null;
  for (const option of options) {
    if (typeof option?.id !== 'string' || ids.has(option.id)) return null;
    ids.add(option.id);
  }
  return ids;
};

/** Preserve saved selections while support loads; queries still validate support. */
export const semanticGrainProps = (
  state: SemanticGrainState,
): {
  choices: [string, string][] | null;
  clearable?: boolean;
} => {
  const choices = state.datasource?.time_grain_sqla ?? null;
  if (state.datasource?.type !== 'semantic_view')
    return { choices: choices ?? [] };
  const axis =
    state.controls?.x_axis?.value ??
    state.form_data?.x_axis ??
    state.controls?.granularity_sqla?.value ??
    state.form_data?.granularity_sqla;
  const name =
    typeof axis === 'string'
      ? axis
      : axis &&
          typeof axis === 'object' &&
          'sqlExpression' in axis &&
          typeof axis.sqlExpression === 'string'
        ? axis.sqlExpression
        : undefined;
  const support =
    (state.compatibility?.status === 'verified' ||
      state.compatibility?.status === 'unknown') &&
    name
      ? state.compatibility.dimensionSupport?.[name]
      : undefined;
  // Table/Pivot groupings have no single axis. The catalog remains selectable
  // until there is verified support for a specific axis. Never coerce a saved
  // bucket to null (an explicit native request) while metadata is unavailable.
  if (!name) {
    return { choices, clearable: true };
  }
  const field = state.datasource.columns?.find(
    column => column.column_name === name,
  );
  const singleAxis = !['table', 'pivot_table_v2', 'sunburst_v2'].includes(
    state.form_data?.viz_type ?? '',
  );
  const catalog = singleAxis ? optionIds(field?.grain_options) : undefined;
  const contextual = singleAxis ? optionIds(support?.grain_options) : undefined;
  if (catalog === null || contextual === null) {
    return { choices: null, clearable: false };
  }
  // This control writes time_grain_sqla: keep its choices strictly standard.
  return {
    choices:
      choices?.filter(
        ([grain]) =>
          (!catalog || catalog.has(grain)) &&
          (!contextual || contextual.has(grain)) &&
          (!support || support.grains.includes(grain)),
      ) ?? null,
    // Clearing omits the grain, which the provider resolves by omitted_grain.
    // Only 'native' makes an empty control mean the raw value; 'reject' would
    // refuse the query and a grain would bucket under an empty control.
    clearable: !support || support.omitted_grain === 'native',
  };
};

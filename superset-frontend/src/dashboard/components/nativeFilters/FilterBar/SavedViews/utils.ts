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
import { t } from '@apache-superset/core/translation';
import {
  ensureIsArray,
  isNativeFilter,
  type DataMask,
  type DataMaskStateWithId,
  type DataMaskWithId,
  type Filter,
  type Filters,
} from '@superset-ui/core';
import { areObjectsEqual } from 'src/reduxUtils';
import { getInitialDataMask } from 'src/dataMask/reducer';
import { extractLabel } from '../../selectors';
import type { SavedView } from './types';

const NO_TIME_RANGE = 'No filter';
const SUMMARY_SEPARATOR = ' · ';

export const getNativeFilters = (filters: Filters): Filter[] =>
  Object.values(filters).filter(isNativeFilter) as Filter[];

/** The data mask keys a saved view keeps for a native filter. */
const pickMask = (mask: DataMask): DataMask => ({
  extraFormData: mask.extraFormData ?? {},
  filterState: mask.filterState ?? {},
  ownState: mask.ownState ?? {},
});

/** The applied selections of the dashboard's native filters, to save in a view. */
export const getNativeFilterSelections = (
  filters: Filters,
  dataMask: DataMaskStateWithId,
): Record<string, DataMask> =>
  Object.fromEntries(
    getNativeFilters(filters)
      .filter(filter => dataMask[filter.id])
      .map(filter => [filter.id, pickMask(dataMask[filter.id])]),
  );

/**
 * The full data mask of every native filter once a view is applied: the
 * view's selection where it has one, the dashboard default otherwise. An
 * empty `selections` gives the dashboard default.
 */
export const getDataMaskForView = (
  filters: Filters,
  selections: Record<string, DataMask>,
): Record<string, DataMaskWithId> =>
  Object.fromEntries(
    getNativeFilters(filters).map(filter => [
      filter.id,
      {
        ...(getInitialDataMask(filter.id) as DataMaskWithId),
        ...(selections[filter.id] ?? filter.defaultDataMask),
        id: filter.id,
      },
    ]),
  );

const normalizeValue = (value: unknown): string | null => {
  if (value === undefined || value === null || value === NO_TIME_RANGE) {
    return null;
  }
  if (Array.isArray(value)) {
    if (value.every(item => item === null || item === undefined)) return null;
    return JSON.stringify(value);
  }
  return JSON.stringify(value);
};

/**
 * Whether the applied native filter values differ from a view's selections,
 * or from the dashboard default when `selections` is null. Filters that pick
 * their first value on their own are not counted against an empty default.
 */
export const hasChangesFromView = (
  filters: Filters,
  dataMask: DataMaskStateWithId,
  selections: Record<string, DataMask> | null,
): boolean =>
  getNativeFilters(filters).some(filter => {
    const baseline = selections?.[filter.id] ?? filter.defaultDataMask;
    const expected = normalizeValue(baseline?.filterState?.value);
    const actual = normalizeValue(dataMask[filter.id]?.filterState?.value);
    if (
      expected === null &&
      actual !== null &&
      filter.controlValues?.defaultToFirstItem &&
      !selections?.[filter.id]
    ) {
      return false;
    }
    return (
      expected !== actual ||
      !areObjectsEqual(
        baseline?.extraFormData ?? {},
        dataMask[filter.id]?.extraFormData ?? {},
        { ignoreUndefined: true },
      )
    );
  });

const describeValue = (mask?: DataMask): string | null => {
  const label = extractLabel(mask?.filterState);
  if (label === null || label === NO_TIME_RANGE) return null;
  return label;
};

/**
 * A short description of the selections, such as "Region: EMEA · Quarter: Q4".
 * Filters without a value are left out. Filters are named after the
 * dashboard's current filters, falling back to the names kept in the view.
 */
export const summarizeSelections = (
  selections: Record<string, DataMask>,
  filters: Filters,
  filterNames: Record<string, string> = {},
): string => {
  // The dashboard's filter order first, then filters it no longer has.
  const order = Object.keys(filters);
  const rank = (filterId: string) => {
    const index = order.indexOf(filterId);
    return index === -1 ? order.length : index;
  };
  const entries = Object.entries(selections).sort(
    ([a], [b]) => rank(a) - rank(b),
  );
  const parts = entries.flatMap(([filterId, mask]) => {
    const value = describeValue(mask);
    if (value === null) return [];
    const name = filters[filterId]?.name ?? filterNames[filterId] ?? filterId;
    return [`${name}: ${value}`];
  });
  return parts.length
    ? parts.join(SUMMARY_SEPARATOR)
    : t('No filters selected');
};

export const formatSkippedValues = (values: unknown[]): string =>
  ensureIsArray(values)
    .map(value => `“${String(value)}”`)
    .join(', ');

// The characters Python's str.strip() removes, which is str.isspace(). JS
// trim() differs: it also strips U+FEFF, and misses U+001C-U+001F and U+0085.
const PYTHON_WHITESPACE =
  '\\t-\\r\\x1c-\\x20\\x85\\xa0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000';
const PYTHON_TRIM = new RegExp(
  `^[${PYTHON_WHITESPACE}]+|[${PYTHON_WHITESPACE}]+$`,
  'g',
);

/** Trims a view name the way the server does (Python's str.strip()). */
export const trimName = (name: string): string => name.replace(PYTHON_TRIM, '');

// Approximates Python's str.casefold(), which the server uses for names
// ("Straße" and "STRASSE" are the same name). Locale-insensitive, folding one
// character at a time so context rules (final sigma) never apply. The dotless
// "ı" is kept as is: upper-casing it gives "I", but casefold leaves it alone.
// Lower-casing the capital "ẞ" gives "ß", which casefold turns into "ss".
const foldName = (name: string): string =>
  Array.from(trimName(name))
    .map(char => (char === 'ı' ? char : char.toUpperCase().toLowerCase()))
    .join('')
    .replace(/ß/g, 'ss');

export const isNameTaken = (
  views: SavedView[],
  name: string,
  exceptViewId?: string,
): boolean => {
  const normalized = foldName(name);
  return views.some(
    view => view.id !== exceptViewId && foldName(view.name) === normalized,
  );
};

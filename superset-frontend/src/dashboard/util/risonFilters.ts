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

import {
  QueryObjectFilterClause,
  PartialFilters,
  DataMaskStateWithId,
} from '@superset-ui/core';
import { isEqual } from 'lodash-es';
import rison from 'rison';
import { navigateWithState, stripAppRoot } from 'src/utils/navigationUtils';
import { isEmptyFilterValue } from 'src/dataMask/utils';
import { getRangeExtraFormData } from 'src/filters/utils';
import { SingleValueType } from 'src/filters/components/Range/SingleValueType';
import { SelectFilterOperatorType } from 'src/filters/components/Select/types';

/**
 * Synthetic dataMask key for URL Rison filters that don't match any native
 * filter on the dashboard. Because no entry in `nativeFilters` claims this id,
 * `getAllActiveFilters` falls through to `allSliceIds`, so the attached
 * `extraFormData.filters` apply to every chart on the dashboard.
 */
export const RISON_UNMATCHED_DATAMASK_ID = '__rison_unmatched__';

/** Keys of a Rison filter object that combine conditions instead of naming a column. */
const RISON_KEYWORDS = new Set(['OR', 'NOT', 'AND']);

export interface RisonFilter {
  subject: string;
  operator: string;
  comparator: string | number | boolean | (string | number)[];
}

export interface IntelligentRisonInjectionResult {
  updatedDataMask: DataMaskStateWithId;
  unmatchedFilters: RisonFilter[];
  /**
   * Whether any filter matched a native filter, either injected into it or
   * routed to URL Filters under its column name. Either way the URL no longer
   * reads the way the filters are applied, so the caller should rewrite it.
   */
  matchedNativeFilter: boolean;
}

/** Rison operator keys, mapped to the operator of the filter they produce. */
const RISON_OPERATORS: Record<string, string> = {
  gt: '>',
  gte: '>=',
  lt: '<',
  lte: '<=',
  between: 'BETWEEN',
  like: 'LIKE',
};

/**
 * Parse one column's condition into filters. An operator object gives one
 * filter per key, so `(gte:2020,lte:2024)` keeps both bounds. Returns null
 * when the condition can't be applied: an empty operator object, a key that
 * isn't an operator, or a between that isn't a two-value list.
 */
function parseFilterCondition(
  key: string,
  value: unknown,
): RisonFilter[] | null {
  // Handle comparison operators: (gt:100), (between:!(1,10))
  if (typeof value === 'object' && value !== null && !Array.isArray(value)) {
    const entries = Object.entries(value as Record<string, unknown>);
    if (entries.length === 0) {
      return null;
    }
    const filters: RisonFilter[] = [];
    for (const [risonOperator, operatorValue] of entries) {
      const operator = Object.hasOwn(RISON_OPERATORS, risonOperator)
        ? RISON_OPERATORS[risonOperator]
        : undefined;
      if (
        !operator ||
        (operator === 'BETWEEN' &&
          !(Array.isArray(operatorValue) && operatorValue.length === 2))
      ) {
        return null;
      }
      filters.push({
        subject: key,
        operator,
        comparator: operatorValue as RisonFilter['comparator'],
      });
    }
    return filters;
  }

  // Handle IN operator: !(value1,value2)
  if (Array.isArray(value)) {
    return [
      {
        subject: key,
        operator: 'IN',
        comparator: value as (string | number)[],
      },
    ];
  }

  // Handle simple equality
  return [
    {
      subject: key,
      operator: '==',
      comparator: value as string | number | boolean,
    },
  ];
}

/**
 * The operator that keeps exactly the rows the given operator drops. BETWEEN
 * has no entry: its negation is a disjunction, which the AND-ed filter list
 * cannot express.
 */
const NEGATED_OPERATORS: Record<string, string> = {
  '==': '!=',
  IN: 'NOT IN',
  '>': '<=',
  '>=': '<',
  '<': '>=',
  '<=': '>',
  LIKE: 'NOT LIKE',
};

/**
 * Whether a parsed comparator is a plain value or a list of plain values. A
 * nested object such as `!((ilike:x))` or `(gt:(a:1))` is neither, and no
 * filter can apply it.
 */
function hasPlainComparator(filter: RisonFilter): boolean {
  const values: unknown[] = Array.isArray(filter.comparator)
    ? filter.comparator
    : [filter.comparator];
  return values.every(value => value === null || typeof value !== 'object');
}

/**
 * Parse the conditions under NOT, negating each one.
 */
function parseNotConditions(notValue: Record<string, unknown>): RisonFilter[] {
  const filters: RisonFilter[] = [];
  Object.entries(notValue).forEach(([key, value]) => {
    // Negating two conditions on a column gives their disjunction, which the
    // AND-ed filter list cannot express, so only a single condition is kept.
    const parsed = RISON_KEYWORDS.has(key)
      ? null
      : parseFilterCondition(key, value);
    const filter = parsed?.length === 1 ? parsed[0] : null;
    const negated =
      filter &&
      hasPlainComparator(filter) &&
      NEGATED_OPERATORS[filter.operator];
    if (filter && negated) {
      filters.push({ ...filter, operator: negated });
    } else {
      console.warn('Ignoring unsupported Rison NOT condition:', key);
    }
  });
  return filters;
}

/**
 * Parse the branches of an OR into a single filter.
 *
 * Filters are AND-ed when applied, so an OR can only be kept when it reduces
 * to one clause: equality or IN branches on the same column, which become one
 * IN. Any other OR is dropped rather than applied as an AND.
 */
function parseOrConditions(branches: unknown[]): RisonFilter | null {
  const parsed = branches.map(branch => {
    if (
      typeof branch !== 'object' ||
      branch === null ||
      Array.isArray(branch)
    ) {
      return null;
    }
    const entries = Object.entries(branch);
    if (entries.length !== 1 || RISON_KEYWORDS.has(entries[0][0])) {
      return null;
    }
    const filters = parseFilterCondition(entries[0][0], entries[0][1]);
    const filter = filters?.length === 1 ? filters[0] : null;
    return filter &&
      (filter.operator === '==' || filter.operator === 'IN') &&
      hasPlainComparator(filter)
      ? filter
      : null;
  });

  if (parsed.length === 0) {
    return null;
  }
  const subject = parsed[0]?.subject;
  if (parsed.some(filter => !filter || filter.subject !== subject)) {
    console.warn('Ignoring unsupported Rison OR condition');
    return null;
  }

  const values = (parsed as RisonFilter[]).flatMap(filter =>
    Array.isArray(filter.comparator) ? filter.comparator : [filter.comparator],
  );
  return {
    subject: subject as string,
    operator: 'IN',
    comparator: [...new Set(values)] as (string | number)[],
  };
}

/**
 * Parse one decoded Rison object into filters. `AND:!(...)` holds further
 * objects in the same format, AND-ed with the rest; the encoder writes a
 * second clause on a column there, since an object holds one entry per key.
 */
function parseRisonObject(parsedObj: Record<string, unknown>): RisonFilter[] {
  const filters: RisonFilter[] = [];

  // Handle OR operator: OR:!(condition1,condition2). Like NOT, it falls
  // through so regular keys at the same level are still picked up below.
  if (parsedObj.OR && Array.isArray(parsedObj.OR)) {
    const orFilter = parseOrConditions(parsedObj.OR);
    if (orFilter) {
      filters.push(orFilter);
    }
  }

  // Handle NOT operator: NOT:(condition). Falls through so regular keys at the
  // same level are still picked up below (supports mixed payloads like
  // `(country:USA,NOT:(status:archived))`).
  if (parsedObj.NOT && typeof parsedObj.NOT === 'object') {
    filters.push(
      ...parseNotConditions(parsedObj.NOT as Record<string, unknown>),
    );
  }

  // Handle regular filters, dropping a condition that can't be applied, such
  // as `(name:(ilike:x))` or `(name:())`, like NOT and OR do, so the other
  // filters still apply.
  Object.entries(parsedObj).forEach(([key, value]) => {
    if (!RISON_KEYWORDS.has(key)) {
      const parsed = parseFilterCondition(key, value);
      if (parsed && parsed.every(hasPlainComparator)) {
        filters.push(...parsed);
      } else {
        console.warn('Ignoring unsupported Rison condition:', key);
      }
    }
  });

  // Handle AND operator: AND:!((condition),(condition)).
  if (Array.isArray(parsedObj.AND)) {
    parsedObj.AND.forEach(branch => {
      if (
        typeof branch === 'object' &&
        branch !== null &&
        !Array.isArray(branch)
      ) {
        filters.push(...parseRisonObject(branch as Record<string, unknown>));
      } else {
        console.warn('Ignoring unsupported Rison AND condition');
      }
    });
  } else if (Object.hasOwn(parsedObj, 'AND')) {
    console.warn('Ignoring unsupported Rison AND condition');
  }

  return filters;
}

/**
 * Parse Rison filter syntax from URL parameter.
 * Supports formats like: (country:USA,year:2024)
 */
export function parseRisonFilters(risonString: string): RisonFilter[] {
  try {
    const parsed = rison.decode(risonString);

    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      return [];
    }

    // An empty list selects nothing to filter on, and the backend rejects it.
    return parseRisonObject(parsed as Record<string, unknown>).filter(
      ({ comparator }) => !Array.isArray(comparator) || comparator.length > 0,
    );
  } catch (error) {
    console.warn('Failed to parse Rison filters:', error);
    return [];
  }
}

/**
 * Convert Rison filters to Superset adhoc filter format
 */
export function risonToAdhocFilters(
  risonFilters: RisonFilter[],
): QueryObjectFilterClause[] {
  return risonFilters.map(
    filter =>
      ({
        expressionType: 'SIMPLE' as const,
        clause: 'WHERE' as const,
        subject: filter.subject,
        operator: filter.operator,
        comparator: filter.comparator,
      }) as unknown as QueryObjectFilterClause,
  );
}

/**
 * Prettify Rison filter URL by replacing encoded characters.
 * Uses browser history API to update URL without page reload.
 */
export function prettifyRisonFilterUrl(): void {
  try {
    const currentUrl = window.location.href;

    if (!currentUrl.includes('&f=') && !currentUrl.includes('?f=')) {
      return;
    }

    const urlMatch = currentUrl.match(/([?&])f=([^&]*)/);
    if (!urlMatch) {
      return;
    }

    const [, separator] = urlMatch;
    let [, , risonValue] = urlMatch;

    if (!risonValue.includes('%') && !risonValue.includes('+')) {
      return;
    }

    let previousValue = '';
    let decodeAttempts = 0;
    while (risonValue !== previousValue && decodeAttempts < 5) {
      previousValue = risonValue;
      try {
        if (risonValue.includes('%')) {
          risonValue = decodeURIComponent(risonValue);
        }
      } catch {
        break;
      }
      decodeAttempts += 1;
    }

    risonValue = risonValue.replace(/\+/g, ' ');

    const matchIndex = urlMatch.index ?? 0;
    const beforeRison = currentUrl.substring(0, matchIndex);
    const afterRison = currentUrl.substring(matchIndex + urlMatch[0].length);
    const prettifiedUrl = `${beforeRison}${separator}f=${risonValue}${afterRison}`;

    if (prettifiedUrl !== currentUrl) {
      // Route through navigateWithState so the navigationUtils guards
      // (`assertSafeNavigationUrl` scheme/userinfo barriers + the
      // CodeQL-recognised inline sanitisers) apply at the
      // `window.history.replaceState` sink. The URL constructor inside
      // `navigateWithState` is conservative about re-encoding: sub-delims
      // like `(`, `)`, `:`, `!` (the meaningful Rison glyphs) survive,
      // so the prettification's visual win is preserved for every
      // character the prettifier actually targets.
      navigateWithState(prettifiedUrl, window.history.state ?? {}, {
        replace: true,
      });
    }
  } catch (error) {
    console.warn('Failed to prettify Rison URL:', error);
  }
}

/**
 * Get Rison filter parameter from URL
 */
export function getRisonFilterParam(): string | null {
  const params = new URLSearchParams(window.location.search);
  return params.get('f');
}

/**
 * Convert an array of RisonFilter back to Rison string format. An object holds
 * one entry per column (and one per column under `NOT`), so a clause whose slot
 * is taken goes into an `AND:!(...)` branch instead of overwriting the first. A
 * clause that repeats an earlier one is written once.
 *
 * Every distinct clause reads back from the result, except on a column called
 * `AND`, `OR` or `NOT`: the parser reads those names as keywords.
 */
export function risonFiltersToString(filters: RisonFilter[]): string {
  if (filters.length === 0) {
    return '';
  }

  type RisonValue =
    | string
    | number
    | boolean
    | (string | number)[]
    | Record<string, unknown>;
  interface RisonLayer {
    positive: Record<string, RisonValue>;
    negative: Record<string, RisonValue>;
  }

  const operatorMap: Record<string, string> = {
    '>': 'gt',
    '>=': 'gte',
    '<': 'lt',
    '<=': 'lte',
    BETWEEN: 'between',
    LIKE: 'like',
    ILIKE: 'ilike',
  };
  const encodeValue = (filter: RisonFilter, op: string): RisonValue =>
    op === '==' || (op === 'IN' && Array.isArray(filter.comparator))
      ? filter.comparator
      : { [operatorMap[op] || op]: filter.comparator };

  // Operators that parseRisonFilters only produces under NOT, mapped to the
  // operator written inside NOT:(...) so the filter reads back the same.
  const notOperators: Record<string, string> = {
    '!=': '==',
    'NOT IN': 'IN',
    'NOT LIKE': 'LIKE',
  };

  // The first layer is the top-level object; the rest become AND branches.
  const layers: RisonLayer[] = [];
  const seen = new Set<string>();
  filters.forEach(filter => {
    const identity = `${filter.subject}|${filter.operator}|${JSON.stringify(
      filter.comparator,
    )}`;
    if (seen.has(identity)) {
      return;
    }
    seen.add(identity);

    const positiveOp = notOperators[filter.operator];
    const side = positiveOp ? 'negative' : 'positive';
    let layer = layers.find(
      candidate => !Object.hasOwn(candidate[side], filter.subject),
    );
    if (!layer) {
      layer = { positive: {}, negative: {} };
      layers.push(layer);
    }
    layer[side][filter.subject] = encodeValue(
      filter,
      positiveOp ?? filter.operator,
    );
  });

  const toObject = ({ positive, negative }: RisonLayer) => {
    const object: Record<string, RisonValue | RisonValue[]> = { ...positive };
    if (Object.keys(negative).length > 0) {
      object.NOT = negative;
    }
    return object;
  };
  const [topLevel, ...rest] = layers;
  const risonObject = toObject(topLevel);
  if (rest.length > 0) {
    risonObject.AND = rest.map(toObject);
  }

  try {
    return rison.encode(risonObject);
  } catch (error) {
    console.warn('Failed to encode Rison filters:', error);
    return '';
  }
}

interface ReplaceHistory {
  replace(location: { pathname: string; search: string; hash: string }): void;
}

/**
 * Update the URL to remove successfully matched filters, keeping only unmatched ones.
 * When a react-router history is supplied, the update goes through it so that
 * components reading from `history.location` (e.g. `publishDataMask` in the
 * filter bar) see the new search string. Otherwise falls back to a raw
 * `window.history.replaceState`.
 */
export function updateUrlWithUnmatchedFilters(
  unmatchedFilters: RisonFilter[],
  history?: ReplaceHistory,
): void {
  try {
    const currentUrl = new URL(window.location.href);

    if (unmatchedFilters.length === 0) {
      currentUrl.searchParams.delete('f');
    } else {
      const newRisonString = risonFiltersToString(unmatchedFilters);
      if (newRisonString) {
        currentUrl.searchParams.set('f', newRisonString);
      } else {
        currentUrl.searchParams.delete('f');
      }
    }

    // Always keep window.history in sync so callers that read
    // `window.location.search` (e.g. `getRisonFilterParam`) see the update.
    // With a real `BrowserRouter`, `history.replace` would do this too — but
    // under a `createMemoryHistory` (used in tests, or in some embedded
    // contexts) it does not, and we'd leak the stale URL into the next
    // `getRisonFilterParam()` call. Routed through navigateWithState so the
    // navigationUtils scheme/userinfo barriers gate the sink.
    navigateWithState(currentUrl.toString(), window.history.state ?? {}, {
      replace: true,
    });
    if (history) {
      // The router has `basename={applicationRoot()}` and adds the root back,
      // so it gets the path without it. The hash carries tab and chart deep
      // links, which hydration reads after this rewrite.
      history.replace({
        pathname: stripAppRoot(currentUrl.pathname),
        search: currentUrl.search,
        hash: currentUrl.hash,
      });
    }
  } catch (error) {
    console.warn('Failed to update URL with unmatched filters:', error);
  }
}

/**
 * Find a native filter that matches a Rison filter by column name.
 * Uses case-insensitive, trimmed comparison to handle column names with spaces.
 * A filter can target several columns, so the result carries the name of the
 * one that matched, in the native filter's spelling, and whether it is the
 * first target (the only one the filter controls can show). A first-target
 * match on any filter wins over a later-target match on another.
 */
function findMatchingNativeFilter(
  risonFilter: RisonFilter,
  nativeFilters: PartialFilters,
): { filterId: string; columnName: string; isFirstTarget: boolean } | null {
  const normalizedSubject = risonFilter.subject.trim().toLowerCase();
  let laterTargetMatch: ReturnType<typeof findMatchingNativeFilter> = null;

  for (const [filterId, nativeFilter] of Object.entries(nativeFilters)) {
    if (!nativeFilter?.targets) continue;

    for (const [index, target] of nativeFilter.targets.entries()) {
      if (typeof target === 'object' && target && 'column' in target) {
        const columnName = target.column?.name;
        if (columnName?.trim().toLowerCase() === normalizedSubject) {
          if (index === 0) {
            return { filterId, columnName, isFirstTarget: true };
          }
          laterTargetMatch ??= { filterId, columnName, isFirstTarget: false };
        }
      }
    }
  }

  return laterTargetMatch;
}

/**
 * Build extraFormData filters for a given rison filter and column name
 */
function buildExtraFormDataFilters(
  risonFilter: RisonFilter,
  columnName: string,
): QueryObjectFilterClause[] {
  const { operator, comparator } = risonFilter;

  if (operator === 'IN' || (operator === '==' && Array.isArray(comparator))) {
    return [
      {
        col: columnName,
        op: 'IN',
        val: Array.isArray(comparator) ? comparator : [comparator],
      },
    ];
  }

  if (operator === '==' && !Array.isArray(comparator)) {
    return [{ col: columnName, op: 'IN', val: [comparator] }];
  }

  if (
    operator === 'BETWEEN' &&
    Array.isArray(comparator) &&
    comparator.length === 2
  ) {
    return [
      { col: columnName, op: '>=', val: comparator[0] },
      { col: columnName, op: '<=', val: comparator[1] },
    ];
  }

  return [
    {
      col: columnName,
      op: operator,
      val: comparator,
    } as QueryObjectFilterClause,
  ];
}

/**
 * Convert a list of Rison filters into the `{col, op, val}` clauses expected
 * by `dataMask[id].extraFormData.filters`. Each filter uses its own subject
 * as the column name.
 */
export function risonFiltersToExtraFormDataFilters(
  filters: RisonFilter[],
): QueryObjectFilterClause[] {
  return filters.flatMap(filter =>
    buildExtraFormDataFilters(filter, filter.subject),
  );
}

interface MatchableNativeFilter {
  id: string;
  filterType?: string;
  controlValues?: {
    enableEmptyFilter?: boolean;
    enableSingleValue?: SingleValueType | null;
    inverseSelection?: boolean;
    multiSelect?: boolean;
    operatorType?: SelectFilterOperatorType | null;
  };
  targets?: { column?: { name?: string } }[];
}

/**
 * The operator a range filter shows in each single-value mode. Without one
 * (a min/max range) it shows BETWEEN, >=, <= and ==.
 */
const SINGLE_VALUE_RANGE_OPERATORS: Record<SingleValueType, string> = {
  [SingleValueType.Minimum]: '>=',
  [SingleValueType.Exact]: '==',
  [SingleValueType.Maximum]: '<=',
};

/**
 * The `[min, max]` value RangeFilterPlugin shows for a Rison filter, with
 * `null` for an open end, or null when the filter cannot show it: strict
 * bounds, LIKE, negations, non-numeric values, or an operator other than the
 * one its single-value mode shows.
 */
function toRangeValue(
  risonFilter: RisonFilter,
  enableSingleValue?: SingleValueType | null,
): [number | null, number | null] | null {
  const { operator, comparator } = risonFilter;
  if (
    enableSingleValue !== undefined &&
    enableSingleValue !== null &&
    SINGLE_VALUE_RANGE_OPERATORS[enableSingleValue] !== operator
  ) {
    return null;
  }

  let bounds: unknown[] = [];
  if (operator === 'BETWEEN') {
    bounds = Array.isArray(comparator) ? comparator : [];
  } else if (!Array.isArray(comparator)) {
    const boundsByOperator: Record<string, unknown[]> = {
      '>=': [comparator, null],
      '<=': [null, comparator],
      '==': [comparator, comparator],
    };
    bounds = boundsByOperator[operator] ?? [];
  }

  const isBound = (bound: unknown) =>
    bound === null || (typeof bound === 'number' && Number.isFinite(bound));
  if (
    bounds.length !== 2 ||
    !bounds.every(isBound) ||
    bounds.every(bound => bound === null) ||
    // The plugin applies a pre-set value without its min > max check.
    (bounds[0] !== null &&
      bounds[1] !== null &&
      (bounds[0] as number) > (bounds[1] as number))
  ) {
    return null;
  }
  return bounds as [number | null, number | null];
}

/**
 * Whether a select filter shows a Rison filter as written: a value or list of
 * values on a plain (not inverted, exact-match) select. Anything else would be
 * shown as an IN, and the next Apply would replace the URL's operator with it.
 */
function isSelectValue(
  risonFilter: RisonFilter,
  controlValues: MatchableNativeFilter['controlValues'] = {},
): boolean {
  const { operator, comparator } = risonFilter;
  const { inverseSelection, multiSelect, operatorType } = controlValues;
  if (
    (operator !== '==' && operator !== 'IN') ||
    inverseSelection ||
    (operatorType && operatorType !== SelectFilterOperatorType.Exact)
  ) {
    return false;
  }
  return (
    multiSelect !== false ||
    !Array.isArray(comparator) ||
    comparator.length <= 1
  );
}

/**
 * Build a complete DataMask entry for a rison filter matched to a native
 * filter, setting both filterState.value and extraFormData so the filter
 * auto-applies. Returns null when the native filter cannot show the Rison
 * filter as written, so the caller applies it as an unmatched (URL) filter.
 */
function buildDataMaskForFilter(
  risonFilter: RisonFilter,
  nativeFilter: MatchableNativeFilter,
  columnName: string,
) {
  const { comparator } = risonFilter;
  let value: unknown;
  let extraFormData: { filters?: QueryObjectFilterClause[] };

  switch (nativeFilter.filterType) {
    case 'filter_select':
      if (!isSelectValue(risonFilter, nativeFilter.controlValues)) {
        return null;
      }
      value = Array.isArray(comparator) ? comparator : [comparator];
      extraFormData = {
        filters: buildExtraFormDataFilters(risonFilter, columnName),
      };
      break;

    case 'filter_range': {
      const range = toRangeValue(
        risonFilter,
        nativeFilter.controlValues?.enableSingleValue,
      );
      if (!range) {
        return null;
      }
      value = range;
      // The same clauses RangeFilterPlugin emits for this value.
      extraFormData = getRangeExtraFormData(columnName, ...range);
      break;
    }

    case 'filter_time_range':
    case 'filter_timecolumn':
      value = comparator;
      extraFormData = {
        filters: buildExtraFormDataFilters(risonFilter, columnName),
      };
      break;

    default:
      value = Array.isArray(comparator) ? comparator : [comparator];
      extraFormData = {
        filters: buildExtraFormDataFilters(risonFilter, columnName),
      };
  }

  return {
    id: nativeFilter.id,
    filterState: { value },
    extraFormData,
    ownState: {},
  };
}

/**
 * Combine a `>=` and a `<=` clause, in either order, into the BETWEEN that
 * keeps the same rows. Returns null for any other pair: BETWEEN is inclusive,
 * so a strict bound would widen.
 */
function combineInclusiveBounds(
  first: RisonFilter,
  second: RisonFilter,
): RisonFilter | null {
  const lower = [first, second].find(({ operator }) => operator === '>=');
  const upper = [first, second].find(({ operator }) => operator === '<=');
  if (!lower || !upper) {
    return null;
  }
  return {
    subject: first.subject,
    operator: 'BETWEEN',
    comparator: [lower.comparator, upper.comparator] as (string | number)[],
  };
}

/**
 * Intelligently inject Rison filters into native filters where possible,
 * falling back to brute-force injection for unmatched filters. A native filter
 * holds one clause, so further clauses that match it are returned as unmatched.
 * The exception is a range filter, which takes a `>=` and a `<=` as one range.
 */
export function injectRisonFiltersIntelligently(
  risonFilters: RisonFilter[],
  nativeFilters: PartialFilters,
  currentDataMask: DataMaskStateWithId,
): IntelligentRisonInjectionResult {
  const updatedDataMask = { ...currentDataMask };
  const unmatchedFilters: RisonFilter[] = [];
  // The clauses each native filter shows, in the order they were injected.
  const shownClauses = new Map<
    string,
    { filter: RisonFilter; extraFormData: unknown }[]
  >();
  let matchedNativeFilter = false;

  risonFilters.forEach(risonFilter => {
    const match = findMatchingNativeFilter(risonFilter, nativeFilters);

    if (match) {
      const { filterId: matchingFilterId, columnName, isFirstTarget } = match;
      const matchedFilter = nativeFilters[matchingFilterId];
      const filterId = matchedFilter?.id ?? matchingFilterId;
      if (matchedFilter && filterId) {
        matchedNativeFilter = true;
        // The filter controls only know the first target's column and rebuild
        // their clause from it, so a clause on any other target can't be
        // shown in the native filter without moving to the wrong column.
        const buildEntry = (filter: RisonFilter) =>
          buildDataMaskForFilter(
            filter,
            { ...matchedFilter, id: filterId } as MatchableNativeFilter,
            columnName,
          );
        const dataMaskEntry = isFirstTarget ? buildEntry(risonFilter) : null;
        const shown = shownClauses.get(filterId);

        if (dataMaskEntry && shown) {
          const { extraFormData } = dataMaskEntry;
          // A clause that repeats one the filter shows is already applied.
          if (
            shown.some(clause => isEqual(clause.extraFormData, extraFormData))
          ) {
            return;
          }

          const combined =
            matchedFilter.filterType === 'filter_range' && shown.length === 1
              ? combineInclusiveBounds(shown[0].filter, risonFilter)
              : null;
          const combinedEntry = combined && buildEntry(combined);
          if (combined && combinedEntry) {
            updatedDataMask[filterId] = {
              ...updatedDataMask[filterId],
              ...combinedEntry,
            };
            shown.push(
              { filter: risonFilter, extraFormData },
              { filter: combined, extraFormData: combinedEntry.extraFormData },
            );
            return;
          }

          // Overwriting would lose the first clause. Known limit: the
          // rewritten URL holds only the routed clause, so reloading it
          // replaces or clears the first one.
          unmatchedFilters.push({ ...risonFilter, subject: columnName });
          return;
        }

        if (dataMaskEntry) {
          updatedDataMask[filterId] = {
            ...updatedDataMask[filterId],
            ...dataMaskEntry,
          };
          shownClauses.set(filterId, [
            { filter: risonFilter, extraFormData: dataMaskEntry.extraFormData },
          ]);
          return;
        }

        // The native filter can't show this clause, so it goes through URL
        // Filters instead. Clear the native filter so its default isn't
        // AND-ed with the clause (a `country` default of USA plus
        // `NOT:(country:USA)` would return nothing). A required filter keeps
        // its default: it must hold a value, and hydration restores the
        // default whenever the loaded value is empty. A value already in the
        // data mask also stays when the clause is on a later target: it is on
        // another column, and clearing it would drop the viewer's selection on
        // every reload. That value is restored from link state, which can
        // also hold the filter's default when it was saved under a
        // `native_filters_key`.
        const keepsRestoredValue =
          !isFirstTarget &&
          !isEmptyFilterValue(
            updatedDataMask[filterId]?.filterState?.value,
            matchedFilter.filterType,
          );
        if (
          !shownClauses.has(filterId) &&
          !keepsRestoredValue &&
          !(matchedFilter as MatchableNativeFilter).controlValues
            ?.enableEmptyFilter
        ) {
          // A range filter seeds its inputs from `value || defaultValue`, so
          // a null value would show the default again. [null, null] is the
          // range plugin's own empty value.
          const clearedValue =
            matchedFilter.filterType === 'filter_range' ? [null, null] : null;
          updatedDataMask[filterId] = {
            ...updatedDataMask[filterId],
            id: filterId,
            filterState: { value: clearedValue },
            extraFormData: {},
          };
        }
        // Use the native filter's column spelling, which the backend resolves.
        unmatchedFilters.push({ ...risonFilter, subject: columnName });
        return;
      }
    }

    unmatchedFilters.push(risonFilter);
  });

  return {
    updatedDataMask,
    unmatchedFilters,
    matchedNativeFilter,
  };
}

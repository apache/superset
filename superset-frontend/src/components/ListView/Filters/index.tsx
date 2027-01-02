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
  createRef,
  forwardRef,
  useCallback,
  useEffect,
  useImperativeHandle,
  useMemo,
  useState,
  RefObject,
} from 'react';

import { withTheme } from '@apache-superset/core/theme';
import { t } from '@apache-superset/core/translation';

import type {
  ListViewFilterValue as FilterValue,
  ListViewFilters as Filters,
  InternalFilter,
  SelectOption,
} from '../types';
import type { FilterHandler } from './types';
import { hasBound } from '../utils';
import { NO_TIME_RANGE } from '@superset-ui/core';
import SearchFilter from './Search';
import NumericalRangeFilter from './NumericalRange';
import TimeRangeFilter from './TimeRange';
import CompactFilterTrigger from './CompactFilterTrigger';
import CompactSelectPanel from './CompactSelectPanel';
import FilterPopoverContent from './FilterPopoverContent';

// Normalize a select filter value (one option, a list of options, or empty)
// into a list of options.
const toSelectOptions = (value: unknown): SelectOption[] => {
  const list: unknown[] = Array.isArray(value) ? value : value ? [value] : [];
  return list.filter(
    (v): v is SelectOption =>
      !!v && typeof v === 'object' && 'value' in v && v.value != null,
  );
};

interface UIFiltersProps {
  filters: Filters;
  internalFilters: InternalFilter[];
  updateFilterValue: (id: number, value: FilterValue['value']) => void;
}

function UIFilters(
  { filters, internalFilters = [], updateFilterValue }: UIFiltersProps,
  ref: RefObject<{
    clearFilters: () => void;
    clearFilterById: (id: string) => void;
  }>,
) {
  const filterRefs = useMemo(
    () =>
      Array.from({ length: filters.length }, () => createRef<FilterHandler>()),
    [filters.length],
  );

  // Cache display labels for select filters so tooltip works after URL round-trip
  // (URL serialization strips the label, leaving only the value).
  const [tooltipLabels, setTooltipLabels] = useState<Record<number, string>>(
    {},
  );

  // Evaluated human-readable labels for datetime_range pills (e.g. "2024-05-01 : 2024-05-31").
  const [timeRangeTooltips, setTimeRangeTooltips] = useState<
    Record<number, string>
  >({});

  // On cold load, URL params restore values but not labels for fetchSelects filters.
  // Fetch the first page of options and cache the matching label so the tooltip works.
  useEffect(() => {
    filters.forEach((filter, index) => {
      if (filter.input !== 'select' || !filter.fetchSelects) return;
      if (tooltipLabels[index]) return;
      const vals = toSelectOptions(internalFilters?.[index]?.value);
      if (!vals.length) return;
      filter.fetchSelects('', 0, 500).then(result => {
        const labels = vals
          .map(val => result?.data?.find(s => s.value === val.value))
          .filter((match): match is SelectOption => !!match)
          .map(match =>
            typeof match.label === 'string'
              ? match.label
              : (match.title ?? String(match.value ?? '')),
          );
        if (labels.length) {
          setTooltipLabels(prev => ({ ...prev, [index]: labels.join(', ') }));
        }
      });
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [internalFilters]);

  // Build datetime_range tooltips from the resolved [start, end] array value.
  // Handles both ISO strings and unix-ms numbers.
  useEffect(() => {
    filters.forEach((filter, index) => {
      if (filter.input !== 'datetime_range') return;
      const val = internalFilters?.[index]?.value;
      if (Array.isArray(val) && val.length === 2 && val.some(hasBound)) {
        const fmt = (v: unknown, isStart: boolean) => {
          if (!hasBound(v)) return isStart ? '-∞' : '∞';
          const d = new Date(v as string | number);
          return isNaN(d.getTime())
            ? String(v)
            : d.toISOString().replace('T', ' ').slice(0, 19);
        };
        const tooltip = `${fmt(val[0], true)} – ${fmt(val[1], false)}`;
        setTimeRangeTooltips(prev =>
          prev[index] === tooltip ? prev : { ...prev, [index]: tooltip },
        );
      } else {
        setTimeRangeTooltips(prev => {
          if (!(index in prev)) return prev;
          const next = { ...prev };
          delete next[index];
          return next;
        });
      }
    });
  }, [filters, internalFilters]);

  const clearFilterAtIndex = useCallback(
    (index: number) => {
      filterRefs[index]?.current?.clearFilter?.();
      updateFilterValue(index, undefined);
      setTooltipLabels(prev => {
        const next = { ...prev };
        delete next[index];
        return next;
      });
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [updateFilterValue],
  );

  useImperativeHandle(ref, () => ({
    clearFilters: () => {
      filterRefs.forEach((_, index) => {
        filterRefs[index]?.current?.clearFilter?.();
        updateFilterValue(index, undefined);
      });
      setTooltipLabels({});
      setTimeRangeTooltips({});
    },
    clearFilterById: (id: string) => {
      const index = filters.findIndex(f => f.id === id);
      if (index >= 0) {
        clearFilterAtIndex(index);
      }
    },
  }));

  // The first `search` filter is the global search and leads the bar; any
  // other one renders as a pill, like `text`.
  const globalSearchIndex = filters.findIndex(f => f.input === 'search');

  const renderFilter = (index: number) => {
    const {
      Header,
      fetchSelects,
      key,
      id,
      input,
      selects,
      toolTipDescription,
      onFilterUpdate,
      loading,
      min,
      max,
      autoComplete,
      inputName,
      popupStyle,
      dateFilterValueType,
      selectMode,
      placeholder,
      numeric,
    } = filters[index];
    const initialValue = internalFilters?.[index]?.value;
    if (input === 'select') {
      const isMultiple = selectMode === 'multiple';
      const selectedOptions = toSelectOptions(initialValue);
      const hasSelectValue = selectedOptions.length > 0;
      // Prefer cached label (survives URL round-trips where only the value
      // is preserved). Fall back to the static selects list for cold loads.
      const cachedLabel = tooltipLabels[index];
      const staticLabel = cachedLabel
        ? undefined
        : selectedOptions
            .map(o => selects?.find(s => s.value === o.value)?.label)
            .filter((l): l is string => typeof l === 'string')
            .join(', ');
      const tooltipTitle = hasSelectValue
        ? cachedLabel || staticLabel || undefined
        : t('Choose...');
      return (
        <span key={key} data-test="select-filter-container">
          <CompactFilterTrigger
            label={Header}
            hasValue={hasSelectValue}
            tooltipTitle={tooltipTitle}
            onClear={() => clearFilterAtIndex(index)}
            onDismiss={() => filterRefs[index]?.current?.commit?.()}
          >
            {({ isOpen, onClose }) => (
              <CompactSelectPanel
                ref={filterRefs[index]}
                selects={selects}
                fetchSelects={fetchSelects}
                multiple={isMultiple}
                value={
                  isMultiple
                    ? selectedOptions
                    : (initialValue as SelectOption | undefined)
                }
                loading={loading ?? false}
                isOpen={isOpen}
                onClose={onClose}
                panelStyle={popupStyle}
                onSelect={(
                  option: SelectOption | SelectOption[] | undefined,
                  isClear?: boolean,
                ) => {
                  if (option && !isClear) {
                    setTooltipLabels(prev => ({
                      ...prev,
                      [index]: toSelectOptions(option)
                        .map(o =>
                          typeof o.label === 'string'
                            ? o.label
                            : String(o.value ?? ''),
                        )
                        .join(', '),
                    }));
                  } else if (isClear) {
                    setTooltipLabels(({ [index]: _removed, ...rest }) => rest);
                  }
                  if (onFilterUpdate && !isClear) {
                    onFilterUpdate(option);
                  }
                  updateFilterValue(index, option);
                }}
              />
            )}
          </CompactFilterTrigger>
        </span>
      );
    }
    const submitText = (value: string) => {
      if (onFilterUpdate) {
        onFilterUpdate(value);
      }

      updateFilterValue(index, value);
    };
    // A value restored from the URL may be a number.
    const textValue =
      initialValue === undefined || initialValue === null
        ? ''
        : String(initialValue);
    if (
      input === 'search' &&
      index === globalSearchIndex &&
      typeof Header === 'string'
    ) {
      return (
        <SearchFilter
          ref={filterRefs[index]}
          Header={Header}
          initialValue={textValue}
          key={key}
          name={inputName ?? id}
          toolTipDescription={toolTipDescription}
          placeholder={placeholder}
          onSubmit={submitText}
          autoComplete={autoComplete}
        />
      );
    }
    if (
      (input === 'text' || input === 'search') &&
      typeof Header === 'string'
    ) {
      return (
        <CompactFilterTrigger
          key={key}
          label={Header}
          hasValue={textValue !== ''}
          tooltipTitle={textValue || undefined}
          popupType="dialog"
          onClear={() => clearFilterAtIndex(index)}
        >
          {({ onClose }) => (
            <FilterPopoverContent onClose={onClose}>
              <SearchFilter
                ref={filterRefs[index]}
                Header={Header}
                initialValue={textValue}
                name={inputName ?? id}
                toolTipDescription={toolTipDescription}
                placeholder={placeholder}
                onSubmit={submitText}
                autoComplete={autoComplete}
                numeric={numeric}
                autoFocus
              />
            </FilterPopoverContent>
          )}
        </CompactFilterTrigger>
      );
    }
    if (input === 'datetime_range') {
      // dateFilterValueType absent or 'unix': column stores unix ms (e.g. Query History start_time).
      // 'iso': column stores ISO date strings (e.g. UsersList created_on, ActionLog dttm).
      const isUnixType = !dateFilterValueType || dateFilterValueType === 'unix';

      // initialValue may be [ms | null, ms | null] (unix), [iso | null, iso | null] (iso), or legacy string.
      // Reconstruct panelValue as "ISO : ISO" (blank for open bounds) so the TimeRange panel
      // can parse it regardless of storage type.
      const formatBound = (bound: unknown): string | null => {
        if (typeof bound === 'number') {
          // A number from the URL can be outside the range a Date supports. It is
          // still sent to the API, so keep it visible and clearable.
          const date = new Date(bound);
          return Number.isNaN(date.getTime())
            ? String(bound)
            : date.toISOString();
        }
        if (typeof bound === 'string' && bound !== '') {
          return bound;
        }
        return null;
      };
      let resolvedIsoRange: [string, string] | null = null;
      if (Array.isArray(initialValue) && initialValue.length === 2) {
        const start = formatBound(initialValue[0]);
        const end = formatBound(initialValue[1]);
        if (start !== null || end !== null) {
          resolvedIsoRange = [start ?? '', end ?? ''];
        }
      }
      const legacyStringVal =
        !resolvedIsoRange &&
        typeof initialValue === 'string' &&
        initialValue !== NO_TIME_RANGE
          ? initialValue
          : null;
      const hasTimeValue = !!(resolvedIsoRange || legacyStringVal);
      const panelValue =
        resolvedIsoRange?.join(' : ') ?? legacyStringVal ?? undefined;
      return (
        <CompactFilterTrigger
          key={key}
          label={Header}
          hasValue={hasTimeValue}
          tooltipTitle={
            hasTimeValue ? (timeRangeTooltips[index] ?? panelValue) : undefined
          }
          popupType="dialog"
          onClear={() => {
            updateFilterValue(index, undefined);
          }}
        >
          {({ onClose }) => (
            <TimeRangeFilter
              ref={filterRefs[index]}
              value={panelValue}
              onClose={onClose}
              onSubmit={value => {
                if (!value) {
                  updateFilterValue(index, undefined);
                  return;
                }
                const start = value[0] || null;
                const end = value[1] || null;
                if (start === null && end === null) {
                  updateFilterValue(index, undefined);
                } else if (isUnixType) {
                  // Empty bounds stay null so absent comparisons are omitted.
                  const toMs = (iso: string | null) =>
                    iso === null ? null : new Date(iso).getTime();
                  updateFilterValue(index, [toMs(start), toMs(end)]);
                } else {
                  updateFilterValue(index, [start, end]);
                }
              }}
            />
          )}
        </CompactFilterTrigger>
      );
    }
    if (input === 'numerical_range') {
      const hasRangeValue =
        Array.isArray(initialValue) &&
        initialValue.some(v => v !== null && v !== undefined);
      const rangeTooltip = hasRangeValue
        ? (initialValue as (number | null | undefined)[])
            .filter(v => v !== null && v !== undefined)
            .join(' – ')
        : undefined;
      return (
        <CompactFilterTrigger
          key={key}
          label={Header}
          hasValue={hasRangeValue}
          tooltipTitle={rangeTooltip}
          popupType="dialog"
          onClear={() => {
            updateFilterValue(index, undefined);
          }}
        >
          {({ onClose }) => (
            <FilterPopoverContent onClose={onClose}>
              <NumericalRangeFilter
                ref={filterRefs[index]}
                Header={Header}
                initialValue={initialValue}
                min={min}
                max={max}
                name={id}
                onSubmit={value => updateFilterValue(index, value)}
              />
            </FilterPopoverContent>
          )}
        </CompactFilterTrigger>
      );
    }
    return null;
  };

  return (
    <>
      {globalSearchIndex >= 0 && renderFilter(globalSearchIndex)}
      {filters.map((_, index) =>
        index === globalSearchIndex ? null : renderFilter(index),
      )}
    </>
  );
}

export default withTheme(forwardRef(UIFilters));

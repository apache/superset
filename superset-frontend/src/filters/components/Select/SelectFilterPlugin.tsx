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
/* eslint-disable no-param-reassign */
import {
  useCallback,
  useDeferredValue,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { t, tn } from '@apache-superset/core/translation';
import {
  AppSection,
  DataMask,
  ensureIsArray,
  ExtraFormData,
  getColumnLabel,
  JsonObject,
  finestTemporalGrainFormatter,
} from '@superset-ui/core';
import { styled } from '@apache-superset/core/theme';
import { GenericDataType } from '@apache-superset/core/common';
import { debounce, isUndefined } from 'lodash-es';
import { useImmerReducer } from 'use-immer';
import {
  FormItem,
  LabeledValue,
  Select,
  Space,
  Constants,
  Input,
} from '@superset-ui/core/components';
import {
  hasOption,
  propertyComparator,
  stripSurroundingQuotes,
} from '@superset-ui/core/components/Select/utils';
import { FilterBarOrientation } from 'src/dashboard/types';
import { getDataRecordFormatter, getSelectExtraFormData } from '../../utils';
import { FilterPluginStyle, StatusMessage } from '../common';
import {
  PluginFilterSelectProps,
  SelectFilterOperatorType,
  SelectValue,
} from './types';

type DataMaskAction =
  | { type: 'ownState'; ownState: JsonObject }
  | {
      type: 'filterState';
      extraFormData: ExtraFormData;
      filterState: {
        value: SelectValue;
        label?: string;
        excludeFilterValues?: boolean;
      };
    };

function reducer(draft: DataMask, action: DataMaskAction) {
  switch (action.type) {
    case 'ownState':
      draft.ownState = {
        ...draft.ownState,
        ...action.ownState,
      };
      return draft;
    case 'filterState':
      if (
        JSON.stringify(draft.extraFormData) !==
        JSON.stringify(action.extraFormData)
      ) {
        draft.extraFormData = action.extraFormData;
      }
      if (
        JSON.stringify(draft.filterState) !== JSON.stringify(action.filterState)
      ) {
        draft.filterState = { ...draft.filterState, ...action.filterState };
      }

      return draft;
    default:
      return draft;
  }
}

const StyledSpace = styled(Space)<{
  inverseSelection: boolean;
  appSection: AppSection;
}>`
  display: flex;
  align-items: center;
  width: 100%;

  .exclude-select {
    width: 100%;
    min-width: 80px;
  }

  &.ant-space {
    .ant-space-item {
      width: ${({ inverseSelection }) => (!inverseSelection ? '100%' : 'auto')};
    }

    ${({ inverseSelection }) =>
      inverseSelection &&
      `
      .ant-space-item:first-of-type {
        flex: 1 1 25%;
      }

      .ant-space-item:last-child {
        flex: 3 1 75%;
        min-width: 0;
      }

      .select-container {
        width: 100% !important;
        max-width: none !important;
      }
    `}
  }
`;

// Keep track of orientation changes outside component with filter ID
const orientationMap = new Map<string, FilterBarOrientation>();

export default function PluginFilterSelect(props: PluginFilterSelectProps) {
  const {
    coltypeMap,
    data,
    filterState,
    formData,
    height,
    isRefreshing,
    width,
    setDataMask,
    setHoveredFilter,
    unsetHoveredFilter,
    setFocusedFilter,
    unsetFocusedFilter,
    setFilterActive,
    appSection,
    showOverflow,
    parentRef,
    inputRef,
    filterBarOrientation,
    clearAllTrigger,
    onClearAllComplete,
    cascadeClearTrigger,
    onCascadeClearComplete,
  } = props;
  const {
    enableEmptyFilter,
    creatable,
    multiSelect,
    showSearch,
    inverseSelection,
    defaultToFirstItem,
    searchAllOptions,
    operatorType = SelectFilterOperatorType.Exact,
  } = formData;

  const groupby = useMemo(
    () => ensureIsArray(formData.groupby).map(getColumnLabel),
    [formData.groupby],
  );
  const [col] = groupby;
  const [initialColtypeMap] = useState(coltypeMap);
  const [searchInput, setSearchInput] = useState('');
  const deferredSearchInput = useDeferredValue(searchInput);
  // Trails searchInput by a quiet period; only this value drives the server
  // search dispatch, since useDeferredValue lowers render priority but does
  // not coalesce keystrokes by time.
  const [settledSearch, setSettledSearch] = useState('');
  const settleSearch = useMemo(
    () => debounce(setSettledSearch, Constants.SLOW_DEBOUNCE),
    [],
  );
  useEffect(() => () => settleSearch.cancel(), [settleSearch]);
  // Set true the first time the user actually searches; distinguishes a real
  // search from the clearAllTrigger reset below, which must not re-trigger
  // the searchAllOptions dispatch once the deferred value catches up.
  const hasSearchedRef = useRef(false);
  const userClearedRef = useRef(false);
  // Set by a cascade clear of a filter that has a default: the options on hand
  // still belong to the parent's previous selection, so the default is only
  // resolved once the re-scoped options have loaded.
  const awaitingCascadeReseedRef = useRef(false);
  // Set when this filter has deliberately settled on an empty value because
  // its default could not be resolved against the options on hand, so the
  // init effect below neither treats the empty value as a real selection nor
  // re-applies the default it just turned down.
  const emptyDefaultRef = useRef(false);
  const [dataMask, dispatchDataMask] = useImmerReducer(reducer, {
    extraFormData: {},
    filterState,
  });
  const datatype: GenericDataType = coltypeMap[col];
  const isLikeOperator =
    operatorType !== SelectFilterOperatorType.Exact &&
    datatype === GenericDataType.String;
  const labelFormatter = useMemo(
    () =>
      getDataRecordFormatter({
        timeFormatter: finestTemporalGrainFormatter(data.map(el => el[col])),
      }),
    [data, col],
  );
  const [excludeFilterValues, setExcludeFilterValues] = useState(
    isUndefined(filterState?.excludeFilterValues)
      ? true
      : filterState?.excludeFilterValues,
  );

  const [likeInputValue, setLikeInputValue] = useState<string>(
    filterState.value?.[0] != null ? String(filterState.value[0]) : '',
  );
  // null until the user types in the LIKE input; distinguishes a real edit
  // from the clearAllTrigger reset below, which also clears likeInputValue
  // but must not re-trigger a dispatch once the deferred value catches up.
  const [pendingLikeValue, setPendingLikeValue] = useState<string | null>(null);
  const settleLikeValue = useMemo(
    () => debounce(setPendingLikeValue, Constants.SLOW_DEBOUNCE),
    [],
  );
  useEffect(() => () => settleLikeValue.cancel(), [settleLikeValue]);
  // Bumped whenever the plugin's selection is reset (clear-all or cascade), so
  // the Select remounts and drops any stale search text still held inside it.
  const [resetToken, setResetToken] = useState(0);

  useEffect(() => {
    const externalValue =
      filterState.value?.[0] != null ? String(filterState.value[0]) : '';
    setLikeInputValue(externalValue);
    // A parent-driven value change supersedes any settled edit, so re-entering
    // the same text afterwards registers as a fresh edit.
    setPendingLikeValue(null);
  }, [filterState.value]);

  const prevExcludeFilterValues = useRef(excludeFilterValues);

  const hasOnlyOrientationChanged = useRef(false);

  useEffect(() => {
    // Get previous orientation for this specific filter
    const previousOrientation = orientationMap.get(formData.nativeFilterId);

    // Check if only orientation changed for this filter
    if (
      previousOrientation !== undefined &&
      previousOrientation !== filterBarOrientation
    ) {
      hasOnlyOrientationChanged.current = true;
    } else {
      hasOnlyOrientationChanged.current = false;
    }

    // Update orientation for this filter
    if (filterBarOrientation) {
      orientationMap.set(formData.nativeFilterId, filterBarOrientation);
    }
  }, [filterBarOrientation]);

  const updateDataMask = useCallback(
    (values: SelectValue) => {
      emptyDefaultRef.current = false;
      const emptyFilter =
        enableEmptyFilter && !inverseSelection && !values?.length;

      const suffix = inverseSelection && values?.length ? t(' (excluded)') : '';
      dispatchDataMask({
        type: 'filterState',
        extraFormData: getSelectExtraFormData(
          col,
          values,
          emptyFilter,
          excludeFilterValues && inverseSelection,
          operatorType,
        ),
        filterState: {
          ...filterState,
          label: values?.length
            ? `${(values || [])
                .map(value => labelFormatter(value, datatype))
                .join(', ')}${suffix}`
            : undefined,
          value:
            appSection === AppSection.FilterConfigModal && defaultToFirstItem
              ? undefined
              : values,
          excludeFilterValues,
        },
      });
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [
      appSection,
      col,
      datatype,
      defaultToFirstItem,
      dispatchDataMask,
      enableEmptyFilter,
      inverseSelection,
      excludeFilterValues,
      operatorType,
      JSON.stringify(filterState),
      labelFormatter,
    ],
  );

  const isDisabled =
    appSection === AppSection.FilterConfigModal && defaultToFirstItem;

  const handleSearch = useCallback(
    (value: string) => {
      hasSearchedRef.current = true;
      setSearchInput(value);
      settleSearch(value);
    },
    [settleSearch],
  );

  // Read through a ref so a parent re-render that hands down new identities
  // for these doesn't, by itself, re-fire the dispatch below -- only an
  // actual search settling (a change to deferredSearchInput) should.
  const searchDispatchRef = useRef({
    searchAllOptions,
    dispatchDataMask,
    initialColtypeMap,
  });
  useEffect(() => {
    searchDispatchRef.current = {
      searchAllOptions,
      dispatchDataMask,
      initialColtypeMap,
    };
  });

  useEffect(() => {
    if (!hasSearchedRef.current) {
      return;
    }
    const {
      searchAllOptions: currentSearchAllOptions,
      dispatchDataMask: currentDispatchDataMask,
      initialColtypeMap: currentInitialColtypeMap,
    } = searchDispatchRef.current;
    if (!currentSearchAllOptions) {
      return;
    }
    currentDispatchDataMask({
      type: 'ownState',
      ownState: {
        coltypeMap: currentInitialColtypeMap,
        // The dropdown offers `stripSurroundingQuotes(search)` as the
        // creatable option, so the server has to be asked for the same
        // string or the two disagree about what was searched for.
        search: stripSurroundingQuotes(settledSearch).trim(),
      },
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [settledSearch]);

  const handleBlur = useCallback(() => {
    unsetFocusedFilter();
    if (searchInput) {
      handleSearch('');
    }
  }, [handleSearch, searchInput, unsetFocusedFilter]);

  const handleChange = useCallback(
    (value?: SelectValue | number | string) => {
      const values = value === null ? [null] : ensureIsArray(value);

      if (values.length === 0) {
        userClearedRef.current = true;
        updateDataMask(null);
      } else {
        userClearedRef.current = false;
        updateDataMask(values);
      }
    },
    [updateDataMask, formData.nativeFilterId, clearAllTrigger],
  );

  const placeholderText =
    data.length === 0
      ? t('No data')
      : tn('%s option', '%s options', data.length, data.length);

  // A capped list reads as the whole set, so a value sitting past the row
  // limit looks like a value that does not exist. Each sentence is only added
  // when it is actually true of this filter's configuration.
  const rowLimit = Number(formData.rowLimit) || 0;
  const helperText = useMemo(() => {
    if (!rowLimit || data.length < rowLimit) {
      return undefined;
    }
    return [
      t('Only the first %s values are listed.', data.length),
      searchAllOptions ? t('Type to search all of them.') : undefined,
      creatable !== false
        ? t('You can enter a value that is not listed.')
        : undefined,
    ]
      .filter(Boolean)
      .join(' ');
  }, [creatable, data.length, rowLimit, searchAllOptions]);

  const formItemExtra = useMemo(() => {
    if (filterState.validateMessage) {
      return (
        <StatusMessage status={filterState.validateStatus}>
          {filterState.validateMessage}
        </StatusMessage>
      );
    }
    return undefined;
  }, [filterState.validateMessage, filterState.validateStatus]);

  // The configured default value, or null when the loaded options no longer
  // offer it. A capped list cannot prove a value absent, and a LIKE match is
  // free text rather than one of the options, so neither rules a default out.
  const resolvableDefaultValue = useMemo((): SelectValue => {
    const defaultValues: (number | string | null)[] = ensureIsArray(
      formData.defaultValue,
    );
    if (!defaultValues.length) {
      return null;
    }
    if (isLikeOperator || (rowLimit > 0 && data.length >= rowLimit)) {
      return defaultValues;
    }
    return defaultValues.every(value => data.some(row => row[col] === value))
      ? defaultValues
      : null;
  }, [col, data, formData.defaultValue, isLikeOperator, rowLimit]);

  const uniqueOptions = useMemo(() => {
    const allOptions = new Set(data.map(el => el[col]));
    const baseOptions = [...allOptions].map((value: string) => ({
      label: labelFormatter(value, datatype),
      value,
      isNewOption: false,
    }));
    if (creatable !== false && filterState.value) {
      ensureIsArray(filterState.value)
        .filter(v => v != null && !hasOption(v, baseOptions, true))
        .forEach(v => {
          baseOptions.push({ label: String(v), value: v, isNewOption: true });
        });
    }
    return baseOptions;
  }, [data, datatype, col, labelFormatter, creatable, filterState.value]);

  const options = useMemo(() => {
    const unquotedSearch = stripSurroundingQuotes(deferredSearchInput);
    if (
      unquotedSearch &&
      creatable !== false &&
      !hasOption(unquotedSearch, uniqueOptions, true)
    ) {
      return [
        { label: unquotedSearch, value: unquotedSearch, isNewOption: true },
        ...uniqueOptions,
      ];
    }
    return uniqueOptions;
  }, [deferredSearchInput, uniqueOptions, creatable]);

  const sortComparator = useCallback(
    (a: LabeledValue, b: LabeledValue) => {
      // When sortMetric is specified, the backend already sorted the data correctly
      // Don't override the backend's metric-based sorting with frontend alphabetical sorting
      if (formData.sortMetric) {
        return 0; // Preserve the original order from the backend
      }

      // Only apply sorting when no sortMetric is specified. `label` is always
      // a formatted string (see getDataRecordFormatter), so comparing by it
      // never reaches propertyComparator's numeric branch; numeric columns
      // sort by the raw `value` instead so "2, 10, 100" doesn't collapse
      // into lexicographic "10, 100, 2".
      const comparator = propertyComparator(
        datatype === GenericDataType.Numeric ? 'value' : 'label',
      );
      if (formData.sortAscending) {
        return comparator(a, b);
      }
      return comparator(b, a);
    },
    [formData.sortAscending, formData.sortMetric, datatype],
  );

  // Use effect for initialisation for filter plugin
  // this should run only once when filter is configured & saved
  // & shouldnt run when the component is remounted on change of
  // orientation of filter bar
  useEffect(() => {
    // Skip if only orientation changed
    if (hasOnlyOrientationChanged.current) {
      return;
    }

    // Case 1: Handle disabled state first
    if (isDisabled) {
      updateDataMask(null);
      return;
    }

    // Reset userClearedRef when clearAllTrigger fires so auto-select
    // can re-apply if the filter is re-initialised after a global clear
    if (clearAllTrigger) {
      userClearedRef.current = false;
    }

    if (
      filterState.value !== undefined &&
      !(filterState.value === null && emptyDefaultRef.current)
    ) {
      // Set the filter state value if it is defined
      updateDataMask(filterState.value);
      return;
    }

    // Handle the default to first Value case
    // Skip default values when clearAllTrigger is active to prevent
    // defaults from being applied during Clear All operation
    if (!clearAllTrigger) {
      if (awaitingCascadeReseedRef.current) {
        // Re-seeded by the effect below once the re-scoped options load.
        return;
      }
      if (defaultToFirstItem && !userClearedRef.current) {
        // Set to first item if defaultToFirstItem is true
        const firstItem: SelectValue = data[0]
          ? (groupby.map(col => data[0][col]) as string[])
          : null;
        if (firstItem?.[0] !== undefined) {
          updateDataMask(firstItem);
        } else if (data.length === 0 && filterState.value === undefined) {
          updateDataMask(null);
          emptyDefaultRef.current = true;
        }
      } else if (formData?.defaultValue && !emptyDefaultRef.current) {
        // Handle defalut value case. The pending re-seed flag above does not
        // survive a remount -- a query that errored and recovered, or an
        // orientation switch -- so while a parent selection is scoping the
        // options, the default is checked against them here as well. An
        // unscoped filter keeps its default whatever the options hold, since a
        // creatable filter may legitimately default to a value not among them.
        const isScopedByParents =
          Object.keys(formData?.extraFormData || {}).length > 0;
        updateDataMask(
          isScopedByParents ? resolvableDefaultValue : formData.defaultValue,
        );
      }
    }
  }, [
    isDisabled,
    enableEmptyFilter,
    defaultToFirstItem,
    formData?.defaultValue,
    data,
    groupby,
    col,
    inverseSelection,
    clearAllTrigger,
  ]);

  useEffect(() => {
    if (
      filterState.value?.every((value?: any) =>
        data.some(row => row[col] === value),
      )
    )
      return;

    const firstItem: SelectValue = data[0]
      ? (groupby.map(col => data[0][col]) as string[])
      : null;

    // Skip default value update when clearAllTrigger is active.
    // `null` is a persisted "user cleared this" state, as opposed to
    // `undefined` for "never set", so it must not be re-defaulted either —
    // `userClearedRef` alone would not survive a reload.
    if (
      !clearAllTrigger &&
      defaultToFirstItem &&
      !userClearedRef.current &&
      Object.keys(formData?.extraFormData || {}).length &&
      filterState.value !== undefined &&
      filterState.value !== null &&
      firstItem !== null &&
      filterState.value !== firstItem
    ) {
      if (firstItem?.[0] !== undefined) {
        updateDataMask(firstItem);
      }
    }
  }, [
    defaultToFirstItem,
    updateDataMask,
    formData,
    data,
    JSON.stringify(filterState.value),
    clearAllTrigger,
  ]);

  useEffect(() => {
    if (!awaitingCascadeReseedRef.current || isRefreshing) {
      return;
    }
    if (filterState.value !== undefined) {
      // Something else settled the value (a user pick, a clear-all, or a
      // config change) before the re-scoped options arrived.
      awaitingCascadeReseedRef.current = false;
      return;
    }
    const reseeded = defaultToFirstItem
      ? data[0]
        ? (groupby.map(col => data[0][col]) as string[])
        : null
      : // A configured default is only restored while the re-scoped options
        // still offer it; restoring one the parent's new selection excludes
        // would recreate the impossible combination the cascade clears.
        resolvableDefaultValue;
    if (reseeded?.[0] !== undefined) {
      awaitingCascadeReseedRef.current = false;
      updateDataMask(reseeded);
    } else if (reseeded === null || data.length === 0) {
      // Nothing to settle on: the re-scoped options are empty, or they no
      // longer contain the default. Settle on null so the dashboard's
      // required-first gate sees an evaluated filter instead of a pending one.
      awaitingCascadeReseedRef.current = false;
      updateDataMask(null);
      emptyDefaultRef.current = true;
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [data, isRefreshing]);

  useEffect(() => {
    setDataMask(dataMask);
  }, [JSON.stringify(dataMask)]);

  const resetFilter = useCallback(
    (onComplete?: (filterId: string) => void, { awaitReseed = false } = {}) => {
      dispatchDataMask({
        type: 'filterState',
        extraFormData: {},
        filterState: {
          value: undefined,
          label: undefined,
        },
      });
      if (!awaitReseed) {
        updateDataMask(null);
      } else {
        // The cascade asks this filter to resolve its default against its new
        // scope, so an earlier manual clear must not block the re-seed.
        userClearedRef.current = false;
        awaitingCascadeReseedRef.current = true;
      }
      settleSearch.cancel();
      settleLikeValue.cancel();
      // A search the user already ran left a server-side subset in ownState;
      // publish the empty search so the cleared filter lists every option.
      const {
        searchAllOptions: currentSearchAllOptions,
        dispatchDataMask: currentDispatchDataMask,
        initialColtypeMap: currentInitialColtypeMap,
      } = searchDispatchRef.current;
      if (hasSearchedRef.current && currentSearchAllOptions) {
        currentDispatchDataMask({
          type: 'ownState',
          ownState: { coltypeMap: currentInitialColtypeMap, search: '' },
        });
      }
      setSearchInput('');
      setSettledSearch('');
      hasSearchedRef.current = false;
      setLikeInputValue('');
      setPendingLikeValue(null);
      // Remount the Select so any stale search text it holds internally
      // disappears instead of being re-fired through onSearch and re-scoping
      // the refetched options to an invisible search term.
      setResetToken(token => token + 1);
      onComplete?.(formData.nativeFilterId);
    },
    [formData.nativeFilterId, settleLikeValue, settleSearch, updateDataMask],
  );

  useEffect(() => {
    if (clearAllTrigger) {
      resetFilter(onClearAllComplete);
    }
  }, [clearAllTrigger, onClearAllComplete, resetFilter]);

  useEffect(() => {
    // When a parent filter's value changes, a cascading clear signals this
    // dependent filter to reset its visual selection. Same behavior as a
    // global clear-all but scoped to one descendant.
    if (cascadeClearTrigger) {
      // A child with a default resolves it against its new scope rather than
      // staying empty: keep the value at undefined so the re-seed effect
      // settles it once the scoped options arrive. That is the first option
      // for defaultToFirstItem, and the configured default otherwise.
      resetFilter(onCascadeClearComplete, {
        awaitReseed:
          !!formData.defaultToFirstItem ||
          ensureIsArray(formData.defaultValue).length > 0,
      });
    }
  }, [
    cascadeClearTrigger,
    formData.defaultToFirstItem,
    formData.defaultValue,
    onCascadeClearComplete,
    resetFilter,
  ]);

  useEffect(() => {
    if (prevExcludeFilterValues.current !== excludeFilterValues) {
      dispatchDataMask({
        type: 'filterState',
        extraFormData: getSelectExtraFormData(
          col,
          filterState.value,
          !filterState.value?.length,
          excludeFilterValues && inverseSelection,
          operatorType,
        ),
        filterState: {
          ...(filterState as {
            value: SelectValue;
            label?: string;
            excludeFilterValues?: boolean;
          }),
          excludeFilterValues,
        },
      });
      prevExcludeFilterValues.current = excludeFilterValues;
    }
  }, [excludeFilterValues]);

  const handleExclusionToggle = (value: string) => {
    setExcludeFilterValues(value === 'true');
  };

  const updateDataMaskRef = useRef(updateDataMask);
  useEffect(() => {
    updateDataMaskRef.current = updateDataMask;
  }, [updateDataMask]);

  // Any match-type change (including between two LIKE modes) discards the
  // pending edit, so text typed under the previous mode is never replayed and
  // re-entering the same text afterwards registers as a fresh edit.
  // The displayed text reverts to the committed value too, so a discarded edit
  // never lingers in the input without a matching filter value.
  const committedLikeValueRef = useRef('');
  committedLikeValueRef.current =
    filterState.value?.[0] != null ? String(filterState.value[0]) : '';
  useEffect(() => {
    settleLikeValue.cancel();
    setPendingLikeValue(null);
    setLikeInputValue(committedLikeValueRef.current);
  }, [operatorType, isLikeOperator, settleLikeValue]);

  useEffect(() => {
    if (
      pendingLikeValue === null ||
      !isLikeOperator ||
      clearAllTrigger ||
      cascadeClearTrigger
    ) {
      return;
    }
    if (pendingLikeValue) {
      updateDataMaskRef.current([pendingLikeValue]);
    } else {
      updateDataMaskRef.current(null);
    }
  }, [pendingLikeValue, isLikeOperator, clearAllTrigger, cascadeClearTrigger]);

  const handleLikeInputChange = useCallback(
    (e: React.ChangeEvent<HTMLInputElement>) => {
      setLikeInputValue(e.target.value);
      settleLikeValue(e.target.value);
    },
    [settleLikeValue],
  );

  const getSelectPopupContainer = useCallback(
    (trigger: HTMLElement) => {
      if (showOverflow) {
        return (parentRef?.current as HTMLElement) || document.body;
      }
      if (appSection === AppSection.FilterConfigModal) {
        return (trigger?.parentNode as HTMLElement) || document.body;
      }
      // The mobile filters Drawer traps focus, and the horizontal bar's
      // "More filters" popover closes on a click outside it, so a popup
      // rendered outside of either gets closed as soon as it's used.
      const overlay = trigger?.closest<HTMLElement>(
        '.ant-drawer-body, .ant-popover',
      );
      if (overlay) {
        return overlay;
      }
      return document.body;
    },
    [appSection, parentRef, showOverflow],
  );

  const likeInputPlaceholder = useMemo(() => {
    switch (operatorType) {
      case SelectFilterOperatorType.Contains:
        return t('Type to search (contains)...');
      case SelectFilterOperatorType.StartsWith:
        return t('Type to search (starts with)...');
      case SelectFilterOperatorType.EndsWith:
        return t('Type to search (ends with)...');
      default:
        return t('Type a value...');
    }
  }, [operatorType]);

  return (
    <FilterPluginStyle height={height} width={width}>
      <FormItem
        validateStatus={filterState.validateStatus}
        extra={formItemExtra}
      >
        <StyledSpace
          appSection={appSection}
          inverseSelection={inverseSelection}
        >
          {appSection !== AppSection.FilterConfigModal && inverseSelection && (
            <Select
              className="exclude-select"
              value={`${excludeFilterValues}`}
              options={[
                { value: 'true', label: t('is not') },
                { value: 'false', label: t('is') },
              ]}
              onChange={handleExclusionToggle}
              getPopupContainer={getSelectPopupContainer}
            />
          )}
          {isLikeOperator ? (
            <Input
              allowClear
              placeholder={likeInputPlaceholder}
              value={likeInputValue}
              onChange={handleLikeInputChange}
              onFocus={setFocusedFilter}
              onBlur={unsetFocusedFilter}
              onMouseEnter={setHoveredFilter}
              onMouseLeave={unsetHoveredFilter}
              disabled={isDisabled}
              ref={inputRef}
            />
          ) : (
            <Select
              name={formData.nativeFilterId}
              key={resetToken}
              allowClear
              autoClearSearchValue
              allowNewOptions={creatable !== false}
              allowNewOptionsOnPaste={multiSelect && searchAllOptions}
              allowSelectAll={!searchAllOptions}
              stableSelectAll={!searchAllOptions}
              value={multiSelect ? filterState.value || [] : filterState.value}
              disabled={isDisabled}
              getPopupContainer={getSelectPopupContainer}
              showSearch={showSearch}
              mode={multiSelect ? 'multiple' : 'single'}
              placeholder={placeholderText}
              helperText={helperText}
              onClear={() => handleSearch('')}
              onSearch={handleSearch}
              onBlur={handleBlur}
              onFocus={setFocusedFilter}
              onMouseEnter={setHoveredFilter}
              onMouseLeave={unsetHoveredFilter}
              // @ts-expect-error
              onChange={handleChange}
              ref={inputRef}
              loading={isRefreshing}
              oneLine={filterBarOrientation === FilterBarOrientation.Horizontal}
              invertSelection={inverseSelection && excludeFilterValues}
              options={options}
              sortComparator={sortComparator}
              onOpenChange={setFilterActive}
              className="select-container"
            />
          )}
        </StyledSpace>
      </FormItem>
    </FilterPluginStyle>
  );
}

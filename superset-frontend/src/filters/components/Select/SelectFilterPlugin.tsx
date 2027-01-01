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
  DataRecordValue,
  ensureIsArray,
  ExtraFormData,
  getColumnLabel,
  JsonObject,
  finestTemporalGrainFormatter,
  stringifyWithBigInt,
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
  Tooltip,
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
  getSingleOptionValue,
  isAutoSelectSingleValueEnabled,
} from './autoSelect';
import { getDisplayColumn } from './displayColumn';
import {
  PluginFilterSelectProps,
  SelectFilterOperatorType,
  SelectValue,
} from './types';

type DataMaskAction =
  | { type: 'restore'; dataMask: DataMask }
  | { type: 'ownState'; ownState: JsonObject }
  | {
      type: 'filterState';
      extraFormData: ExtraFormData;
      filterState: {
        value: SelectValue;
        label?: string;
        excludeFilterValues?: boolean;
        autoSelected?: boolean;
        autoSelectPending?: boolean;
        autoSelectEvaluated?: boolean;
      };
    };

function reducer(draft: DataMask, action: DataMaskAction) {
  switch (action.type) {
    case 'restore':
      draft.filterState = action.dataMask.filterState;
      draft.extraFormData = action.dataMask.extraFormData;
      return draft;
    case 'ownState':
      draft.ownState = {
        ...draft.ownState,
        ...action.ownState,
      };
      return draft;
    case 'filterState':
      if (
        stringifyWithBigInt(draft.extraFormData) !==
        stringifyWithBigInt(action.extraFormData)
      ) {
        draft.extraFormData = action.extraFormData;
      }
      if (
        stringifyWithBigInt(draft.filterState) !==
        stringifyWithBigInt(action.filterState)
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
  autoSelected?: boolean;
}>`
  display: flex;
  align-items: center;
  width: 100%;

  ${({ autoSelected, theme }) =>
    autoSelected &&
    `
    .select-container .ant-select {
      border-color: ${theme.colorPrimary};
      background-color: ${theme.colorPrimaryBg};
    }
  `}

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
    restoredDataMask,
    onClearAllComplete,
    cascadeReinitPending,
    cascadeReinitTrigger,
    onCascadeReinitComplete,
    appliedOwnState,
  } = props;
  const {
    enableEmptyFilter,
    creatable,
    multiSelect,
    showSearch,
    inverseSelection,
    defaultToFirstItem,
    searchAllOptions,
  } = formData;
  const operatorType = formData.operatorType ?? SelectFilterOperatorType.Exact;
  const isAutoSelectEnabled =
    appSection !== AppSection.FilterConfigModal &&
    isAutoSelectSingleValueEnabled('filter_select', formData);

  const groupby = useMemo(
    () => ensureIsArray(formData.groupby).map(getColumnLabel),
    [formData.groupby],
  );
  const [col] = groupby;
  const displayCol = useMemo(
    () => getDisplayColumn(formData),
    [formData.groupby, formData.displayColumn, formData.operatorType],
  );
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
  // Retains the automatic provenance until the new options settle.
  const clearedAutoPickRef = useRef(false);
  const restoringPendingRef = useRef(
    !cascadeReinitPending && !!filterState.autoSelectPending,
  );
  const [showAutoPickCleared, setShowAutoPickCleared] = useState(false);
  // Read through a ref so `resetSearchState` keeps a stable identity: it is
  // consumed by effects that must fire on their signal, not on this changing.
  const appliedOwnStateRef = useRef(appliedOwnState);
  appliedOwnStateRef.current = appliedOwnState;
  // Set when this filter has deliberately settled on an empty value because
  // the options offered no default to resolve, so the init effect below does
  // not read that empty value back as a real selection.
  const emptyDefaultRef = useRef(false);
  const [dataMask, dispatchDataMask] = useImmerReducer(reducer, {
    extraFormData: {},
    filterState,
  });
  const datatype: GenericDataType = coltypeMap[col];
  const isLikeOperator =
    operatorType !== SelectFilterOperatorType.Exact &&
    datatype === GenericDataType.String;
  const valueFormatter = useMemo(
    () =>
      getDataRecordFormatter({
        timeFormatter: finestTemporalGrainFormatter(data.map(el => el[col])),
      }),
    [data, col],
  );
  const labelSource = JSON.stringify([formData.datasource, col, displayCol]);
  // With a display column, every value the options have ever offered keeps
  // the text it came with. A selected value can drop out of the options (a
  // search or a parent filter narrows them) and must not turn back into its
  // raw value while it is still selected.
  const displayLabelsRef = useRef<{
    source?: string;
    rows?: typeof data;
    labels: Map<DataRecordValue, string>;
  }>({ labels: new Map() });
  const labelFormatter = useMemo(() => {
    if (!displayCol) {
      return valueFormatter;
    }
    const cache = displayLabelsRef.current;
    if (cache.rows !== data) {
      // Another dataset or column can reuse the same values for other things.
      // Its settings arrive before its rows, so the texts are dropped with the
      // first new rows: until then the options still list the old ones.
      if (cache.source !== labelSource) {
        cache.source = labelSource;
        cache.labels = new Map();
      }
      cache.rows = data;
      const displayFormatter = getDataRecordFormatter({
        timeFormatter: finestTemporalGrainFormatter(
          data.map(el => el[displayCol]),
        ),
      });
      const current = new Set<DataRecordValue>();
      data.forEach(row => {
        const text = row[displayCol];
        // A value that comes with several texts shows the first one, and a
        // value with no text shows itself.
        if (text != null && !current.has(row[col])) {
          current.add(row[col]);
          cache.labels.set(
            row[col],
            displayFormatter(text, coltypeMap[displayCol]),
          );
        }
      });
    }
    const { labels } = cache;
    const formatter: typeof valueFormatter = (value, dtype) =>
      labels.get(value) ?? valueFormatter(value, dtype);
    return formatter;
  }, [coltypeMap, col, data, displayCol, labelSource, valueFormatter]);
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
  const [republishToken, setRepublishToken] = useState(0);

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
    (
      values: SelectValue,
      {
        autoSelected = false,
        autoSelectEvaluated = filterState.autoSelectEvaluated,
        exclude = excludeFilterValues,
      } = {},
    ) => {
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
          exclude && inverseSelection,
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
          excludeFilterValues: exclude,
          // Undefined rather than false so a filter that never used the
          // option keeps the same state shape as before.
          autoSelected: autoSelected && values?.length ? true : undefined,
          autoSelectPending: undefined,
          autoSelectEvaluated,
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
      stringifyWithBigInt(filterState),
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
      setShowAutoPickCleared(false);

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

  // The options show the display column's text, so text typed in is not one
  // of the values the filter's own column holds.
  const allowNewValues = creatable !== false && !displayCol;

  const rowLimit = Number(formData.rowLimit) || 0;
  const optionsMayBeTruncated = rowLimit > 0 && data.length >= rowLimit;
  const singleOptionValue = optionsMayBeTruncated
    ? null
    : getSingleOptionValue(data, col);

  const isAutoSelected =
    !!filterState.autoSelected &&
    !isRefreshing &&
    !(searchAllOptions && hasSearchedRef.current) &&
    singleOptionValue?.[0] === filterState.value?.[0] &&
    ensureIsArray(filterState.value).length > 0;

  // A capped list reads as the whole set, so a value sitting past the row
  // limit looks like a value that does not exist. Each sentence is only added
  // when it is actually true of this filter's configuration.
  const helperText = useMemo(() => {
    if (!rowLimit || data.length < rowLimit) {
      return undefined;
    }
    return [
      t('Only the first %s values are listed.', data.length),
      searchAllOptions ? t('Type to search all of them.') : undefined,
      allowNewValues
        ? t('You can enter a value that is not listed.')
        : undefined,
    ]
      .filter(Boolean)
      .join(' ');
  }, [allowNewValues, data.length, rowLimit, searchAllOptions]);

  const formItemExtra = useMemo(() => {
    if (filterState.validateMessage) {
      return (
        <StatusMessage status={filterState.validateStatus}>
          {filterState.validateMessage}
        </StatusMessage>
      );
    }
    if (isAutoSelectEnabled && isAutoSelected) {
      return (
        <StatusMessage status="info" data-test="auto-selected-hint">
          {t('Selected automatically (only option)')}
        </StatusMessage>
      );
    }
    if (isAutoSelectEnabled && showAutoPickCleared) {
      return (
        <StatusMessage status="info" data-test="auto-select-cleared-hint">
          {t('Automatic selection cleared: more than one option is available')}
        </StatusMessage>
      );
    }
    return undefined;
  }, [
    filterState.validateMessage,
    filterState.validateStatus,
    isAutoSelectEnabled,
    isAutoSelected,
    showAutoPickCleared,
  ]);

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
    if ((creatable !== false || displayCol) && filterState.value) {
      ensureIsArray(filterState.value)
        .filter(v => v != null && !hasOption(v, baseOptions, !displayCol))
        .forEach(v => {
          baseOptions.push({
            label: displayCol ? labelFormatter(v, datatype) : String(v),
            value: v,
            isNewOption: true,
          });
        });
    }
    return baseOptions;
  }, [
    data,
    datatype,
    col,
    displayCol,
    labelFormatter,
    creatable,
    filterState.value,
  ]);

  const options = useMemo(() => {
    const unquotedSearch = stripSurroundingQuotes(deferredSearchInput);
    if (
      unquotedSearch &&
      allowNewValues &&
      !hasOption(unquotedSearch, uniqueOptions, true)
    ) {
      return [
        { label: unquotedSearch, value: unquotedSearch, isNewOption: true },
        ...uniqueOptions,
      ];
    }
    return uniqueOptions;
  }, [deferredSearchInput, uniqueOptions, allowNewValues]);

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
      // With a display column the viewer reads its text, so that is the order.
      const comparator = propertyComparator(
        datatype === GenericDataType.Numeric && !displayCol ? 'value' : 'label',
      );
      if (formData.sortAscending) {
        return comparator(a, b);
      }
      return comparator(b, a);
    },
    [formData.sortAscending, formData.sortMetric, datatype, displayCol],
  );

  // `undefined` means "never set", as opposed to `null` for "user cleared".
  // A value reset to `undefined` from outside (e.g. the dashboard being
  // re-hydrated) must re-run the defaults below, even when `data` is unchanged.
  const isValueUnset = filterState.value === undefined;

  const wasValueUnsetRef = useRef(isValueUnset);
  // Declared before the defaults effect so it runs first in the same commit.
  useEffect(() => {
    const becameUnset = isValueUnset && !wasValueUnsetRef.current;
    wasValueUnsetRef.current = isValueUnset;
    // A parent change stages `undefined` too, but the mask on hand still
    // holds the value the parent's old selection scoped. That value is
    // resolved by the re-initialization below once the re-scoped options
    // arrive, so republishing it here would send a stale first option.
    if (
      !becameUnset ||
      !defaultToFirstItem ||
      cascadeReinitPending ||
      cascadeReinitTrigger
    ) {
      return;
    }
    // A reset to "never set" discards a clear the user had not applied, so it
    // must not keep the first value from being selected again.
    userClearedRef.current = false;
    // Republished on the next render, once the defaults below have rebuilt
    // the mask.
    setRepublishToken(token => token + 1);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isValueUnset]);

  // Use effect for initialisation for filter plugin
  // this should run only once when filter is configured & saved
  // & shouldnt run when the component is remounted on change of
  // orientation of filter bar
  useEffect(() => {
    // Skip defaulting if only orientation changed, but still derive the
    // clauses of the value on hand: the remounted reducer starts with an
    // empty extraFormData.
    if (hasOnlyOrientationChanged.current) {
      if (!isDisabled && filterState.value != null) {
        updateDataMask(filterState.value, {
          autoSelected: !!filterState.autoSelected,
        });
      }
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
      updateDataMask(filterState.value, {
        autoSelected: !!filterState.autoSelected,
      });
      return;
    }

    // Handle the default to first Value case
    // Skip default values when clearAllTrigger is active to prevent
    // defaults from being applied during Clear All operation
    if (!clearAllTrigger) {
      if (cascadeReinitPending) {
        // Resolved by the re-initialization effect below once the options the
        // parent's new value scopes arrive. Initializing from the ones on hand
        // would apply a default the new scope may not even offer.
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
        // Handle defalut value case. Not checked against the options: a
        // creatable filter may legitimately default to a value the column does
        // not hold. A default that has to survive a parent's scope goes
        // through the re-initialization effect below instead.
        updateDataMask(formData.defaultValue);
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
    isValueUnset,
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
      !cascadeReinitPending &&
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
    stringifyWithBigInt(filterState.value),
    clearAllTrigger,
  ]);

  // Only unsearched, fully loaded options may initialize an automatic pick.
  const hasDefaultValue = ensureIsArray(formData.defaultValue).length > 0;
  useEffect(() => {
    if (
      !isAutoSelectEnabled ||
      isRefreshing ||
      clearAllTrigger ||
      cascadeReinitPending ||
      cascadeReinitTrigger ||
      filterState.autoSelectPending ||
      !isValueUnset ||
      hasDefaultValue ||
      userClearedRef.current ||
      searchInput ||
      settledSearch ||
      (searchAllOptions && hasSearchedRef.current)
    ) {
      return;
    }
    updateDataMask(singleOptionValue, {
      autoSelected: !!singleOptionValue,
      autoSelectEvaluated: true,
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    isAutoSelectEnabled,
    isRefreshing,
    clearAllTrigger,
    cascadeReinitPending,
    cascadeReinitTrigger,
    isValueUnset,
    hasDefaultValue,
    data,
    col,
    optionsMayBeTruncated,
    settledSearch,
    searchAllOptions,
  ]);

  useEffect(() => {
    setDataMask(dataMask);
  }, [stringifyWithBigInt(dataMask), republishToken]);

  // Drops the local value, so the clauses this filter contributes go with it.
  const clearFilterState = useCallback(() => {
    dispatchDataMask({
      type: 'filterState',
      extraFormData: {},
      filterState: {
        value: undefined,
        label: undefined,
        autoSelected: undefined,
        autoSelectPending: undefined,
      },
    });
  }, [dispatchDataMask]);

  // Drops what the user was in the middle of: the pending edits, the search
  // term (locally and on the server) and the Select's own input. Kept apart
  // from the value, because a re-initialization always discards these while it
  // only sometimes gets to decide the value.
  const resetSearchState = useCallback(() => {
    settleSearch.cancel();
    settleLikeValue.cancel();
    // A search already run left a server-side subset in ownState; publish the
    // empty search so the cleared filter lists every option. Keyed on the
    // search that is applied rather than on whether this mount watched it
    // being typed: the data mask outlives the plugin, so a search restored
    // with the dashboard would otherwise go on scoping the options with
    // nothing on screen to show for it.
    const {
      searchAllOptions: currentSearchAllOptions,
      dispatchDataMask: currentDispatchDataMask,
      initialColtypeMap: currentInitialColtypeMap,
    } = searchDispatchRef.current;
    const hasAppliedSearch = !!appliedOwnStateRef.current?.search;
    if (
      (hasSearchedRef.current || hasAppliedSearch) &&
      currentSearchAllOptions
    ) {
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
  }, [settleLikeValue, settleSearch]);

  useEffect(() => {
    if (!restoredDataMask && !clearAllTrigger) return;
    resetSearchState();
    setShowAutoPickCleared(false);
    if (restoredDataMask) {
      const restoredState = restoredDataMask.filterState;
      const exclude = restoredState?.excludeFilterValues ?? true;
      prevExcludeFilterValues.current = exclude;
      setExcludeFilterValues(exclude);
      setLikeInputValue(String(restoredState?.value?.[0] ?? ''));
      userClearedRef.current = false;
      if (restoredState?.value === undefined && defaultToFirstItem) {
        // The saved default has no value: the first option is the default, and
        // the defaults effect has selected it. Only its exclude mode, which
        // that effect read before the reset above, is left to restore.
        if (data[0]?.[col] !== undefined) {
          updateDataMask(groupby.map(col => data[0][col]) as string[], {
            exclude,
          });
        }
      } else {
        dispatchDataMask({ type: 'restore', dataMask: restoredDataMask });
      }
    } else {
      clearFilterState();
      updateDataMask(null);
    }
    onClearAllComplete?.(formData.nativeFilterId);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    clearAllTrigger,
    restoredDataMask,
    clearFilterState,
    formData.nativeFilterId,
    onClearAllComplete,
    resetSearchState,
    updateDataMask,
  ]);

  // A parent change asks this filter to re-initialize. The view state goes
  // first, on the raw signal rather than on the resolved one below: a search
  // the user already ran scopes the options server-side, so leaving it in
  // place would have the re-scoped options fetched through it, and the default
  // would then be judged absent because the search excluded it rather than
  // because the parent's new value does. Publishing the empty search here is
  // what makes the request the resolution waits for an unscoped one.
  useEffect(() => {
    if (cascadeReinitPending) {
      clearedAutoPickRef.current = !!filterState.autoSelected;
      setShowAutoPickCleared(false);
      resetSearchState();
      // A cascade re-initializes the filter, so a clear from before this round
      // does not stand in the way of the default it resolves to. Scoped to the
      // round starting, which is what makes a clear during the round -- while
      // the options reload -- distinguishable from the empty value the cascade
      // staged itself.
      userClearedRef.current = false;
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cascadeReinitPending]);

  // ...and then the value, once FilterValue hands over the latch, which it
  // does only when the options on hand came from a request for what this
  // filter is being asked about now.
  const restoredPending =
    restoringPendingRef.current &&
    isAutoSelectEnabled &&
    filterState.autoSelectPending &&
    !cascadeReinitPending &&
    !isRefreshing;
  useEffect(() => {
    if (!cascadeReinitTrigger && !restoredPending) {
      return;
    }
    restoringPendingRef.current = false;
    if (filterState.value != null || userClearedRef.current) {
      // The control stays usable while its options reload, so what the user
      // did in that window is the answer and there is nothing left to resolve
      // -- a value they picked, or a clear of theirs. An empty value on its
      // own is not one of those: that is the cascade's own staging, which is
      // why the clear is told apart by the flag set when they ask for it.
      onCascadeReinitComplete?.(formData.nativeFilterId);
      return;
    }
    clearFilterState();
    if (isAutoSelectEnabled) {
      updateDataMask(singleOptionValue, {
        autoSelected: !!singleOptionValue,
        autoSelectEvaluated: true,
      });
      setShowAutoPickCleared(
        clearedAutoPickRef.current && !singleOptionValue && data.length > 1,
      );
      clearedAutoPickRef.current = false;
      // An unchanged result still completes this cascade. Publish it so the
      // bar drops its pending marker before Apply can commit that marker.
      setRepublishToken(token => token + 1);
      onCascadeReinitComplete?.(formData.nativeFilterId);
      return;
    }
    const resolved = defaultToFirstItem
      ? data[0]
        ? (groupby.map(col => data[0][col]) as string[])
        : null
      : // A configured default is only restored while the re-scoped options
        // still offer it; restoring one the parent's new selection excludes
        // would recreate the impossible combination the cascade prevents.
        resolvableDefaultValue;
    if (resolved?.[0] !== undefined) {
      updateDataMask(resolved);
    } else {
      // Nothing to settle on: the re-scoped options are empty, or they no
      // longer offer the default. Settle on null so the dashboard's
      // required-first gate sees an evaluated filter instead of a pending one.
      updateDataMask(null);
      emptyDefaultRef.current = true;
    }
    onCascadeReinitComplete?.(formData.nativeFilterId);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cascadeReinitTrigger, restoredPending]);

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
      cascadeReinitPending ||
      cascadeReinitTrigger
    ) {
      return;
    }
    if (pendingLikeValue) {
      updateDataMaskRef.current([pendingLikeValue]);
    } else {
      updateDataMaskRef.current(null);
    }
  }, [
    pendingLikeValue,
    isLikeOperator,
    clearAllTrigger,
    cascadeReinitPending,
    cascadeReinitTrigger,
  ]);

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

  const horizontalAutoHint =
    filterBarOrientation === FilterBarOrientation.Horizontal &&
    !filterState.validateMessage &&
    isAutoSelectEnabled &&
    (isAutoSelected || showAutoPickCleared);

  const selectControl = (
    <StyledSpace
      appSection={appSection}
      inverseSelection={inverseSelection}
      autoSelected={isAutoSelectEnabled && isAutoSelected}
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
          allowNewOptions={allowNewValues}
          allowNewOptionsOnPaste={
            !displayCol && multiSelect && searchAllOptions
          }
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
  );

  return (
    <FilterPluginStyle height={height} width={width}>
      <FormItem
        validateStatus={filterState.validateStatus}
        extra={horizontalAutoHint ? undefined : formItemExtra}
      >
        {horizontalAutoHint ? (
          <Tooltip title={formItemExtra} trigger={['hover', 'focus']}>
            {selectControl}
          </Tooltip>
        ) : (
          selectControl
        )}
      </FormItem>
    </FilterPluginStyle>
  );
}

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
  forwardRef,
  ForwardedRef,
  FocusEvent,
  ReactElement,
  RefObject,
  UIEvent,
  useEffect,
  useMemo,
  useContext,
  useState,
  useRef,
  useCallback,
  useImperativeHandle,
  ClipboardEvent,
} from 'react';

import { t } from '@apache-superset/core/translation';
import { ConfigProvider } from 'antd';
import {
  ensureIsArray,
  usePrevious,
  getClientErrorObject,
} from '@superset-ui/core';
import {
  BaseOptionType,
  DefaultOptionType,
  LabeledValue as AntdLabeledValue,
  RefSelectProps,
} from 'antd/es/select';
import { debounce, isEqual, uniq } from 'lodash-es';
import { Constants, Icons } from '@superset-ui/core/components';
import {
  getAccessibleName,
  getSelectedLabel,
  getValue,
  hasOption,
  hasSingleValueChanged,
  isLabeledValue,
  isNewOption,
  sortSelectedFirstHelper,
  sortComparatorWithSearchHelper,
  sortComparatorForNoSearchHelper,
  getSuffixIcon,
  dropDownRenderHelper,
  countPopupRows,
  getPopupPlacement,
  handleFilterOptionHelper,
  makeQuoteAwareTokenizer,
  mapOptions,
  getOption,
  isObject,
  splitWithQuoteEscaping,
  stripSurroundingQuotes,
  isEqual as utilsIsEqual,
} from './utils';
import {
  AsyncSelectProps,
  AsyncSelectRef,
  RawValue,
  SelectOptionsPagePromise,
  SelectOptionsType,
  SelectOptionsTypePage,
  SelectProps,
} from './types';
import {
  StyledCheckOutlined,
  StyledContainer,
  StyledError,
  StyledErrorMessage,
  StyledHeader,
  StyledNewOptionBadge,
  StyledSelect,
  StyledStopOutlined,
} from './styles';
import {
  DEFAULT_PAGE_SIZE,
  EMPTY_OPTIONS,
  MAX_TAG_COUNT,
  TOKEN_SEPARATORS,
  DEFAULT_SORT_COMPARATOR,
  DROPDOWN_BUILTIN_PLACEMENTS,
} from './constants';

const Error = ({ error }: { error: string }) => (
  <StyledError>
    <Icons.ExclamationCircleOutlined />{' '}
    <StyledErrorMessage>{error}</StyledErrorMessage>
  </StyledError>
);

const getQueryCacheKey = (value: string, page: number, pageSize: number) =>
  `${value};${page};${pageSize}`;

const normalizeOptionLabel = (label: unknown): string | undefined =>
  typeof label === 'string' || typeof label === 'number'
    ? String(label).trim().toLowerCase()
    : undefined;

const hasMatchingLabel = (
  options: SelectOptionsType,
  label: string | number,
  caseSensitive: boolean,
): boolean =>
  options.some(option =>
    isObject(option) && Array.isArray((option as any).options)
      ? hasMatchingLabel((option as any).options, label, caseSensitive)
      : caseSensitive
        ? utilsIsEqual(option, label, 'label')
        : normalizeOptionLabel(option.label) === normalizeOptionLabel(label),
  );

/**
 * This component is a customized version of the Antdesign 4.X Select component
 * https://ant.design/components/select/.
 * This Select component provides an API that is tested against all the different use cases of Superset.
 * It limits and overrides the existing Antdesign API in order to keep their usage to the minimum
 * and to enforce simplification and standardization.
 * It is divided into two macro categories, Static and Async.
 * The Static type accepts a static array of options.
 * The Async type accepts a promise that will return the options.
 * Each of the categories come with different abilities. For a comprehensive guide please refer to
 * the storybook in @superset-ui/core/components/Select/Select.stories.tsx.
 */
const AsyncSelect = forwardRef(
  (
    {
      allowClear,
      allowNewOptions = false,
      caseSensitiveNewOptionMatching = true,
      ariaLabel,
      'aria-label': ariaLabelProp,
      autoClearSearchValue = true,
      fetchOnlyOnSearch,
      filterOption = true,
      header = null,
      headerPosition = 'top',
      helperText,
      invertSelection = false,
      lazyLoading = true,
      loading,
      mode = 'single',
      name,
      notFoundContent,
      onBlur,
      onError,
      onChange,
      onClear,
      onOpenChange,
      onDeselect,
      onSearch,
      onSelect,
      optionFilterProps = ['label', 'value'],
      options,
      pageSize = DEFAULT_PAGE_SIZE,
      placeholder = t('Select ...'),
      showSearch = true,
      sortComparator = DEFAULT_SORT_COMPARATOR,
      tokenSeparators = TOKEN_SEPARATORS,
      value,
      getPopupContainer,
      oneLine,
      maxTagCount: propsMaxTagCount,
      ...props
    }: AsyncSelectProps,
    ref: ForwardedRef<AsyncSelectRef>,
  ) => {
    const isSingleMode = mode === 'single';
    // AntdThemeProvider can supply a context-aware container (e.g. chart
    // fullscreen); an explicit callback below would otherwise shadow it.
    const { getPopupContainer: configGetPopupContainer, direction } =
      useContext(ConfigProvider.ConfigContext);
    const { componentDisabled } = ConfigProvider.useConfig();
    const shouldShowSearch = allowNewOptions ? true : Boolean(showSearch);
    const [selectValue, setSelectValue] = useState(value);
    const [inputValue, setInputValue] = useState('');
    const [isLoading, setIsLoading] = useState(loading);
    const [error, setError] = useState('');
    const [isDropdownVisible, setIsDropdownVisible] = useState(false);
    const [isInModal, setIsInModal] = useState(false);
    const [popupPlacement, setPopupPlacement] = useState<
      'topLeft' | 'topRight'
    >();
    const selectContainerRef = useRef<HTMLDivElement>(null);
    const [page, setPage] = useState(0);
    const [totalCount, setTotalCount] = useState(0);
    const [loadingEnabled, setLoadingEnabled] = useState(!lazyLoading);
    const [allValuesLoaded, setAllValuesLoaded] = useState(false);
    const selectValueRef = useRef(selectValue);
    const fetchedQueries = useRef(new Map<string, number>());
    const initialOptionsRef = useRef<SelectOptionsType>(EMPTY_OPTIONS);
    const inputValueRef = useRef('');
    // Counts fetches whose `.finally` has not yet run. Loading is cleared only
    // when this drops to 0, so a stale response (which returns early without
    // updating selectOptions) cannot flip the spinner off while a newer
    // request is still pending.
    const inFlightFetchesRef = useRef(0);
    const mappedMode = isSingleMode ? undefined : 'multiple';

    const reconcileTokensRef = useRef<(tokens: string[]) => void>(() => {});
    const fullSelectOptionsRef = useRef<SelectOptionsType>(EMPTY_OPTIONS);
    // Every option any fetch has returned, keyed by value. A selection only
    // stores { label, value }, so when a selected value is missing from the
    // loaded options (e.g. it was picked or pasted from search results that
    // have since been replaced) the option rebuilt for it is completed from
    // here and keeps its aria-label, title and filter props.
    const seenOptionsRef = useRef(
      new Map<ReturnType<typeof getValue>, SelectOptionsType[number]>(),
    );

    const quoteAwareTokenSeparators = useMemo(() => {
      const tokenize = makeQuoteAwareTokenizer(tokenSeparators);
      return (input: string) => {
        const tokens = tokenize(input);
        if (tokens.length !== 1 || tokens[0] !== input) {
          reconcileTokensRef.current(tokens);
        }
        return tokens;
      };
    }, [tokenSeparators]);

    const allowFetch = !fetchOnlyOnSearch || inputValue;
    const [maxTagCount, setMaxTagCount] = useState(
      propsMaxTagCount ?? MAX_TAG_COUNT,
    );
    const [onChangeCount, setOnChangeCount] = useState(0);
    const previousChangeCount = usePrevious(onChangeCount, 0);

    const fireOnChange = useCallback(
      () => setOnChangeCount(onChangeCount + 1),
      [onChangeCount],
    );

    useEffect(() => {
      if (oneLine) {
        setMaxTagCount(isDropdownVisible ? 0 : 1);
      }
    }, [isDropdownVisible, oneLine]);

    useEffect(() => {
      selectValueRef.current = selectValue;
    }, [selectValue]);

    useEffect(() => {
      inputValueRef.current = inputValue;
    }, [inputValue]);

    const sortSelectedFirst = useCallback(
      (a: AntdLabeledValue, b: AntdLabeledValue) =>
        sortSelectedFirstHelper(a, b, selectValueRef.current),
      [],
    );

    const sortComparatorWithSearch = useCallback(
      (a: AntdLabeledValue, b: AntdLabeledValue) =>
        sortComparatorWithSearchHelper(
          a,
          b,
          inputValue,
          sortSelectedFirst,
          sortComparator,
        ),
      [inputValue, sortComparator, sortSelectedFirst],
    );

    const sortComparatorForNoSearch = useCallback(
      (a: AntdLabeledValue, b: AntdLabeledValue) =>
        sortComparatorForNoSearchHelper(
          a,
          b,
          sortSelectedFirst,
          sortComparator,
        ),
      [sortComparator, sortSelectedFirst],
    );

    const [selectOptions, setSelectOptions] =
      useState<SelectOptionsType>(EMPTY_OPTIONS);

    const isRedundantNewOption = useCallback(
      (
        opt: DefaultOptionType | AntdLabeledValue,
        incomingData: SelectOptionsType,
        currentValue: typeof selectValue,
      ) => {
        if (!isNewOption(opt)) {
          return false;
        }
        // A differently cased new option the user already picked stays.
        if (
          !caseSensitiveNewOptionMatching &&
          hasOption(opt.value as string | number, currentValue)
        ) {
          return false;
        }
        const label =
          typeof opt.label === 'string' || typeof opt.label === 'number'
            ? opt.label
            : undefined;
        return (
          label !== undefined &&
          hasMatchingLabel(incomingData, label, caseSensitiveNewOptionMatching)
        );
      },
      [caseSensitiveNewOptionMatching],
    );

    // add selected values to options list if they are not in it, keeping any
    // extra option props (aria-label, title, filter props) a labeled value has
    const fullSelectOptions = useMemo(() => {
      const missingValues: SelectOptionsType = ensureIsArray(selectValue)
        .filter(opt => !hasOption(getValue(opt), selectOptions))
        .map(opt =>
          isLabeledValue(opt)
            ? { ...seenOptionsRef.current.get(opt.value), ...opt }
            : { value: opt, label: String(opt) },
        );
      const combined =
        missingValues.length > 0
          ? missingValues.concat(selectOptions)
          : selectOptions;
      if (caseSensitiveNewOptionMatching) {
        return combined;
      }
      // A new option kept while selected becomes redundant once deselected.
      const serverOptions = combined.filter(opt => !isNewOption(opt));
      return combined.filter(
        opt => !isRedundantNewOption(opt, serverOptions, selectValue),
      );
    }, [
      caseSensitiveNewOptionMatching,
      isRedundantNewOption,
      selectOptions,
      selectValue,
    ]);

    const handleOnSelect: SelectProps['onSelect'] = (selectedItem, option) => {
      if (isSingleMode) {
        // on select is fired in single value mode if the same value is selected
        const valueChanged = !utilsIsEqual(
          selectedItem,
          selectValue as RawValue | AntdLabeledValue,
          'value',
        );
        setSelectValue(selectedItem);
        if (valueChanged) {
          fireOnChange();
        }
      } else {
        setSelectValue(previousState => {
          const array = ensureIsArray(previousState);
          const value = getValue(selectedItem);
          // Tokenized values can contain duplicated values
          if (!hasOption(value, array)) {
            const result = [...array, selectedItem];
            return isLabeledValue(selectedItem)
              ? (result as AntdLabeledValue[])
              : (result as (string | number)[]);
          }
          return previousState;
        });
        fireOnChange();
      }
      if (autoClearSearchValue) {
        setInputValue('');
        if (fetchOnlyOnSearch) {
          setSelectOptions([]);
        }
      }
      onSelect?.(selectedItem, option);
    };

    // The underlying Select silently drops tokens it cannot match against the
    // rendered options. That happens whenever tokenization outpaces the
    // debounced option registration, e.g. dead-key keyboard layouts deliver a
    // closing quote and a separator in a single input event.
    reconcileTokensRef.current = (tokens: string[]) => {
      if (isSingleMode || !allowNewOptions) {
        return;
      }
      setTimeout(() => {
        tokens.forEach(token => {
          const matched = getOption(token, fullSelectOptionsRef.current, true);
          const matchedValue = isObject(matched) ? matched.value : matched;
          if (hasOption(matchedValue ?? token, selectValueRef.current)) {
            return;
          }
          const option = isObject(matched)
            ? (matched as AntdLabeledValue)
            : { label: token, value: token, isNewOption: true };
          if (!matched) {
            setSelectOptions(previous =>
              hasOption(token, previous, true)
                ? previous
                : [option, ...previous],
            );
          }
          handleOnSelect(
            { label: option.label, value: option.value } as AntdLabeledValue,
            option as AntdLabeledValue,
          );
        });
      });
    };

    const handleOnDeselect: SelectProps['onDeselect'] = (value, option) => {
      if (Array.isArray(selectValue)) {
        if (isLabeledValue(value)) {
          const array = selectValue as AntdLabeledValue[];
          setSelectValue(
            array.filter(element => element.value !== value.value),
          );
        } else {
          const array = selectValue as (string | number)[];
          setSelectValue(array.filter(element => element !== value));
        }
        // removes new option
        if (isNewOption(option)) {
          const targetVal = getValue(value);
          setSelectOptions(
            fullSelectOptions.filter(
              opt =>
                getValue(opt.value) !== targetVal && opt.label !== targetVal,
            ),
          );
        }
      }
      fireOnChange();
      onDeselect?.(value, option);
    };

    const internalOnError = useCallback(
      (response: Response) =>
        getClientErrorObject(response).then(e => {
          const { error } = e;
          setError(error);

          if (onError) {
            onError(error);
          }
        }),
      [onError],
    );

    fullSelectOptionsRef.current = fullSelectOptions;

    const mergeData = useCallback(
      (data: SelectOptionsType) => {
        let mergedData: SelectOptionsType = [];
        if (data && Array.isArray(data) && data.length) {
          // unique option values should always be case sensitive so don't lowercase
          const dataValues = new Set(data.map(opt => opt.value));
          // merges with existing and creates unique options
          setSelectOptions(prevOptions => {
            mergedData = prevOptions
              .filter(previousOption => {
                if (dataValues.has(previousOption.value)) {
                  return false;
                }
                if (
                  isRedundantNewOption(
                    previousOption,
                    data,
                    selectValueRef.current,
                  )
                ) {
                  return false;
                }
                return true;
              })
              .concat(data)
              // Forward-compat: TS 6.0 infers stricter antd option types; widen
              // the comparator to accept the broader DefaultOptionType shape.
              .sort(
                sortComparatorForNoSearch as unknown as (
                  a: BaseOptionType | DefaultOptionType,
                  b: BaseOptionType | DefaultOptionType,
                ) => number,
              );
            return mergedData;
          });
        }
        return mergedData;
      },
      [isRedundantNewOption, sortComparatorForNoSearch],
    );

    // All fetches go through here so every option returned is remembered.
    const fetchAndRememberOptions = useCallback(
      (search: string, page: number, size: number) =>
        (options as SelectOptionsPagePromise)(search, page, size).then(
          (result: SelectOptionsTypePage) => {
            result.data.forEach(opt =>
              seenOptionsRef.current.set(opt.value, opt),
            );
            return result;
          },
        ),
      [options],
    );

    const fetchPage = useMemo(
      () => (search: string, page: number) => {
        setPage(page);
        // A previous fetch may have left an error on screen. Clear it before
        // any early return so a page served from cache, or from an already
        // complete option set, is not shown next to a stale error.
        setError('');
        if (allValuesLoaded) {
          setIsLoading(false);
          return;
        }
        const key = getQueryCacheKey(search, page, pageSize);
        const cachedCount = fetchedQueries.current.get(key);
        if (cachedCount !== undefined) {
          setTotalCount(cachedCount);
          setIsLoading(false);
          return;
        }
        setIsLoading(true);

        inFlightFetchesRef.current += 1;
        fetchAndRememberOptions(search, page, pageSize)
          .then(({ data, totalCount }: SelectOptionsTypePage) => {
            // Drop responses whose search arg no longer matches the user's
            // current input — otherwise a slow base fetch can land after a
            // search fetch (or a stale debounced search after a clear) and
            // re-pollute the dropdown via mergeData / search-replace. Search
            // responses are never cached in fetchedQueries: the cache stores
            // only totalCount, so a cache hit would short-circuit the fetch
            // and leave selectOptions stale (e.g. after restore-on-clear).
            // Re-issuing the search is cheap and correct.
            const matchesCurrentSearch = inputValueRef.current === search;
            if (search && !matchesCurrentSearch) {
              return;
            }
            if (!search) {
              // Accumulate base pages in a ref independent of selectOptions
              // (during an active search, selectOptions holds search results
              // and is not a safe accumulator). The accumulator is kept up
              // to date even when this response landed during a search, so
              // restore-on-clear has a complete snapshot. We don't sort here
              // — restore-on-clear sorts a copy at consumption time, and the
              // live selectOptions path below goes through mergeData which
              // sorts there. Sorting here too would double the per-page sort
              // cost on large cached option sets.
              const dataValues = new Set(data.map(opt => opt.value));
              const accumulated = initialOptionsRef.current
                .filter(opt => !dataValues.has(opt.value))
                .concat(data);
              initialOptionsRef.current = accumulated;
              if (!fetchOnlyOnSearch && accumulated.length >= totalCount) {
                setAllValuesLoaded(true);
                // Once every base value is loaded, searches are served by
                // client-side filtering (fetchPage short-circuits), so the
                // full set must reach the live options even when this
                // response lands mid-search — otherwise the dropdown stays
                // empty for the active search.
                if (!matchesCurrentSearch) {
                  mergeData(accumulated);
                }
              }
              fetchedQueries.current.set(key, totalCount);
              if (matchesCurrentSearch) {
                // No active search — push to live selectOptions and update
                // totalCount. When matchesCurrentSearch is false, the user
                // is mid-search; leave the search's totalCount in place so
                // pagination math stays correct.
                mergeData(data);
                setTotalCount(totalCount);
              }
            } else if (page === 0) {
              // Replace cached options with server results; preserve
              // optimistic isNewOption entries inserted by handleOnSearch
              // so allowNewOptions users can still click the value they
              // typed when the server returns no match.
              setSelectOptions(prevOptions => {
                const dataValues = new Set(data.map(opt => opt.value));
                const preservedNew = prevOptions.filter(
                  opt =>
                    isNewOption(opt) &&
                    !dataValues.has(opt.value) &&
                    !isRedundantNewOption(opt, data, selectValueRef.current),
                );
                return preservedNew
                  .concat(data)
                  .sort(sortComparatorForNoSearch);
              });
              setTotalCount(totalCount);
            } else {
              // page > 0 during an active search — append normally.
              mergeData(data);
              setTotalCount(totalCount);
            }
          })
          .catch((response: Response) => {
            // Mirror the results guard above: a failure belonging to a search
            // the user has since moved on from must not replace the outcome
            // of the fetch that superseded it. Base fetches (search === '')
            // are exempt exactly as their results are — they maintain the
            // accumulator and allValuesLoaded, so their failures must stay
            // visible even when they land mid-search. The consumer's onError
            // is skipped along with the banner for superseded searches.
            if (search && inputValueRef.current !== search) {
              return undefined;
            }
            return internalOnError(response);
          })
          .finally(() => {
            inFlightFetchesRef.current = Math.max(
              0,
              inFlightFetchesRef.current - 1,
            );
            if (inFlightFetchesRef.current === 0) {
              setIsLoading(false);
            }
          });
      },
      [
        allValuesLoaded,
        fetchOnlyOnSearch,
        isRedundantNewOption,
        mergeData,
        internalOnError,
        fetchAndRememberOptions,
        pageSize,
        sortComparatorForNoSearch,
      ],
    );

    const debouncedFetchPage = useMemo(
      () => debounce(fetchPage, Constants.SLOW_DEBOUNCE),
      [fetchPage],
    );

    const searchStateRef = useRef({
      allowNewOptions,
      caseSensitiveNewOptionMatching,
      fullSelectOptions,
      selectValue,
      allValuesLoaded,
      loadingEnabled,
      fetchOnlyOnSearch,
      pageSize,
      onSearch,
    });

    useEffect(() => {
      searchStateRef.current = {
        allowNewOptions,
        caseSensitiveNewOptionMatching,
        fullSelectOptions,
        selectValue,
        allValuesLoaded,
        loadingEnabled,
        fetchOnlyOnSearch,
        pageSize,
        onSearch,
      };
    });

    const handleOnSearch = useMemo(
      () =>
        debounce((search: string) => {
          const {
            allowNewOptions,
            caseSensitiveNewOptionMatching,
            fullSelectOptions,
            selectValue,
            allValuesLoaded,
            loadingEnabled,
            fetchOnlyOnSearch,
            pageSize,
            onSearch,
          } = searchStateRef.current;

          const searchValue = search.trim();

          if (allowNewOptions) {
            const unquotedSearch = stripSurroundingQuotes(searchValue);
            const cleanSelectOptions = fullSelectOptions.filter(
              opt => !isNewOption(opt) || hasOption(opt.value, selectValue),
            );
            // Unselected new options from earlier keystrokes are excluded, so
            // correcting the casing of the search still offers a new option.
            const hasMatch = caseSensitiveNewOptionMatching
              ? hasOption(unquotedSearch, fullSelectOptions, true)
              : hasMatchingLabel(cleanSelectOptions, unquotedSearch, false);
            const newOption = unquotedSearch &&
              !hasMatch && {
                label: unquotedSearch,
                value: unquotedSearch,
                isNewOption: true,
              };
            const newOptions = newOption
              ? [newOption, ...cleanSelectOptions]
              : cleanSelectOptions;
            setSelectOptions(newOptions);
          }

          if (
            !allValuesLoaded &&
            loadingEnabled &&
            !fetchedQueries.current.has(
              getQueryCacheKey(searchValue, 0, pageSize),
            )
          ) {
            // if fetch only on search but search value is empty, then should not be
            // in loading state
            setIsLoading(!(fetchOnlyOnSearch && !searchValue));
          }

          setInputValue(search);
          onSearch?.(searchValue);
        }, Constants.FAST_DEBOUNCE),
      [],
    );

    useEffect(
      () => () => {
        handleOnSearch.cancel?.();
      },
      [handleOnSearch],
    );

    const handlePagination = (e: UIEvent<HTMLElement>) => {
      const vScroll = e.currentTarget;
      const thresholdReached =
        vScroll.scrollTop > (vScroll.scrollHeight - vScroll.offsetHeight) * 0.7;
      const hasMoreData = page * pageSize + pageSize < totalCount;

      if (!isLoading && hasMoreData && thresholdReached) {
        const newPage = page + 1;
        fetchPage(inputValue, newPage);
      }
    };

    const handleFilterOption = (search: string, option: AntdLabeledValue) =>
      handleFilterOptionHelper(search, option, optionFilterProps, filterOption);

    const handleOnDropdownVisibleChange = (isDropdownVisible: boolean) => {
      setIsDropdownVisible(isDropdownVisible);
      if (isDropdownVisible) {
        // Done is offered only inside a modal, where a click away from the
        // popup can land outside the modal and close it.
        setIsInModal(
          Boolean(selectContainerRef.current?.closest('.ant-modal-container')),
        );
        // Inside a modal, open upward if the popup would cover the footer.
        // Options load only after opening; size for a full page until then.
        setPopupPlacement(
          getPopupPlacement(
            selectContainerRef.current,
            fullSelectOptions.length
              ? countPopupRows(fullSelectOptions, helperText)
              : pageSize,
            direction,
          ),
        );
      }

      // loading is enabled when dropdown is open,
      // disabled when dropdown is closed
      if (loadingEnabled !== isDropdownVisible) {
        setLoadingEnabled(isDropdownVisible);
      }
      // when closing dropdown, always reset loading state
      if (!isDropdownVisible && isLoading) {
        // delay is for the animation of closing the dropdown
        // so the dropdown doesn't flash between "Loading..." and "No data"
        // before closing.
        setTimeout(() => {
          setIsLoading(false);
        }, 250);
      }
      // if no search input value, force sort options because it won't be sorted by
      // `filterSort`.
      if (isDropdownVisible && !inputValue && selectOptions.length > 1) {
        const sortedOptions = selectOptions
          .slice()
          // Forward-compat: see note in mergeData above.
          .sort(
            sortComparatorForNoSearch as unknown as (
              a: BaseOptionType | DefaultOptionType,
              b: BaseOptionType | DefaultOptionType,
            ) => number,
          );
        if (!isEqual(sortedOptions, selectOptions)) {
          setSelectOptions(sortedOptions);
        }
      }

      if (onOpenChange) {
        onOpenChange(isDropdownVisible);
      }
    };

    const closeDropdown = () => handleOnDropdownVisibleChange(false);

    // With `open` controlled (inside a modal), antd does not report closing
    // when the select becomes disabled while open, so sync the state here.
    // A select can be disabled by its own prop or by antd context
    // (ConfigProvider, Form).
    const isDisabled = props.disabled ?? componentDisabled;
    useEffect(() => {
      if (isInModal && isDisabled && isDropdownVisible) {
        handleOnDropdownVisibleChange(false);
      }
      // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [isDisabled]);

    const popupRender = (
      originNode: ReactElement & { ref?: RefObject<HTMLElement> },
    ) =>
      dropDownRenderHelper(
        originNode,
        isDropdownVisible,
        isLoading,
        fullSelectOptions.length,
        helperText,
        error ? <Error error={error} /> : undefined,
        undefined,
        isInModal && !isSingleMode ? closeDropdown : undefined,
      );

    const handleClear = () => {
      setSelectValue(undefined);
      if (onClear) {
        onClear();
      }
      fireOnChange();
    };

    const handleOnBlur = (event: FocusEvent<HTMLElement>) => {
      setInputValue('');
      onBlur?.(event);
    };

    useEffect(() => {
      if (onChangeCount !== previousChangeCount) {
        const array = ensureIsArray(selectValue);
        const set = new Set(array.map(getValue));
        const options = mapOptions(
          fullSelectOptions.filter(opt => set.has(opt.value)),
        );
        if (isSingleMode) {
          // @ts-expect-error
          onChange?.(selectValue, options[0]);
        } else {
          // @ts-expect-error
          onChange?.(array, options);
        }
      }
    }, [
      fullSelectOptions,
      isSingleMode,
      onChange,
      onChangeCount,
      previousChangeCount,
      selectValue,
    ]);

    useEffect(() => {
      // when `options` list is updated from component prop, reset states
      fetchedQueries.current.clear();
      setAllValuesLoaded(false);
      setSelectOptions(EMPTY_OPTIONS);
      initialOptionsRef.current = EMPTY_OPTIONS;
    }, [options]);

    useEffect(() => {
      setSelectValue(value);
    }, [value]);

    // Stop the invocation of the debounced function after unmounting
    useEffect(
      () => () => {
        debouncedFetchPage.cancel();
      },
      [debouncedFetchPage],
    );

    const previousInputValue = usePrevious(inputValue, '');
    useEffect(() => {
      if (loadingEnabled && allowFetch) {
        // trigger fetch every time inputValue changes
        if (inputValue) {
          debouncedFetchPage(inputValue, 0);
        } else {
          // Cancel any pending debounced search fetch so it can't fire after
          // we've already restored the base list.
          debouncedFetchPage.cancel();
          // On returning to empty input after a search, restore the cached
          // base options so the dropdown shows the original page-0 list
          // instead of the stale search results.
          if (previousInputValue && initialOptionsRef.current.length > 0) {
            setSelectOptions(
              [...initialOptionsRef.current].sort(sortComparatorForNoSearch),
            );
          }
          fetchPage('', 0);
        }
      }
    }, [
      loadingEnabled,
      fetchPage,
      allowFetch,
      inputValue,
      previousInputValue,
      debouncedFetchPage,
      sortComparatorForNoSearch,
    ]);

    useEffect(() => {
      if (loading !== undefined && loading !== isLoading) {
        setIsLoading(loading);
      }
    }, [isLoading, loading]);

    const clearCache = () => {
      fetchedQueries.current.clear();
      initialOptionsRef.current = EMPTY_OPTIONS;
      setAllValuesLoaded(false);
    };

    useImperativeHandle(ref, () => {
      const current =
        ref && typeof ref !== 'function' && ref.current
          ? (ref.current as RefSelectProps)
          : ({} as RefSelectProps);
      return {
        ...current,
        clearCache,
      };
    }, [ref]);

    const getPastedTextValue = useCallback(
      async (text: string) => {
        // An option with a React label has no text to compare the paste
        // against, so match the plain text its caller put in `title`.
        const findByText = (data: SelectOptionsType) =>
          data.find(
            item =>
              (typeof item.label === 'string' ? item.label : item.title) ===
              text,
          );
        let option =
          getOption(text, fullSelectOptions, true) ??
          findByText(fullSelectOptions);
        if (!option && !allValuesLoaded) {
          option = await fetchAndRememberOptions(text, 0, pageSize).then(
            ({ data }: SelectOptionsTypePage) => findByText(data),
          );
        }
        if (!option && !allowNewOptions) {
          return undefined;
        }
        const value: AntdLabeledValue = {
          label: text,
          value: text,
        };
        if (option) {
          value.label = isObject(option) ? option.label : option;
          value.value = isObject(option) ? option.value! : option;
        }
        return value;
      },
      [
        allValuesLoaded,
        allowNewOptions,
        fetchAndRememberOptions,
        fullSelectOptions,
        pageSize,
      ],
    );

    const onPaste = async (e: ClipboardEvent<HTMLInputElement>) => {
      const pastedText = e.clipboardData.getData('text');
      if (isSingleMode) {
        const value = await getPastedTextValue(pastedText);
        if (value !== undefined) {
          const valueChanged = hasSingleValueChanged(
            value,
            selectValueRef.current as RawValue | AntdLabeledValue,
          );
          setSelectValue(value);
          if (valueChanged) {
            fireOnChange();
          }
        }
      } else {
        // Superset's prop is the array form; antd receives the function form
        const separators = Array.isArray(tokenSeparators)
          ? tokenSeparators
          : [];
        const array = uniq(splitWithQuoteEscaping(pastedText, separators));
        const values = (
          await Promise.all(array.map(item => getPastedTextValue(item)))
        ).filter(item => item !== undefined) as AntdLabeledValue[];
        const newValues = values.filter(
          value => !hasOption(value.value, selectValueRef.current),
        );
        if (newValues.length > 0) {
          setSelectValue(previous => [
            ...((previous || []) as AntdLabeledValue[]),
            ...newValues.filter(value => !hasOption(value.value, previous)),
          ]);
          fireOnChange();
        }
      }
    };

    // The selected label is appended to the name so that assistive technology
    // announces "Name: Label" for a single selection.
    const accessibleName = getAccessibleName(
      ariaLabel || ariaLabelProp || name,
      isSingleMode
        ? getSelectedLabel(selectValue, fullSelectOptions)
        : undefined,
    );

    return (
      <StyledContainer ref={selectContainerRef} headerPosition={headerPosition}>
        {header && (
          <StyledHeader headerPosition={headerPosition}>{header}</StyledHeader>
        )}
        <StyledSelect
          allowClear={!isLoading && allowClear}
          aria-label={accessibleName}
          data-test={ariaLabel || name}
          autoClearSearchValue={autoClearSearchValue}
          popupRender={popupRender}
          placement={popupPlacement}
          // Controlled inside a modal so the multi-select "Done" action can
          // close the popup; a mousedown inside it would otherwise keep it open.
          open={isInModal ? isDropdownVisible : undefined}
          // Forward-compat: TS 6.0 infers stricter antd option types; local
          // helpers typed against AntdLabeledValue are behaviorally compatible
          // with the broader BaseOptionType/DefaultOptionType antd expects.
          filterOption={
            handleFilterOption as unknown as (
              search: string,
              option?: BaseOptionType | DefaultOptionType,
            ) => boolean
          }
          filterSort={
            sortComparatorWithSearch as unknown as (
              a: BaseOptionType | DefaultOptionType,
              b: BaseOptionType | DefaultOptionType,
            ) => number
          }
          getPopupContainer={
            getPopupContainer ||
            ((triggerNode: HTMLElement) =>
              (triggerNode?.closest('.ant-modal-container') as HTMLElement) ||
              configGetPopupContainer?.(triggerNode) ||
              document.body)
          }
          headerPosition={headerPosition}
          labelInValue
          maxTagCount={maxTagCount}
          mode={mappedMode}
          notFoundContent={isLoading ? t('Loading...') : notFoundContent}
          onBlur={handleOnBlur}
          // Forward-compat: TS 6.0 narrows the Select value type handed to
          // SelectHandler; our local handlers already accept the broader union.
          onDeselect={
            handleOnDeselect as unknown as (
              value: unknown,
              option: BaseOptionType | DefaultOptionType,
            ) => void
          }
          onOpenChange={handleOnDropdownVisibleChange}
          // @ts-expect-error antd Select does not declare onPaste on its prop
          // surface, but the underlying input accepts it and we rely on that.
          onPaste={onPaste}
          onPopupScroll={handlePagination}
          onSearch={shouldShowSearch ? handleOnSearch : undefined}
          onSelect={
            handleOnSelect as unknown as (
              value: unknown,
              option: BaseOptionType | DefaultOptionType,
            ) => void
          }
          onClear={handleClear}
          options={fullSelectOptions}
          // Filtering goes through `filterOption`, so antd only reads this to
          // match a typed token such as `Jane Smith,` to an option. Like the
          // paste path, that lets an option with a React label match on the
          // plain text its caller put in `title`.
          optionFilterProp="title"
          optionRender={option =>
            isNewOption(option.data) || isNewOption(option) ? (
              <>
                {option.label || option.value}
                <StyledNewOptionBadge data-test="new-option-badge">
                  {t('New')}
                </StyledNewOptionBadge>
              </>
            ) : (
              option.label || option.value
            )
          }
          placeholder={placeholder}
          showSearch={shouldShowSearch}
          tokenSeparators={quoteAwareTokenSeparators}
          builtinPlacements={DROPDOWN_BUILTIN_PLACEMENTS}
          value={selectValue}
          suffixIcon={getSuffixIcon(
            isLoading,
            shouldShowSearch,
            isDropdownVisible,
          )}
          menuItemSelectedIcon={
            invertSelection ? (
              <StyledStopOutlined iconSize="m" aria-label="stop" />
            ) : (
              <StyledCheckOutlined iconSize="m" aria-label="check" />
            )
          }
          oneLine={oneLine}
          {...props}
          ref={ref}
        />
      </StyledContainer>
    );
  },
);

export default AsyncSelect;

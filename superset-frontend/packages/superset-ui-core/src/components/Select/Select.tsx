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
  FocusEvent,
  RefObject,
  useEffect,
  useMemo,
  useContext,
  useState,
  useCallback,
  useRef,
  ClipboardEvent,
  Ref,
  ReactElement,
} from 'react';

import { t } from '@apache-superset/core/translation';
import { ConfigProvider } from 'antd';
import { ensureIsArray, formatNumber, usePrevious } from '@superset-ui/core';
import { Constants } from '@superset-ui/core/components';
import {
  BaseOptionType,
  DefaultOptionType,
  LabeledValue as AntdLabeledValue,
  RefSelectProps,
} from 'antd/es/select';
import { debounce, isEqual, uniq } from 'lodash-es';
import {
  dropDownRenderHelper,
  countPopupRows,
  getPopupPlacement,
  getOption,
  getSuffixIcon,
  getValue,
  handleFilterOptionHelper,
  hasOption,
  hasSingleValueChanged,
  isLabeledValue,
  isNewOption,
  isObject,
  makeQuoteAwareTokenizer,
  mapOptions,
  mapValues,
  sortComparatorWithSearchHelper,
  sortSelectedFirstHelper,
  splitWithQuoteEscaping,
  stripSurroundingQuotes,
  isEqual as utilsIsEqual,
} from './utils';
import { RawValue, SelectOptionsType, SelectProps } from './types';
import {
  StyledCheckOutlined,
  StyledContainer,
  StyledHeader,
  StyledNewOptionBadge,
  StyledSelect,
  StyledStopOutlined,
} from './styles';
import {
  DEFAULT_SORT_COMPARATOR,
  DROPDOWN_BUILTIN_PLACEMENTS,
  EMPTY_OPTIONS,
  MAX_TAG_COUNT,
  TOKEN_SEPARATORS,
  VIRTUAL_THRESHOLD,
} from './constants';
import { Button } from '../Button';

// An option is eligible for a bulk "Select all" when it carries a truthy value
// and is neither disabled nor the transient "create new option" entry. Shared
// by the count, the visibility gate, and the click handler so they cannot drift.
const isBulkSelectable = (option: SelectOptionsType[number]): boolean =>
  Boolean(option.value) && !option.disabled && !option.isNewOption;

// Grouped option lists nest their selectable entries under `.options`; the group
// headers themselves carry no `value`. Flatten one level so the bulk "Select
// all" machinery targets the actual leaf options rather than the headers. A flat
// list passes through unchanged.
const flattenGroupedOptions = (options: SelectOptionsType): SelectOptionsType =>
  options.flatMap(option =>
    'options' in option && Array.isArray(option.options)
      ? (option.options as SelectOptionsType)
      : option,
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
const Select = forwardRef(
  (
    {
      className,
      allowClear,
      allowNewOptions = false,
      allowNewOptionsOnPaste = false,
      allowSelectAll = true,
      stableSelectAll = false,
      ariaLabel,
      autoClearSearchValue = true,
      filterOption = true,
      header = null,
      headerPosition = 'top',
      helperText,
      invertSelection = false,
      labelInValue = false,
      loading,
      mode = 'single',
      name,
      notFoundContent,
      onBlur,
      onChange,
      onClear,
      onOpenChange,
      onDeselect,
      onSearch,
      onSelect,
      optionFilterProps = ['label', 'value'],
      options,
      placeholder = t('Select ...'),
      showSearch = true,
      sortComparator = DEFAULT_SORT_COMPARATOR,
      tokenSeparators = TOKEN_SEPARATORS,
      value,
      getPopupContainer,
      oneLine,
      maxTagCount: propsMaxTagCount,
      virtual = undefined,
      ...props
    }: SelectProps,
    ref: Ref<RefSelectProps>,
  ) => {
    const isSingleMode = mode === 'single';
    // AntdThemeProvider can supply a context-aware container (e.g. chart
    // fullscreen); an explicit callback below would otherwise shadow it.
    const { getPopupContainer: configGetPopupContainer, direction } =
      useContext(ConfigProvider.ConfigContext);
    const { componentDisabled } = ConfigProvider.useConfig();
    // antd v6 widened `showSearch` to `boolean | SearchConfig`; coerce to a
    // plain boolean for Superset's internal toggles and helpers.
    const shouldShowSearch = allowNewOptions ? true : Boolean(showSearch);
    const [selectValue, setSelectValue] = useState(value);
    const [inputValue, setInputValue] = useState('');
    const [isDropdownVisible, setIsDropdownVisible] = useState(false);
    const [popupPlacement, setPopupPlacement] = useState<
      'topLeft' | 'topRight'
    >();
    const [isSearching, setIsSearching] = useState(false);
    const [visibleOptions, setVisibleOptions] = useState<SelectOptionsType>([]);
    const [onChangeCount, setOnChangeCount] = useState(0);
    const previousChangeCount = usePrevious(onChangeCount, 0);
    const fireOnChange = useCallback(
      () => setOnChangeCount(onChangeCount + 1),
      [onChangeCount],
    );

    const maxTagCount = oneLine
      ? isDropdownVisible
        ? 0
        : 1
      : (propsMaxTagCount ?? MAX_TAG_COUNT);

    // Prevent maxTagCount change during click events to avoid click target disappearing
    const [stableMaxTagCount, setStableMaxTagCount] = useState(maxTagCount);
    const isOpeningRef = useRef(false);
    const selectContainerRef = useRef<HTMLDivElement>(null);
    const [dropdownWidth, setDropdownWidth] = useState<number | true>(true);

    useEffect(() => {
      if (oneLine) {
        if (isDropdownVisible && !isOpeningRef.current) {
          // Mark that we're in the opening process
          isOpeningRef.current = true;
          // Use requestAnimationFrame to ensure DOM has settled after the click
          requestAnimationFrame(() => {
            setStableMaxTagCount(0);
            isOpeningRef.current = false;

            // Measure collapsed width and update dropdown width
            const selectElement =
              selectContainerRef.current?.querySelector('.ant-select');
            if (selectElement) {
              const { width } = selectElement.getBoundingClientRect();
              if (width > 0) {
                setDropdownWidth(width);
              }
            }
          });
          return;
        }
        if (!isDropdownVisible) {
          // When closing, immediately show the first tag
          setStableMaxTagCount(1);
          setDropdownWidth(true); // Reset to default when closing
          isOpeningRef.current = false;
        }
        return;
      }
      setStableMaxTagCount(maxTagCount);
    }, [maxTagCount, isDropdownVisible, oneLine]);

    const mappedMode = isSingleMode ? undefined : 'multiple';

    const reconcileTokensRef = useRef<(tokens: string[]) => void>(() => {});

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

    const sortSelectedFirst = useCallback(
      (a: AntdLabeledValue, b: AntdLabeledValue) =>
        sortSelectedFirstHelper(a, b, selectValue),
      [selectValue],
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
      [inputValue, sortComparator, isDropdownVisible],
    );

    const initialOptions = useMemo(
      () => (Array.isArray(options) ? options.slice() : EMPTY_OPTIONS),
      [options],
    );

    const initialOptionsSorted = useMemo(
      () =>
        initialOptions
          .slice()
          // Forward-compat: TS 6.0 infers stricter antd option types; widen the
          // comparator to accept the broader DefaultOptionType shape.
          .sort(
            sortSelectedFirst as unknown as (
              a: BaseOptionType | DefaultOptionType,
              b: BaseOptionType | DefaultOptionType,
            ) => number,
          ),
      [initialOptions, sortSelectedFirst],
    );

    const [selectOptions, setSelectOptions] =
      useState<SelectOptionsType>(initialOptionsSorted);

    // add selected values to options list if they are not in it
    const fullSelectOptions = useMemo(() => {
      // check to see if selectOptions are grouped
      let groupedOptions: SelectOptionsType;
      if (selectOptions.some(opt => opt.options)) {
        groupedOptions = selectOptions.reduce(
          (acc, group) => [...acc, ...(group.options as SelectOptionsType)],
          [] as SelectOptionsType,
        );
      }
      const missingValues: SelectOptionsType = ensureIsArray(selectValue)
        .filter(
          opt => !hasOption(getValue(opt), groupedOptions || selectOptions),
        )
        .map(opt =>
          isLabeledValue(opt) ? opt : { value: opt, label: String(opt) },
        );
      const result =
        missingValues.length > 0
          ? missingValues.concat(selectOptions)
          : selectOptions;
      return (
        result
          .slice()
          // Forward-compat: see note on initialOptionsSorted.
          .sort(
            sortSelectedFirst as unknown as (
              a: BaseOptionType | DefaultOptionType,
              b: BaseOptionType | DefaultOptionType,
            ) => number,
          )
      );
    }, [selectOptions, selectValue, sortSelectedFirst]);

    const fullSelectOptionsRef = useRef(fullSelectOptions);
    fullSelectOptionsRef.current = fullSelectOptions;
    const selectValueRef = useRef(selectValue);
    selectValueRef.current = selectValue;

    const enabledOptions = useMemo(
      () => visibleOptions.filter(option => !option.disabled),
      [visibleOptions],
    );

    // The full (search-independent) option set flattened to its leaf options, so
    // the stableSelectAll bulk machinery treats grouped columns the same as flat
    // ones. Gated on stableSelectAll so consumers that don't use the feature skip
    // the work; a flat list is returned unchanged either way.
    const flatFullSelectOptions = useMemo(
      () =>
        stableSelectAll
          ? flattenGroupedOptions(fullSelectOptions)
          : EMPTY_OPTIONS,
      [fullSelectOptions, stableSelectAll],
    );

    // The stable, full-set counterpart of enabledOptions: every bulk-selectable
    // option across the entire (search-independent) option set. Used when
    // stableSelectAll is on so the "Select all" action and visibility stay
    // pinned to the full column while a search narrows visibleOptions.
    const fullSelectAllOptions = useMemo(
      () => flatFullSelectOptions.filter(isBulkSelectable),
      [flatFullSelectOptions],
    );

    const selectAllEligible = useMemo(
      () =>
        visibleOptions.filter(
          option =>
            (hasOption(option.value, selectValue) || !option.disabled) &&
            !option.isNewOption,
        ),
      [visibleOptions, selectValue],
    );

    const selectAllEnabled = useMemo(
      () =>
        !isSingleMode &&
        allowSelectAll &&
        selectOptions.length > 0 &&
        // When stableSelectAll is on, gate visibility on the full eligible set
        // so the bulk control does not hide/flicker while a search narrows
        // visibleOptions.
        (stableSelectAll
          ? fullSelectAllOptions.length
          : enabledOptions.length) > 1,
      [
        isSingleMode,
        allowSelectAll,
        selectOptions.length,
        enabledOptions.length,
        stableSelectAll,
        fullSelectAllOptions.length,
      ],
    );

    const selectAllMode = useMemo(
      () =>
        // stableSelectAll adds real values across the full column with no legacy
        // "Select all" sentinel occupying a slot in selectValue, so the
        // eligible+1 phantom detection does not apply. Force it off so a search
        // that narrows selectAllEligible cannot make a normal selection read as
        // the sentinel (which drives the collapsed-tag off-by-one).
        !stableSelectAll &&
        ensureIsArray(selectValue).length === selectAllEligible.length + 1,
      [selectValue, selectAllEligible, stableSelectAll],
    );

    const bulkSelectCounts = useMemo(() => {
      const selectedValuesSet = new Set(
        ensureIsArray(selectValue).map(getValue),
      );
      // When stableSelectAll is on, both counts reduce over the full
      // (search-independent) loaded option set — flattened so grouped columns
      // count their leaf options — so they stay stable and consistent with each
      // other while searching. When it is off, countSource === visibleOptions,
      // so the counts are unchanged for generic consumers.
      const countSource = stableSelectAll
        ? flatFullSelectOptions
        : visibleOptions;
      const selectable = countSource.reduce((acc, option) => {
        // "Select all" only adds, so the post-click count is every eligible
        // option plus any already-selected option that will remain selected
        // (a selected disabled/new option is not toggled off). Falsy-valued
        // options (e.g. the <NULL> option) are never bulk-selectable.
        const willBeSelected =
          isBulkSelectable(option) ||
          (Boolean(option.value) && selectedValuesSet.has(option.value));
        return willBeSelected ? acc + 1 : acc;
      }, 0);
      const deselectable = countSource.reduce((acc, option) => {
        const isSelected = selectedValuesSet.has(option.value);
        return isSelected && !option.disabled ? acc + 1 : acc;
      }, 0);
      return { selectable, deselectable };
    }, [visibleOptions, selectValue, flatFullSelectOptions, stableSelectAll]);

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
          if (!hasOption(value, array)) {
            const result = [...array, selectedItem];
            if (
              result.length === selectAllEligible.length &&
              selectAllEnabled
            ) {
              return isLabeledValue(selectedItem)
                ? ([...result] as AntdLabeledValue[])
                : ([...result] as (string | number)[]);
            }
            return result as AntdLabeledValue[];
          }
          return previousState;
        });
        fireOnChange();
      }
      if (autoClearSearchValue) {
        setInputValue('');
        setIsSearching(false);
        setVisibleOptions(fullSelectOptions);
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
            const addOption = (previous: SelectOptionsType) =>
              hasOption(token, previous, true)
                ? previous
                : [option, ...previous];
            setSelectOptions(addOption);
            setVisibleOptions(addOption);
          }
          handleOnSelect(
            (labelInValue
              ? { label: option.label, value: option.value }
              : option.value) as string | AntdLabeledValue,
            option as AntdLabeledValue,
          );
        });
      });
    };

    const clear = () => {
      if (isSingleMode) {
        setSelectValue(undefined);
      } else {
        setSelectValue(
          fullSelectOptions
            .filter(
              option => option.disabled && hasOption(option.value, selectValue),
            )
            .map(option =>
              labelInValue
                ? {
                    label: option.label,
                    value: option.value,
                  }
                : option.value,
            )
            .filter(
              (val): val is RawValue => val !== null && val !== undefined,
            ),
        );
      }
      fireOnChange();
    };

    const handleOnDeselect: SelectProps['onDeselect'] = (value, option) => {
      if (Array.isArray(selectValue)) {
        const array = (selectValue as AntdLabeledValue[]).filter(
          element => getValue(element) !== getValue(value),
        );
        setSelectValue(array);

        // removes new option
        if (isNewOption(option)) {
          const targetVal = getValue(value);
          const updatedOptions = fullSelectOptions.filter(
            opt => getValue(opt.value) !== targetVal && opt.label !== targetVal,
          );
          setSelectOptions(updatedOptions);
          setVisibleOptions(updatedOptions);
        }
      }
      fireOnChange();
      onDeselect?.(value, option);
    };

    const handleFilterOption = (search: string, option: AntdLabeledValue) =>
      handleFilterOptionHelper(search, option, optionFilterProps, filterOption);

    const stateRef = useRef({
      selectOptions,
      allowNewOptions,
      fullSelectOptions,
      selectValue,
      handleFilterOption,
      onSearch,
    });

    useEffect(() => {
      stateRef.current = {
        selectOptions,
        allowNewOptions,
        fullSelectOptions,
        selectValue,
        handleFilterOption,
        onSearch,
      };
    });

    const handleOnSearch = useMemo(
      () =>
        debounce((search: string) => {
          const {
            selectOptions,
            allowNewOptions,
            fullSelectOptions,
            selectValue,
            handleFilterOption,
            onSearch,
          } = stateRef.current;

          const searchValue = search.trim();
          setIsSearching(!!searchValue);

          let updatedOptions = selectOptions;

          if (allowNewOptions) {
            const optionsWithoutTemporary = ensureIsArray(
              fullSelectOptions,
            ).filter(opt => !opt.isNewOption);
            const unquotedSearch = stripSurroundingQuotes(searchValue);
            const shouldCreateNewOption =
              unquotedSearch &&
              !hasOption(unquotedSearch, optionsWithoutTemporary, true);

            const newOption = shouldCreateNewOption && {
              label: unquotedSearch,
              value: unquotedSearch,
              isNewOption: true,
            };
            const cleanSelectOptions = ensureIsArray(fullSelectOptions).filter(
              opt => !isNewOption(opt) || hasOption(opt.value, selectValue),
            );
            updatedOptions = newOption
              ? [newOption, ...cleanSelectOptions]
              : cleanSelectOptions;
            setSelectOptions(updatedOptions);
          }

          const filteredOptions = updatedOptions
            .map((option: DefaultOptionType) => {
              /*
          If it's a group, filter its nested options and only return it
          if it has matching options
          */
              if ('options' in option && Array.isArray(option.options)) {
                const filteredGroupOptions = option.options.filter(
                  (subOption: AntdLabeledValue) =>
                    handleFilterOption(search, subOption),
                );
                return filteredGroupOptions.length > 0
                  ? { ...option, options: filteredGroupOptions }
                  : null;
              }

              return handleFilterOption(search, option as AntdLabeledValue)
                ? option
                : null;
            })
            .filter((option): option is AntdLabeledValue => option !== null);

          setVisibleOptions(filteredOptions);
          setInputValue(searchValue);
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

    const handleOnDropdownVisibleChange = (isDropdownVisible: boolean) => {
      setIsDropdownVisible(isDropdownVisible);
      if (isDropdownVisible) {
        // Inside a modal, open upward if the popup would cover the footer.
        setPopupPlacement(
          getPopupPlacement(
            selectContainerRef.current,
            countPopupRows(fullSelectOptions, helperText),
            direction,
          ),
        );
      }

      setVisibleOptions(fullSelectOptions);
      // if no search input value, force sort options because it won't be sorted by
      // `filterSort`.
      if (isDropdownVisible && !inputValue && selectOptions.length > 1) {
        if (!isEqual(initialOptionsSorted, selectOptions)) {
          setSelectOptions(initialOptionsSorted);
        }
      }
      if (!isDropdownVisible) {
        setSelectOptions(initialOptionsSorted);
      }
      if (onOpenChange) {
        onOpenChange(isDropdownVisible);
      }
    };

    const handleSelectAll = useCallback(() => {
      if (isSingleMode) return;

      const searchScopedOptions = isSearching
        ? visibleOptions.filter(option => !option.isNewOption)
        : enabledOptions;
      // When stableSelectAll is on, always select the full eligible set
      // regardless of any active search, so "Select all" targets the whole
      // column rather than the search-filtered subset.
      const optionsToSelect = stableSelectAll
        ? fullSelectAllOptions
        : searchScopedOptions;

      const currentValues = ensureIsArray(selectValue);
      const currentValuesSet = new Set(currentValues.map(getValue));

      const newValues = [...currentValues] as RawValue[];
      optionsToSelect.forEach(option => {
        if (
          option.value &&
          !option.disabled &&
          !currentValuesSet.has(option.value)
        ) {
          newValues.push(option.value);
        }
      });

      setSelectValue(newValues);
      fireOnChange();
    }, [
      isSingleMode,
      isSearching,
      visibleOptions,
      enabledOptions,
      stableSelectAll,
      fullSelectAllOptions,
      selectValue,
      fireOnChange,
    ]);

    const handleDeselectAll = useCallback(() => {
      if (isSingleMode) return;

      // In stableSelectAll mode "Clear" removes the whole non-disabled
      // selection across the full loaded set — flattened so grouped columns
      // clear their leaf options, the full-set parallel of enabledOptions — so
      // it matches the `deselectable` count (which counts every selected
      // non-disabled option). Otherwise it clears only the search-scoped visible
      // options.
      const deselectionSource = stableSelectAll
        ? flatFullSelectOptions.filter(option => !option.disabled)
        : enabledOptions;
      const deselectionValues = new Set(
        deselectionSource.map(opt => opt.value),
      );

      const newValues = ensureIsArray(selectValue).filter(item => {
        const itemValue = getValue(item);
        return !deselectionValues.has(itemValue);
      }) as AntdLabeledValue[];

      setSelectValue(newValues);
      fireOnChange();
    }, [
      isSingleMode,
      enabledOptions,
      stableSelectAll,
      flatFullSelectOptions,
      selectValue,
      fireOnChange,
    ]);

    const bulkSelectComponent = useMemo(
      () => (
        <>
          <Button
            type="link"
            buttonStyle="link"
            buttonSize="xsmall"
            disabled={bulkSelectCounts.selectable === 0}
            onMouseDown={e => {
              e.preventDefault();
              e.stopPropagation();
              handleSelectAll();
            }}
          >
            {t('Select all')}{' '}
            {`(${formatNumber('SMART_NUMBER', bulkSelectCounts.selectable)})`}
          </Button>
          <Button
            type="link"
            buttonStyle="link"
            buttonSize="xsmall"
            disabled={bulkSelectCounts.deselectable === 0}
            onMouseDown={e => {
              e.preventDefault();
              e.stopPropagation();
            }}
            onClick={e => {
              e.preventDefault();
              e.stopPropagation();
              handleDeselectAll();
            }}
          >
            {t('Clear')}{' '}
            {`(${formatNumber('SMART_NUMBER', bulkSelectCounts.deselectable)})`}
          </Button>
        </>
      ),
      [
        handleSelectAll,
        handleDeselectAll,
        bulkSelectCounts.selectable,
        bulkSelectCounts.deselectable,
      ],
    );

    const isLoading = loading ?? false;

    const closeDropdown = () => handleOnDropdownVisibleChange(false);

    // With `open` controlled, antd does not report closing when the select
    // becomes disabled while open, so sync the state here. A select can be
    // disabled by its own prop or by antd context (ConfigProvider, Form).
    const isDisabled = props.disabled ?? componentDisabled;
    useEffect(() => {
      if (isDisabled && isDropdownVisible) {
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
        undefined,
        selectAllEnabled ? bulkSelectComponent : undefined,
        isSingleMode ? undefined : closeDropdown,
      );

    const handleClear = () => {
      clear();
      if (onClear) {
        onClear();
      }
    };

    useEffect(() => {
      // when `options` list is updated from component prop, reset states
      setSelectOptions(initialOptions);
      setVisibleOptions(initialOptions);
    }, [initialOptions]);

    useEffect(() => {
      setSelectValue(value);
    }, [value]);

    const handleOnBlur = (event: FocusEvent<HTMLElement>) => {
      setInputValue('');
      onBlur?.(event);
    };

    const handleOnChange = useCallback(
      (values: any, options: any) => {
        // intercept onChange call to handle the select all case
        // if the "select all" option is selected, we want to send all options to the onChange,
        // otherwise we want to remove
        let newValues = values;
        let newOptions = options;
        if (!isSingleMode) {
          if (
            ensureIsArray(values).length === selectAllEligible.length &&
            selectAllMode
          ) {
            const array = selectAllEligible.filter(
              option => hasOption(option.value, selectValue) && option.disabled,
            );
            newValues = mapValues(array, labelInValue);
            newOptions = mapOptions(array);
          }
        }
        onChange?.(newValues, newOptions);
      },
      [
        isSingleMode,
        labelInValue,
        onChange,
        selectAllEligible,
        selectAllMode,
        selectValue,
      ],
    );

    useEffect(() => {
      if (onChangeCount !== previousChangeCount) {
        const array = ensureIsArray(selectValue);
        const set = new Set(array.map(getValue));
        // Flatten grouped columns so the option metadata resolves to the leaf
        // options rather than the value-less group headers (which would leave
        // this array empty). A flat list is returned unchanged.
        // Flatten grouped columns so the option metadata resolves to the leaf
        // options rather than the value-less group headers (which would leave
        // this array empty). A flat list is returned unchanged.
        const options = mapOptions(
          flattenGroupedOptions(fullSelectOptions).filter(opt =>
            set.has(opt.value),
          ),
        );
        if (isSingleMode) {
          handleOnChange(
            selectValue,
            selectValue !== undefined && selectValue !== null
              ? options[0]
              : undefined,
          );
        } else {
          handleOnChange(array, options);
        }
      }
    }, [
      fullSelectOptions,
      handleOnChange,
      isSingleMode,
      onChange,
      onChangeCount,
      previousChangeCount,
      selectValue,
    ]);

    const omittedCount = useMemo(() => {
      const num_selected = ensureIsArray(selectValue).length;
      const num_shown = stableMaxTagCount as number;
      return num_selected - num_shown - (selectAllMode ? 1 : 0);
    }, [stableMaxTagCount, selectAllMode, selectValue]);

    const customMaxTagPlaceholder = () =>
      `+ ${omittedCount > 0 ? omittedCount : 1} ...`;

    // We can't remove the + tag so when Select All
    // is the only item omitted, we subtract one from maxTagCount
    let actualMaxTagCount = stableMaxTagCount;
    if (
      actualMaxTagCount !== 'responsive' &&
      omittedCount === 0 &&
      selectAllMode
    ) {
      actualMaxTagCount -= 1;
    }

    const getPastedTextValue = useCallback(
      (text: string) => {
        const option = getOption(text, fullSelectOptions, true);
        if (!option && !allowNewOptions) {
          return undefined;
        }
        if (labelInValue) {
          const value: AntdLabeledValue = {
            label: text,
            value: text,
          };
          if (option) {
            value.label = isObject(option) ? option.label : option;
            value.value = isObject(option) ? option.value! : option;
          }
          return value;
        }
        return option ? (isObject(option) ? option.value! : option) : text;
      },
      [allowNewOptions, fullSelectOptions, labelInValue],
    );

    const onPaste = (e: ClipboardEvent<HTMLInputElement>) => {
      const pastedText = e.clipboardData.getData('text');
      if (isSingleMode) {
        const value = getPastedTextValue(pastedText);
        if (value !== undefined) {
          const valueChanged = hasSingleValueChanged(
            value,
            selectValue as RawValue | AntdLabeledValue,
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

        const newOptions: SelectOptionsType = [];
        // When `allowNewOptionsOnPaste` is set, accept pasted values that are
        // not in the loaded options even if `allowNewOptions` is false. The
        // full option set is searched server-side and only partially loaded
        // client-side, so a pasted value can legitimately exist in the dataset
        // but fall outside the loaded page.
        const keepUnknownValues = allowNewOptions || allowNewOptionsOnPaste;

        const values = array
          .map(item => {
            const option = getOption(item, fullSelectOptions, true);
            if (!option && keepUnknownValues) {
              const newOption = {
                label: item,
                value: item,
                isNewOption: true,
              };
              newOptions.push(newOption);
              return labelInValue ? { label: item, value: item } : item;
            }
            return getPastedTextValue(item);
          })
          .filter(item => item !== undefined);

        if (values.length > 0) {
          e.preventDefault();
        }

        if (newOptions.length > 0) {
          const updatedOptions = [...fullSelectOptions, ...newOptions];
          setSelectOptions(updatedOptions);
          setVisibleOptions(updatedOptions);
        }
        const newValues = values.filter(
          value => !hasOption(getValue(value), selectValue),
        );
        if (newValues.length > 0) {
          if (labelInValue) {
            setSelectValue(previous => [
              ...((previous || []) as AntdLabeledValue[]),
              ...(newValues as AntdLabeledValue[]),
            ]);
          } else {
            setSelectValue(previous => [
              ...((previous || []) as string[]),
              ...(newValues as string[]),
            ]);
          }
          fireOnChange();
        }
      }
    };

    return (
      <StyledContainer
        ref={selectContainerRef}
        className={className}
        headerPosition={headerPosition}
      >
        {header && (
          <StyledHeader headerPosition={headerPosition}>{header}</StyledHeader>
        )}
        <StyledSelect
          id={name}
          allowClear={!isLoading && allowClear}
          aria-label={
            isSingleMode &&
            isLabeledValue(selectValue) &&
            typeof selectValue.label === 'string'
              ? `${ariaLabel || name}: ${selectValue.label}`
              : ariaLabel || name
          }
          data-test={ariaLabel || name}
          autoClearSearchValue={autoClearSearchValue}
          popupRender={popupRender}
          placement={popupPlacement}
          // Controlled so the multi-select "Done" action can close the popup;
          // a mousedown inside the popup would otherwise keep it open.
          open={isDropdownVisible}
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
          labelInValue={labelInValue}
          maxTagCount={actualMaxTagCount}
          maxTagPlaceholder={customMaxTagPlaceholder}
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
          onPopupScroll={undefined}
          onSearch={shouldShowSearch ? handleOnSearch : undefined}
          onSelect={
            handleOnSelect as unknown as (
              value: unknown,
              option: BaseOptionType | DefaultOptionType,
            ) => void
          }
          onClear={handleClear}
          placeholder={placeholder}
          tokenSeparators={quoteAwareTokenSeparators}
          value={selectValue}
          virtual={
            virtual !== undefined
              ? virtual
              : fullSelectOptions.length > VIRTUAL_THRESHOLD
          }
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
          options={visibleOptions}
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
          oneLine={oneLine}
          popupMatchSelectWidth={oneLine ? dropdownWidth : true}
          builtinPlacements={DROPDOWN_BUILTIN_PLACEMENTS}
          css={props.css}
          {...props}
          showSearch={shouldShowSearch}
          ref={ref}
        />
      </StyledContainer>
    );
  },
);

export default Select;

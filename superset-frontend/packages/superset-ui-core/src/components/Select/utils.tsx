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
import { ensureIsArray } from '@superset-ui/core';
import { ReactElement, RefObject } from 'react';
import { Icons } from '@superset-ui/core/components/Icons';
import { LabeledValue as AntdLabeledValue, SELECT_ALL_VALUE } from '.';
import {
  StyledBulkActionsContainer,
  StyledHelperText,
  StyledLoadingText,
  StyledNewOptionBadge,
  StyledSpin,
} from './styles';
import { Button } from '../Button';
import {
  AntdProps,
  CustomLabeledValue,
  RawValue,
  SelectOptionsType,
  SelectValue,
  V,
} from './types';

export function isObject(value: unknown): value is Record<string, unknown> {
  return (
    value !== null &&
    typeof value === 'object' &&
    Array.isArray(value) === false
  );
}

export function isLabeledValue(value: unknown): value is AntdLabeledValue {
  return isObject(value) && 'value' in value && 'label' in value;
}

export function isNewOption(option: unknown): boolean {
  return isObject(option) && Boolean(option.isNewOption);
}

export function getValue(
  option: string | number | AntdLabeledValue | null | undefined,
) {
  return isLabeledValue(option) ? option.value : option;
}

export function isEqual(
  a: V | CustomLabeledValue,
  b: V | CustomLabeledValue,
  key: string,
) {
  const actualA =
    isObject(a) && key in a ? a[key as keyof CustomLabeledValue] : a;
  const actualB =
    isObject(b) && key in b ? b[key as keyof CustomLabeledValue] : b;

  if (
    (typeof actualA === 'number' &&
      typeof actualB === 'string' &&
      actualB.trim() === '') ||
    (typeof actualB === 'number' &&
      typeof actualA === 'string' &&
      actualA.trim() === '')
  ) {
    return false;
  }

  // When comparing the values we use the equality
  // operator to automatically convert different types
  // eslint-disable-next-line eqeqeq
  if (actualA == actualB) {
    return true;
  }
  if (
    key === 'label' &&
    typeof actualA === 'string' &&
    typeof actualB === 'string'
  ) {
    const trimmedA = actualA.trim();
    const trimmedB = actualB.trim();
    return trimmedA.length > 0 && trimmedA === trimmedB;
  }
  return false;
}

/**
 * Checks whether assigning `nextValue` in single-select mode changes the
 * current selection, distinguishing an empty selection (`null`/`undefined`)
 * from selecting an option whose underlying value is `null`.
 */
export function hasSingleValueChanged(
  nextValue: V | CustomLabeledValue,
  currentValue: V | CustomLabeledValue,
): boolean {
  return (
    currentValue === undefined ||
    currentValue === null ||
    !isEqual(nextValue, currentValue, 'value')
  );
}

export function getOption(
  value: V | CustomLabeledValue,
  options?: V | CustomLabeledValue | (V | CustomLabeledValue)[],
  checkLabel = false,
): V | CustomLabeledValue {
  const optionsArray = ensureIsArray(options);
  const targetValue = (isObject(value) ? value.value : value) as V;
  const targetLabel = (isObject(value) ? value.label : value) as V;
  for (const x of optionsArray) {
    if (
      isEqual(x, targetValue, 'value') ||
      (checkLabel &&
        (isEqual(x, targetLabel, 'label') || isEqual(x, targetValue, 'label')))
    ) {
      return x;
    }
    if (isObject(x) && Array.isArray((x as any).options)) {
      const child = getOption(
        value,
        (x as any).options as (V | CustomLabeledValue)[],
        checkLabel,
      );
      if (child !== undefined) {
        return child;
      }
    }
  }
  return undefined;
}

export function hasOption(
  value: V | CustomLabeledValue,
  options?: V | CustomLabeledValue | (V | CustomLabeledValue)[],
  checkLabel = false,
): boolean {
  return getOption(value, options, checkLabel) !== undefined;
}

/**
 * Finds the leaf option whose value is strictly equal to the given value,
 * descending into grouped options. Unlike `getOption`, a number never matches
 * its string form, as in the selection the Select renders.
 */
const findOptionByStrictValue = (
  value: RawValue | null,
  options: unknown,
): CustomLabeledValue | undefined => {
  for (const option of ensureIsArray(options)) {
    if (isObject(option)) {
      if (Array.isArray(option.options)) {
        const nested = findOptionByStrictValue(value, option.options);
        if (nested) {
          return nested;
        }
      } else if (option.value === value) {
        return option as CustomLabeledValue;
      }
    }
  }
  return undefined;
};

/**
 * Plain-text label of the selected value of a single-mode Select, used to
 * announce the selection in its accessible name. It follows the text the
 * Select renders: the label of the value when it is a labeled value, else the
 * label of the option with the same value (nested options of grouped lists
 * included), else the value itself. A null value is shown only when an option
 * with a null value has a label. Labels that are not plain strings, such as
 * React nodes, are not announced.
 */
export function getSelectedLabel(
  value: SelectValue,
  options?: V | CustomLabeledValue | (V | CustomLabeledValue)[],
): string | undefined {
  if (value === undefined || Array.isArray(value)) {
    return undefined;
  }
  const rawValue = isLabeledValue(value) ? value.value : value;
  if (rawValue === undefined) {
    return undefined;
  }
  let label: unknown = isLabeledValue(value) ? value.label : undefined;
  if (label === undefined) {
    label = findOptionByStrictValue(rawValue, options)?.label;
  }
  if (label === undefined || label === null) {
    label = rawValue === null ? undefined : String(rawValue);
  }
  return typeof label === 'string' && label !== '' ? label : undefined;
}

/**
 * Accessible name of a Select: the name followed by the selected label, e.g.
 * "Color scheme: Superset Colors". A trailing colon on the name is not
 * doubled. A Select without a name is left unnamed here, so that a form
 * `<label>` or `aria-labelledby` keeps naming it instead of an `aria-label`
 * that would hide the field name behind the selected label.
 */
export function getAccessibleName(
  name?: string,
  selectedLabel?: string,
): string | undefined {
  if (!selectedLabel || !name) {
    return name;
  }
  return `${name.replace(/:\s*$/, '')}: ${selectedLabel}`;
}

/**
 * It creates a comparator to check for a specific property.
 * Can be used with string, number, and bigint property values.
 * */
export const propertyComparator =
  (property: string) => (a: AntdLabeledValue, b: AntdLabeledValue) => {
    const propertyA = (a as CustomLabeledValue)[
      property as keyof CustomLabeledValue
    ];
    const propertyB = (b as CustomLabeledValue)[
      property as keyof CustomLabeledValue
    ];
    if (typeof propertyA === 'string' && typeof propertyB === 'string') {
      return propertyA.localeCompare(propertyB);
    }
    if (typeof propertyA === 'number' && typeof propertyB === 'number') {
      return propertyA - propertyB;
    }
    // BIGINT columns can decode to native `bigint` values (see json-bigint
    // parsing of large numeric values). Compare numerically rather than
    // falling through to the string fallback below, which would sort them
    // lexicographically (e.g. "10", "100", "2").
    if (
      (typeof propertyA === 'bigint' || typeof propertyA === 'number') &&
      (typeof propertyB === 'bigint' || typeof propertyB === 'number')
    ) {
      if (propertyA < propertyB) return -1;
      if (propertyA > propertyB) return 1;
      return 0;
    }
    return String(propertyA).localeCompare(String(propertyB)); // fallback to string comparison
  };

export const sortSelectedFirstHelper = (
  a: AntdLabeledValue,
  b: AntdLabeledValue,
  selectValue:
    | string
    | number
    | RawValue[]
    | AntdLabeledValue
    | AntdLabeledValue[]
    | undefined
    | null,
) => {
  if (a.value === SELECT_ALL_VALUE) return -1;
  if (b.value === SELECT_ALL_VALUE) return 1;
  return selectValue && a.value !== undefined && b.value !== undefined
    ? Number(hasOption(b.value, selectValue)) -
        Number(hasOption(a.value, selectValue))
    : 0;
};

export const sortComparatorWithSearchHelper = (
  a: AntdLabeledValue,
  b: AntdLabeledValue,
  inputValue: string,
  sortCallback: (a: AntdLabeledValue, b: AntdLabeledValue) => number,
  sortComparator: (
    a: AntdLabeledValue,
    b: AntdLabeledValue,
    search?: string | undefined,
  ) => number,
) => sortCallback(a, b) || sortComparator(a, b, inputValue);

export const sortComparatorForNoSearchHelper = (
  a: AntdLabeledValue,
  b: AntdLabeledValue,
  sortCallback: (a: AntdLabeledValue, b: AntdLabeledValue) => number,
  sortComparator: (
    a: AntdLabeledValue,
    b: AntdLabeledValue,
    search?: string | undefined,
  ) => number,
) => sortCallback(a, b) || sortComparator(a, b, '');

// use a function instead of component since every rerender of the
// Select component will create a new component
export const getSuffixIcon = (
  isLoading: boolean | undefined,
  showSearch: boolean,
  isDropdownVisible: boolean,
) => {
  if (isLoading) {
    return <StyledSpin size="small" />;
  }
  if (showSearch && isDropdownVisible) {
    return <Icons.SearchOutlined iconSize="s" />;
  }
  return <Icons.DownOutlined iconSize="s" aria-label="down" />;
};

/** Renders a dropdown option, with a badge on the ones typed in by the user. */
export const renderOption: NonNullable<AntdProps['optionRender']> = option =>
  isNewOption(option.data) || isNewOption(option) ? (
    <>
      {option.label || option.value}
      <StyledNewOptionBadge data-test="new-option-badge">
        {t('New')}
      </StyledNewOptionBadge>
    </>
  ) : (
    option.label || option.value
  );

export const dropDownRenderHelper = (
  originNode: ReactElement & { ref?: RefObject<HTMLElement> },
  isDropdownVisible: boolean,
  isLoading: boolean | undefined,
  optionsLength: number,
  helperText: string | undefined,
  errorComponent?: JSX.Element,
  bulkSelectComponents?: JSX.Element,
  onDone?: () => void,
) => {
  if (!isDropdownVisible) {
    originNode.ref?.current?.scrollTo({ top: 0 });
  }
  if (isLoading && optionsLength === 0) {
    return <StyledLoadingText>{t('Loading...')}</StyledLoadingText>;
  }
  if (errorComponent) {
    return errorComponent;
  }

  // remap for accessibility for proper item count
  const accessibilityNode = {
    ...originNode,
    props: {
      ...originNode.props,
      flattenOptions: ensureIsArray(originNode.props.flattenOptions).map(
        (opt: Record<string, any>, idx: number) => ({
          ...opt,
          data: {
            ...opt.data,
            'aria-setsize': originNode.props.flattenOptions?.length || 0,
            'aria-posinset': idx + 1,
          },
        }),
      ),
    },
  };

  return (
    <>
      {helperText && (
        <StyledHelperText role="note">{helperText}</StyledHelperText>
      )}
      {accessibilityNode}
      {(bulkSelectComponents || onDone) && (
        <StyledBulkActionsContainer justify="center" gap="small" wrap>
          {bulkSelectComponents}
          {onDone && (
            <Button
              type="link"
              buttonStyle="link"
              buttonSize="xsmall"
              // Keep focus on the select input while clicking.
              onMouseDown={e => e.preventDefault()}
              onClick={e => {
                e.stopPropagation();
                onDone();
              }}
            >
              {t('Done')}
            </Button>
          )}
        </StyledBulkActionsContainer>
      )}
    </>
  );
};

/**
 * Rows the popup list renders: a grouped option takes one header row plus a
 * row per nested option. A helper text line above the list counts as one
 * more row.
 */
export const countPopupRows = (
  options: SelectOptionsType,
  helperText?: string,
) =>
  options.reduce(
    (rows, option) =>
      rows +
      ('options' in option && Array.isArray(option.options)
        ? 1 + option.options.length
        : 1),
    helperText ? 1 : 0,
  );

// Rough popup height used to decide placement before the popup renders:
// option rows (capped at antd's default listHeight) plus list padding and
// the footer row. Approximations of the default theme.
const ESTIMATED_OPTION_HEIGHT = 32;
const ESTIMATED_POPUP_CHROME = 48;
const MAX_LIST_HEIGHT = 256;

export const estimatePopupHeight = (rowCount: number) =>
  Math.min(Math.max(rowCount, 1) * ESTIMATED_OPTION_HEIGHT, MAX_LIST_HEIGHT) +
  ESTIMATED_POPUP_CHROME;

/**
 * Inside a modal the popup is portalled into `.ant-modal-container`, which
 * also holds the footer, so a downward popup can cover the footer actions
 * (e.g. Save) without ever leaving the viewport, and antd never flips it.
 * Open upward when the space down to the footer is too small and the modal
 * has more room above the trigger; otherwise return undefined to keep
 * antd's default placement. Evaluated once per open so the popup never
 * jumps while the user is picking options.
 */
export const getPopupPlacement = (
  container: Element | null | undefined,
  rowCount: number,
  direction?: string,
): 'topLeft' | 'topRight' | undefined => {
  const trigger = container?.querySelector('.ant-select');
  const modal = trigger?.closest('.ant-modal-container');
  const footer = modal?.querySelector('.ant-modal-footer');
  if (!trigger || !modal || !footer) return undefined;
  const triggerRect = trigger.getBoundingClientRect();
  const spaceBelow = footer.getBoundingClientRect().top - triggerRect.bottom;
  const spaceAbove = triggerRect.top - modal.getBoundingClientRect().top;
  if (spaceBelow >= estimatePopupHeight(rowCount)) return undefined;
  if (spaceAbove <= spaceBelow) return undefined;
  return direction === 'rtl' ? 'topRight' : 'topLeft';
};

// Strips surrounding double quotes from a string, e.g. `"foo"` → `foo`.
export function stripSurroundingQuotes(text: string): string {
  const trimmed = text.trim();
  if (trimmed.length > 1 && trimmed.startsWith('"') && trimmed.endsWith('"')) {
    return trimmed.slice(1, -1).replace(/""/g, '"');
  }
  return trimmed;
}

export const handleFilterOptionHelper = (
  search: string,
  option: AntdLabeledValue,
  optionFilterProps: string[],
  filterOption: boolean | Function,
) => {
  if (typeof filterOption === 'function') {
    return filterOption(search, option);
  }

  if (filterOption === false) {
    return true;
  }

  if (filterOption) {
    const searchValue = stripSurroundingQuotes(search).toLowerCase();
    if (optionFilterProps?.length) {
      return optionFilterProps.some(prop => {
        const propVal = (option as CustomLabeledValue)?.[
          prop as keyof CustomLabeledValue
        ];
        const optionProp = propVal ? String(propVal).trim().toLowerCase() : '';
        return optionProp.includes(searchValue);
      });
    }
  }

  return false;
};

export const mapValues = (
  values: SelectOptionsType,
  labelInValue: boolean,
): (Record<string, any> | any)[] =>
  labelInValue
    ? values.map(opt => ({
        key: opt.value,
        value: opt.value,
        label: opt.label,
      }))
    : values.map(opt => opt.value);

export const mapOptions = (values: SelectOptionsType): Record<string, any>[] =>
  values.map(opt => ({
    children: opt.label,
    key: opt.value,
    ...opt,
  }));

// Splits text by separators, preserving commas inside double quotes.
export function splitWithQuoteEscaping(
  text: string,
  separators: string[],
): string[] {
  const separator = separators.find(sep => text.includes(sep));
  if (!separator) {
    return [stripSurroundingQuotes(text)].filter(Boolean);
  }

  const results: string[] = [];
  let current = '';
  let inQuotes = false;

  for (let i = 0; i < text.length; i += 1) {
    const char = text[i];

    if (char === '"') {
      if (inQuotes && text[i + 1] === '"') {
        current += '"';
        i += 1;
      } else {
        inQuotes = !inQuotes;
      }
    } else if (!inQuotes && text.startsWith(separator, i)) {
      results.push(current.trim());
      current = '';
      i += separator.length - 1;
    } else {
      current += char;
    }
  }

  if (current.trim()) {
    results.push(current.trim());
  }

  return results.filter(Boolean);
}

function hasUnquotedSeparator(text: string, separators: string[]): boolean {
  let inQuotes = false;
  for (let i = 0; i < text.length; i += 1) {
    if (text[i] === '"') {
      inQuotes = !inQuotes;
    } else if (!inQuotes && separators.some(sep => text.startsWith(sep, i))) {
      return true;
    }
  }
  return false;
}

// Quote-aware tokenizer for antd's function form of `tokenSeparators`.
// Returning the input unchanged tells the Select not to tokenize, so typing
// continues while quotes are open or separators only appear inside them.
export function makeQuoteAwareTokenizer(
  separators: string[],
): (input: string) => string[] {
  return (input: string) =>
    hasUnquotedSeparator(input, separators)
      ? splitWithQuoteEscaping(input, separators)
      : [input];
}

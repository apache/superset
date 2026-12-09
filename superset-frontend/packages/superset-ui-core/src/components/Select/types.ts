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
import { JSXElementConstructor, ReactElement, ReactNode, Ref } from 'react';
import {
  SelectProps as AntdSelectProps,
  SelectValue as AntdSelectValue,
  LabeledValue as AntdLabeledValue,
  RefSelectProps,
} from 'antd/es/select';
import { Interpolation, Theme } from '@emotion/react';

export type RawValue = string | number;

export type V = string | number | null | undefined;

export type LabeledValue = AntdLabeledValue & {
  isNewOption?: boolean;
};

export type CustomLabeledValue = {
  label?: ReactNode;
  value?: V;
  /** Flag identifying optimistic custom options created when allowNewOptions is enabled */
  isNewOption?: boolean;
};

export type AntdProps = AntdSelectProps<AntdSelectValue>;

export type SelectValue =
  | RawValue
  | RawValue[]
  | LabeledValue
  | LabeledValue[]
  | null
  | undefined;

export type { RefSelectProps };

export type AntdExposedProps = Pick<
  AntdProps,
  | 'allowClear'
  | 'autoClearSearchValue'
  | 'autoFocus'
  | 'className'
  | 'defaultValue'
  | 'disabled'
  | 'filterOption'
  | 'filterSort'
  | 'loading'
  | 'labelInValue'
  | 'labelRender'
  | 'maxTagCount'
  | 'notFoundContent'
  | 'onChange'
  | 'onClear'
  | 'onDeselect'
  | 'onSelect'
  | 'onFocus'
  | 'onBlur'
  | 'onPopupScroll'
  | 'onSearch'
  | 'onOpenChange'
  | 'optionRender'
  | 'placeholder'
  | 'prefix'
  | 'showArrow'
  | 'showSearch'
  | 'tokenSeparators'
  | 'virtual'
  | 'getPopupContainer'
  | 'menuItemSelectedIcon'
  // lets a caller with long option labels stop the popup inheriting the
  // trigger's width, which otherwise truncates every option
  | 'popupMatchSelectWidth'
  // let a caller style the popup, which portals to document.body and is
  // therefore out of reach of the caller's scoped css/className
  | 'styles'
  | 'classNames'
>;

export type SelectOptionsType = Exclude<AntdProps['options'], undefined>;

export interface BaseSelectProps extends AntdExposedProps {
  /**
   * Whether the select is searchable. antd 6 also accepts a `SearchConfig`
   * object here, but Superset's Select manages search behavior itself
   * (filtering, sorting, "create option" handling), so only the boolean
   * form is supported — an object would be silently discarded.
   */
  showSearch?: boolean;
  /**
   * Separators used to tokenize pasted text into multiple values.
   * antd 6 also accepts a function form, but Superset's paste handling
   * only supports the array form.
   */
  tokenSeparators?: string[];
  /**
   * Optional CSS class name to apply to the select container
   */
  className?: string;
  /**
   * It enables the user to create new options.
   * Can be used with standard or async select types.
   * Can be used with any mode, single or multiple.
   * False by default.
   * */
  allowNewOptions?: boolean;
  /**
   * Accept values pasted into the Select even when they are not part of the
   * currently loaded options and `allowNewOptions` is false. Useful for
   * selects whose full option set is searched server-side and only partially
   * loaded on the client (e.g. dashboard filters with "Dynamically search all
   * filter values"), where a pasted value can legitimately exist in the
   * dataset but fall outside the loaded page.
   * Only applies to multi-select paste; single-select paste resolves through
   * `allowNewOptions` and ignores this flag.
   * False by default.
   * */
  allowNewOptionsOnPaste?: boolean;
  /**
   * It adds the aria-label tag for accessibility standards.
   * Must be plain English and localized.
   */
  ariaLabel?: string;
  /**
   * Native `aria-label`. It is used as the name when `ariaLabel` is not set,
   * and the selected label is appended to it. Prefer ariaLabel.
   */
  'aria-label'?: string;
  /**
   * Renders the dropdown
   */
  popupRender?: (
    menu: ReactElement<any, string | JSXElementConstructor<any>>,
  ) => ReactElement<any, string | JSXElementConstructor<any>>;
  /**
   * It adds a header on top of the Select.
   * Can be any ReactNode.
   */
  header?: ReactNode;
  /**
   * It changes the position of the header.
   */
  headerPosition?: 'top' | 'left';
  /**
   * It adds a helper text on top of the Select options
   * with additional context to help with the interaction.
   */
  helperText?: string;
  /**
   * It allows to define which properties of the option object
   * should be looked for when searching.
   * By default label and value.
   */
  mappedMode?: 'multiple' | 'tags';
  /**
   * It defines whether the Select should allow for the
   * selection of multiple options or single.
   * Single by default.
   */
  mode?: 'single' | 'multiple';
  /**
   * Deprecated.
   * Prefer ariaLabel instead.
   */
  name?: string; // discourage usage
  /**
   * It allows to define which properties of the option object
   * should be looked for when searching.
   * By default label and value.
   */
  optionFilterProps?: string[];
  /**
   * It shows a stop-outlined icon at the far right of a selected
   * option instead of the default checkmark.
   * Useful to better indicate to the user that by clicking on a selected
   * option it will be de-selected.
   * False by default.
   */
  invertSelection?: boolean;
  /**
   * Customize how filtered options are sorted while users search.
   * Will not apply to predefined `options` array when users are not searching.
   */
  sortComparator?: (
    a: AntdLabeledValue,
    b: AntdLabeledValue,
    search?: string,
  ) => number;
  /**
   * Sets maxTagCount to 1. The overflow tag is always displayed in
   * the same line, line wrapping is disabled.
   * When the dropdown is open, sets maxTagCount to 0,
   * displays only the overflow tag.
   */
  oneLine?: boolean;

  suffixIcon?: ReactNode;

  value?: SelectValue | null;

  ref: Ref<RefSelectProps>;

  dropdownStyle?: React.CSSProperties;
}

export interface SelectProps extends BaseSelectProps {
  css?: Interpolation<Theme>;
  /**
   * It enables the user to select all options.
   * True by default.
   * */
  allowSelectAll?: boolean;
  /**
   * When true, the bulk "Select all" / "Clear" controls operate on the full
   * loaded option set instead of the search-filtered subset, so their counts
   * stay stable and the controls stay visible while searching. Clicking
   * "Select all" selects every selectable option in the loaded set regardless
   * of the active search, and "Clear" removes the corresponding selections;
   * options with a falsy value (e.g. `0`, `''`, `false`, `<NULL>`), disabled
   * options, and the transient "create new option" entry are not selectable.
   * "Full set" here means the currently loaded options, which for async or
   * row-limited selects may be fewer than the column's full cardinality.
   * Intended for the native Value filter, whose "Select all" targets the whole
   * column.
   * Default false.
   * */
  stableSelectAll?: boolean;
  /**
   * It defines the options of the Select.
   * The options can be static, an array of options.
   */
  options: SelectOptionsType;
}

export type AsyncSelectRef = RefSelectProps & {
  clearCache: () => void;
};

export type SelectOptionsTypePage = {
  data: SelectOptionsType;
  totalCount: number;
};

export type SelectOptionsPagePromise = (
  search: string,
  page: number,
  pageSize: number,
) => Promise<SelectOptionsTypePage>;

export interface AsyncSelectProps extends BaseSelectProps {
  /**
   * Whether labels are matched exactly before creating a new option.
   * Set to false to treat labels that differ only by case as a match,
   * e.g. to discourage near-duplicate names.
   * True by default.
   */
  caseSensitiveNewOptionMatching?: boolean;
  /**
   * It fires a request against the server after
   * the first interaction and not on render.
   * Works in async mode only (See the options property).
   * True by default.
   */
  lazyLoading?: boolean;
  /**
   * It defines the options of the Select.
   * The options are async, a promise that returns
   * an array of options.
   */
  options: SelectOptionsPagePromise;
  /**
   * It defines how many results should be included
   * in the query response.
   * Works in async mode only (See the options property).
   */
  pageSize?: number;
  /**
   * It fires a request against the server only after
   * searching.
   * Works in async mode only (See the options property).
   * Undefined by default.
   */
  fetchOnlyOnSearch?: boolean;
  /**
   * It provides a callback function when an error
   * is generated after a request is fired.
   * Works in async mode only (See the options property).
   */
  onError?: (error: string) => void;
}

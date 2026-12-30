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
  useImperativeHandle,
  useRef,
  useState,
  useEffect,
  RefObject,
  ChangeEvent,
} from 'react';

import { t } from '@apache-superset/core/translation';
import { useTheme } from '@apache-superset/core/theme';
import {
  Input,
  InfoTooltip,
  FormLabel,
  Icons,
  Flex,
  type InputRef,
} from '@superset-ui/core/components';
import type { BaseFilter, FilterHandler } from './types';
import { FilterContainer } from './Base';
import { SELECT_WIDTH } from '../utils';

interface SearchHeaderProps extends BaseFilter {
  Header: string;
  onSubmit: (val: string) => void;
  name: string;
  toolTipDescription: string | undefined;
  autoComplete?: string;
  placeholder?: string;
  autoFocus?: boolean;
  numeric?: boolean;
}

function SearchFilter(
  {
    Header,
    name,
    initialValue,
    toolTipDescription,
    onSubmit,
    autoComplete = 'off',
    placeholder,
    autoFocus,
    numeric,
  }: SearchHeaderProps,
  ref: RefObject<FilterHandler>,
) {
  const theme = useTheme();
  const inputRef = useRef<InputRef>(null);
  const [value, setValue] = useState(initialValue || '');
  useEffect(() => {
    setValue(initialValue || '');
  }, [initialValue]);
  // A popup is positioned after its content mounts, so focus late.
  useEffect(() => {
    if (!autoFocus) return undefined;
    const timeoutId = setTimeout(() => {
      inputRef.current?.focus({ preventScroll: true });
    }, 100);
    return () => clearTimeout(timeoutId);
  }, [autoFocus]);
  const handleSubmit = () => {
    if (value) {
      onSubmit(value.trim());
    }
  };
  const handleChange = (e: ChangeEvent<HTMLInputElement>) => {
    // The API reads text on an integer column as "is empty".
    const next = numeric
      ? e.currentTarget.value.replace(/\D/g, '')
      : e.currentTarget.value;
    setValue(next);
    if (next === '' && value !== '') {
      onSubmit('');
    }
  };

  useImperativeHandle(ref, () => ({
    clearFilter: () => {
      setValue('');
      onSubmit('');
    },
  }));

  return (
    <FilterContainer
      className="search-filter-container"
      data-test="search-filter-container"
      width={SELECT_WIDTH}
      vertical
      justify="center"
      align="start"
    >
      <Flex>
        <FormLabel>{Header}</FormLabel>
      </Flex>
      <Input
        allowClear
        data-test="filters-search"
        // The filter bar hides the label.
        aria-label={Header}
        placeholder={placeholder ?? t('Type a value')}
        autoComplete={autoComplete}
        inputMode={numeric ? 'numeric' : undefined}
        ref={inputRef}
        name={name}
        value={value}
        onChange={handleChange}
        onPressEnter={handleSubmit}
        onBlur={handleSubmit}
        prefix={
          <Icons.SearchOutlined iconColor={theme.colorIcon} iconSize="l" />
        }
        suffix={
          toolTipDescription ? (
            <InfoTooltip tooltip={toolTipDescription} placement="bottom" />
          ) : undefined
        }
      />
    </FilterContainer>
  );
}

export default forwardRef(SearchFilter);

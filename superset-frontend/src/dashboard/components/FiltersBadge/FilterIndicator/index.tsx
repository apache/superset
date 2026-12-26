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

import { forwardRef } from 'react';
import { t } from '@apache-superset/core/translation';
import { css, useTheme } from '@apache-superset/core/theme';
import { Icons } from '@superset-ui/core/components/Icons';
import { Tooltip } from '@superset-ui/core/components';
import { getFilterValueForDisplay } from 'src/dashboard/components/nativeFilters/utils';
import {
  FilterValue,
  FilterItem,
  FilterName,
} from 'src/dashboard/components/FiltersBadge/Styles';
import { Indicator } from 'src/dashboard/components/nativeFilters/selectors';

export interface IndicatorProps {
  indicator: Indicator;
  onClick?: (path: string[]) => void;
  /** Set when the filter also narrows this partition column: shows the ⚡. */
  partitionColumn?: string | null;
}

const FilterIndicator = forwardRef<HTMLButtonElement, IndicatorProps>(
  (
    { indicator: { column, name, value, path = [] }, onClick, partitionColumn },
    ref,
  ) => {
    const theme = useTheme();
    const resultValue = getFilterValueForDisplay(value);
    return (
      <FilterItem
        ref={ref}
        onClick={
          onClick ? () => onClick([...path, `LABEL-${column}`]) : undefined
        }
        tabIndex={-1}
      >
        {onClick && (
          <i>
            <Icons.SearchOutlined
              iconSize="m"
              css={css`
                span {
                  vertical-align: 0;
                }
              `}
            />
          </i>
        )}
        <div>
          <FilterName>
            {name}
            {resultValue ? ': ' : ''}
          </FilterName>
          <FilterValue>{resultValue}</FilterValue>
        </div>
        {partitionColumn && (
          <Tooltip
            title={t('Faster: also narrows %(partition)s.', {
              partition: partitionColumn,
            })}
          >
            <Icons.ThunderboltOutlined
              iconSize="s"
              iconColor={theme.colorPrimary}
              aria-label={t('Faster: also narrows %(partition)s.', {
                partition: partitionColumn,
              })}
              data-test="filter-indicator-partition"
              css={css`
                margin-left: auto;
                padding-left: ${theme.sizeUnit * 2}px;
                align-self: center;
              `}
            />
          </Tooltip>
        )}
      </FilterItem>
    );
  },
);

export default FilterIndicator;

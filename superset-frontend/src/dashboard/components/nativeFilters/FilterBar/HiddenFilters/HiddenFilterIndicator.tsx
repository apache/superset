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
import { useSelector } from 'react-redux';
import { styled, useTheme } from '@apache-superset/core/theme';
import { Tag, Tooltip } from '@superset-ui/core/components';
import { Icons } from '@superset-ui/core/components/Icons';
import { RootState } from 'src/dashboard/types';
import { isFilterHidden } from '../../hiddenFilters';
import { getStaleDefaultMessage } from '../../hiddenFilterUtils';

const Marker = styled.span`
  ${({ theme }) => `
    display: inline-flex;
    align-items: center;
    margin-left: ${theme.sizeUnit}px;
    .ant-tag {
      margin: 0;
      display: inline-flex;
      align-items: center;
      gap: ${theme.sizeUnit}px;
      font-size: ${theme.fontSizeSM}px;
      line-height: ${theme.fontSizeSM * 1.5}px;
    }
  `}
`;

/**
 * "Hidden" tag shown next to a hidden filter's name. It only renders for
 * editors; viewers never get the hidden filter's control at all.
 */
type IndicatorFilter = { id?: string; type?: string; hidden?: boolean };

const HiddenFilterTag = ({ filter }: { filter: IndicatorFilter }) => {
  const theme = useTheme();
  const staleDefaults = useSelector<RootState, string[] | undefined>(state =>
    filter.id
      ? state.dashboardState?.hiddenFilterStaleDefaults?.[filter.id]
      : undefined,
  );
  const staleMessage = staleDefaults?.length
    ? getStaleDefaultMessage(staleDefaults)
    : undefined;
  return (
    <>
      <Tooltip title={t('Hidden from viewers. It still applies to charts.')}>
        <Marker data-test="hidden-filter-indicator">
          <Tag
            icon={
              <Icons.EyeInvisibleOutlined
                iconSize="s"
                aria-label={t('Hidden from viewers')}
              />
            }
          >
            {t('Hidden')}
          </Tag>
        </Marker>
      </Tooltip>
      {staleMessage && (
        <Tooltip title={staleMessage}>
          <Marker data-test="hidden-filter-stale-default">
            <Icons.WarningOutlined
              iconSize="m"
              iconColor={theme.colorWarning}
              aria-label={staleMessage}
            />
          </Marker>
        </Tooltip>
      )}
    </>
  );
};

export const HiddenFilterIndicator = ({
  filter,
}: {
  filter: IndicatorFilter;
}) => (isFilterHidden(filter) ? <HiddenFilterTag filter={filter} /> : null);

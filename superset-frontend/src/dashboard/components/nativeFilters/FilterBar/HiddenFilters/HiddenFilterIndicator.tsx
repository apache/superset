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
import { useMemo } from 'react';
import { uniqueId } from 'lodash-es';
import { t } from '@apache-superset/core/translation';
import { useSelector } from 'react-redux';
import { styled } from '@apache-superset/core/theme';
import { Tag, Tooltip } from '@superset-ui/core/components';
import { Icons } from '@superset-ui/core/components/Icons';
import { VisuallyHidden } from 'src/components/Accessibility';
import { RootState } from 'src/dashboard/types';
import { isFilterHidden } from '../../hiddenFilters';
import HiddenFiltersInfoButton from './HiddenFiltersInfoButton';
import { getStaleDefaultMessage } from '../../hiddenFilterUtils';

const Marker = styled.span`
  ${({ theme }) => `
    display: inline-flex;
    align-items: center;
    margin-left: ${theme.sizeUnit}px;
    border-radius: ${theme.borderRadiusSM}px;
    &:focus-visible {
      outline: 2px solid ${theme.colorPrimary};
      outline-offset: 2px;
    }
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

const HiddenFilterTag = ({
  filter,
  compact,
}: {
  filter: IndicatorFilter;
  compact: boolean;
}) => {
  const descriptionId = useMemo(() => uniqueId('hidden-filter-'), []);
  const staleDefaults = useSelector<RootState, string[] | undefined>(state =>
    filter.id
      ? state.dashboardState?.hiddenFilterStaleDefaults?.[filter.id]
      : undefined,
  );
  const staleMessage = staleDefaults?.length
    ? getStaleDefaultMessage(staleDefaults)
    : undefined;
  const hiddenMessage = t('Hidden from viewers. It still applies to charts.');
  return (
    <>
      <Tooltip
        title={hiddenMessage}
        trigger={['hover', 'focus']}
        styles={{ root: { pointerEvents: 'none' } }}
      >
        <span css={{ display: 'inline-flex' }}>
          <Marker
            data-test="hidden-filter-indicator"
            tabIndex={0}
            aria-describedby={descriptionId}
          >
            {compact ? (
              <Icons.EyeInvisibleOutlined
                iconSize="s"
                aria-label={t('Hidden from viewers')}
              />
            ) : (
              <Tag
                icon={<Icons.EyeInvisibleOutlined iconSize="s" aria-hidden />}
              >
                {t('Hidden')}
              </Tag>
            )}
          </Marker>
        </span>
      </Tooltip>
      <VisuallyHidden id={descriptionId}>{hiddenMessage}</VisuallyHidden>
      {staleMessage && (
        <Marker data-test="hidden-filter-stale-default">
          <HiddenFiltersInfoButton tooltip={staleMessage} type="warning" />
        </Marker>
      )}
    </>
  );
};

export const HiddenFilterIndicator = ({
  filter,
  compact = false,
}: {
  filter: IndicatorFilter;
  /** Icon only, for places too narrow for the tag. */
  compact?: boolean;
}) =>
  isFilterHidden(filter) ? (
    <HiddenFilterTag filter={filter} compact={compact} />
  ) : null;

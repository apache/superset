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
import { memo } from 'react';
import { keyframes, styled } from '@apache-superset/core/theme';
import { Badge, Tooltip } from '@superset-ui/core/components';
import { Icons } from '@superset-ui/core/components/Icons';
import {
  isHiddenNativeFiltersEnabled,
  useHiddenFiltersSummary,
} from '../../hiddenFilters';
import {
  getHiddenFiltersNoteText,
  getHiddenFiltersTooltip,
} from '../../hiddenFilterUtils';

const popIn = keyframes`
  from { opacity: 0; transform: scale(0.8); }
  to { opacity: 1; transform: scale(1); }
`;

const Indicator = styled.span`
  ${({ theme }) => `
    display: inline-flex;
    margin-top: ${theme.sizeUnit * 3}px;
    color: ${theme.colorTextTertiary};
    animation: ${popIn} ${theme.motionDurationMid} ease-out;
    @media (prefers-reduced-motion: reduce) {
      animation: none;
    }
  `}
`;

/**
 * Shown on the collapsed filter bar rail so viewers learn about fixed filters
 * without expanding the bar.
 */
const CollapsedHiddenFiltersIndicator = () => {
  const { hiddenInScopeCount, isViewerView } = useHiddenFiltersSummary();
  if (
    !isHiddenNativeFiltersEnabled() ||
    !isViewerView ||
    hiddenInScopeCount === 0
  ) {
    return null;
  }
  const label = getHiddenFiltersNoteText(hiddenInScopeCount);
  return (
    <Tooltip title={`${label}. ${getHiddenFiltersTooltip()}`} placement="right">
      <Indicator
        data-test="collapsed-hidden-filters-indicator"
        aria-label={label}
      >
        <Badge count={hiddenInScopeCount} size="small" color="grey">
          <Icons.EyeInvisibleOutlined iconSize="l" />
        </Badge>
      </Indicator>
    </Tooltip>
  );
};

export default memo(CollapsedHiddenFiltersIndicator);

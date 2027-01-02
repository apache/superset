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
import { memo, useMemo } from 'react';
import { uniqueId } from 'lodash-es';
import { styled } from '@apache-superset/core/theme';
import { Badge, Tooltip } from '@superset-ui/core/components';
import { Icons } from '@superset-ui/core/components/Icons';
import { VisuallyHidden } from 'src/components/Accessibility';
import AnimatedCollapse from './AnimatedCollapse';
import {
  isHiddenNativeFiltersEnabled,
  useHiddenFiltersSummary,
} from '../../hiddenFilters';
import {
  getHiddenFiltersNoteText,
  getHiddenFiltersTooltip,
} from '../../hiddenFilterUtils';

const Indicator = styled.span`
  ${({ theme }) => `
    display: inline-flex;
    color: ${theme.colorTextSecondary};
    border-radius: ${theme.borderRadiusSM}px;
    cursor: default;
    &:focus-visible {
      outline: 2px solid ${theme.colorPrimary};
      outline-offset: 2px;
    }
  `}
`;

/**
 * Shown on the collapsed filter bar rail so viewers learn about fixed filters
 * without expanding the bar. Place it next to the rail button, not inside it:
 * it is focusable so the keyboard can reach the explanation.
 */
const CollapsedHiddenFiltersIndicator = () => {
  const { hiddenInScopeCount, isViewerView } = useHiddenFiltersSummary();
  const descriptionId = useMemo(() => uniqueId('rail-hidden-filters-'), []);
  const show =
    isHiddenNativeFiltersEnabled() && isViewerView && hiddenInScopeCount > 0;
  const label = getHiddenFiltersNoteText(hiddenInScopeCount);
  const description = `${label}. ${getHiddenFiltersTooltip()}`;
  return (
    <AnimatedCollapse show={show} animateOnMount>
      <Tooltip
        title={description}
        placement="right"
        trigger={['hover', 'focus']}
      >
        <Indicator
          role="note"
          tabIndex={0}
          data-test="collapsed-hidden-filters-indicator"
          aria-label={label}
          aria-describedby={descriptionId}
        >
          <Badge count={hiddenInScopeCount} size="small" color="grey">
            <Icons.EyeInvisibleOutlined iconSize="l" aria-hidden />
          </Badge>
        </Indicator>
      </Tooltip>
      <VisuallyHidden id={descriptionId}>{description}</VisuallyHidden>
    </AnimatedCollapse>
  );
};

export default memo(CollapsedHiddenFiltersIndicator);

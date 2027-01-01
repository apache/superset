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
import { styled } from '@apache-superset/core/theme';
import { Tooltip } from '@superset-ui/core/components';
import { Icons } from '@superset-ui/core/components/Icons';
import AnimatedCollapse from './AnimatedCollapse';
import HiddenFiltersInfoButton from './HiddenFiltersInfoButton';
import { FilterBarOrientation } from 'src/dashboard/types';
import {
  isHiddenNativeFiltersEnabled,
  useHiddenFiltersSummary,
} from '../../hiddenFilters';
import {
  getHiddenFiltersNoteText,
  getHiddenFiltersTooltip,
} from '../../hiddenFilterUtils';

const NoteContainer = styled.div<{ horizontal: boolean }>`
  ${({ theme, horizontal }) => `
    display: flex;
    align-items: center;
    gap: ${theme.sizeUnit}px;
    padding: ${theme.sizeUnit}px ${horizontal ? theme.sizeUnit * 2 : theme.sizeUnit * 4}px;
    font-size: ${theme.fontSizeSM}px;
    color: ${theme.colorTextSecondary};
    white-space: nowrap;
  `}
`;

/**
 * Tells viewers that the dashboard owner applies fixed filters, without
 * naming them or their values.
 */
const ViewerHiddenFiltersNote = ({
  orientation,
}: {
  orientation: FilterBarOrientation;
}) => {
  const { hiddenInScopeCount, isViewerView } = useHiddenFiltersSummary();
  const show =
    isHiddenNativeFiltersEnabled() && isViewerView && hiddenInScopeCount > 0;
  const horizontal = orientation === FilterBarOrientation.Horizontal;
  return (
    <AnimatedCollapse show={show} horizontal={horizontal} animateOnMount>
      <Tooltip
        title={getHiddenFiltersTooltip()}
        placement="bottom"
        trigger={['hover', 'focus']}
      >
        <NoteContainer horizontal={horizontal} data-test="hidden-filters-note">
          <Icons.EyeInvisibleOutlined iconSize="s" aria-hidden />
          <span>{getHiddenFiltersNoteText(hiddenInScopeCount)}</span>
          <HiddenFiltersInfoButton
            tooltip={getHiddenFiltersTooltip()}
            ownTooltip={false}
            data-test="hidden-filters-note-info"
          />
        </NoteContainer>
      </Tooltip>
    </AnimatedCollapse>
  );
};

export default memo(ViewerHiddenFiltersNote);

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
import { t, tn } from '@apache-superset/core/translation';
import { keyframes, styled } from '@apache-superset/core/theme';
import { Tooltip } from '@superset-ui/core/components';
import { Icons } from '@superset-ui/core/components/Icons';
import { FilterBarOrientation } from 'src/dashboard/types';
import {
  isHiddenNativeFiltersEnabled,
  useHiddenFiltersSummary,
} from '../../hiddenFilters';

const fadeIn = keyframes`
  from { opacity: 0; transform: translateY(-2px); }
  to { opacity: 1; transform: translateY(0); }
`;

const NoteContainer = styled.div<{ horizontal: boolean }>`
  ${({ theme, horizontal }) => `
    display: flex;
    align-items: center;
    gap: ${theme.sizeUnit}px;
    padding: ${theme.sizeUnit}px ${horizontal ? theme.sizeUnit * 2 : theme.sizeUnit * 4}px;
    font-size: ${theme.fontSizeSM}px;
    color: ${theme.colorTextTertiary};
    white-space: nowrap;
    animation: ${fadeIn} ${theme.motionDurationMid} ease-out;
    @media (prefers-reduced-motion: reduce) {
      animation: none;
    }
  `}
`;

const getHiddenFiltersNoteText = (count: number) =>
  tn(
    '%s filter applied by the owner',
    '%s filters applied by the owner',
    count,
    count,
  );

const getHiddenFiltersTooltip = () =>
  t(
    'The dashboard owner applies fixed filters to the charts. They affect the numbers you see but are not shown or changeable here.',
  );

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
  if (
    !isHiddenNativeFiltersEnabled() ||
    !isViewerView ||
    hiddenInScopeCount === 0
  ) {
    return null;
  }
  return (
    <Tooltip title={getHiddenFiltersTooltip()} placement="bottom">
      <NoteContainer
        horizontal={orientation === FilterBarOrientation.Horizontal}
        data-test="hidden-filters-note"
      >
        <Icons.EyeInvisibleOutlined iconSize="s" />
        <span>{getHiddenFiltersNoteText(hiddenInScopeCount)}</span>
        <Icons.InfoCircleOutlined iconSize="s" />
      </NoteContainer>
    </Tooltip>
  );
};

export default memo(ViewerHiddenFiltersNote);

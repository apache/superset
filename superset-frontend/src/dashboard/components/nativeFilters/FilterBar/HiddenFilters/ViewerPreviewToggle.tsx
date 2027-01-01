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
import { memo, useCallback } from 'react';
import { useDispatch } from 'react-redux';
import { t } from '@apache-superset/core/translation';
import { styled } from '@apache-superset/core/theme';
import { InfoTooltip, Switch } from '@superset-ui/core/components';
import { setPreviewAsViewer } from 'src/dashboard/actions/dashboardState';
import {
  isHiddenNativeFiltersEnabled,
  useHiddenFiltersSummary,
} from '../../hiddenFilters';

const Wrapper = styled.div`
  ${({ theme }) => `
    display: flex;
    align-items: center;
    gap: ${theme.sizeUnit * 2}px;
    padding: ${theme.sizeUnit}px ${theme.sizeUnit * 4}px;
    font-size: ${theme.fontSizeSM}px;
    color: ${theme.colorTextSecondary};
    white-space: nowrap;
  `}
`;

/**
 * Lets editors see the filter bar the way viewers do, without saving
 * anything. Only shown when the dashboard has at least one hidden filter.
 */
const ViewerPreviewToggle = () => {
  const dispatch = useDispatch();
  const { canEdit, hiddenTotalCount, isViewerView } = useHiddenFiltersSummary();
  const handleChange = useCallback(
    (checked: boolean) => dispatch(setPreviewAsViewer(checked)),
    [dispatch],
  );

  if (!isHiddenNativeFiltersEnabled() || !canEdit || hiddenTotalCount === 0) {
    return null;
  }

  return (
    <Wrapper data-test="view-as-viewer-toggle">
      <Switch
        size="small"
        checked={isViewerView}
        onChange={handleChange}
        aria-label={t('View as viewer')}
      />
      <span>{t('View as viewer')}</span>
      <InfoTooltip
        placement="top"
        tooltip={t(
          'Preview the filter bar as viewers see it, with hidden filters removed. Nothing is saved.',
        )}
      />
    </Wrapper>
  );
};

export default memo(ViewerPreviewToggle);

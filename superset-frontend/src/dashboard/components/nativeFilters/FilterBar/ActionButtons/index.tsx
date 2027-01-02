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
import { useSelector } from 'react-redux';
import { t, tn } from '@apache-superset/core/translation';
import {
  DataMaskState,
  DataMaskStateWithId,
  isDefined,
  ChartCustomization,
  ChartCustomizationDivider,
} from '@superset-ui/core';
import { css, SupersetTheme, styled } from '@apache-superset/core/theme';
import { Button, Tooltip, Icons, Flex } from '@superset-ui/core/components';
import { colord } from 'colord';
import { FilterBarOrientation, RootState } from 'src/dashboard/types';
import { getRunningChartQuery } from 'src/components/Chart/useStopChartQueriesOnLeave';
import { getFilterBarTestId } from '../utils';
import { isChartCustomization } from '../../FiltersConfigModal/utils';

interface ActionButtonsProps {
  onApply: () => void;
  onClearAll: () => void;
  dataMaskSelected: DataMaskState;
  dataMaskApplied: DataMaskStateWithId;
  chartCustomizationItems?: (ChartCustomization | ChartCustomizationDivider)[];
  isApplyDisabled: boolean;
  filterBarOrientation?: FilterBarOrientation;
  hasOutOfScopeRequiredFilters?: boolean;
  /** Filters viewers cannot change; they do not enable Clear all. */
  lockedFilterIds?: ReadonlySet<string>;
  applyDescribedBy?: string;
  missingRequiredFilterNames?: string[];
}

const ButtonsContainer = styled.div<{ isVertical: boolean }>`
  ${({ theme, isVertical }) => css`
    display: flex;

    ${
      isVertical
        ? css`
            flex-direction: column;
            align-items: center;
            position: sticky;
            z-index: 100;
            bottom: 0;
            padding: ${theme.sizeUnit * 4}px;
            padding-top: ${theme.sizeUnit * 6}px;
            background: linear-gradient(
              ${colord(theme.colorBgLayout).alpha(0).toRgbString()},
              ${theme.colorBgContainer} 20%
            );
          `
        : css`
            align-items: center;
            margin-left: auto;
          `
    }
  `}
`;

const LoadingNotice = styled.output`
  ${({ theme }) => css`
    display: block;
    margin: 0 ${theme.sizeUnit * 2}px ${theme.sizeUnit * 2}px;
    color: ${theme.colorTextSecondary};
    white-space: nowrap;
  `}
`;

const applyButtonStyle = (theme: SupersetTheme, isVertical: boolean) => css`
  ${
    isVertical &&
    css`
      margin-bottom: ${theme.sizeUnit * 3}px;
    `
  }
`;

// The tooltip needs a wrapper element, and this keeps it from changing how the
// Apply button sits in either orientation.
const ApplyButtonWrapper = styled.span`
  display: inline-flex;
`;

const clearAllButtonStyle = (theme: SupersetTheme, isVertical: boolean) => css`
  && {
    color: ${theme.colorTextSecondary};
    margin-left: 0;

    &:hover {
      color: ${theme.colorPrimaryText};
    }

    &[disabled],
    &[disabled]:hover {
      color: ${theme.colorTextDisabled};
    }

    ${
      !isVertical &&
      css`
        text-transform: capitalize;
        font-weight: ${theme.fontWeightNormal};
      `
    }
  }
`;

const ActionButtons = ({
  onApply,
  onClearAll,
  dataMaskApplied,
  dataMaskSelected,
  isApplyDisabled,
  filterBarOrientation = FilterBarOrientation.Vertical,
  chartCustomizationItems,
  hasOutOfScopeRequiredFilters = false,
  lockedFilterIds,
  applyDescribedBy,
  missingRequiredFilterNames = [],
}: ActionButtonsProps) => {
  const isVertical = filterBarOrientation === FilterBarOrientation.Vertical;

  // 'loading' alone is not enough: unopened tabs report it, and so does a
  // finished chart that is queued again but deferred until scrolled into view.
  const isLoadingCharts = useSelector((state: RootState) =>
    Object.values(state.charts ?? {}).some(chart =>
      getRunningChartQuery(chart),
    ),
  );

  const isClearAllEnabled = useMemo(() => {
    const isVisibleMask = (id: string) =>
      !lockedFilterIds?.has(id) &&
      (!isChartCustomization(id) ||
        chartCustomizationItems?.some(item => item.id === id));
    const hasSelectedChanges = Object.entries(dataMaskSelected).some(
      ([id, mask]) => {
        const hasValue = isDefined(mask?.filterState?.value);
        const hasGroupBy = isDefined(mask?.ownState?.column);
        return isVisibleMask(id) && (hasValue || hasGroupBy);
      },
    );

    const hasAppliedChanges = Object.entries(dataMaskApplied).some(
      ([id, mask]) => {
        const hasValue = isDefined(mask?.filterState?.value);
        const hasGroupBy = isDefined(mask?.ownState?.column);
        return isVisibleMask(id) && (hasValue || hasGroupBy);
      },
    );

    const hasChartCustomizations = chartCustomizationItems?.some(item => {
      if (item.removed) return false;
      const mask = dataMaskApplied[item.id] || dataMaskSelected[item.id];
      const hasValue = isDefined(mask?.filterState?.value);
      const hasGroupBy = isDefined(mask?.ownState?.column);
      return hasValue || hasGroupBy;
    });

    return hasSelectedChanges || hasAppliedChanges || hasChartCustomizations;
  }, [
    dataMaskSelected,
    dataMaskApplied,
    chartCustomizationItems,
    lockedFilterIds,
  ]);

  const applyButtonElement = (
    <Button
      disabled={isApplyDisabled}
      buttonStyle="primary"
      htmlType="submit"
      css={(theme: SupersetTheme) => applyButtonStyle(theme, isVertical)}
      onClick={onApply}
      aria-describedby={applyDescribedBy}
      {...getFilterBarTestId('apply-button')}
    >
      {isVertical ? t('Apply filters') : t('Apply')}
    </Button>
  );

  // A disabled button fires no mouse events of its own, so the reason Apply is
  // unavailable is announced from a wrapper the pointer can still reach. Only
  // when it really is unavailable: a pending chart customization can keep
  // Apply live while a required filter is still empty.
  const applyButton =
    isApplyDisabled && missingRequiredFilterNames.length ? (
      <Tooltip
        title={tn(
          'This filter needs a value before the changes can be applied: %s',
          'These filters need a value before the changes can be applied: %s',
          missingRequiredFilterNames.length,
          missingRequiredFilterNames.join(', '),
        )}
      >
        <ApplyButtonWrapper>{applyButtonElement}</ApplyButtonWrapper>
      </Tooltip>
    ) : (
      applyButtonElement
    );

  return (
    <ButtonsContainer
      isVertical={isVertical}
      data-test="filterbar-action-buttons"
    >
      {isLoadingCharts && <LoadingNotice>{t('Loading charts…')}</LoadingNotice>}
      {applyButton}
      <Flex>
        <Button
          disabled={!isClearAllEnabled}
          buttonStyle="link"
          css={(theme: SupersetTheme) => clearAllButtonStyle(theme, isVertical)}
          onClick={onClearAll}
          {...getFilterBarTestId('clear-button')}
        >
          {t('Clear all')}
        </Button>
        {hasOutOfScopeRequiredFilters && (
          <Tooltip
            title={t(
              'Some required filters on other tabs have values and will not be cleared',
            )}
          >
            <Icons.InfoCircleOutlined
              iconSize="s"
              css={(theme: SupersetTheme) => css`
                margin-left: ${theme.sizeUnit}px;
              `}
            />
          </Tooltip>
        )}
      </Flex>
    </ButtonsContainer>
  );
};

export default ActionButtons;

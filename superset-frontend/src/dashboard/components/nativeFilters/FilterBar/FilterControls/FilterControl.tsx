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
import { memo, useContext, useMemo, useState } from 'react';
import {
  createHtmlPortalNode,
  InPortal,
  OutPortal,
} from 'react-reverse-portal';
import { SupersetTheme } from '@apache-superset/core/theme';
import { FilterBarOrientation } from 'src/dashboard/types';
import { isChartCustomization } from '@superset-ui/core';
import { ChartCustomizationPlugins } from 'src/constants';
import { checkIsMissingRequiredValue } from '../utils';
import { getFilterDisplayName } from '../../utils';
import FilterValue from './FilterValue';
import { FilterCard } from '../../FilterCard';
import { FilterBarScrollContext } from '../Vertical';
import { FilterControlProps } from './types';
import { FilterCardPlacement } from '../../FilterCard/types';
import { isFilterWithoutScope, useIsFilterInScope } from '../../state';
import { isFilterHidden } from '../../hiddenFilters';
import { HiddenFilterIndicator } from '../HiddenFilters/HiddenFilterIndicator';
import {
  FilterStyledIcon,
  FilterControlTitleGroup,
  RequiredFieldIndicator,
  DescriptionToolTip,
  OutOfScopeFilterToolTip,
  DeckglLayerVisibilityTooltip,
  useFilterControlDisplay,
} from './FilterControlShared';
import GroupByFilterCard from './GroupByFilterCard';

const FilterControl = ({
  dataMaskSelected,
  filter,
  icon,
  onFilterSelectionChange,
  inView,
  showOverflow,
  parentRef,
  orientation = FilterBarOrientation.Vertical,
  overflow = false,
  clearAllTrigger,
  onClearAllComplete,
  cascadeReinitTrigger,
  onCascadeReinitComplete,
}: FilterControlProps) => {
  const portalNode = useMemo(() => createHtmlPortalNode(), []);
  const [isFilterActive, setIsFilterActive] = useState(false);

  const { name = '<undefined>' } = filter;
  // Display label prefers the locale-resolved name (SIP-161); identity still
  // keys off the canonical `name` everywhere else.
  const displayName = getFilterDisplayName(filter) || name;

  const isFilterInScope = useIsFilterInScope();
  const isMissingRequiredValue =
    isFilterInScope(filter) &&
    checkIsMissingRequiredValue(filter, filter.dataMask?.filterState);
  const validateStatus =
    isMissingRequiredValue || filter.dataMask?.filterState?.limitInvalid
      ? 'error'
      : undefined;
  const isRequired = !!filter.controlValues?.enableEmptyFilter;
  const isHiddenFilter = isFilterHidden(filter);
  const inverseSelection = !!filter.controlValues?.inverseSelection;
  const isOutOfScope = isFilterWithoutScope(filter);

  const {
    FilterControlContainer,
    FormItem,
    FilterControlTitleBox,
    FilterControlTitle,
  } = useFilterControlDisplay(orientation, overflow, inverseSelection);

  const label = useMemo(
    () => (
      <FilterControlTitleBox>
        <FilterControlTitleGroup data-test="filter-control-title-group">
          <FilterControlTitle
            id={`filter-name-${filter.id}`}
            data-test="filter-control-name"
          >
            {displayName}
          </FilterControlTitle>
          {isRequired && <RequiredFieldIndicator />}
          {isOutOfScope && <OutOfScopeFilterToolTip />}
          <HiddenFilterIndicator filter={filter} />
        </FilterControlTitleGroup>
        {filter.description?.trim() && (
          <DescriptionToolTip description={filter.description} />
        )}
        {filter.filterType ===
          ChartCustomizationPlugins.DeckglLayerVisibility && (
          <DeckglLayerVisibilityTooltip />
        )}
        <FilterStyledIcon data-test="filter-icon">{icon}</FilterStyledIcon>
      </FilterControlTitleBox>
    ),
    [
      FilterControlTitleBox,
      FilterControlTitle,
      displayName,
      filter.id,
      isRequired,
      filter.description,
      filter.filterType,
      icon,
      isOutOfScope,
      filter,
    ],
  );

  const isScrolling = useContext(FilterBarScrollContext);
  const filterCardPlacement = useMemo(() => {
    if (orientation === FilterBarOrientation.Horizontal) {
      if (overflow) {
        return FilterCardPlacement.Left;
      }
      return FilterCardPlacement.Bottom;
    }
    return FilterCardPlacement.Right;
  }, [orientation, overflow]);

  if (
    isChartCustomization(filter) &&
    filter.filterType === 'chart_customization_dynamic_groupby'
  ) {
    return (
      <GroupByFilterCard
        customizationItem={filter}
        orientation={
          orientation === FilterBarOrientation.Horizontal
            ? 'horizontal'
            : 'vertical'
        }
        dataMaskSelected={dataMaskSelected}
        onFilterSelectionChange={onFilterSelectionChange}
      />
    );
  }

  return (
    <>
      <InPortal node={portalNode}>
        <FilterValue
          dataMaskSelected={dataMaskSelected}
          filter={filter}
          showOverflow={showOverflow}
          onFilterSelectionChange={onFilterSelectionChange}
          inView={inView}
          parentRef={parentRef}
          setFilterActive={setIsFilterActive}
          orientation={orientation}
          overflow={overflow}
          validateStatus={validateStatus}
          clearAllTrigger={clearAllTrigger}
          onClearAllComplete={onClearAllComplete}
          cascadeReinitTrigger={cascadeReinitTrigger}
          onCascadeReinitComplete={onCascadeReinitComplete}
        />
      </InPortal>
      <FilterControlContainer
        layout={
          orientation === FilterBarOrientation.Horizontal && !overflow
            ? 'horizontal'
            : 'vertical'
        }
      >
        <FilterCard
          filter={filter}
          isVisible={!isFilterActive && !isScrolling}
          placement={filterCardPlacement}
        >
          <div
            css={
              isHiddenFilter &&
              ((theme: SupersetTheme) => ({
                opacity: 0.65,
                transition: `opacity ${theme.motionDurationMid}`,
                '&:hover': { opacity: 1 },
              }))
            }
          >
            <FormItem
              label={label}
              htmlFor={filter.id}
              required={filter?.controlValues?.enableEmptyFilter}
              validateStatus={validateStatus}
            >
              <OutPortal node={portalNode} />
            </FormItem>
          </div>
        </FilterCard>
      </FilterControlContainer>
    </>
  );
};

export default memo(FilterControl);

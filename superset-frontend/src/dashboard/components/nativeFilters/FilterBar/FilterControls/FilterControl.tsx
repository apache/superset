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
import { Tooltip } from '@superset-ui/core/components';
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
  const inverseSelection = !!filter.controlValues?.inverseSelection;
  const isOutOfScope = isFilterWithoutScope(filter);

  const {
    FilterControlContainer,
    FormItem,
    FilterControlTitleBox,
    FilterControlTitle,
  } = useFilterControlDisplay(orientation, overflow, inverseSelection);

  const isHiddenFilter = isFilterHidden(filter);
  const isCompactLabel =
    orientation === FilterBarOrientation.Horizontal && !overflow;

  const label = useMemo(() => {
    const title = (
      <FilterControlTitle
        id={`filter-name-${filter.id}`}
        data-test="filter-control-name"
        css={
          isHiddenFilter && {
            // Doubled selector: the title component sets `overflow-wrap`
            // itself, and a long name must not break inside a word.
            '&&': {
              overflowWrap: 'normal',
              wordBreak: 'normal',
              overflow: 'hidden',
              textOverflow: 'ellipsis',
              whiteSpace: 'nowrap',
            },
          }
        }
      >
        {displayName}
      </FilterControlTitle>
    );
    const titleBox = (
      <FilterControlTitleBox>
        <FilterControlTitleGroup data-test="filter-control-title-group">
          {isHiddenFilter ? (
            <Tooltip
              title={displayName}
              placement="top"
              styles={{ root: { pointerEvents: 'none' } }}
            >
              {title}
            </Tooltip>
          ) : (
            title
          )}
          {isRequired && <RequiredFieldIndicator />}
          {isOutOfScope && <OutOfScopeFilterToolTip />}
          {isHiddenFilter && isCompactLabel && (
            <HiddenFilterIndicator filter={filter} compact />
          )}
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
    );
    if (!isHiddenFilter || isCompactLabel) {
      return titleBox;
    }
    // The tag goes under the name so a long name keeps the whole row.
    return (
      <div css={{ width: '100%', minWidth: 0 }}>
        {titleBox}
        <div css={{ marginTop: 2 }}>
          <HiddenFilterIndicator filter={filter} />
        </div>
      </div>
    );
  }, [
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
    isHiddenFilter,
    isCompactLabel,
  ]);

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
          <div>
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

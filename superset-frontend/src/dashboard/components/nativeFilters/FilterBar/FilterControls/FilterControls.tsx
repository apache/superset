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
import {
  memo,
  Fragment,
  FC,
  useEffect,
  useCallback,
  useMemo,
  useRef,
  useState,
} from 'react';
import { t } from '@apache-superset/core/translation';
import {
  DataMask,
  DataMaskStateWithId,
  Filter,
  Divider,
  isNativeFilterWithDataMask,
  NativeFilterTarget,
  ChartCustomization,
  isChartCustomizationDivider,
  ChartCustomizationDivider,
} from '@superset-ui/core';
import {
  css,
  SupersetTheme,
  useTheme,
  styled,
} from '@apache-superset/core/theme';
import {
  createHtmlPortalNode,
  InPortal,
  OutPortal,
} from 'react-reverse-portal';
import { useSelector, useDispatch } from 'react-redux';
import {
  useDashboardHasTabs,
  useSelectFiltersInScope,
  useSelectCustomizationsInScope,
} from 'src/dashboard/components/nativeFilters/state';
import { FilterBarOrientation, RootState } from 'src/dashboard/types';
import {
  DropdownContainer,
  type DropdownItem,
  type DropdownRef as DropdownContainerRef,
  Typography,
} from '@superset-ui/core/components';
import { Icons } from '@superset-ui/core/components/Icons';
import { useChartIds } from 'src/dashboard/util/charts/useChartIds';
import { useChartLayoutItems } from 'src/dashboard/util/useChartLayoutItems';
import { setPendingChartCustomization } from 'src/dashboard/actions/chartCustomizationActions';
import { getInitialDataMask } from 'src/dataMask/reducer';
import { FiltersOutOfScopeCollapsible } from '../FiltersOutOfScopeCollapsible';
import { CustomizationsOutOfScopeCollapsible } from '../CustomizationsOutOfScopeCollapsible';
import { useFilterControlFactory } from '../useFilterControlFactory';
import { FiltersDropdownContent } from '../FiltersDropdownContent';
import { crossFiltersSelector } from '../CrossFilters/selectors';
import { CrossFilterIndicator } from '../../selectors';
import CrossFilter from '../CrossFilters/CrossFilter';
import { useFilterOutlined } from '../useFilterOutlined';
import { isRequiredFirst, useChartsVerboseMaps } from '../utils';
import {
  getFilterDisplayName,
  isHiddenSemanticCustomization,
} from '../../utils';
import {
  useHiddenFilterPresence,
  useIsViewerView,
  useVisibleFilters,
} from '../../hiddenFilters';
import {
  isFilterHidden,
  isHiddenNativeFiltersEnabled,
} from '../../hiddenFilterUtils';
import AnimatedCollapse from '../HiddenFilters/AnimatedCollapse';
import FilterControl from './FilterControl';
import FilterDivider from './FilterDivider';

function addDataMaskToCustomization(
  customization: ChartCustomization,
  dataMaskSelected: DataMaskStateWithId,
): ChartCustomization & { dataMask: DataMask } {
  const dataMask =
    dataMaskSelected[customization.id] ?? getInitialDataMask(customization.id);
  return { ...customization, dataMask };
}

type FilterControlsProps = {
  dataMaskSelected: DataMaskStateWithId;
  onFilterSelectionChange: (filter: Filter, dataMask: DataMask) => void;
  onPendingCustomizationDataMaskChange: (
    customizationId: string,
    dataMask: DataMask,
  ) => void;
  chartCustomizationValues: (ChartCustomization | ChartCustomizationDivider)[];
  clearAllTriggers?: Record<string, boolean | DataMask>;
  onClearAllComplete?: (filterId: string) => void;
  cascadeReinitTriggers?: Record<string, number>;
  onCascadeReinitComplete?: (filterId: string) => void;
  hideHeader?: boolean;
  orientation?: FilterBarOrientation;
};

const SectionHeader = styled.button`
  appearance: none;
  border: none;
  background: none;
  font: inherit;
  text-align: left;
  width: 100%;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: ${({ theme }) => theme.sizeUnit * 2}px 0;
  cursor: pointer;
  user-select: none;

  &:hover {
    background: ${({ theme }) => theme.colorBgTextHover};
    margin: 0 -${({ theme }) => theme.sizeUnit * 2}px;
    padding: ${({ theme }) => theme.sizeUnit * 2}px;
    border-radius: ${({ theme }) => theme.borderRadius}px;
  }
`;

const { Title } = Typography;

const SectionContent = styled.div`
  padding: ${({ theme }) => theme.sizeUnit * 2}px 0;
`;

const StyledDivider = styled.div`
  height: 1px;
  background: ${({ theme }) => theme.colorSplit};
  margin: ${({ theme }) => theme.sizeUnit * 2}px 0;
`;

const StyledIcon = styled(Icons.UpOutlined)<{ isOpen: boolean }>`
  transform: ${({ isOpen }) => (isOpen ? 'rotate(0deg)' : 'rotate(180deg)')};
  transition: transform 0.2s ease;
  color: ${({ theme }) => theme.colorTextSecondary};
`;

const ChartCustomizationContent = styled.div`
  display: flex;
  flex-direction: column;
  gap: ${({ theme }) => theme.sizeUnit * 2}px;
`;

const FilterControls: FC<FilterControlsProps> = ({
  dataMaskSelected,
  onFilterSelectionChange,
  onPendingCustomizationDataMaskChange,
  chartCustomizationValues,
  clearAllTriggers,
  onClearAllComplete,
  cascadeReinitTriggers,
  onCascadeReinitComplete,
  hideHeader = false,
  orientation,
}) => {
  const theme = useTheme();
  const dispatch = useDispatch();
  const savedOrientation = useSelector<RootState, FilterBarOrientation>(
    ({ dashboardInfo }) => dashboardInfo.filterBarOrientation,
  );
  const filterBarOrientation = orientation ?? savedOrientation;

  const { outlinedFilterId, lastUpdated } = useFilterOutlined();

  const [overflowedIds, setOverflowedIds] = useState<string[]>([]);
  const popoverRef = useRef<DropdownContainerRef>(null);

  const dataMask = useSelector<RootState, DataMaskStateWithId>(
    state => state.dataMask,
  );
  const chartIds = useChartIds();
  const chartLayoutItems = useChartLayoutItems();
  const verboseMaps = useChartsVerboseMaps();

  const selectedCrossFilters = useMemo(
    () =>
      crossFiltersSelector({
        dataMask,
        chartIds,
        chartLayoutItems,
        verboseMaps,
      }),
    [chartIds, chartLayoutItems, dataMask, verboseMaps],
  );
  const { filterControlFactory, filtersWithValues } = useFilterControlFactory(
    dataMaskSelected,
    onFilterSelectionChange,
    clearAllTriggers,
    onClearAllComplete,
    cascadeReinitTriggers,
    onCascadeReinitComplete,
  );
  const portalNodes = useMemo(
    () =>
      Array.from({ length: filtersWithValues.length }, () =>
        createHtmlPortalNode(),
      ),
    [filtersWithValues.length],
  );

  const filterIds = new Set(filtersWithValues.map(item => item.id));

  const [allFiltersInScope, allFiltersOutOfScope] =
    useSelectFiltersInScope(filtersWithValues);
  // Hidden filters stay mounted in their portals, so they keep resolving
  // defaults and applying values; they are only left out of what is rendered.
  // When an editor turns on the viewer preview they collapse first, then leave.
  const isViewerView = useIsViewerView();
  const { keepHiddenRendered, hasToggled } =
    useHiddenFilterPresence(isViewerView);
  const filtersInScope = useVisibleFilters(
    allFiltersInScope,
    keepHiddenRendered,
  );
  const filtersOutOfScope = useVisibleFilters(
    allFiltersOutOfScope,
    keepHiddenRendered,
  );

  const filteredChartCustomizationValues = useMemo(
    () =>
      chartCustomizationValues.filter(
        item => !item.removed && !isHiddenSemanticCustomization(item),
      ),
    [chartCustomizationValues],
  );

  const [customizationsInScope, customizationsOutOfScope] =
    useSelectCustomizationsInScope(filteredChartCustomizationValues);

  const hasRequiredFirst = useMemo(
    () => filtersWithValues.some(isRequiredFirst),
    [filtersWithValues],
  );

  const dashboardHasTabs = useDashboardHasTabs();
  const showCollapsePanel = dashboardHasTabs && filtersWithValues.length > 0;
  const showCustomizationCollapsePanel =
    dashboardHasTabs && filteredChartCustomizationValues.length > 0;

  const [sectionsOpen, setSectionsOpen] = useState({
    filters: true,
    chartCustomization: true,
  });

  const showFiltersOutOfScope =
    showCollapsePanel &&
    (hideHeader || sectionsOpen.filters) &&
    filtersOutOfScope.length > 0;

  const toggleSection = useCallback((section: keyof typeof sectionsOpen) => {
    setSectionsOpen(prev => ({
      ...prev,
      [section]: !prev[section],
    }));
  }, []);

  const handleChartCustomizationChange = useCallback(
    (customizationItem: ChartCustomization, dataMask: DataMask) => {
      const columnValue = dataMask.ownState?.column;
      const existingTarget = customizationItem.targets?.[0] || {};

      dispatch(
        setPendingChartCustomization({
          ...customizationItem,
          targets: [
            {
              ...existingTarget,
              ...(columnValue && {
                column: {
                  ...existingTarget.column,
                  name: columnValue,
                },
              }),
            },
          ] as [Partial<NativeFilterTarget>],
        }),
      );

      onPendingCustomizationDataMaskChange(customizationItem.id, dataMask);
    },
    [dispatch, onPendingCustomizationDataMaskChange],
  );

  const renderer = useCallback(
    (
      { id, type, hidden }: Filter | Divider | (Filter & { hidden?: boolean }),
      index?: number,
    ) => {
      const filterIndex = filtersWithValues.findIndex(f => f.id === id);
      const hiddenFiltersEnabled = isHiddenNativeFiltersEnabled();
      const key = hiddenFiltersEnabled ? id : (index ?? id);
      const outPortal = (
        // Empty text node is to ensure there's always an element preceding
        // the OutPortal, otherwise react-reverse-portal crashes
        <Fragment>
          {'' /* eslint-disable-line react/jsx-curly-brace-presence */}
          <OutPortal node={portalNodes[filterIndex]} inView />
        </Fragment>
      );
      if (!hiddenFiltersEnabled) {
        return <Fragment key={key}>{outPortal}</Fragment>;
      }
      // An OutPortal swaps its placeholder for the portal's DOM node, so
      // filters added to or removed from the list around it need a real
      // element of their own to be placed against.
      if (!isFilterHidden({ type, hidden })) {
        return (
          <div key={key} css={{ display: 'contents' }}>
            {outPortal}
          </div>
        );
      }
      return (
        <AnimatedCollapse
          key={key}
          show={!isViewerView}
          animateOnMount={hasToggled}
          horizontal={filterBarOrientation === FilterBarOrientation.Horizontal}
        >
          {outPortal}
        </AnimatedCollapse>
      );
    },
    [
      filtersWithValues,
      portalNodes,
      isViewerView,
      hasToggled,
      filterBarOrientation,
    ],
  );

  const customizationRenderer = useCallback(
    (item: ChartCustomization | ChartCustomizationDivider, _index: number) => {
      if (isChartCustomizationDivider(item)) {
        return (
          <FilterDivider
            key={item.id}
            title={item.title}
            description={item.description}
            orientation={FilterBarOrientation.Vertical}
          />
        );
      }
      const filterWithDataMask = addDataMaskToCustomization(
        item,
        dataMaskSelected,
      );
      return (
        <FilterControl
          key={item.id}
          filter={filterWithDataMask}
          dataMaskSelected={dataMaskSelected}
          onFilterSelectionChange={(_, dataMask) =>
            handleChartCustomizationChange(item, dataMask)
          }
          orientation={FilterBarOrientation.Vertical}
          overflow={false}
        />
      );
    },
    [dataMaskSelected, handleChartCustomizationChange],
  );

  const renderVerticalContent = useCallback(
    () => (
      <>
        {filtersInScope.length > 0 && (
          <div>
            {!hideHeader && (
              <SectionHeader
                type="button"
                aria-expanded={sectionsOpen.filters}
                onClick={() => toggleSection('filters')}
              >
                <Title
                  level={5}
                  style={{
                    margin: 0,
                    fontSize: theme.fontSize,
                    fontWeight: theme.fontWeightNormal,
                    color: theme.colorText,
                    lineHeight: 1.3,
                  }}
                >
                  {t('Filters')}
                </Title>
                <StyledIcon iconSize="m" isOpen={sectionsOpen.filters} />
              </SectionHeader>
            )}
            {(hideHeader || sectionsOpen.filters) && (
              <SectionContent>{filtersInScope.map(renderer)}</SectionContent>
            )}
            {(hideHeader || sectionsOpen.filters) && <StyledDivider />}
          </div>
        )}

        {showFiltersOutOfScope && (
          <FiltersOutOfScopeCollapsible
            filtersOutOfScope={filtersOutOfScope}
            renderer={renderer}
            forceRender={hasRequiredFirst}
          />
        )}

        {customizationsInScope.length > 0 && (
          <div>
            {!hideHeader && (
              <SectionHeader
                type="button"
                aria-expanded={sectionsOpen.chartCustomization}
                onClick={() => toggleSection('chartCustomization')}
              >
                <Title
                  level={5}
                  style={{
                    margin: 0,
                    fontSize: theme.fontSize,
                    fontWeight: theme.fontWeightNormal,
                    color: theme.colorText,
                    lineHeight: 1.3,
                  }}
                >
                  {t('Display controls')}
                </Title>
                <StyledIcon
                  iconSize="m"
                  isOpen={sectionsOpen.chartCustomization}
                />
              </SectionHeader>
            )}
            {(hideHeader || sectionsOpen.chartCustomization) && (
              <SectionContent>
                <ChartCustomizationContent>
                  {customizationsInScope.map((item, index) =>
                    customizationRenderer(item, index),
                  )}
                </ChartCustomizationContent>
              </SectionContent>
            )}
            {(hideHeader || sectionsOpen.chartCustomization) && (
              <StyledDivider />
            )}
          </div>
        )}

        {showCustomizationCollapsePanel &&
          (hideHeader || sectionsOpen.chartCustomization) && (
            <CustomizationsOutOfScopeCollapsible
              customizationsOutOfScope={customizationsOutOfScope}
              renderer={customizationRenderer}
              forceRender={false}
            />
          )}
      </>
    ),
    [
      filtersInScope,
      renderer,
      showCollapsePanel,
      filtersOutOfScope,
      hasRequiredFirst,
      customizationsInScope,
      customizationsOutOfScope,
      showCustomizationCollapsePanel,
      customizationRenderer,
      sectionsOpen,
      toggleSection,
      theme,
      hideHeader,
    ],
  );

  const overflowedFiltersInScope = useMemo(
    () => filtersInScope.filter(({ id }) => overflowedIds?.includes(id)),
    [filtersInScope, overflowedIds],
  );

  const overflowedCrossFilters = useMemo(
    () =>
      selectedCrossFilters.filter(({ emitterId, name }) =>
        overflowedIds?.includes(`${name}${emitterId}`),
      ),
    [overflowedIds, selectedCrossFilters],
  );

  const activeOverflowedFiltersInScope = useMemo(() => {
    const activeOverflowedFilters = overflowedFiltersInScope.filter(filter =>
      isNativeFilterWithDataMask(filter),
    );
    return [...activeOverflowedFilters, ...overflowedCrossFilters];
  }, [overflowedCrossFilters, overflowedFiltersInScope]);

  const overflowedCustomizationsInScope = useMemo(
    () =>
      customizationsInScope.filter(({ id }) =>
        overflowedIds?.includes(`chart-customization-${id}`),
      ),
    [customizationsInScope, overflowedIds],
  );

  const rendererCrossFilter = useCallback(
    (
      crossFilter: CrossFilterIndicator,
      orientation: FilterBarOrientation,
      last: CrossFilterIndicator | undefined,
    ) => (
      <CrossFilter
        filter={crossFilter}
        orientation={orientation}
        last={
          filtersInScope.length > 0 &&
          !!last &&
          `${last.name}${last.emitterId}` ===
            `${crossFilter.name}${crossFilter.emitterId}`
        }
      />
    ),
    [filtersInScope.length],
  );

  const items = useMemo(() => {
    const crossFilters = selectedCrossFilters.map(c => ({
      // a combination of filter name and chart id to account
      // for multiple cross filters from the same chart in the future
      id: `${c.name}${c.emitterId}`,
      element: rendererCrossFilter(
        c,
        FilterBarOrientation.Horizontal,
        selectedCrossFilters.at(-1),
      ),
    }));
    const nativeFiltersInScope = filtersInScope.map((filter, index) => ({
      id: filter.id,
      element: (
        <div
          className="filter-item-wrapper"
          css={css`
            flex-shrink: 0;
          `}
        >
          {renderer(filter, index)}
        </div>
      ),
    }));
    const dividerItems = [];
    if (
      (crossFilters.length > 0 || nativeFiltersInScope.length > 0) &&
      customizationsInScope.length > 0
    ) {
      dividerItems.push({
        id: 'chart-customization-divider',
        element: (
          <div
            css={css`
              width: 1px;
              height: 22px;
              background: ${theme.colorBorder};
              margin-left: ${theme.sizeUnit * 4}px;
              margin-right: ${theme.sizeUnit}px;
              flex-shrink: 0;
            `}
          />
        ),
      });
    }

    const chartCustomizations = customizationsInScope.map(item => {
      if (isChartCustomizationDivider(item)) {
        return {
          id: `chart-customization-${item.id}`,
          element: (
            <div
              className="chart-customization-item-wrapper"
              css={css`
                flex-shrink: 0;
              `}
            >
              <FilterDivider
                title={item.title}
                description={item.description}
                orientation={FilterBarOrientation.Horizontal}
              />
            </div>
          ),
        };
      }
      return {
        id: `chart-customization-${item.id}`,
        element: (
          <div
            className="chart-customization-item-wrapper"
            css={css`
              flex-shrink: 0;
            `}
          >
            <FilterControl
              filter={addDataMaskToCustomization(item, dataMaskSelected)}
              dataMaskSelected={dataMaskSelected}
              onFilterSelectionChange={(_, dataMask) =>
                handleChartCustomizationChange(item, dataMask)
              }
              orientation={FilterBarOrientation.Horizontal}
              overflow={false}
            />
          </div>
        ),
      };
    });

    return [
      ...chartCustomizations,
      ...dividerItems,
      ...crossFilters,
      ...nativeFiltersInScope,
    ];
  }, [
    filtersInScope,
    renderer,
    rendererCrossFilter,
    selectedCrossFilters,
    customizationsInScope,
    theme,
    handleChartCustomizationChange,
    dataMaskSelected,
  ]);

  const renderDropdownContent = useCallback(
    (overflowedItems: DropdownItem[]) => {
      // Which ids are overflowed comes from DropdownContainer's own fresh,
      // synchronous partition of `items` (the argument it passes here), not
      // from `overflowedIds` state — that state only updates one render later
      // via onOverflowingStateChange, so using it here could show a filter
      // that DropdownContainer's *own* main row, computed this same render,
      // has already stopped excluding (duplicate chip).
      const overflowedItemIds = new Set(overflowedItems.map(item => item.id));
      const freshOverflowedFiltersInScope = filtersInScope.filter(({ id }) =>
        overflowedItemIds.has(id),
      );
      const freshOverflowedCrossFilters = selectedCrossFilters.filter(
        ({ emitterId, name }) => overflowedItemIds.has(`${name}${emitterId}`),
      );
      const freshOverflowedCustomizationsInScope = customizationsInScope.filter(
        ({ id }) => overflowedItemIds.has(`chart-customization-${id}`),
      );
      return (
        <>
          <FiltersDropdownContent
            overflowedCrossFilters={freshOverflowedCrossFilters}
            filtersInScope={freshOverflowedFiltersInScope}
            filtersOutOfScope={filtersOutOfScope}
            overflowedCustomizationsInScope={
              freshOverflowedCustomizationsInScope
            }
            renderer={renderer}
            rendererCrossFilter={rendererCrossFilter}
            customizationRenderer={customizationRenderer}
            showCollapsePanel={showCollapsePanel}
            // Out-of-scope collapsible panels inside opened dropdown content
            forceRenderOutOfScope={hasRequiredFirst}
          />
          {showCustomizationCollapsePanel && (
            <CustomizationsOutOfScopeCollapsible
              customizationsOutOfScope={customizationsOutOfScope}
              renderer={customizationRenderer}
              forceRender={false}
            />
          )}
        </>
      );
    },
    [
      filtersInScope,
      selectedCrossFilters,
      customizationsInScope,
      filtersOutOfScope,
      renderer,
      rendererCrossFilter,
      customizationRenderer,
      showCollapsePanel,
      hasRequiredFirst,
      showCustomizationCollapsePanel,
      customizationsOutOfScope,
    ],
  );

  const renderHorizontalContent = useCallback(
    () => (
      <div
        css={(theme: SupersetTheme) => css`
          padding: 0 ${theme.sizeUnit * 4}px;
          min-width: 0;
          flex: 1;
        `}
      >
        <DropdownContainer
          items={items}
          dropdownTriggerIcon={
            <Icons.FilterOutlined
              css={css`
                && {
                  margin-right: -4px;
                  display: flex;
                }
              `}
            />
          }
          dropdownTriggerText={t('More filters')}
          dropdownTriggerCount={activeOverflowedFiltersInScope.length}
          dropdownTriggerTooltip={
            activeOverflowedFiltersInScope.length === 0
              ? t('No applied filters')
              : t(
                  'Applied filters: %s',
                  activeOverflowedFiltersInScope
                    .map(filter => getFilterDisplayName(filter))
                    .join(', '),
                )
          }
          dropdownContent={
            overflowedFiltersInScope.length ||
            overflowedCrossFilters.length ||
            overflowedCustomizationsInScope.length ||
            (filtersOutOfScope.length && showCollapsePanel) ||
            (customizationsOutOfScope.length && showCustomizationCollapsePanel)
              ? renderDropdownContent
              : undefined
          }
          ref={popoverRef}
          onOverflowingStateChange={({ overflowed: nextOverflowedIds }) => {
            if (
              nextOverflowedIds.length !== overflowedIds.length ||
              overflowedIds.reduce(
                (a, b, i) => a || b !== nextOverflowedIds[i],
                false,
              )
            ) {
              setOverflowedIds(nextOverflowedIds);
            }
          }}
        />
      </div>
    ),
    [
      items,
      activeOverflowedFiltersInScope,
      overflowedFiltersInScope,
      overflowedCrossFilters,
      overflowedCustomizationsInScope,
      filtersOutOfScope,
      showCollapsePanel,
      customizationsOutOfScope,
      showCustomizationCollapsePanel,
      renderDropdownContent,
      overflowedIds,
    ],
  );

  const overflowedByIndex = useMemo(() => {
    const filtersOutOfScopeIds = new Set(filtersOutOfScope.map(({ id }) => id));
    const overflowedFiltersInScopeIds = new Set(
      overflowedFiltersInScope.map(({ id }) => id),
    );

    return filtersWithValues.map(filter => {
      // Out-of-scope filters in vertical mode are in a Collapse panel, not overflowed
      if (filtersOutOfScopeIds.has(filter.id)) {
        return filterBarOrientation === FilterBarOrientation.Horizontal;
      }
      return overflowedFiltersInScopeIds.has(filter.id);
    });
  }, [
    filtersOutOfScope,
    filtersWithValues,
    overflowedFiltersInScope,
    filterBarOrientation,
  ]);

  useEffect(() => {
    if (outlinedFilterId && overflowedIds.includes(outlinedFilterId)) {
      popoverRef?.current?.open();
    }
  }, [outlinedFilterId, lastUpdated, popoverRef, overflowedIds]);

  return (
    <>
      {portalNodes
        .filter((node, index) => filterIds.has(filtersWithValues[index].id))
        .map((node, index) => (
          <InPortal node={node} key={filtersWithValues[index].id}>
            {filterControlFactory(
              index,
              filterBarOrientation,
              overflowedByIndex[index],
            )}
          </InPortal>
        ))}
      {filterBarOrientation === FilterBarOrientation.Vertical &&
        renderVerticalContent()}
      {filterBarOrientation === FilterBarOrientation.Horizontal &&
        renderHorizontalContent()}
    </>
  );
};

export default memo(FilterControls);

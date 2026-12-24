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
// Test comment for pre-commit
import {
  forwardRef,
  ReactNode,
  RefObject,
  useCallback,
  useImperativeHandle,
  useMemo,
  useRef,
  useState,
} from 'react';
import ReactDOM from 'react-dom';
import { useDispatch, useSelector } from 'react-redux';
import { t } from '@apache-superset/core/translation';
import {
  Behavior,
  BinaryQueryObjectFilterClause,
  Column,
  ContextMenuFilters,
  DataMask,
  ensureIsArray,
  FeatureFlag,
  getChartMetadataRegistry,
  isFeatureEnabled,
  QueryFormData,
} from '@superset-ui/core';
import { useTheme } from '@apache-superset/core/theme';
import { RootState } from 'src/dashboard/types';
import { MenuItem } from '@superset-ui/core/components/Menu';
import { usePermissions } from 'src/hooks/usePermissions';
import { Dropdown } from '@superset-ui/core/components';
import { updateDataMask } from 'src/dataMask/actions';
import { releaseFilterKeyPublish } from 'src/dashboard/util/sharedFilterStateHold';
import { selectHasCrossFilterTargets } from 'src/dashboard/util/crossFilters';
import DrillByModal from 'src/components/Chart/DrillBy/DrillByModal';
import { useDatasetDrillInfo } from 'src/hooks/apiResources/datasets';
import { ResourceStatus } from 'src/hooks/apiResources/apiResources';
import { useDrillDetailMenuItems } from '../useDrillDetailMenuItems';
import { getMenuAdjustedY } from '../utils';
import { DrillBySubmenu } from '../DrillBy/DrillBySubmenu';
import DrillDetailModal from '../DrillDetail/DrillDetailModal';
import { MenuItemTooltip } from '../DisabledMenuItemTooltip';
import { Dataset } from '../types';

export enum ContextMenuItem {
  CrossFilter,
  DrillToDetail,
  DrillBy,
  All,
}
export interface ChartContextMenuProps {
  id: number;
  formData: QueryFormData;
  setDataMask?: (dataMask: DataMask) => void;
  onSelection: (args?: any) => void;
  onClose: () => void;
  additionalConfig?: {
    crossFilter?: Record<string, any>;
    drillToDetail?: Record<string, any>;
    drillBy?: Record<string, any>;
  };
  displayedItems?: ContextMenuItem[] | ContextMenuItem;
}

export interface ChartContextMenuRef {
  open: (
    clientX: number,
    clientY: number,
    filters?: ContextMenuFilters,
  ) => void;
}

function ChartContextMenuDropdown({ menu }: { menu: ReactNode }) {
  return <div data-test="chart-context-menu">{menu}</div>;
}

const ChartContextMenu = (
  {
    id,
    formData,
    setDataMask,
    onSelection,
    onClose,
    displayedItems = ContextMenuItem.All,
    additionalConfig,
  }: ChartContextMenuProps,
  ref: RefObject<ChartContextMenuRef | null>,
) => {
  const dispatch = useDispatch();
  const theme = useTheme();
  const { canDrillToDetail, canDrillBy, canDownload } = usePermissions();

  const crossFiltersEnabled = useSelector<RootState, boolean>(
    ({ dashboardInfo }) => dashboardInfo.crossFiltersEnabled,
  );
  const hasCrossFilterTargets = useSelector<RootState, boolean>(state =>
    selectHasCrossFilterTargets(state, id),
  );
  const dashboardId = useSelector<RootState, number>(
    ({ dashboardInfo }) => dashboardInfo.id,
  );

  const [modalFilters, setFilters] = useState<BinaryQueryObjectFilterClause[]>(
    [],
  );

  const [visible, setVisible] = useState(false);
  // `visible` state updates aren't synchronous, so a second open() call that
  // runs before React re-renders would still see the stale `false` closure.
  // This ref is updated synchronously (both here and in onOpenChange) so the
  // guard below always reflects the latest known open state.
  const visibleRef = useRef(false);

  const isDisplayed = (item: ContextMenuItem) =>
    displayedItems === ContextMenuItem.All ||
    ensureIsArray(displayedItems).includes(item);

  const [{ filters, clientX, clientY }, setState] = useState<{
    clientX: number;
    clientY: number;
    filters?: ContextMenuFilters;
  }>({ clientX: 0, clientY: 0 });

  // Extract matrixifyContext if present and merge cell filters
  const enhancedFilters = useMemo(() => {
    if (!filters) return filters;

    // Check if this is from a matrixified cell
    const matrixifyContext = (filters as any)?.matrixifyContext;
    if (!matrixifyContext) return filters;

    // Merge cell filters with drill filters
    const enhancedDrillBy = filters.drillBy
      ? {
          ...filters.drillBy,
          filters: [
            ...(filters.drillBy.filters || []),
            ...(matrixifyContext.cellFilters || []),
          ],
        }
      : undefined;

    return {
      ...filters,
      drillBy: enhancedDrillBy,
    };
  }, [filters]);

  // Use cell's formData for drill-to-detail if from matrixified cell
  const drillFormData = useMemo(() => {
    const matrixifyContext = (filters as any)?.matrixifyContext;
    // If this is from a matrixified cell, use the cell's formData which includes adhoc_filters
    return matrixifyContext?.cellFormData || formData;
  }, [filters, formData]);

  const [drillModalIsOpen, setDrillModalIsOpen] = useState(false);
  const [drillByColumn, setDrillByColumn] = useState<Column>();
  // Drill by config as selected in the submenu (e.g. with the chosen
  // x-axis/series filter scope applied), used over the raw context filters
  const [selectedDrillByConfig, setSelectedDrillByConfig] =
    useState<ContextMenuFilters['drillBy']>();
  const [showDrillByModal, setShowDrillByModal] = useState(false);

  const closeContextMenu = useCallback(() => {
    visibleRef.current = false;
    setVisible(false);
    onClose();
  }, [onClose]);

  const handleDrillBy = useCallback(
    (
      column: Column,
      _dataset: Dataset,
      drillByConfig?: ContextMenuFilters['drillBy'],
    ) => {
      setDrillByColumn(column);
      setSelectedDrillByConfig(drillByConfig);
      setShowDrillByModal(true);
    },
    [],
  );

  const handleCloseDrillByModal = useCallback(() => {
    setShowDrillByModal(false);
  }, []);

  const drillByModalConfig = selectedDrillByConfig ?? enhancedFilters?.drillBy;

  const menuItems: MenuItem[] = [];

  const showDrillToDetail =
    isFeatureEnabled(FeatureFlag.DrillToDetail) &&
    canDrillToDetail &&
    isDisplayed(ContextMenuItem.DrillToDetail);

  const showDrillBy =
    isFeatureEnabled(FeatureFlag.DrillBy) &&
    canDrillBy &&
    isDisplayed(ContextMenuItem.DrillBy) &&
    !(
      formData.matrixify_enable === true &&
      ((formData.matrixify_mode_rows !== undefined &&
        formData.matrixify_mode_rows !== 'disabled') ||
        (formData.matrixify_mode_columns !== undefined &&
          formData.matrixify_mode_columns !== 'disabled'))
    ); // Disable drill by when matrixify is enabled

  const datasetResource = useDatasetDrillInfo(
    formData.datasource,
    dashboardId,
    formData,
    !canDrillToDetail && !canDrillBy,
  );

  const isLoadingDataset = datasetResource.status === ResourceStatus.Loading;

  // Compute filteredDataset with all columns returned + a filtered list of valid drillable options
  const filteredDataset = useMemo(() => {
    // Short circuit if still loading
    if (datasetResource.status !== ResourceStatus.Complete) {
      return undefined;
    }

    // No need to filter the dataset if Drill By is not allowed
    if (!showDrillBy) {
      return datasetResource.result;
    }

    const dataset = datasetResource.result;

    const filteredColumns = ensureIsArray(dataset.columns).filter(
      column =>
        // Both the API and the extension return every column, since the same
        // payload resolves display labels elsewhere. Only dimensions are drillable.
        column.groupby &&
        !ensureIsArray(
          formData[filters?.drillBy?.groupbyFieldName ?? ''],
        ).includes(column.column_name) &&
        column.column_name !== formData.x_axis &&
        ensureIsArray(additionalConfig?.drillBy?.excludedColumns)?.every(
          excludedCol => excludedCol.column_name !== column.column_name,
        ),
    );

    return {
      ...dataset,
      drillable_columns: filteredColumns,
    };
  }, [
    datasetResource.status,
    datasetResource.result,
    showDrillBy,
    enhancedFilters?.drillBy?.groupbyFieldName,
    formData.x_axis,
    formData[enhancedFilters?.drillBy?.groupbyFieldName ?? ''],
    additionalConfig?.drillBy?.excludedColumns,
  ]);

  const showCrossFilters = isDisplayed(ContextMenuItem.CrossFilter);

  const isCrossFilteringSupportedByChart = getChartMetadataRegistry()
    .get(formData.viz_type)
    ?.behaviors?.includes(Behavior.InteractiveChart);

  let itemsCount = 0;
  if (showCrossFilters) {
    itemsCount += 1;
  }
  if (showDrillToDetail) {
    itemsCount += 2; // Drill to detail always has 2 top-level menu items
  }
  if (showDrillBy) {
    itemsCount += 1;
  }
  if (itemsCount === 0) {
    itemsCount = 1; // "No actions" appears if no actions in menu
  }

  const drillDetailMenuItems = useDrillDetailMenuItems({
    formData: drillFormData,
    filters: filters?.drillToDetail,
    setFilters,
    isContextMenu: true,
    contextMenuY: clientY,
    onSelection,
    submenuIndex: showCrossFilters ? 2 : 1,
    setShowModal: setDrillModalIsOpen,
    dataset: filteredDataset,
    isLoadingDataset,
    ...additionalConfig?.drillToDetail,
  });

  if (showCrossFilters) {
    // Removing an applied cross-filter stays possible when the scope is empty
    const isCrossFilterDisabled =
      !isCrossFilteringSupportedByChart ||
      !crossFiltersEnabled ||
      !filters?.crossFilter ||
      (!hasCrossFilterTargets && !filters.crossFilter.isCurrentValueSelected);

    let crossFilteringTooltipTitle: ReactNode = null;
    if (!isCrossFilterDisabled) {
      crossFilteringTooltipTitle = (
        <>
          <div>
            {t(
              "Cross-filter will be applied to the charts in this chart's cross-filtering scope.",
            )}
          </div>
          <div>
            {t('You can also just click on the chart to apply cross-filter.')}
          </div>
        </>
      );
    } else if (!crossFiltersEnabled) {
      crossFilteringTooltipTitle = (
        <>
          <div>{t('Cross-filtering is not enabled for this dashboard.')}</div>
        </>
      );
    } else if (!isCrossFilteringSupportedByChart) {
      crossFilteringTooltipTitle = (
        <>
          <div>
            {t('This visualization type does not support cross-filtering.')}
          </div>
        </>
      );
    } else if (!filters?.crossFilter) {
      crossFilteringTooltipTitle = (
        <>
          <div>{t(`You can't apply cross-filter on this data point.`)}</div>
        </>
      );
    } else if (!hasCrossFilterTargets) {
      crossFilteringTooltipTitle = (
        <>
          <div>
            {t(
              "This chart's cross-filtering scope doesn't include any other charts.",
            )}
          </div>
        </>
      );
    }

    menuItems.push(
      {
        key: 'cross-filtering-menu-item',
        label: filters?.crossFilter?.isCurrentValueSelected ? (
          t('Remove cross-filter')
        ) : (
          <span>
            {t('Add cross-filter')}
            <MenuItemTooltip
              title={crossFilteringTooltipTitle}
              color={!isCrossFilterDisabled ? theme.colorIcon : undefined}
            />
          </span>
        ),
        disabled: isCrossFilterDisabled,
        onClick: () => {
          if (filters?.crossFilter) {
            if (setDataMask) {
              setDataMask(filters.crossFilter.dataMask);
            } else {
              releaseFilterKeyPublish();
              dispatch(updateDataMask(id, filters.crossFilter.dataMask));
            }
          }
        },
      },
      ...(itemsCount > 1
        ? [{ key: 'divider-1', type: 'divider' as const }]
        : []),
    );
  }
  if (showDrillToDetail) {
    menuItems.push(...drillDetailMenuItems);
  }

  if (showDrillBy) {
    if (menuItems.length > 0) {
      menuItems.push({ key: 'divider-drill-by', type: 'divider' as const });
    }

    const hasDrillBy = enhancedFilters?.drillBy?.groupbyFieldName;
    const handlesDimensionContextMenu = getChartMetadataRegistry()
      .get(formData.viz_type)
      ?.behaviors.find(behavior => behavior === Behavior.DrillBy);
    const isDrillByDisabled = !handlesDimensionContextMenu || !hasDrillBy;

    // Add a custom render component for DrillBy submenu to support react-window
    menuItems.push({
      key: 'drill-by-submenu',
      disabled: isDrillByDisabled,
      label: (
        <DrillBySubmenu
          drillByConfig={enhancedFilters?.drillBy}
          onSelection={onSelection}
          onCloseMenu={closeContextMenu}
          formData={formData}
          onDrillBy={handleDrillBy}
          dataset={filteredDataset}
          isLoadingDataset={isLoadingDataset}
          {...(additionalConfig?.drillBy || {})}
        />
      ),
    });
  }

  const open = useCallback(
    (clientX: number, clientY: number, filters?: ContextMenuFilters) => {
      const adjustedY = getMenuAdjustedY(clientY, itemsCount);
      setState({
        clientX,
        clientY: adjustedY,
        filters,
      });

      // Some chart libraries (e.g. AG Grid) can dispatch a single logical
      // right-click as two contextmenu events in quick succession, calling
      // `open()` twice. Since Ant Design's Dropdown treats a click on an
      // already-open trigger as a toggle-to-close, re-clicking the hidden
      // span here on the second call would immediately close the menu we
      // just opened. Only click it when the menu isn't already visible; the
      // position/filters update above still applies on every call.
      //
      // visibleRef (not the `visible` state) drives this guard: the state
      // update from the first call's click hasn't been committed by the time
      // the second call runs, so a state-based check would still read the
      // stale `false` from this render's closure and click twice anyway.
      if (!visibleRef.current) {
        visibleRef.current = true;
        // Ant Design's Dropdown does not offer an imperative API and we
        // can't attach event triggers to charts' SVG elements, so we use a
        // hidden span that gets clicked on when receiving click events from
        // the charts.
        document.getElementById(`hidden-span-${id}`)?.click();
      }
    },
    [id, itemsCount],
  );

  useImperativeHandle(
    ref,
    () => ({
      open,
    }),
    [open],
  );

  const renderDropdown = useCallback(
    (menu: ReactNode) => <ChartContextMenuDropdown menu={menu} />,
    [],
  );

  return ReactDOM.createPortal(
    <>
      <Dropdown
        menu={{
          items:
            menuItems.length > 0
              ? menuItems
              : [{ key: 'no-actions', label: t('No actions'), disabled: true }],
          onClick: () => {
            visibleRef.current = false;
            setVisible(false);
            onClose();
          },
        }}
        dropdownRender={renderDropdown}
        trigger={['click']}
        onOpenChange={value => {
          visibleRef.current = value;
          setVisible(value);
          if (!value) {
            onClose();
          }
        }}
        open={visible}
      >
        <span
          id={`hidden-span-${id}`}
          css={{
            visibility: 'hidden',
            position: 'fixed',
            top: clientY,
            left: clientX,
            width: 1,
            height: 1,
          }}
        />
      </Dropdown>
      {showDrillToDetail && (
        <DrillDetailModal
          initialFilters={modalFilters}
          chartId={id}
          formData={drillFormData}
          showModal={drillModalIsOpen}
          onHideModal={() => {
            setDrillModalIsOpen(false);
          }}
          dataset={filteredDataset}
        />
      )}
      {showDrillByModal &&
        drillByColumn &&
        filteredDataset &&
        drillByModalConfig && (
          <DrillByModal
            column={drillByColumn}
            drillByConfig={drillByModalConfig}
            formData={formData}
            onHideModal={handleCloseDrillByModal}
            dataset={filteredDataset}
            canDownload={canDownload}
          />
        )}
    </>,
    document.body,
  );
};

export default forwardRef(ChartContextMenu);

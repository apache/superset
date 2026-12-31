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
import { useState, useMemo, useCallback, useEffect, useRef, memo } from 'react';

import { ResizeCallback, ResizeStartCallback } from 're-resizable';
import cx from 'classnames';
import { useSelector } from 'react-redux';
import { css, useTheme } from '@apache-superset/core/theme';
import { DynamicTitleConfig, LayoutItem, RootState } from 'src/dashboard/types';
import AnchorLink from 'src/dashboard/components/AnchorLink';
import Chart from 'src/dashboard/components/gridComponents/Chart';
import DeleteComponentButton from 'src/dashboard/components/DeleteComponentButton';
import CssHooksSettings from 'src/dashboard/components/CssHooksSettings';
import ChartTitleEditor from 'src/dashboard/components/ChartTitleEditor';
import IconButton from 'src/dashboard/components/IconButton';
import { useDynamicChartTitle } from 'src/dashboard/util/useDynamicChartTitle';
import { getCssHookProps } from 'src/dashboard/util/cssHooks';
import { getChartBaseTitle } from 'src/dashboard/util/dynamicTitle';
import { t } from '@apache-superset/core/translation';
import { Draggable } from 'src/dashboard/components/dnd/DragDroppable';
import { ConnectDragSource } from 'react-dnd';
import HoverMenu from 'src/dashboard/components/menu/HoverMenu';
import ResizableContainer from 'src/dashboard/components/resizable/ResizableContainer';
import getChartAndLabelComponentIdFromPath from 'src/dashboard/util/getChartAndLabelComponentIdFromPath';
import useFilterFocusHighlightStyles from 'src/dashboard/util/useFilterFocusHighlightStyles';
import { AntdThemeProvider, Icons } from '@superset-ui/core/components';
import { COLUMN_TYPE, ROW_TYPE } from 'src/dashboard/util/componentTypes';
import {
  GRID_BASE_UNIT,
  GRID_COLUMN_COUNT,
  GRID_GUTTER_SIZE,
  GRID_MIN_COLUMN_COUNT,
  GRID_MIN_ROW_UNITS,
} from 'src/dashboard/util/constants';
import { useIsMobile } from 'src/hooks/useIsMobile';

export const CHART_MARGIN = 32;

// Vertical space reserved for app chrome (main nav + dashboard header +
// tab bar) when capping chart heights to the viewport on mobile.
export const MOBILE_CHROME_HEIGHT = 160;

export interface ChartHolderProps {
  id: string;
  parentId: string;
  dashboardId: number;
  component: LayoutItem;
  parentComponent: LayoutItem;
  getComponentById?: (id?: string) => LayoutItem | undefined;
  index: number;
  depth: number;
  editMode: boolean;
  directPathLastUpdated?: number;
  fullSizeChartId: number | null;
  isComponentVisible: boolean;

  // grid related
  availableColumnCount: number;
  columnWidth: number;
  onResizeStart: ResizeStartCallback;
  onResize: ResizeCallback;
  onResizeStop: ResizeCallback;

  // dnd
  deleteComponent: (id: string, parentId: string) => void;
  updateComponents: (components: Record<string, LayoutItem>) => void;
  handleComponentDrop: (...args: unknown[]) => unknown;
  setFullSizeChartId: (chartId: number | null) => void;
  isInView: boolean;
}

const ChartHolder = ({
  id,
  parentId,
  component,
  parentComponent,
  index,
  depth,
  availableColumnCount,
  columnWidth,
  onResizeStart,
  onResize,
  onResizeStop,
  editMode,
  isComponentVisible,
  dashboardId,
  fullSizeChartId,
  getComponentById = () => undefined,
  deleteComponent,
  updateComponents,
  handleComponentDrop,
  setFullSizeChartId,
  isInView,
}: ChartHolderProps) => {
  const theme = useTheme();
  const isMobile = useIsMobile();
  const fullSizeStyle = css`
    && {
      position: fixed !important;
      z-index: 3000;
      left: 0;
      top: 0;
      padding: ${theme.sizeUnit * 2}px;
    }
  `;
  const { chartId } = component.meta;
  const cssHookProps = getCssHookProps(component.meta);
  const [isTitleEditorOpen, setTitleEditorOpen] = useState(false);
  const titleEditorButtonRef = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (!isTitleEditorOpen) {
      return undefined;
    }
    // Restore focus after the dialog has unmounted, outside its focus trap.
    return () => titleEditorButtonRef.current?.focus();
  }, [isTitleEditorOpen]);
  // The editor renders only in edit mode; close it when edit mode ends so it
  // does not reopen on its own the next time edit mode starts.
  useEffect(() => {
    if (!editMode) {
      setTitleEditorOpen(false);
    }
  }, [editMode]);
  const baseTitle = getChartBaseTitle(
    component.meta.sliceNameOverride,
    component.meta.sliceName,
  );
  const localizedName = useSelector((state: RootState) =>
    chartId === undefined
      ? undefined
      : state.sliceEntities?.slices?.[chartId]?.localized_name,
  );
  // Chart localizes only a title equal to the chart name, which a dynamic title
  // never is, so {{chart_title}} uses the localized name when nothing overrides it.
  const dynamicBaseTitle =
    component.meta.sliceNameOverride ||
    localizedName ||
    component.meta.sliceName ||
    '';
  const { title: displayTitle } = useDynamicChartTitle(
    chartId ?? 0,
    component.meta.dynamicTitle ? dynamicBaseTitle : baseTitle,
    component.meta.dynamicTitle,
  );
  const isFullSize = fullSizeChartId === chartId;
  const chartHolderRef = useRef<HTMLDivElement | null>(null);

  // Tracks viewport height while mobile so the height cap below stays
  // correct across device rotation and mobile browser chrome (address
  // bar) show/hide, instead of freezing at whatever height was current
  // when isMobile last flipped.
  const [viewportHeight, setViewportHeight] = useState(
    () => window.innerHeight,
  );
  useEffect(() => {
    if (!isMobile) {
      return undefined;
    }
    const updateViewportHeight = () => setViewportHeight(window.innerHeight);
    updateViewportHeight();
    window.addEventListener('resize', updateViewportHeight);
    window.addEventListener('orientationchange', updateViewportHeight);
    return () => {
      window.removeEventListener('resize', updateViewportHeight);
      window.removeEventListener('orientationchange', updateViewportHeight);
    };
  }, [isMobile]);

  const focusHighlightStyles = useFilterFocusHighlightStyles(chartId ?? 0);
  const directPathToChild = useSelector(
    (state: RootState) => state.dashboardState.directPathToChild,
  );
  const directPathLastUpdated = useSelector(
    (state: RootState) => state.dashboardState.directPathLastUpdated ?? 0,
  );

  const [extraControls, setExtraControls] = useState<Record<string, unknown>>(
    {},
  );
  const [outlinedComponentId, setOutlinedComponentId] = useState<string>();
  const [outlinedColumnName, setOutlinedColumnName] = useState<string>();
  const [currentDirectPathLastUpdated, setCurrentDirectPathLastUpdated] =
    useState(0);

  const infoFromPath = useMemo(
    () => getChartAndLabelComponentIdFromPath(directPathToChild ?? []) as any,
    [directPathToChild],
  );

  // Calculate if the chart should be outlined
  useEffect(() => {
    const { label: columnName, chart: chartComponentId } = infoFromPath;

    if (
      directPathLastUpdated !== currentDirectPathLastUpdated &&
      component.id === chartComponentId
    ) {
      setCurrentDirectPathLastUpdated(directPathLastUpdated);
      setOutlinedComponentId(component.id);
      setOutlinedColumnName(columnName);
    }
  }, [
    component,
    currentDirectPathLastUpdated,
    directPathLastUpdated,
    infoFromPath,
  ]);

  // Remove the chart outline after a defined time
  useEffect(() => {
    let timerId: NodeJS.Timeout | undefined;
    if (outlinedComponentId) {
      timerId = setTimeout(() => {
        setOutlinedComponentId(undefined);
        setOutlinedColumnName(undefined);
      }, 2000);
    }

    return () => {
      if (timerId) {
        clearTimeout(timerId);
      }
    };
  }, [outlinedComponentId]);

  const widthMultiple = useMemo(() => {
    // Mobile consumption mode stacks charts vertically at full width, so
    // report the full column count. This keeps the pixel width handed to the
    // chart plugin (and to ResizableContainer's inline size) in sync with the
    // stacked layout instead of the desktop grid fraction.
    if (isMobile && !editMode) {
      return GRID_COLUMN_COUNT;
    }

    const columnParentWidth = getComponentById(
      parentComponent.parents?.find(parent => parent.startsWith(COLUMN_TYPE)),
    )?.meta?.width;

    let widthMultiple = component.meta.width || GRID_MIN_COLUMN_COUNT;
    if (parentComponent.type === COLUMN_TYPE) {
      widthMultiple = parentComponent.meta.width || GRID_MIN_COLUMN_COUNT;
    } else if (columnParentWidth && widthMultiple > columnParentWidth) {
      widthMultiple = columnParentWidth;
    }

    return widthMultiple;
  }, [
    component,
    getComponentById,
    isMobile,
    editMode,
    parentComponent.meta.width,
    parentComponent.parents,
    parentComponent.type,
  ]);

  // Grid units of height for this chart. In mobile consumption mode the
  // authored desktop height is capped to the viewport (minus app chrome) so
  // tall charts don't dominate the single-column stacked layout. Used for
  // both the ResizableContainer shell and the height handed to the plugin,
  // so the two can't disagree.
  const heightMultiple = useMemo(() => {
    const authoredHeight = component.meta.height ?? GRID_MIN_ROW_UNITS;
    if (isMobile && !editMode) {
      const maxUnits = Math.floor(
        (viewportHeight - MOBILE_CHROME_HEIGHT) / GRID_BASE_UNIT,
      );
      return Math.max(GRID_MIN_ROW_UNITS, Math.min(authoredHeight, maxUnits));
    }
    return authoredHeight;
  }, [component.meta.height, isMobile, editMode, viewportHeight]);

  const { chartWidth, chartHeight } = useMemo(() => {
    let width = 0;
    let height = 0;

    if (isFullSize) {
      width = window.innerWidth - CHART_MARGIN;
      height = window.innerHeight - CHART_MARGIN;
    } else {
      width = Math.floor(
        widthMultiple * columnWidth +
          (widthMultiple - 1) * GRID_GUTTER_SIZE -
          CHART_MARGIN,
      );
      height = Math.floor(heightMultiple * GRID_BASE_UNIT - CHART_MARGIN);
    }

    return {
      chartWidth: width,
      chartHeight: height,
    };
  }, [columnWidth, heightMultiple, isFullSize, widthMultiple]);

  const handleDeleteComponent = useCallback(() => {
    deleteComponent(id, parentId);
  }, [deleteComponent, id, parentId]);

  const handleUpdateSliceName = useCallback(
    (nextName: string) => {
      updateComponents({
        [component.id]: {
          ...component,
          meta: {
            ...component.meta,
            sliceNameOverride: nextName,
          },
        },
      });
    },
    [component, updateComponents],
  );

  const handleHideTitleEditor = () => {
    setTitleEditorOpen(false);
  };

  const handleApplyTitle = (
    nextTitle: string,
    dynamicTitle?: DynamicTitleConfig,
  ) => {
    const meta = { ...component.meta, dynamicTitle };
    if (nextTitle !== baseTitle) {
      meta.sliceNameOverride = nextTitle;
    }
    updateComponents({
      [component.id]: {
        ...component,
        meta,
      },
    });
    handleHideTitleEditor();
  };

  const handleToggleFullSize = useCallback(() => {
    setFullSizeChartId(isFullSize ? null : (chartId ?? null));
  }, [chartId, isFullSize, setFullSizeChartId]);

  const handleExtraControl = useCallback((name: string, value: unknown) => {
    setExtraControls(current => ({
      ...current,
      [name]: value,
    }));
  }, []);

  const renderChild = useCallback(
    ({ dragSourceRef }: { dragSourceRef?: ConnectDragSource }) => (
      <ResizableContainer
        id={component.id}
        adjustableWidth={parentComponent.type === ROW_TYPE}
        adjustableHeight
        widthStep={columnWidth}
        widthMultiple={widthMultiple}
        heightStep={GRID_BASE_UNIT}
        heightMultiple={heightMultiple}
        minWidthMultiple={GRID_MIN_COLUMN_COUNT}
        minHeightMultiple={GRID_MIN_ROW_UNITS}
        maxWidthMultiple={availableColumnCount + widthMultiple}
        onResizeStart={onResizeStart}
        onResize={onResize}
        onResizeStop={onResizeStop}
        editMode={editMode}
      >
        <div
          ref={el => {
            if (typeof dragSourceRef === 'function') {
              dragSourceRef(el);
            } else if (
              dragSourceRef &&
              Object.prototype.hasOwnProperty.call(dragSourceRef, 'current')
            ) {
              (
                dragSourceRef as React.MutableRefObject<HTMLDivElement | null>
              ).current = el;
            }
            chartHolderRef.current = el;
          }}
          data-test="dashboard-component-chart-holder"
          style={focusHighlightStyles}
          css={isFullSize ? fullSizeStyle : undefined}
          className={cx(
            'dashboard-component',
            'dashboard-component-chart-holder',
            // The following class is added to support custom dashboard styling via the CSS editor
            `dashboard-chart-id-${chartId}`,
            outlinedComponentId ? 'fade-in' : 'fade-out',
            cssHookProps.className,
          )}
          id={cssHookProps.id}
        >
          <AntdThemeProvider
            getPopupContainer={(triggerNode?: HTMLElement) => {
              // Only the fullscreen element's subtree is painted, so popups
              // have to be portaled into it rather than to document.body.
              // Resolve it directly instead of matching a selector: the
              // production build strips data-test attributes.
              const fullscreenElement =
                document.fullscreenElement as HTMLElement | null;
              return triggerNode && fullscreenElement?.contains(triggerNode)
                ? fullscreenElement
                : document.body;
            }}
          >
            {!editMode && (
              <AnchorLink
                id={component.id}
                scrollIntoView={outlinedComponentId === component.id}
              />
            )}
            {!!outlinedComponentId && (
              <style>
                {`label[for=${outlinedColumnName}] + .Select .Select__control {
                      border-color: ${theme.colorPrimary};
                      transition: border-color 1s ease-in-out;
                    }`}
              </style>
            )}
            <Chart
              componentId={component.id}
              id={component.meta.chartId ?? 0}
              dashboardId={dashboardId}
              width={chartWidth}
              height={chartHeight}
              sliceName={editMode ? baseTitle : displayTitle}
              updateSliceName={(_sliceId: number, name: string) =>
                handleUpdateSliceName(name)
              }
              isComponentVisible={isComponentVisible}
              handleToggleFullSize={handleToggleFullSize}
              isFullSize={isFullSize}
              setControlValue={handleExtraControl}
              extraControls={extraControls}
              isInView={isInView}
              chartHolderRef={chartHolderRef}
            />
            {editMode && (
              <HoverMenu position="top">
                <IconButton
                  ref={titleEditorButtonRef}
                  label={t('Configure chart title')}
                  hideVisibleLabel
                  icon={<Icons.EditOutlined iconSize="l" />}
                  onClick={() => setTitleEditorOpen(true)}
                />
                <CssHooksSettings
                  component={component}
                  updateComponents={updateComponents}
                />
                <div data-test="dashboard-delete-component-button">
                  <DeleteComponentButton onDelete={handleDeleteComponent} />
                </div>
              </HoverMenu>
            )}
          </AntdThemeProvider>
        </div>
      </ResizableContainer>
    ),
    [
      component,
      updateComponents,
      cssHookProps.id,
      cssHookProps.className,
      baseTitle,
      displayTitle,
      parentComponent.type,
      columnWidth,
      heightMultiple,
      widthMultiple,
      availableColumnCount,
      onResizeStart,
      onResize,
      onResizeStop,
      editMode,
      focusHighlightStyles,
      isFullSize,
      fullSizeStyle,
      chartId,
      outlinedComponentId,
      outlinedColumnName,
      dashboardId,
      chartWidth,
      chartHeight,
      handleUpdateSliceName,
      isComponentVisible,
      handleToggleFullSize,
      handleExtraControl,
      extraControls,
      isInView,
      handleDeleteComponent,
    ],
  );

  return (
    <>
      <Draggable
        component={component}
        parentComponent={parentComponent}
        orientation={parentComponent.type === ROW_TYPE ? 'column' : 'row'}
        index={index}
        depth={depth}
        onDrop={handleComponentDrop}
        disableDragDrop={false}
        editMode={editMode}
      >
        {renderChild}
      </Draggable>
      {editMode && isTitleEditorOpen && (
        <ChartTitleEditor
          chartId={chartId ?? 0}
          baseTitle={baseTitle}
          originalTitle={localizedName || component.meta.sliceName || ''}
          displayBaseTitle={dynamicBaseTitle}
          config={component.meta.dynamicTitle}
          onApply={handleApplyTitle}
          onHide={handleHideTitleEditor}
        />
      )}
    </>
  );
};

export default memo(ChartHolder);

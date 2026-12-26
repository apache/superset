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
/* eslint-env browser */
import cx from 'classnames';
import { useDispatch, useSelector } from 'react-redux';
import {
  Suspense,
  memo,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { lazyWithRetry } from 'src/utils/lazyWithRetry';
import { t } from '@apache-superset/core/translation';
import {
  addAlpha,
  isFeatureEnabled,
  FeatureFlag,
  JsonObject,
  useElementOnScreen,
} from '@superset-ui/core';
import { css, styled, useTheme } from '@apache-superset/core/theme';
import type { AppDispatch } from 'src/views/store';
import { Drawer, EmptyState, Loading } from '@superset-ui/core/components';
import { ErrorBoundary, BasicErrorAlert } from 'src/components';
import { VisuallyHidden } from 'src/components/Accessibility';
import BuilderComponentPane from 'src/dashboard/components/BuilderComponentPane';
import DashboardHeader from 'src/dashboard/components/Header';
import HeadlessAutoRefresh from 'src/dashboard/components/Header/HeadlessAutoRefresh';
import { Icons } from '@superset-ui/core/components/Icons';
import IconButton from 'src/dashboard/components/IconButton';
import { Droppable } from 'src/dashboard/components/dnd/DragDroppable';
import DashboardComponent from 'src/dashboard/containers/DashboardComponent';
import WithPopoverMenu from 'src/dashboard/components/menu/WithPopoverMenu';
import getDirectPathToTabIndex from 'src/dashboard/util/getDirectPathToTabIndex';
import { URL_PARAMS } from 'src/constants';
import { getUrlParam } from 'src/utils/urlUtils';
import { FilterBarOrientation } from 'src/dashboard/types';
import {
  DASHBOARD_GRID_ID,
  DASHBOARD_ROOT_DEPTH,
  DASHBOARD_ROOT_ID,
  DashboardStandaloneMode,
} from 'src/dashboard/util/constants';
import FilterBar from 'src/dashboard/components/nativeFilters/FilterBar';
import {
  useDashboardLayout,
  deleteTopLevelTabs,
  clearLayoutHistory,
  useFilterBarOrientation,
  useCanEditDashboard,
  useDashboardId,
  useEditMode,
  useFullSizeChartId,
  useDashboardIsSaving,
  setDirectPathToChild,
  setEditMode,
} from 'src/dashboard/stores';
import { useHandleComponentDrop } from 'src/dashboard/hooks/useHandleComponentDrop';
import { useUiConfig } from 'src/components/UiConfigContext';
import { isDashboardHeaderHidden } from 'src/dashboard/util/isDashboardHeaderHidden';
import { isMobileConsumptionEnabled, useIsMobile } from 'src/hooks/useIsMobile';
import ResizableSidebar from 'src/components/ResizableSidebar';
import {
  BUILDER_SIDEPANEL_WIDTH,
  CLOSED_FILTER_BAR_WIDTH,
  FILTER_BAR_HEADER_HEIGHT,
  MAIN_HEADER_HEIGHT,
  OPEN_FILTER_BAR_MAX_WIDTH,
  OPEN_FILTER_BAR_WIDTH,
  EMPTY_CONTAINER_Z_INDEX,
} from 'src/dashboard/constants';
import { useCanRestoreDashboard } from 'src/features/versionHistory/canRestoreDashboard';
import {
  closeVersionHistoryPanel,
  selectIsDashboardVersionPreviewActive,
} from 'src/features/versionHistory/reducer';
import { StickyTabsOffsetContext } from 'src/dashboard/components/gridComponents/TabsRenderer';
import { isEmbedded } from 'src/dashboard/util/isEmbedded';
import { getRootLevelTabsComponent, shouldFocusTabs } from './utils';
import DashboardContainer from './DashboardContainer';
import { useNativeFilters } from './state';
import { useTimeRangeLimitsMode } from 'src/dashboard/components/nativeFilters/FilterBar/utils';
import ViewListExtension from 'src/components/ViewListExtension';
import { ViewLocations } from 'src/core/viewLocations';
import DashboardWrapper from './DashboardWrapper';
import TimeRangeLimitsAlert from './TimeRangeLimitsAlert';
import TimeRangeLimitsEditorNotice from './TimeRangeLimitsEditorNotice';

// Lazy-loaded so deployments with the VersionHistory flag off never pay
// the bundle cost of the feature's component graph.
const DashboardVersionHistory = lazyWithRetry(
  () => import('src/features/versionHistory/DashboardVersionHistory'),
);
const PreviewBanner = lazyWithRetry(
  () => import('src/features/versionHistory/PreviewBanner'),
);

// @z-index-above-dashboard-charts + 1 = 11
const FiltersPanel = styled.div<{ width: number; hidden: boolean }>`
  background-color: ${({ theme }) => theme.colorBgContainer};
  grid-column: 1;
  grid-row: 1 / span 2;
  z-index: 11;
  width: ${({ width }) => width}px;
  /* In an embed the bar inside this column is bounded to its content so the
     action buttons stay reachable, which leaves its own border ending partway
     down. This column always spans the full grid, so the separator lives here
     instead of on the bar. */
  ${({ theme }) =>
    isEmbedded() && `border-right: 1px solid ${theme.colorSplit};`}
  ${({ hidden }) => hidden && `display: none;`}
`;

const StickyPanel = styled.div<{ width: number }>`
  position: sticky;
  top: -1px;
  width: ${({ width }) => width}px;
  flex: 0 0 ${({ width }) => width}px;
`;

// Gates the horizontal filter bar while a historical version is previewed.
// The bar sits in the sticky header, which has no background of its own, so
// fading the gate itself would let content scrolled beneath the header show
// through the bar. The gate stays opaque and only the bar inside it fades.
const HorizontalFilterBarGate = styled.div<{ gated: boolean }>`
  ${({ theme, gated }) =>
    gated &&
    css`
      pointer-events: none;
      background-color: ${theme.colorBgBase};
      & > * {
        opacity: 0.5;
      }
    `}
`;

// The sticky header has no background of its own; this keeps content
// scrolled beneath it from showing through the banner's rounded corners.
const PreviewBannerSlot = styled.div`
  background-color: ${({ theme }) => theme.colorBgBase};
`;

// @z-index-above-dashboard-popovers (99) + 1 = 100
const StyledHeader = styled.div`
  ${({ theme }) => css`
    grid-column: 2;
    grid-row: 1;
    position: sticky;
    top: 0;
    z-index: 99;
    /* The grid track already knows how wide this column is. Capping against
       100vw measured the viewport including the scrollbar gutter, so the
       header could run past the visible edge. */
    min-width: 0;
    max-width: 100%;

    /* Mobile consumption mode: let the dashboard title scroll away and keep
       only the tab bar sticky. A pinned title would sit underneath the
       higher-z sticky tabs, leaving its bottom edge (kebab button) peeking
       out below the tab bar. */
    ${
      isMobileConsumptionEnabled() &&
      css`
        @media (max-width: ${theme.screenSMMax}px) {
          position: relative;
        }
      `
    }

    .empty-droptarget {
      min-height: ${theme.sizeUnit * 4}px;
    }

    .empty-droptarget:before {
      position: absolute;
      content: '';
      display: none;
      width: calc(100% - ${theme.sizeUnit * 2}px);
      height: calc(100% - ${theme.sizeUnit * 2}px);
      left: ${theme.sizeUnit}px;
      top: ${theme.sizeUnit}px;
      border: 1px dashed transparent;
      border-radius: ${theme.borderRadius}px;
      opacity: 0.5;
    }
  `}
`;

const StyledContent = styled.div<{
  fullSizeChartId: number | null;
}>`
  grid-column: 2;
  grid-row: 2;
  /* @z-index-above-dashboard-header (100) + 2 = 102: a maximized chart
     must also cover the version-history panel (98, the content-area
     overlay). */
  ${({ fullSizeChartId }) => fullSizeChartId && `z-index: 102;`}
`;

// The version-history panel lives in the dashboard CONTENT area, below the
// header, mirroring the chart panel's placement in Explore: the
// page header, the global nav and the dashboard's Share / Edit / ⋯ controls
// stay in the document flow above it and remain visible and clickable.
//
// It has one layout at every viewport width, so window width and browser
// zoom never change where it opens. It cannot be an in-flow grid column:
// the content column cannot shrink below the dashboard's min-content width,
// so below roughly 1450px the panel would be pushed past the page's right
// edge.
//
// The column is therefore an absolutely-positioned grid item placed in the
// content cell (column 2, row 2) — an absolutely-positioned grid item uses
// its grid AREA as containing block — so it overlays the content's right
// edge, adds no width to the grid, and never covers the header row or the
// nav. It stacks below the sticky header (99) and below a maximized chart
// (102). Because the dashboard page owns the scroll and the content cell is
// as tall as the dashboard, the panel itself (the ``aside``) is sticky at
// the measured header height so it never slides under the header while
// scrolled.
const VersionHistoryColumn = styled.div<{
  topOffset: number;
  bottomOffset: number;
}>`
  ${({ theme, topOffset, bottomOffset }) => css`
    /* Below the sticky header (99) and a maximized chart (102). */
    grid-column: 2;
    grid-row: 2;
    position: absolute;
    top: 0;
    right: 0;
    bottom: 0;
    align-self: stretch;
    z-index: 98;
    box-shadow: ${theme.boxShadow};
    /* Load-bearing contract with DashboardVersionHistory's closed state:
       it must render nothing in place (its restore modal portals out), so
       :empty hides the host and its shadow at the content's right edge.
       Pinned by the closed-state test in DashboardVersionHistory.test.tsx. */
    &:empty {
      display: none;
    }
    /* The column spans the whole (tall) content cell; keep the panel itself
       in view below the sticky header while the page scrolls. The visible
       header bottom includes any global navigation that has not scrolled
       away, so re-measuring it keeps the panel at the viewport bottom. The
       panel's root is VersionHistoryPanel's <aside>. */
    & > aside {
      position: sticky;
      top: ${topOffset}px;
      height: calc(100vh - ${bottomOffset}px);
    }
  `}
`;

// Host-only. Contributions arrive by registering at `dashboard.sidebar`,
// not by finding this element and portaling into it.
const EXTENSION_SIDEBAR_COLUMN_ID = 'superset-dashboard-extension-sidebar';

/**
 * The column extensions contribute a dashboard-side panel into.
 *
 * `&:empty` is load-bearing: laid out with nothing in it, the column still
 * covers the right-hand edge of the grid and swallows clicks meant for the
 * charts under it. The height stops at the viewport bottom rather than
 * running `100vh` from below the header, which would push its last rows off
 * the screen.
 */
const ExtensionSidebarColumn = styled.div`
  grid-column: 3;
  grid-row: 1 / span 2;
  position: sticky;
  top: 0;
  align-self: start;
  height: calc(100vh - ${MAIN_HEADER_HEIGHT}px);
  z-index: 99;
  /* An implicit third track (DashboardWrapper declares two: auto 1fr),
     sized to its content -- so capped, or a wide contribution takes the
     width it asks for out of the chart area beside it. */
  max-width: min(400px, 33vw);
  overflow-x: hidden;

  &:empty {
    display: none;
  }
`;

const DashboardContentWrapper = styled.div`
  ${({ theme }) => css`
    &.dashboard {
      position: relative;
      flex-grow: 1;
      display: flex;
      flex-direction: column;
      height: 100%;

      /* drop shadow for top-level tabs only */
      & .dashboard-component-tabs {
        box-shadow: 0 ${theme.sizeUnit}px ${theme.sizeUnit}px 0
          ${addAlpha(theme.colorBorderSecondary, 0.1)};
        padding-left: ${
          theme.sizeUnit * 2
        }px; /* note this is added to tab-level padding, to match header */
      }

      .dropdown-toggle.btn.btn-primary .caret {
        color: ${theme.colorText};
      }

      .background--transparent {
        background-color: transparent;
      }

      .background--white {
        background-color: ${theme.colorBgContainer};
      }
    }
    &.dashboard--editing {
      .grid-row:after,
      .dashboard-component-tabs > .hover-menu:hover + div:after {
        border: 1px dashed transparent;
        content: '';
        position: absolute;
        width: 100%;
        height: 100%;
        top: 0;
        left: 0;
        z-index: 1;
        pointer-events: none;
      }

      .grid-row.grid-row--hovered:after,
      .dashboard-component-tabs > .grid-row--hovered:after {
        border: 2px dashed ${theme.colorPrimary};
      }

      .resizable-container {
        & .dashboard-component-chart-holder {
          .dashboard-chart {
            .chart-container {
              cursor: move;
              opacity: 0.2;
            }

            .slice_container {
              /* disable chart interactions in edit mode */
              pointer-events: none;
            }
          }

          &:hover .dashboard-chart .chart-container {
            opacity: 0.7;
          }
        }

        &:hover,
        &.resizable-container--resizing:hover {
          & > .dashboard-component-chart-holder:after {
            border: 1px dashed ${theme.colorPrimary};
          }
        }
      }

      .resizable-container--resizing:hover > .grid-row:after,
      .hover-menu:hover + .grid-row:after,
      .dashboard-component-tabs > .hover-menu:hover + div:after {
        border: 1px dashed ${theme.colorPrimary};
        z-index: 2;
      }

      .grid-row:after,
      .dashboard-component-tabs > .hover-menu + div:after {
        border: 1px dashed ${theme.colorBorder};
      }

      /* provide hit area in case row contents is edge to edge */
      .dashboard-component-tabs-content {
        > .dragdroppable-row {
          padding-top: ${theme.sizeUnit * 4}px;
        }
      }

      .dashboard-component-chart-holder {
        &:after {
          content: '';
          position: absolute;
          width: 100%;
          height: 100%;
          top: 0;
          left: 0;
          z-index: 1;
          pointer-events: none;
          border: 1px solid transparent;
        }

        &:hover:after {
          border: 1px dashed ${theme.colorPrimary};
          z-index: 2;
        }
      }

      .contract-trigger:before {
        display: none;
      }
    }

    & .dashboard-component-tabs-content {
      & > div:not(:last-child):not(.empty-droptarget) {
        margin-bottom: ${theme.sizeUnit * 4}px;
      }

      & > .empty-droptarget {
        z-index: ${EMPTY_CONTAINER_Z_INDEX};
        position: absolute;
        width: 100%;
      }

      & > .empty-droptarget:first-of-type:not(.empty-droptarget--full) {
        height: ${theme.sizeUnit * 4}px;
        top: 0;
      }

      & > .empty-droptarget:last-child {
        height: ${theme.sizeUnit * 4}px;
        bottom: ${-theme.sizeUnit * 4}px;
      }
    }
  `}
`;

const StyledDashboardContent = styled.div<{
  editMode: boolean;
  marginLeft: number;
  previewGated: boolean;
}>`
  ${({ theme, editMode, marginLeft, previewGated }) => css`
    background-color: ${theme.colorBgLayout};
    display: flex;
    flex-direction: row;
    flex-wrap: nowrap;
    height: auto;
    flex: 1;

    ${
      previewGated &&
      `
      /* Block chart interactions (context menus, cross-filters, drills)
         while previewing a historical version. Tab bars deliberately stay
         clickable: previewing a tabbed dashboard requires navigating its
         tabs, and tab state is ephemeral — exiting the preview re-hydrates
         and wipes it. Page scrolling is unaffected because the page, not
         this subtree, owns the scroll. */
      pointer-events: none;
      .ant-tabs-nav {
        pointer-events: auto;
      }
    `
    }

    .grid-container .dashboard-component-tabs {
      box-shadow: none;
      padding-left: 0;
    }

    .grid-container {
      /* without this, the grid will not get smaller upon toggling the builder panel on */
      width: 0;
      flex: 1;
      position: relative;
      margin: ${theme.sizeUnit * 4}px;
      margin-left: ${marginLeft}px;

      ${
        editMode &&
        `
      max-width: calc(100% - ${
        BUILDER_SIDEPANEL_WIDTH + theme.sizeUnit * 16
      }px);
    `
      }

      /* this is the ParentSize wrapper */
      & > div:first-of-type {
        height: 100% !important;
      }
    }

    .dashboard-builder-sidepane {
      width: ${BUILDER_SIDEPANEL_WIDTH}px;
      z-index: 1;
    }

    .dashboard-component-chart-holder {
      width: 100%;
      height: 100%;
      background-color: ${theme.dashboardTileBg ?? theme.colorBgContainer};
      border: ${theme.dashboardTileBorder ?? `1px solid ${theme.colorBorder}`};
      border-radius: ${theme.dashboardTileBorderRadius ?? theme.borderRadius}px;
      position: relative;
      padding: ${theme.sizeUnit * 4}px;
      box-sizing: border-box;
      overflow-y: visible;

      /* transitionable traits to show filter relevance */
      transition:
        opacity ${theme.motionDurationMid} ease-in-out,
        border-color ${theme.motionDurationMid} ease-in-out,
        box-shadow ${theme.motionDurationMid} ease-in-out;

      &.fade-in {
        box-shadow:
          inset 0 0 0 2px ${theme.colorPrimary},
          0 0 0 3px ${addAlpha(theme.colorPrimary, 0.1)};
      }

      &.fade-out {
        box-shadow: ${
          theme.dashboardTileBoxShadow ??
          `0 0 0 1px ${addAlpha(theme.colorBorder, 0.5)}`
        };
      }

      & .missing-chart-container {
        display: flex;
        flex-direction: column;
        align-items: center;
        overflow-y: auto;
        justify-content: center;

        .missing-chart-body {
          font-size: ${theme.fontSizeSM}px;
          position: relative;
          display: flex;
        }
      }
    }
  `}
`;

/** Keys that only move the viewport. A mouse user can still scroll a gated
 * preview with the wheel, so blocking the keyboard equivalent would leave a
 * long dashboard unreadable by keyboard alone (WCAG 2.1.1). */
const SCROLL_KEYS = new Set([
  'ArrowUp',
  'ArrowDown',
  'ArrowLeft',
  'ArrowRight',
  'PageUp',
  'PageDown',
  'Home',
  'End',
]);

const ELEMENT_ON_SCREEN_OPTIONS = {
  threshold: [1],
};

const DashboardBuilder = () => {
  const dispatch = useDispatch<AppDispatch>();
  const uiConfig = useUiConfig();
  const theme = useTheme();
  // Standalone views (standalone=1/2/3), embedded dashboards and uiConfig
  // hideTitle render their own chrome and may hide DashboardHeader entirely
  // (see hideDashboardHeader below), which is the only place the mobile
  // filter drawer's trigger lives. Rather than leave native filters
  // unreachable in those cases, they always get the desktop layout, as the
  // docs promise for embedded dashboards.
  const standaloneMode =
    getUrlParam(URL_PARAMS.standalone) ?? DashboardStandaloneMode.None;
  const isMobileViewport = useIsMobile();
  const isNotMobile =
    !isMobileViewport ||
    standaloneMode !== DashboardStandaloneMode.None ||
    isEmbedded() ||
    uiConfig.hideTitle;
  const [mobileFiltersOpen, setMobileFiltersOpen] = useState(false);

  // Reset the drawer's open state when leaving mobile mode so it doesn't
  // reopen unexpectedly if the viewport later shrinks back below the
  // breakpoint (the drawer unmounts on desktop, but its state persists).
  useEffect(() => {
    if (isNotMobile) {
      setMobileFiltersOpen(false);
    }
  }, [isNotMobile]);

  const dashboardId = `${useDashboardId()}`;
  const dashboardLayout = useDashboardLayout();
  const editMode = useEditMode();
  useEffect(() => {
    if (editMode) {
      dispatch(closeVersionHistoryPanel());
    }
  }, [dispatch, editMode]);
  const fullSizeChartId = useFullSizeChartId();
  const canEdit = useCanEditDashboard();
  const dashboardIsSaving = useDashboardIsSaving();
  const filterBarOrientation = useFilterBarOrientation();
  // Deliberately not canEdit: restoring an externally managed dashboard would
  // be undone by the next sync, and unlike editing there is no server-side
  // check to fall back on. Shared with the history panel so the two cannot
  // drift.
  const canRestoreVersion = useCanRestoreDashboard();
  const isVersionPreviewActive = useSelector(
    selectIsDashboardVersionPreviewActive,
  );
  // The empty-state call to action sits outside the preview gate below, so it
  // needs its own term: a previewed version whose layout happens to be empty
  // would otherwise offer "Edit the dashboard" over a historical snapshot and
  // clear the undo history on the way in. Mirrors userCanEdit in the Header.
  const canEnterEditMode = canEdit && !isVersionPreviewActive;

  const handleChangeTab = useCallback(
    ({ pathToTabIndex }: { pathToTabIndex: string[] }) => {
      setDirectPathToChild(pathToTabIndex);
      window.scrollTo(0, 0);
    },
    [],
  );

  const handleDeleteTopLevelTabs = useCallback(() => {
    deleteTopLevelTabs();

    const firstTab = getDirectPathToTabIndex(
      getRootLevelTabsComponent(dashboardLayout),
      0,
    );
    setDirectPathToChild(firstTab);
  }, [dashboardLayout]);

  const handleDrop = useHandleComponentDrop();

  const headerRef = useRef<HTMLDivElement>(null);
  const dashboardRoot = dashboardLayout[DASHBOARD_ROOT_ID];
  const rootChildId = dashboardRoot?.children[0];
  const topLevelTabs =
    rootChildId !== DASHBOARD_GRID_ID
      ? dashboardLayout[rootChildId]
      : undefined;
  const isReport = standaloneMode === DashboardStandaloneMode.Report;
  // Report mode (standalone=3) hides the filter bar by default, since it's used
  // for one-shot screenshot renders (email reports, thumbnails). Embedded SDK
  // consumers also use standalone=3 to hide the title/tabs/nav, but may still
  // want filters visible via dashboardUiConfig.filters.visible, which maps to
  // the show_filters URL param. An explicit show_filters=true overrides the
  // report-mode default so the filter bar stays visible.
  const showFiltersUrlParam = getUrlParam(URL_PARAMS.showFilters);
  const hideFilterBar = isReport && showFiltersUrlParam !== true;
  const hideDashboardHeader = isDashboardHeaderHidden(
    uiConfig.hideTitle,
    standaloneMode,
  );

  const [barTopOffset, setBarTopOffset] = useState(0);
  // The visible bottom includes global navigation until it scrolls away.
  const [barBottomOffset, setBarBottomOffset] = useState(0);
  const [currentFilterBarWidth, setCurrentFilterBarWidth] = useState(
    CLOSED_FILTER_BAR_WIDTH,
  );
  // renderChild runs inside ResizableSidebar's render; deferring the setState
  // here avoids a setState-during-render warning on every dashboard load.
  const pendingFilterBarWidthRef = useRef(currentFilterBarWidth);
  useLayoutEffect(() => {
    if (pendingFilterBarWidthRef.current !== currentFilterBarWidth) {
      setCurrentFilterBarWidth(pendingFilterBarWidthRef.current);
    }
  });
  // A resize drag re-renders only ResizableSidebar, so it wouldn't trigger the
  // effect above; lift the new width here so the sticky header offset keeps up.
  const handleFilterBarWidthChange = useCallback((width: number) => {
    setCurrentFilterBarWidth(width);
  }, []);

  useEffect(() => {
    setBarTopOffset(headerRef.current?.getBoundingClientRect()?.height || 0);
    const measureHistory =
      isFeatureEnabled(FeatureFlag.VersionHistory) && !isEmbedded();
    const updateBottomOffset = () => {
      if (!measureHistory) return;
      const headerRect = headerRef.current?.getBoundingClientRect();
      setBarBottomOffset(
        Math.max(headerRect?.height || 0, headerRect?.bottom || 0),
      );
    };
    updateBottomOffset();

    let observer: ResizeObserver;
    if (global.hasOwnProperty('ResizeObserver') && headerRef.current) {
      observer = new ResizeObserver(entries => {
        setBarTopOffset(
          current => entries?.[0]?.contentRect?.height || current,
        );
        updateBottomOffset();
      });

      observer.observe(headerRef.current);
    }

    // Capture also observes the content scrollport used by the chat shell.
    if (measureHistory) {
      window.addEventListener('scroll', updateBottomOffset, {
        capture: true,
        passive: true,
      });
      window.addEventListener('resize', updateBottomOffset);
    }

    return () => {
      observer?.disconnect();
      window.removeEventListener('scroll', updateBottomOffset, true);
      window.removeEventListener('resize', updateBottomOffset);
    };
  }, []);

  const {
    showDashboard,
    missingInitialFilters,
    dashboardFiltersOpen,
    toggleDashboardFiltersOpen,
    nativeFiltersEnabled,
    hasFilters,
  } = useNativeFilters();

  const [containerRef, isSticky] = useElementOnScreen<HTMLDivElement>(
    ELEMENT_ON_SCREEN_OPTIONS,
  );

  const showFilterBar = isNotMobile && !editMode && nativeFiltersEnabled;
  const limitsMode = useTimeRangeLimitsMode();

  const offset =
    FILTER_BAR_HEADER_HEIGHT +
    (isSticky || standaloneMode ? 0 : MAIN_HEADER_HEIGHT);

  const filterBarHeight = `calc(100vh - ${offset}px)`;
  const filterBarOffset = dashboardFiltersOpen ? 0 : barTopOffset + 20;

  const draggableStyle = useMemo(
    () => ({
      marginLeft:
        !isNotMobile ||
        dashboardFiltersOpen ||
        editMode ||
        !nativeFiltersEnabled ||
        filterBarOrientation === FilterBarOrientation.Horizontal
          ? 0
          : -32,
    }),
    [
      isNotMobile,
      dashboardFiltersOpen,
      editMode,
      filterBarOrientation,
      nativeFiltersEnabled,
    ],
  );

  // If a new tab was added, update the directPathToChild to reflect it
  const currentTopLevelTabs = useRef(topLevelTabs);
  useEffect(() => {
    const currentTabsLength = currentTopLevelTabs.current?.children?.length;
    const newTabsLength = topLevelTabs?.children?.length;

    if (
      currentTabsLength !== undefined &&
      newTabsLength !== undefined &&
      newTabsLength > currentTabsLength
    ) {
      const lastTab = getDirectPathToTabIndex(
        getRootLevelTabsComponent(dashboardLayout),
        newTabsLength - 1,
      );
      setDirectPathToChild(lastTab);
    }

    currentTopLevelTabs.current = topLevelTabs;
  }, [topLevelTabs]);

  const headerContent = useMemo(
    () => (
      <>
        {!hideDashboardHeader && (
          <DashboardHeader
            onOpenMobileFilters={
              !isNotMobile && nativeFiltersEnabled && hasFilters
                ? () => setMobileFiltersOpen(true)
                : undefined
            }
          />
        )}
        {/* Report mode is a one-shot screenshot render (reports, thumbnails),
            so it must never start a refresh timer that could re-fetch charts
            mid-capture. */}
        {hideDashboardHeader && !isReport && <HeadlessAutoRefresh />}
        {showFilterBar &&
          filterBarOrientation === FilterBarOrientation.Horizontal &&
          !hideFilterBar && (
            <VisuallyHidden as="h2">{t('Filters')}</VisuallyHidden>
          )}
        {showFilterBar &&
          filterBarOrientation === FilterBarOrientation.Horizontal && (
            <HorizontalFilterBarGate
              data-test="dashboard-filter-bar-gate"
              aria-disabled={isVersionPreviewActive}
              gated={isVersionPreviewActive}
              // inert blocks keyboard focus too; React 18 needs the spread form
              {...(isVersionPreviewActive ? { inert: '' } : {})}
            >
              <FilterBar
                orientation={FilterBarOrientation.Horizontal}
                hidden={hideFilterBar}
              />
            </HorizontalFilterBarGate>
          )}
      </>
    ),
    [
      hideDashboardHeader,
      isNotMobile,
      nativeFiltersEnabled,
      hasFilters,
      showFilterBar,
      filterBarOrientation,
      hideFilterBar,
      isVersionPreviewActive,
      isReport,
    ],
  );

  const renderDraggableContent = useCallback(
    ({ dropIndicatorProps }: { dropIndicatorProps: JsonObject }) => (
      <div>
        {dropIndicatorProps && <div {...dropIndicatorProps} />}
        {!isReport &&
          topLevelTabs &&
          !uiConfig.hideTab &&
          !uiConfig.hideNav && (
            <WithPopoverMenu
              shouldFocus={shouldFocusTabs}
              menuItems={[
                <IconButton
                  key="collapse-tabs"
                  icon={<Icons.FallOutlined iconSize="xl" />}
                  label={t('Collapse tab content')}
                  onClick={handleDeleteTopLevelTabs}
                />,
              ]}
              editMode={editMode}
            >
              <DashboardComponent
                id={topLevelTabs?.id}
                parentId={DASHBOARD_ROOT_ID}
                depth={DASHBOARD_ROOT_DEPTH + 1}
                index={0}
                renderTabContent={false}
                renderHoverMenu={false}
                onChangeTab={handleChangeTab}
              />
            </WithPopoverMenu>
          )}
      </div>
    ),
    [
      editMode,
      handleChangeTab,
      handleDeleteTopLevelTabs,
      isReport,
      topLevelTabs,
      uiConfig.hideTab,
      uiConfig.hideNav,
      isNotMobile,
      theme,
    ],
  );

  const dashboardContentMarginLeft = !editMode
    ? theme.sizeUnit * 4
    : theme.sizeUnit * 8;

  // Tab bars nested in the grid pin just below the sticky header while the
  // page scrolls. Not in the mobile viewport, where the header scrolls away
  // and the mobile styling pins tab bars on its own; not in report mode,
  // whose tiled screenshots scroll the page and would capture a pinned bar
  // in every tile; and not while a chart is maximized, which sits inside its
  // own stacking context and must not be covered by a pinned bar.
  // (TabsRenderer itself opts out while editing, since drop targets rely on
  // document flow.)
  const stickyTabsOffset =
    isMobileViewport || isReport || fullSizeChartId ? undefined : barTopOffset;

  const renderChild = useCallback(
    (adjustedWidth: number) => {
      const filterBarWidth = dashboardFiltersOpen
        ? adjustedWidth
        : CLOSED_FILTER_BAR_WIDTH;
      pendingFilterBarWidthRef.current = filterBarWidth;
      return (
        <FiltersPanel
          width={filterBarWidth}
          hidden={hideFilterBar}
          data-test="dashboard-filters-panel"
        >
          <VisuallyHidden as="h2">{t('Filters')}</VisuallyHidden>
          <StickyPanel ref={containerRef} width={filterBarWidth}>
            <ErrorBoundary>
              <div
                data-test="dashboard-filter-bar-gate"
                aria-disabled={isVersionPreviewActive}
                css={css`
                  height: 100%;
                  ${
                    isVersionPreviewActive
                      ? `
                      pointer-events: none;
                      opacity: 0.5;
                    `
                      : ''
                  }
                `}
                // inert blocks keyboard focus too; React 18 needs the spread form
                {...(isVersionPreviewActive ? { inert: '' } : {})}
              >
                <FilterBar
                  orientation={FilterBarOrientation.Vertical}
                  verticalConfig={{
                    filtersOpen: dashboardFiltersOpen,
                    toggleFiltersBar: toggleDashboardFiltersOpen,
                    width: filterBarWidth,
                    height: filterBarHeight,
                    offset: filterBarOffset,
                  }}
                />
              </div>
            </ErrorBoundary>
          </StickyPanel>
        </FiltersPanel>
      );
    },
    [
      dashboardFiltersOpen,
      toggleDashboardFiltersOpen,
      filterBarHeight,
      filterBarOffset,
      hideFilterBar,
      isVersionPreviewActive,
    ],
  );

  const isVerticalFilterBarVisible =
    showFilterBar && filterBarOrientation === FilterBarOrientation.Vertical;
  return (
    <DashboardWrapper>
      {isVerticalFilterBarVisible && (
        <ResizableSidebar
          id={`dashboard:${dashboardId}`}
          enable={dashboardFiltersOpen}
          minWidth={OPEN_FILTER_BAR_WIDTH}
          maxWidth={OPEN_FILTER_BAR_MAX_WIDTH}
          initialWidth={OPEN_FILTER_BAR_WIDTH}
          onWidthChange={handleFilterBarWidthChange}
        >
          {renderChild}
        </ResizableSidebar>
      )}
      <StyledHeader data-test="dashboard-header-wrapper" ref={headerRef}>
        {headerContent}
        <Droppable
          data-test="top-level-tabs"
          className={cx(!topLevelTabs && editMode && 'empty-droptarget')}
          component={dashboardRoot}
          parentComponent={null}
          depth={DASHBOARD_ROOT_DEPTH}
          index={0}
          orientation="column"
          onDrop={handleDrop}
          editMode={editMode}
          // you cannot drop on/displace tabs if they already exist
          disableDragDrop={!!topLevelTabs}
          style={draggableStyle}
        >
          {renderDraggableContent}
        </Droppable>
        {/* Part of the sticky header, below the horizontal filter bar and the
            tabs: the preview's controls stay reachable while scrolling, and
            the measured header height (the offset for the history panel and
            nested tab bars) includes the banner. */}
        {isFeatureEnabled(FeatureFlag.VersionHistory) && (
          <PreviewBannerSlot data-test="dashboard-preview-banner-slot">
            <Suspense fallback={null}>
              <PreviewBanner
                entityType="dashboard"
                canRestore={canRestoreVersion}
              />
            </Suspense>
          </PreviewBannerSlot>
        )}
      </StyledHeader>
      <StyledContent fullSizeChartId={fullSizeChartId}>
        <VisuallyHidden as="h2">{t('Dashboard content')}</VisuallyHidden>
        {/* Not in a capture: a report or thumbnail is rendered by a headless
            browser signed in as a real user, so an unguarded slot draws one
            editor's workflow UI into a PNG emailed to everyone else. */}
        {!isReport && (
          <ViewListExtension viewId={ViewLocations.dashboard.panel} />
        )}
        <DashboardContentWrapper
          data-test="dashboard-content-wrapper"
          className={cx('dashboard', editMode && 'dashboard--editing')}
          aria-busy={limitsMode === 'loading' || undefined}
        >
          {limitsMode !== 'off' && (
            <TimeRangeLimitsAlert
              filterBarOpen={
                showFilterBar &&
                !isReport &&
                (filterBarOrientation === FilterBarOrientation.Horizontal ||
                  dashboardFiltersOpen)
              }
            />
          )}
          {limitsMode !== 'off' && <TimeRangeLimitsEditorNotice />}
          {!editMode &&
            !topLevelTabs &&
            dashboardLayout[DASHBOARD_GRID_ID]?.children?.length === 0 && (
              <EmptyState
                title={t('There are no charts added to this dashboard')}
                size="large"
                description={
                  canEnterEditMode &&
                  t(
                    'Go to the edit mode to configure the dashboard and add charts',
                  )
                }
                buttonText={canEnterEditMode && t('Edit the dashboard')}
                buttonAction={() => {
                  setEditMode(true);
                  clearLayoutHistory();
                }}
                image="dashboard.svg"
              />
            )}
          <StyledDashboardContent
            className="dashboard-content"
            editMode={editMode}
            marginLeft={dashboardContentMarginLeft}
            data-test="dashboard-grid-gate"
            aria-disabled={isVersionPreviewActive}
            previewGated={isVersionPreviewActive}
            onKeyDownCapture={event => {
              if (!isVersionPreviewActive) {
                return;
              }
              // pointer-events: none leaves the subtree tab-focusable, so
              // focus-navigation keys must pass through — swallowing Tab
              // would trap keyboard focus inside the gated grid
              // (WCAG 2.1.2). Activation/typing keys stay blocked outside
              // the tab navs, which remain interactive during preview.
              if (event.key === 'Tab' || event.key === 'Escape') {
                return;
              }
              // Scrolling is not interaction. A mouse user can still scroll a
              // gated preview with the wheel, so blocking the keyboard
              // equivalent would leave a long dashboard unreadable by
              // keyboard alone (WCAG 2.1.1).
              if (SCROLL_KEYS.has(event.key)) {
                return;
              }
              // Space scrolls too, but only where it would not also press
              // something: the gate exists to stop activation, and
              // pointer-events does not cover the keyboard.
              if (
                event.key === ' ' &&
                !(event.target as HTMLElement).closest(
                  'a, button, input, select, textarea, [role="button"], [tabindex]:not([tabindex="-1"])',
                )
              ) {
                return;
              }
              if (!(event.target as HTMLElement).closest('.ant-tabs-nav')) {
                event.preventDefault();
                event.stopPropagation();
              }
            }}
          >
            {showDashboard ? (
              missingInitialFilters.length > 0 ? (
                <div
                  css={css`
                    display: flex;
                    flex-direction: row;
                    align-items: center;
                    justify-content: center;
                    flex: 1;
                    & div {
                      width: 500px;
                    }
                  `}
                >
                  <BasicErrorAlert
                    title={t('Unable to load dashboard')}
                    body={t(
                      `The following filters have the 'Select first filter value by default'
                    or 'Auto-select when only one value is available' option checked and could not be loaded, which is preventing the dashboard
                    from rendering: %s`,
                      missingInitialFilters.join(', '),
                    )}
                  />
                </div>
              ) : (
                <StickyTabsOffsetContext.Provider value={stickyTabsOffset}>
                  <DashboardContainer topLevelTabs={topLevelTabs} />
                </StickyTabsOffsetContext.Provider>
              )
            ) : (
              <Loading />
            )}
            {editMode && <BuilderComponentPane topOffset={barTopOffset} />}
          </StyledDashboardContent>
        </DashboardContentWrapper>
      </StyledContent>
      {/* Guarded like `dashboard.panel` above, the column included, so a
          report lays out no track for it at all. */}
      {!isReport && (
        <ExtensionSidebarColumn id={EXTENSION_SIDEBAR_COLUMN_ID}>
          <ViewListExtension viewId={ViewLocations.dashboard.sidebar} />
        </ExtensionSidebarColumn>
      )}
      {/* Guests have no version history to show; keep its viewport-sized host
          out of embedded documents so it cannot affect iframe sizing. */}
      {isFeatureEnabled(FeatureFlag.VersionHistory) && !isEmbedded() && (
        <VersionHistoryColumn
          data-test="dashboard-version-history-column"
          hidden={editMode}
          topOffset={barTopOffset}
          bottomOffset={barBottomOffset}
        >
          <Suspense fallback={null}>
            <DashboardVersionHistory />
          </Suspense>
        </VersionHistoryColumn>
      )}
      {dashboardIsSaving && (
        <Loading
          css={css`
            && {
              position: fixed;
            }
          `}
        />
      )}
      {/* Mobile filters drawer */}
      {!isNotMobile && nativeFiltersEnabled && hasFilters && (
        <Drawer
          title={t('Filters')}
          placement="left"
          onClose={() => setMobileFiltersOpen(false)}
          open={mobileFiltersOpen}
          width="85vw"
          styles={{
            body: {
              padding: 0,
              display: 'flex',
              flexDirection: 'column',
            },
          }}
        >
          <FilterBar
            orientation={FilterBarOrientation.Vertical}
            verticalConfig={{
              filtersOpen: true,
              toggleFiltersBar: () => {},
              width: 300,
              height: '100%',
              offset: 0,
              mobileMode: true,
            }}
            hidden={false}
          />
        </Drawer>
      )}
    </DashboardWrapper>
  );
};

export default memo(DashboardBuilder);

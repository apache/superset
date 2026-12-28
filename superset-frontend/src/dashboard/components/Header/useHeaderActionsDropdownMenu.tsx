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
import type { Dispatch, ReactElement, SetStateAction } from 'react';
import { useState, useEffect, useCallback, useMemo } from 'react';
import { useDispatch, useSelector } from 'react-redux';
import { useHistory, useLocation } from 'react-router-dom';
import { isFeatureEnabled, FeatureFlag } from '@superset-ui/core';
import { Menu, MenuItem } from '@superset-ui/core/components/Menu';
import { t } from '@apache-superset/core/translation';
import { resolveView, useViews } from 'src/core/views';
import { ViewLocations } from 'src/core/viewLocations';
import { isEmpty } from 'lodash-es';
import { URL_PARAMS } from 'src/constants';
import { useShareMenuItems } from 'src/dashboard/components/menu/ShareMenuItems';
import { useDownloadMenuItems } from 'src/dashboard/components/menu/DownloadMenuItems';
import { useHeaderReportMenuItems } from 'src/features/reports/ReportModal/HeaderReportDropdown';
import SaveModal from 'src/dashboard/components/SaveModal';
import injectCustomCss from 'src/dashboard/util/injectCustomCss';
import { SAVE_TYPE_NEWDASHBOARD } from 'src/dashboard/util/constants';
import FilterScopeModal from 'src/dashboard/components/filterscope/FilterScopeModal';
import getDashboardUrl from 'src/dashboard/util/getDashboardUrl';
import { getActiveFilters } from 'src/dashboard/util/activeDashboardFilters';
import { isEmbedded as isInIframe } from 'src/dashboard/util/isEmbedded';
import { getUrlParam } from 'src/utils/urlUtils';
import { MenuKeys, RootState } from 'src/dashboard/types';
import { HeaderDropdownProps } from 'src/dashboard/components/Header/types';
import { usePermissions } from 'src/hooks/usePermissions';
import { selectCanRestoreDashboard } from 'src/features/versionHistory/canRestoreDashboard';
import { openVersionHistoryPanel } from 'src/features/versionHistory/reducer';
import getUserName from 'src/utils/getUserName';

export const useHeaderActionsMenu = ({
  customCss,
  dashboardId,
  dashboardInfo,
  refreshFrequency,
  autoRefreshAllowed = true,
  shouldPersistRefreshFrequency,
  editMode,
  colorNamespace,
  colorScheme,
  layout,
  expandedSlices,
  onSave,
  userCanEdit,
  userCanShare,
  userCanSave,
  userCanCurate,
  userCanExport,
  isLoading,
  isMobile,
  isStarred,
  isPublished,
  saveFaveStar,
  lastModifiedTime,
  addSuccessToast,
  addDangerToast,
  forceRefreshAllCharts,
  showPropertiesModal,
  showRefreshModal,
  showReportModal,
  manageEmbedded,
  userCanConvertToCanvas,
  showConvertToCanvasModal,
  dashboardTitle,
  logEvent,
  setCurrentReportDeleting,
}: HeaderDropdownProps): [
  ReactElement,
  boolean,
  Dispatch<SetStateAction<boolean>>,
] => {
  const [isDropdownVisible, setIsDropdownVisible] = useState(false);
  const dispatch = useDispatch();
  const { canExportImage, canExportAsExample } = usePermissions();
  const history = useHistory();
  const location = useLocation();
  const directPathToChild = useSelector(
    (state: RootState) => state.dashboardState.directPathToChild,
  );

  useEffect(() => {
    if (customCss) {
      injectCustomCss(customCss);
    }
  }, [customCss]);

  const handleMenuClick = useCallback(
    ({ key }: { key: string }) => {
      switch (key) {
        case MenuKeys.RefreshDashboard:
          forceRefreshAllCharts();
          addSuccessToast(t('Refreshing charts'));
          break;
        case MenuKeys.EditProperties:
          showPropertiesModal();
          break;
        case MenuKeys.AutorefreshModal:
          showRefreshModal();
          break;
        case MenuKeys.ToggleFullscreen: {
          const isCurrentlyStandalone =
            Number(getUrlParam(URL_PARAMS.standalone)) === 1;
          // Use location.pathname from React Router (relative to basename) rather than
          // window.location.pathname to avoid duplicating the subdirectory prefix when
          // history.replace prepends it again.
          const url = getDashboardUrl({
            pathname: location.pathname,
            filters: getActiveFilters(),
            hash: window.location.hash,
            standalone: isCurrentlyStandalone ? null : 1,
          });
          history.replace(url);
          break;
        }
        case MenuKeys.ManageEmbedded:
          manageEmbedded();
          break;
        case MenuKeys.ConvertToCanvas:
          showConvertToCanvasModal?.();
          break;
        case MenuKeys.VersionHistory:
          dispatch(
            openVersionHistoryPanel('dashboard', { focusCloseOnOpen: true }),
          );
          break;
        case 'toggle-favorite':
          if (saveFaveStar && isStarred !== undefined) {
            saveFaveStar(dashboardId, isStarred);
          }
          break;
        default:
          break;
      }
      setIsDropdownVisible(false);
    },
    [
      forceRefreshAllCharts,
      addSuccessToast,
      showPropertiesModal,
      showRefreshModal,
      manageEmbedded,
      showConvertToCanvasModal,
      dispatch,
      saveFaveStar,
      dashboardId,
      isStarred,
      history,
      location,
    ],
  );

  const emailSubject = useMemo(
    () => `${t('Superset dashboard')} ${dashboardTitle}`,
    [dashboardTitle],
  );

  // window.location.pathname is intentional here: this URL is used for sharing
  // (email, embed, copy link) and must be a full browser-absolute path that
  // includes the application root. Do NOT replace with useLocation().pathname —
  // that would strip the subdirectory prefix and produce a broken share link.
  const url = useMemo(
    () =>
      getDashboardUrl({
        pathname: window.location.pathname,
        filters: getActiveFilters(),
        hash: window.location.hash,
      }),
    [],
  );

  const dashboardComponentId = useMemo(
    () => [...(directPathToChild || [])].pop(),
    [directPathToChild],
  );

  const shareMenuItems = useShareMenuItems({
    title: t('Share'),
    disabled: isLoading,
    url,
    dashboardId,
    dashboardComponentId,
    tabLinkMenuItemTitle: t('Copy link to this tab'),
    copyMenuItemTitle: t('Copy link with current filters'),
    emailMenuItemTitle: t('Share permalink by email'),
    emailSubject,
    emailBody: t('Check out this dashboard: '),
    addSuccessToast,
    addDangerToast,
  });

  const downloadMenuItem = useDownloadMenuItems({
    pdfMenuItemTitle: t('Export to PDF'),
    imageMenuItemTitle: t('Download as Image'),
    dashboardTitle: dashboardTitle ?? '',
    dashboardId,
    title: t('Download'),
    disabled: isLoading,
    logEvent,
    userCanExport,
    canExportImage,
    canExportAsExample,
    editMode,
  });

  const reportMenuItem = useHeaderReportMenuItems({
    dashboardId: dashboardInfo?.id,
    showReportModal,
    setCurrentReportDeleting: setCurrentReportDeleting as (
      report: unknown,
    ) => void,
  });

  // Helper function to create menu items for components with triggerNode
  const createModalMenuItem = (
    key: string,
    modalComponent: React.ReactElement,
  ): MenuItem => ({
    key,
    label: modalComponent,
  });

  // Subscribed, not read in the memo: an extension may register later.
  const contributedItems = useViews(ViewLocations.dashboard.headerActions);

  const canRestore = useSelector(selectCanRestoreDashboard);
  const menu = useMemo(() => {
    const isEmbedded = !dashboardInfo?.userId;

    const menuItems: MenuItem[] = [];

    // Mobile-only: show dashboard info items in menu
    if (isMobile && !editMode) {
      // Favorite toggle
      if (saveFaveStar) {
        menuItems.push({
          key: 'toggle-favorite',
          label: isStarred ? t('Remove from favorites') : t('Add to favorites'),
        });
      }

      // Published status
      menuItems.push({
        key: 'status-info',
        label: isPublished ? t('Status: Published') : t('Status: Draft'),
        disabled: true,
      });

      // Editor info
      const editorNames = dashboardInfo?.editors?.length
        ? dashboardInfo.editors
            .map((editor: { label?: string }) => editor.label)
            .filter(Boolean)
            .join(', ')
        : t('None');
      menuItems.push({
        key: 'owner-info',
        label: t('Owner: %(names)s', { names: editorNames }),
        disabled: true,
      });

      // Last modified
      const modifiedBy =
        getUserName(dashboardInfo?.changed_by) || t('Not available');
      const modifiedDate = dashboardInfo?.changed_on_delta_humanized || '';
      menuItems.push({
        key: 'modified-info',
        label: t('Modified %(date)s by %(user)s', {
          date: modifiedDate,
          user: modifiedBy,
        }),
        disabled: true,
      });

      menuItems.push({ type: 'divider' });
    }

    // Refresh dashboard
    if (!editMode) {
      menuItems.push({
        key: MenuKeys.RefreshDashboard,
        label: t('Refresh dashboard'),
        disabled: isLoading,
      });

      // Auto-refresh settings (session-only in view mode)
      if (autoRefreshAllowed) {
        menuItems.push({
          key: MenuKeys.AutorefreshModal,
          label:
            refreshFrequency > 0
              ? t('Update auto-refresh')
              : t('Set auto-refresh'),
          disabled: isLoading,
        });
      }
    }

    // Toggle fullscreen (hide on mobile). Hidden entirely inside an iframe: there,
    // "Exit fullscreen" reloads without the standalone param and brings back the full
    // Superset nav, breaking the embed. Note `isEmbedded` above is
    // `!dashboardInfo.userId` (anonymous guest via the embedded SDK), which does not
    // cover an authenticated user whose dashboard is iframed, hence the separate check.
    // Top-level users keep both directions so fullscreen is not a one-way door.
    if (!editMode && !isEmbedded && !isMobile && !isInIframe()) {
      menuItems.push({
        key: MenuKeys.ToggleFullscreen,
        label: getUrlParam(URL_PARAMS.standalone)
          ? t('Exit fullscreen')
          : t('Enter fullscreen'),
      });
    }

    // Edit properties
    if (editMode) {
      menuItems.push({
        key: MenuKeys.EditProperties,
        label: t('Edit properties'),
      });
    }

    // Divider
    menuItems.push({ type: 'divider' });

    // Save as (authoring action, hidden on mobile consumption-only menu)
    if (userCanSave && !isMobile) {
      menuItems.push(
        createModalMenuItem(
          MenuKeys.SaveModal,
          <SaveModal
            addSuccessToast={addSuccessToast}
            addDangerToast={addDangerToast}
            dashboardId={dashboardId}
            dashboardTitle={dashboardTitle ?? ''}
            dashboardInfo={dashboardInfo}
            saveType={SAVE_TYPE_NEWDASHBOARD}
            layout={layout}
            expandedSlices={expandedSlices ?? {}}
            refreshFrequency={refreshFrequency}
            shouldPersistRefreshFrequency={shouldPersistRefreshFrequency}
            lastModifiedTime={lastModifiedTime}
            customCss={customCss ?? ''}
            colorNamespace={colorNamespace}
            colorScheme={colorScheme}
            onSave={onSave}
            triggerNode={
              <div data-test="save-as-menu-item">{t('Save as')}</div>
            }
            canOverwrite={userCanEdit ?? false}
          />,
        ),
      );
    }

    // Download submenu
    menuItems.push(downloadMenuItem);

    // Share submenu
    if (userCanShare) {
      menuItems.push(shareMenuItems);
    }

    // Embed dashboard (authoring action, hidden on mobile consumption-only menu)
    if (!editMode && userCanCurate && !isMobile) {
      menuItems.push({
        key: MenuKeys.ManageEmbedded,
        label: t('Embed dashboard'),
      });
    }

    // Only add divider if there are items after it
    const hasItemsAfterDivider =
      (!editMode && reportMenuItem && !isMobile) ||
      (editMode && !isEmpty(dashboardInfo?.metadata?.filter_scopes));

    if (hasItemsAfterDivider) {
      menuItems.push({ type: 'divider' });
    }

    // Report dropdown (hide on mobile)
    if (!editMode && reportMenuItem && !isMobile) {
      menuItems.push(reportMenuItem);
    }

    // Set filter mapping
    if (editMode && !isEmpty(dashboardInfo?.metadata?.filter_scopes)) {
      menuItems.push(
        createModalMenuItem(
          MenuKeys.SetFilterMapping,
          <FilterScopeModal
            triggerNode={<div>{t('Set filter mapping')}</div>}
          />,
        ),
      );
    }

    if (
      isFeatureEnabled(FeatureFlag.VersionHistory) &&
      (dashboardInfo.restorePending ? canRestore : userCanEdit) &&
      !editMode
    ) {
      menuItems.push({
        key: MenuKeys.VersionHistory,
        label: t('View version history'),
      });
    }
    if (userCanConvertToCanvas && !editMode && !isMobile) {
      menuItems.push({
        key: MenuKeys.ConvertToCanvas,
        label: t('Create canvas from dashboard'),
      });
    }

    // The contributed component is the item's label, so it owns its own
    // click handling without this menu knowing what it does.
    if (contributedItems?.length) {
      menuItems.push({ type: 'divider' });
      contributedItems.forEach(view => {
        menuItems.push({
          key: view.id,
          label: resolveView(view.id, { assetId: dashboardId }),
        });
      });
    }

    return (
      <Menu
        selectable={false}
        data-test="header-actions-menu"
        onClick={handleMenuClick}
        // Keep history reachable after a failed reload without offering
        // actions on the snapshot still displayed underneath.
        items={
          dashboardInfo.restorePending
            ? menuItems.filter(item => item?.key === MenuKeys.VersionHistory)
            : menuItems
        }
      />
    );
  }, [
    contributedItems,
    canRestore,
    addDangerToast,
    addSuccessToast,
    autoRefreshAllowed,
    colorNamespace,
    colorScheme,
    customCss,
    dashboardId,
    dashboardInfo,
    dashboardTitle,
    downloadMenuItem,
    editMode,
    expandedSlices,
    handleMenuClick,
    isLoading,
    isMobile,
    isPublished,
    isStarred,
    lastModifiedTime,
    layout,
    onSave,
    refreshFrequency,
    reportMenuItem,
    saveFaveStar,
    shareMenuItems,
    shouldPersistRefreshFrequency,
    userCanConvertToCanvas,
    userCanCurate,
    userCanEdit,
    userCanSave,
    userCanShare,
  ]);

  return [menu, isDropdownVisible, setIsDropdownVisible];
};

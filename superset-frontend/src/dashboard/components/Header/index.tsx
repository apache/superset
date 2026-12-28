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
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  isFeatureEnabled,
  FeatureFlag,
  getExtensionsRegistry,
} from '@superset-ui/core';
import {
  styled,
  css,
  SupersetTheme,
  useTheme,
} from '@apache-superset/core/theme';
import { t } from '@apache-superset/core/translation';
import { Global } from '@emotion/react';
import { useDispatch, useSelector } from 'react-redux';
import type { AppDispatch } from 'src/views/store';
import { shallowEqual } from 'src/utils/shallowEqual';
import { bindActionCreators } from 'redux';
import { VisuallyHidden } from 'src/components/Accessibility';
import { LOG_ACTIONS_TOGGLE_EDIT_DASHBOARD } from 'src/logger/LogUtils';
import { Icons } from '@superset-ui/core/components/Icons';
import {
  Button,
  Tooltip,
  DeleteModal,
  UnsavedChangesModal,
} from '@superset-ui/core/components';
import { findPermission } from 'src/utils/findPermission';
import { useIsMobile } from 'src/hooks/useIsMobile';
import { parseDashboardMetadata } from 'src/dashboard/util/dashboardMetadata';
import { safeStringify } from 'src/utils/safeStringify';
import Subject from 'src/types/Subject';
import { DashboardLayout, RootState } from 'src/dashboard/types';
import { UserWithPermissionsAndRoles } from 'src/types/bootstrapTypes';
import { AlertObject } from 'src/features/alerts/types';
import PublishedStatus from 'src/dashboard/components/PublishedStatus';
import UndoRedoKeyListeners from 'src/dashboard/components/UndoRedoKeyListeners';
import ConvertToCanvasModal from 'src/dashboard/components/ConvertToCanvasModal';
import PropertiesModal from 'src/dashboard/components/PropertiesModal';
import RefreshIntervalModal from 'src/dashboard/components/RefreshIntervalModal';
import {
  getAllowedRefreshOptions,
  getEffectiveRefreshFrequency,
  isMalformedRefreshPolicy,
} from 'src/dashboard/components/RefreshFrequency';
import {
  UNDO_LIMIT,
  SAVE_TYPE_OVERWRITE,
  DASHBOARD_POSITION_DATA_LIMIT,
  DASHBOARD_HEADER_ID,
} from 'src/dashboard/util/constants';
import { TagType, TagTypeEnum } from 'src/components/Tag/TagType';
import ReportModal from 'src/features/reports/ReportModal';
import {
  deleteActiveReport,
  DeletableReport,
} from 'src/features/reports/ReportModal/actions';
import { PageHeaderWithActions } from '@superset-ui/core/components/PageHeaderWithActions';
import { useUnsavedChangesPrompt } from 'src/hooks/useUnsavedChangesPrompt';
import { selectIsDashboardVersionPreviewActive } from 'src/features/versionHistory/reducer';
import { VERSION_HISTORY_TRIGGER_IDS } from 'src/features/versionHistory/constants';
import DashboardEmbedModal from '../EmbeddedModal';
import OverwriteConfirm from '../OverwriteConfirm';
import CopyRefreshAdjustConfirm from '../CopyRefreshAdjustConfirm';
import CopyAdjustConfirm from '../CopyAdjustConfirm';
import {
  addDangerToast,
  addSuccessToast,
  addWarningToast,
} from '../../../components/MessageToasts/actions';
import {
  dashboardTitleChanged,
  redoLayoutAction,
  undoLayoutAction,
  updateDashboardTitle,
  clearDashboardHistory,
} from '../../actions/dashboardLayout';
import {
  fetchCharts,
  fetchFaveStar,
  maxUndoHistoryToast,
  onChange,
  onRefresh,
  saveDashboardRequest,
  saveFaveStar,
  savePublished,
  propertiesModalRequestHandled,
  setEditMode,
  setMaxUndoHistoryExceeded,
  setRefreshFrequency,
  setUnsavedChanges,
} from '../../actions/dashboardState';
import { logEvent } from '../../../logger/actions';
import { dashboardInfoChanged } from '../../actions/dashboardInfo';
import { ChartState } from 'src/explore/types';
import { useChartIds } from '../../util/charts/useChartIds';
import isDashboardLoading from '../../util/isDashboardLoading';
import { useDashboardMetadataBar } from './useDashboardMetadataBar';
import { useHeaderActionsMenu } from './useHeaderActionsDropdownMenu';
import { useHeaderAutoRefresh } from './useHeaderAutoRefresh';
import { AutoRefreshIndicator } from '../AutoRefreshIndicator';
import { CacheFreshnessIndicator } from '../CacheFreshnessIndicator';
import { RefreshButton } from '../RefreshButton';
import ViewListExtension from 'src/components/ViewListExtension';
import { ViewLocations } from 'src/core/viewLocations';
import { registerDashboardSaveHandle } from 'src/core/dashboard';

type DashboardPropertiesUpdate = {
  slug?: string;
  description?: string | null;
  jsonMetadata?: string;
  certifiedBy?: string;
  certificationDetails?: string;
  editors?: Subject[];
  viewers?: Subject[];
  tags?: TagType[];
  theme?: { id: number; theme_name: string; json_data: string } | null;
  css?: string;
  title?: string;
};

type DashboardLayoutStateWithHistory = RootState['dashboardLayout'] & {
  past: DashboardLayout[];
  future: DashboardLayout[];
};

type DashboardInfoState = RootState['dashboardInfo'] & {
  dash_save_perm?: boolean;
  dash_share_perm?: boolean;
  is_managed_externally?: boolean;
  slug?: string;
  description?: string | null;
  last_modified_time?: number;
  certified_by?: string;
  certification_details?: string;
  tags?: TagType[];
  metadata: RootState['dashboardInfo']['metadata'] & {
    timed_refresh_immune_slices?: number[];
    refresh_frequency?: number;
  };
};

type DashboardStateWithExtras = RootState['dashboardState'] & {
  expandedSlices: Record<number, boolean>;
  shouldPersistRefreshFrequency?: boolean;
  colorNamespace?: string;
  isStarred?: boolean;
  maxUndoHistoryExceeded?: boolean;
};

type HeaderRootState = Omit<
  RootState,
  'dashboardLayout' | 'dashboardInfo' | 'dashboardState' | 'charts' | 'user'
> & {
  dashboardLayout: DashboardLayoutStateWithHistory;
  dashboardInfo: DashboardInfoState;
  dashboardState: DashboardStateWithExtras;
  charts: Record<string, ChartState>;
  user: UserWithPermissionsAndRoles;
  lastModifiedTime: number;
};

const extensionsRegistry = getExtensionsRegistry();

const headerContainerStyle = (theme: SupersetTheme) => css`
  border-bottom: 1px solid ${theme.colorBorder};
`;

const editButtonStyle = (theme: SupersetTheme) => css`
  color: ${theme.colorPrimary};
`;

const actionButtonsStyle = (theme: SupersetTheme) => css`
  display: flex;
  align-items: center;

  .action-schedule-report {
    margin-left: ${theme.sizeUnit * 2}px;
  }

  .undoRedo {
    display: flex;
    margin-right: ${theme.sizeUnit * 2}px;
  }
`;

const StyledUndoRedoButton = styled(Button)`
  /* TODO: check if we need this */
  padding: 0;
  &:hover {
    background: transparent;
  }
`;

const undoRedoStyle = (theme: SupersetTheme) => css`
  color: ${theme.colorIcon};
  &:hover {
    color: ${theme.colorIconHover};
  }
`;

const undoRedoEmphasized = (theme: SupersetTheme) => css`
  color: ${theme.colorIcon};
`;

const undoRedoDisabled = (theme: SupersetTheme) => css`
  color: ${theme.colorTextDisabled};
`;

const saveBtnStyle = (theme: SupersetTheme) => css`
  min-width: ${theme.sizeUnit * 17}px;
  height: ${theme.sizeUnit * 8}px;
  span > :first-of-type {
    margin-right: 0;
  }
`;

const discardBtnStyle = (theme: SupersetTheme) => css`
  min-width: ${theme.sizeUnit * 22}px;
  height: ${theme.sizeUnit * 8}px;
`;

const discardChanges = () => {
  const url = new URL(window.location.href);

  url.searchParams.delete('edit');
  window.location.assign(url);
};

interface HeaderComponentProps {
  onOpenMobileFilters?: () => void;
}

const Header = ({ onOpenMobileFilters }: HeaderComponentProps): JSX.Element => {
  const dispatch = useDispatch<AppDispatch>();
  const theme = useTheme();
  const isMobile = useIsMobile();
  const [didNotifyMaxUndoHistoryToast, setDidNotifyMaxUndoHistoryToast] =
    useState(false);
  const [emphasizeUndo, setEmphasizeUndo] = useState(false);
  const [emphasizeRedo, setEmphasizeRedo] = useState(false);
  const [showingPropertiesModal, setShowingPropertiesModal] = useState(false);
  const [propertiesSection, setPropertiesSection] = useState<string>();
  const requestedPropertiesSection = useSelector(
    (state: HeaderRootState) => state.dashboardState.propertiesModalSection,
  );
  const [showingRefreshModal, setShowingRefreshModal] = useState(false);
  const [showingEmbedModal, setShowingEmbedModal] = useState(false);
  const [showingReportModal, setShowingReportModal] = useState(false);
  const [currentReportDeleting, setCurrentReportDeleting] =
    useState<AlertObject | null>(null);
  const dashboardInfo = useSelector(
    (state: HeaderRootState) => state.dashboardInfo,
  );
  const layout = useSelector(
    (state: HeaderRootState) => state.dashboardLayout.present,
  );
  const undoLength = useSelector(
    (state: HeaderRootState) => state.dashboardLayout.past.length,
  );
  const redoLength = useSelector(
    (state: HeaderRootState) => state.dashboardLayout.future.length,
  );
  const user = useSelector((state: HeaderRootState) => state.user);
  const chartIds = useChartIds();

  const {
    expandedSlices,
    refreshFrequency,
    shouldPersistRefreshFrequency,
    customCss,
    colorNamespace,
    colorScheme,
    isStarred,
    isPublished,
    hasUnsavedChanges,
    maxUndoHistoryExceeded,
    editMode,
    lastModifiedTime,
    localizedTitle,
    localizedTitleFor,
  } = useSelector(
    (state: HeaderRootState) => ({
      expandedSlices: state.dashboardState.expandedSlices ?? {},
      refreshFrequency: state.dashboardState.refreshFrequency ?? 0,
      shouldPersistRefreshFrequency:
        !!state.dashboardState.shouldPersistRefreshFrequency,
      customCss: state.dashboardInfo.css ?? '',
      colorNamespace: state.dashboardState.colorNamespace,
      colorScheme: state.dashboardState.colorScheme,
      isStarred: !!state.dashboardState.isStarred,
      isPublished: !!state.dashboardState.isPublished,
      hasUnsavedChanges: !!state.dashboardState.hasUnsavedChanges,
      maxUndoHistoryExceeded: !!state.dashboardState.maxUndoHistoryExceeded,
      editMode: !!state.dashboardState.editMode,
      lastModifiedTime: state.lastModifiedTime ?? 0,
      localizedTitle: state.dashboardState.localizedTitle,
      localizedTitleFor: state.dashboardState.localizedTitleFor,
    }),
    shallowEqual,
  );
  const isLoading = useSelector((state: HeaderRootState) =>
    isDashboardLoading(state.charts),
  );
  const ctrlYTimeout = useRef<ReturnType<typeof setTimeout> | null>(null);
  const ctrlZTimeout = useRef<ReturnType<typeof setTimeout> | null>(null);
  const previousThemeRef = useRef(dashboardInfo.theme);

  const dashboardTitle = layout[DASHBOARD_HEADER_ID]?.meta?.text ?? '';
  const slug = dashboardInfo.slug ?? '';
  const actualLastModifiedTime = Math.max(
    lastModifiedTime,
    dashboardInfo.last_modified_time ?? 0,
  );
  const themeId = dashboardInfo.theme ? dashboardInfo.theme.id : null;
  const boundActionCreators = useMemo(
    () =>
      bindActionCreators(
        {
          addSuccessToast,
          addDangerToast,
          addWarningToast,
          onUndo: undoLayoutAction,
          onRedo: redoLayoutAction,
          clearDashboardHistory,
          setEditMode,
          setUnsavedChanges,
          fetchFaveStar,
          saveFaveStar,
          savePublished,
          fetchCharts,
          updateDashboardTitle,
          onChange,
          onSave: saveDashboardRequest,
          setMaxUndoHistoryExceeded,
          maxUndoHistoryToast,
          logEvent,
          setRefreshFrequency,
          onRefresh,
          dashboardInfoChanged,
          dashboardTitleChanged,
        },
        dispatch,
      ),
    [dispatch],
  );

  // Extract stable values from dashboardInfo for use in callbacks
  // This prevents unnecessary recreations when unrelated dashboardInfo properties change
  const timedRefreshImmuneSlices = useMemo(
    () => dashboardInfo.metadata?.timed_refresh_immune_slices || [],
    [dashboardInfo.metadata?.timed_refresh_immune_slices],
  );
  const autoRefreshMode =
    dashboardInfo.common?.conf?.DASHBOARD_AUTO_REFRESH_MODE;
  const allowedRefreshOptions = useMemo(
    () =>
      getAllowedRefreshOptions(
        isFeatureEnabled(FeatureFlag.AutoRefreshPolicy)
          ? dashboardInfo.metadata?.auto_refresh_policy
          : undefined,
        dashboardInfo.common?.conf?.DASHBOARD_AUTO_REFRESH_INTERVALS,
        dashboardInfo.common?.conf?.SUPERSET_DASHBOARD_PERIODICAL_REFRESH_LIMIT,
      ),
    [
      dashboardInfo.metadata?.auto_refresh_policy,
      dashboardInfo.common?.conf?.DASHBOARD_AUTO_REFRESH_INTERVALS,
      dashboardInfo.common?.conf?.SUPERSET_DASHBOARD_PERIODICAL_REFRESH_LIMIT,
    ],
  );
  // An allowed policy keeps “Don't refresh” reachable even when no
  // positive interval fits. Prohibited and malformed policies return [].
  const autoRefreshAllowed = allowedRefreshOptions.length > 0;
  const hasRefreshPolicy =
    isFeatureEnabled(FeatureFlag.AutoRefreshPolicy) &&
    dashboardInfo.metadata?.auto_refresh_policy !== undefined &&
    dashboardInfo.metadata?.auto_refresh_policy !== null;
  const refreshPolicyMalformed =
    hasRefreshPolicy &&
    isMalformedRefreshPolicy(dashboardInfo.metadata?.auto_refresh_policy);
  const malformedRefreshPolicyNote = t(
    'The auto-refresh policy is invalid, so auto-refresh is off. Fix it in Dashboard properties.',
  );
  const effectiveFrequency = getEffectiveRefreshFrequency(
    refreshFrequency,
    allowedRefreshOptions,
  );
  const {
    forceRefresh,
    handlePauseToggle,
    autoRefreshPauseOnInactiveTab,
    setPauseOnInactiveTab,
  } = useHeaderAutoRefresh({
    chartIds,
    dashboardId: dashboardInfo.id,
    refreshFrequency: effectiveFrequency,
    timedRefreshImmuneSlices,
    autoRefreshMode,
    isLoading,
    onRefresh: boundActionCreators.onRefresh,
    setRefreshFrequency: boundActionCreators.setRefreshFrequency,
    logEvent: boundActionCreators.logEvent,
  });

  // Track theme changes as unsaved changes, and sync ref when navigating between dashboards
  useEffect(() => {
    if (editMode && dashboardInfo.theme !== previousThemeRef.current) {
      boundActionCreators.setUnsavedChanges(true);
    }
    previousThemeRef.current = dashboardInfo.theme;
  }, [dashboardInfo.theme, editMode, boundActionCreators]);

  useEffect(() => {
    if (UNDO_LIMIT - undoLength <= 0 && !didNotifyMaxUndoHistoryToast) {
      setDidNotifyMaxUndoHistoryToast(true);
      boundActionCreators.maxUndoHistoryToast();
    }
    if (undoLength > UNDO_LIMIT && !maxUndoHistoryExceeded) {
      boundActionCreators.setMaxUndoHistoryExceeded();
    }
  }, [
    boundActionCreators,
    didNotifyMaxUndoHistoryToast,
    maxUndoHistoryExceeded,
    undoLength,
  ]);

  useEffect(
    () => () => {
      if (ctrlYTimeout.current !== null) {
        clearTimeout(ctrlYTimeout.current);
      }
      if (ctrlZTimeout.current !== null) {
        clearTimeout(ctrlZTimeout.current);
      }
    },
    [],
  );

  const handleChangeText = useCallback(
    (nextText: string) => {
      if (nextText && dashboardTitle !== nextText) {
        boundActionCreators.updateDashboardTitle(nextText);
        boundActionCreators.onChange();
      }
    },
    [boundActionCreators, dashboardTitle],
  );

  const handleCtrlY = useCallback(() => {
    boundActionCreators.onRedo();
    setEmphasizeRedo(true);
    if (ctrlYTimeout.current !== null) {
      clearTimeout(ctrlYTimeout.current);
    }
    ctrlYTimeout.current = setTimeout(() => {
      setEmphasizeRedo(false);
    }, 100);
  }, [boundActionCreators]);

  const handleCtrlZ = useCallback(() => {
    boundActionCreators.onUndo();
    setEmphasizeUndo(true);
    if (ctrlZTimeout.current !== null) {
      clearTimeout(ctrlZTimeout.current);
    }
    ctrlZTimeout.current = setTimeout(() => {
      setEmphasizeUndo(false);
    }, 100);
  }, [boundActionCreators]);

  const toggleEditMode = useCallback(() => {
    boundActionCreators.logEvent(LOG_ACTIONS_TOGGLE_EDIT_DASHBOARD, {
      edit_mode: !editMode,
    });
    boundActionCreators.setEditMode(!editMode);
  }, [boundActionCreators, editMode]);

  const overwriteDashboard = useCallback(() => {
    const currentColorNamespace =
      dashboardInfo?.metadata?.color_namespace || colorNamespace;
    const currentColorScheme =
      dashboardInfo?.metadata?.color_scheme || colorScheme;

    const data = {
      certified_by: dashboardInfo.certified_by,
      certification_details: dashboardInfo.certification_details,
      css: customCss,
      dashboard_title: dashboardTitle,
      last_modified_time: actualLastModifiedTime,
      editors: dashboardInfo.editors,
      ...(isFeatureEnabled(FeatureFlag.EnableViewers) && {
        viewers: dashboardInfo.viewers,
      }),
      slug,
      description: dashboardInfo.description,
      tags: (dashboardInfo.tags || []).filter(
        item => item.type === TagTypeEnum.Custom || !item.type,
      ),
      theme_id: themeId,
      metadata: {
        ...dashboardInfo?.metadata,
        color_namespace: currentColorNamespace,
        color_scheme: currentColorScheme,
        positions: layout,
        refresh_frequency: shouldPersistRefreshFrequency
          ? refreshFrequency
          : dashboardInfo.metadata?.refresh_frequency,
      },
    };

    // make sure positions data less than DB storage limitation:
    const positionJSONLength = safeStringify(layout).length;
    const limit =
      dashboardInfo.common?.conf?.SUPERSET_DASHBOARD_POSITION_DATA_LIMIT ||
      DASHBOARD_POSITION_DATA_LIMIT;
    if (positionJSONLength >= limit) {
      boundActionCreators.addDangerToast(
        t(
          'Your dashboard is too large to save: the serialized layout length is %s but the limit is %s. Reduce the dashboard size (for example, split it into multiple dashboards) or raise the SUPERSET_DASHBOARD_POSITION_DATA_LIMIT config setting.',
          positionJSONLength.toLocaleString(),
          limit.toLocaleString(),
        ),
      );
    } else {
      if (positionJSONLength >= limit * 0.9) {
        boundActionCreators.addWarningToast(
          t('Your dashboard is near the size limit.'),
        );
      }

      boundActionCreators.onSave(data, dashboardInfo.id, SAVE_TYPE_OVERWRITE);
    }
  }, [
    actualLastModifiedTime,
    boundActionCreators,
    colorNamespace,
    colorScheme,
    customCss,
    dashboardInfo.certification_details,
    dashboardInfo.certified_by,
    dashboardInfo.common?.conf?.SUPERSET_DASHBOARD_POSITION_DATA_LIMIT,
    dashboardInfo.id,
    dashboardInfo.metadata,
    dashboardInfo.editors,
    dashboardInfo.viewers,
    dashboardInfo.tags,
    dashboardTitle,
    layout,
    refreshFrequency,
    shouldPersistRefreshFrequency,
    slug,
    themeId,
    dashboardInfo.description,
  ]);

  // Lends this header's own Save to the `dashboard` namespace, so an
  // extension can commit the author's edits before acting on them. Scoped to
  // edit mode, where `dashboard.save()` means what pressing Save means.
  useEffect(() => {
    if (!editMode) return undefined;
    const registration = registerDashboardSaveHandle(overwriteDashboard);
    return () => registration.dispose();
  }, [editMode, overwriteDashboard]);

  const {
    showModal: showUnsavedChangesModal,
    setShowModal: setShowUnsavedChangesModal,
    handleConfirmNavigation,
    handleSaveAndCloseModal,
  } = useUnsavedChangesPrompt({
    hasUnsavedChanges,
    onSave: overwriteDashboard,
  });

  const showPropertiesModal = useCallback(() => {
    setPropertiesSection(undefined);
    setShowingPropertiesModal(true);
  }, []);

  const hidePropertiesModal = useCallback(() => {
    setShowingPropertiesModal(false);
  }, []);
  const showRefreshModal = useCallback(() => {
    setShowingRefreshModal(true);
  }, []);
  const hideRefreshModal = useCallback(() => {
    setShowingRefreshModal(false);
  }, []);

  const showEmbedModal = useCallback(() => {
    setShowingEmbedModal(true);
  }, []);

  const hideEmbedModal = useCallback(() => {
    setShowingEmbedModal(false);
  }, []);

  const showReportModal = useCallback(() => {
    setShowingReportModal(true);
  }, []);
  const [showingConvertToCanvasModal, setShowingConvertToCanvasModal] =
    useState(false);
  const showConvertToCanvasModal = useCallback(() => {
    setShowingConvertToCanvasModal(true);
  }, []);
  const hideConvertToCanvasModal = useCallback(() => {
    setShowingConvertToCanvasModal(false);
  }, []);

  const hideReportModal = useCallback(() => {
    setShowingReportModal(false);
  }, []);

  const metadataBar = useDashboardMetadataBar(dashboardInfo);

  const isVersionPreviewActive = useSelector(
    selectIsDashboardVersionPreviewActive,
  );
  const userCanEdit =
    dashboardInfo.dash_edit_perm &&
    !dashboardInfo.is_managed_externally &&
    !isVersionPreviewActive;
  const userCanShare =
    !!dashboardInfo.dash_share_perm && !isVersionPreviewActive;
  // Gated on preview like userCanEdit above: the Save/Discard toolbar acts on
  // whatever is currently hydrated, and during a preview that is the
  // snapshot's layout -- so leaving this ungated is a route to writing a
  // historical version over the live dashboard.
  const userCanSaveAs =
    !!dashboardInfo.dash_save_perm && !isVersionPreviewActive;
  const userCanCurate =
    isFeatureEnabled(FeatureFlag.EmbeddedSuperset) &&
    findPermission('can_set_embedded', 'Dashboard', user.roles);
  const userCanExport = !!dashboardInfo.dash_export_perm;
  const userCanConvertToCanvas =
    isFeatureEnabled(FeatureFlag.Canvas) &&
    findPermission('can_write', 'Canvas', user.roles) &&
    !isVersionPreviewActive;
  const isEmbedded = !dashboardInfo?.userId;

  const handleOnPropertiesChange = useCallback(
    (updates: DashboardPropertiesUpdate) => {
      const applied = parseDashboardMetadata(
        updates.jsonMetadata || '{}',
      ) as RootState['dashboardInfo']['metadata'];
      if (
        !isFeatureEnabled(FeatureFlag.AutoRefreshPolicy) &&
        !Object.hasOwn(applied, 'auto_refresh_policy')
      ) {
        applied.auto_refresh_policy =
          dashboardInfo.metadata?.auto_refresh_policy;
      }
      boundActionCreators.dashboardInfoChanged({
        slug: updates.slug,
        description: updates.description,
        metadata: applied,
        certified_by: updates.certifiedBy,
        certification_details: updates.certificationDetails,
        editors: updates.editors,
        ...(updates.viewers !== undefined && { viewers: updates.viewers }),
        tags: updates.tags,
        // Conditional spread: omit `theme` key entirely when undefined
        // to prevent the reducer from overwriting the existing theme.
        // `undefined` means "not changed" (e.g., theme not in fetched list).
        ...(updates.theme !== undefined && { theme: updates.theme }),
        css: updates.css,
      });
      const allowed = getAllowedRefreshOptions(
        isFeatureEnabled(FeatureFlag.AutoRefreshPolicy)
          ? applied.auto_refresh_policy
          : undefined,
        dashboardInfo.common?.conf?.DASHBOARD_AUTO_REFRESH_INTERVALS,
        dashboardInfo.common?.conf?.SUPERSET_DASHBOARD_PERIODICAL_REFRESH_LIMIT,
      );
      const changed =
        (applied.refresh_frequency ?? 0) !==
        (dashboardInfo.metadata?.refresh_frequency ?? 0);
      const next = getEffectiveRefreshFrequency(
        changed ? (applied.refresh_frequency ?? 0) : refreshFrequency,
        allowed,
      );
      // Update the session timer before marking the applied properties unsaved.
      if (
        isFeatureEnabled(FeatureFlag.AutoRefreshPolicy) &&
        next !== refreshFrequency
      ) {
        boundActionCreators.setRefreshFrequency(next, false);
      }
      boundActionCreators.setUnsavedChanges(true);

      if (updates.title && dashboardTitle !== updates.title) {
        boundActionCreators.updateDashboardTitle(updates.title);
        boundActionCreators.onChange();
      }
    },
    [
      boundActionCreators,
      dashboardTitle,
      refreshFrequency,
      dashboardInfo.metadata,
      dashboardInfo.common?.conf?.DASHBOARD_AUTO_REFRESH_INTERVALS,
    ],
  );

  const handleRefreshChange = useCallback(
    (refreshFrequency: number, editMode: boolean) => {
      boundActionCreators.setRefreshFrequency(refreshFrequency, !!editMode);
    },
    [boundActionCreators],
  );

  const handleEnterEditMode = useCallback(() => {
    toggleEditMode();
    boundActionCreators.clearDashboardHistory?.();
    boundActionCreators.setUnsavedChanges(false);
  }, [toggleEditMode, boundActionCreators]);

  useEffect(() => {
    if (!requestedPropertiesSection) return;
    dispatch(propertiesModalRequestHandled());
    if (!editMode) {
      handleEnterEditMode();
    }
    setPropertiesSection(requestedPropertiesSection);
    setShowingPropertiesModal(true);
  }, [requestedPropertiesSection, dispatch, editMode, handleEnterEditMode]);

  const NavExtension = extensionsRegistry.get('dashboard.nav.right');

  const editableTitleProps = useMemo(
    () => ({
      // Editing operates on the canonical title; display localizes.
      // The translation belongs to the title it was resolved for. After a
      // rename it is stale, so fall back to the canonical title until a reload
      // supplies a fresh one -- and it becomes valid again if the rename is
      // undone.
      title:
        editMode || localizedTitleFor !== dashboardTitle
          ? dashboardTitle
          : (localizedTitle ?? dashboardTitle),
      canEdit: userCanEdit && editMode,
      onSave: handleChangeText,
      placeholder: t('Add the name of the dashboard'),
      label: t('Dashboard title'),
      showTooltip: false,
      // Matches dashboard_title Column(String(500)) / schema Length(0, 500)
      maxLength: 500,
    }),
    [
      dashboardTitle,
      localizedTitle,
      localizedTitleFor,
      editMode,
      handleChangeText,
      userCanEdit,
    ],
  );

  const certifiedBadgeProps = useMemo(
    () => ({
      certifiedBy: dashboardInfo.certified_by,
      details: dashboardInfo.certification_details,
    }),
    [dashboardInfo.certification_details, dashboardInfo.certified_by],
  );

  const faveStarProps = useMemo(
    () => ({
      itemId: dashboardInfo.id,
      fetchFaveStar: boundActionCreators.fetchFaveStar,
      saveFaveStar: boundActionCreators.saveFaveStar,
      isStarred,
      showTooltip: true,
    }),
    [
      boundActionCreators.fetchFaveStar,
      boundActionCreators.saveFaveStar,
      dashboardInfo.id,
      isStarred,
    ],
  );

  const titlePanelAdditionalItems = useMemo(
    () => [
      // The kebab menu's "Refresh dashboard" item covers this on mobile
      !editMode && !isMobile && (
        <RefreshButton key="refresh-button" onRefresh={forceRefresh} />
      ),
      !editMode && autoRefreshAllowed && (
        <AutoRefreshIndicator
          key="auto-refresh-indicator"
          onTogglePause={handlePauseToggle}
        />
      ),
      !editMode && userCanEdit && refreshPolicyMalformed && (
        <Tooltip
          key="refresh-policy-malformed"
          title={malformedRefreshPolicyNote}
          placement="bottom"
        >
          <Icons.WarningOutlined
            iconSize="m"
            iconColor={theme.colorWarning}
            aria-label={malformedRefreshPolicyNote}
            data-test="refresh-policy-malformed-note"
          />
        </Tooltip>
      ),
      !editMode && !isMobile && (
        <PublishedStatus
          key="published-status"
          dashboardId={dashboardInfo.id}
          isPublished={isPublished}
          savePublished={boundActionCreators.savePublished}
          userCanEdit={userCanEdit}
          userCanSave={userCanSaveAs}
        />
      ),
      !editMode && !isEmbedded && !isMobile && metadataBar,
      !editMode &&
        !isEmbedded &&
        !isMobile &&
        dashboardInfo.metadata?.show_chart_timestamps && (
          <CacheFreshnessIndicator
            key="cache-freshness-indicator"
            userCanEdit={userCanEdit}
          />
        ),
      <ViewListExtension
        key="dashboard-header-extension"
        viewId={ViewLocations.dashboard.header}
      />,
    ],
    [
      autoRefreshAllowed,
      refreshPolicyMalformed,
      malformedRefreshPolicyNote,
      theme.colorWarning,
      boundActionCreators.savePublished,
      dashboardInfo.id,
      editMode,
      isMobile,
      metadataBar,
      isEmbedded,
      isPublished,
      userCanEdit,
      userCanSaveAs,
      handlePauseToggle,
      forceRefresh,
    ],
  );

  const rightPanelAdditionalItems = useMemo(
    () => (
      <div className="button-container">
        {userCanSaveAs && (
          <div className="button-container" data-test="dashboard-edit-actions">
            {editMode && (
              <div css={actionButtonsStyle}>
                <div className="undoRedo">
                  <Tooltip
                    id="dashboard-undo-tooltip"
                    title={t('Undo the action')}
                  >
                    <StyledUndoRedoButton
                      buttonStyle="link"
                      disabled={undoLength < 1}
                      onClick={
                        undoLength > 0 ? boundActionCreators.onUndo : undefined
                      }
                      aria-label={t('Undo the action')}
                    >
                      <Icons.Undo
                        css={[
                          undoRedoStyle,
                          emphasizeUndo && undoRedoEmphasized,
                          undoLength < 1 && undoRedoDisabled,
                        ]}
                        data-test="undo-action"
                        iconSize="xl"
                        aria-hidden
                      />
                    </StyledUndoRedoButton>
                  </Tooltip>
                  <Tooltip
                    id="dashboard-redo-tooltip"
                    title={t('Redo the action')}
                  >
                    <StyledUndoRedoButton
                      buttonStyle="link"
                      disabled={redoLength < 1}
                      onClick={
                        redoLength > 0 ? boundActionCreators.onRedo : undefined
                      }
                      aria-label={t('Redo the action')}
                    >
                      <Icons.Redo
                        css={[
                          undoRedoStyle,
                          emphasizeRedo && undoRedoEmphasized,
                          redoLength < 1 && undoRedoDisabled,
                        ]}
                        data-test="redo-action"
                        iconSize="xl"
                        aria-hidden
                      />
                    </StyledUndoRedoButton>
                  </Tooltip>
                </div>
                <Button
                  css={discardBtnStyle}
                  buttonSize="small"
                  onClick={discardChanges}
                  buttonStyle="secondary"
                  data-test="discard-changes-button"
                  aria-label={
                    hasUnsavedChanges ? t('Discard') : t('Exit edit mode')
                  }
                >
                  {hasUnsavedChanges ? t('Discard') : t('Exit edit mode')}
                </Button>
                <Button
                  css={saveBtnStyle}
                  buttonSize="small"
                  disabled={!hasUnsavedChanges}
                  buttonStyle="primary"
                  onClick={overwriteDashboard}
                  data-test="header-save-button"
                  aria-label={t('Save')}
                >
                  <Icons.SaveOutlined iconSize="m" />
                  {t('Save')}
                </Button>
                <ViewListExtension
                  viewId={ViewLocations.dashboard.editActions}
                />
              </div>
            )}
          </div>
        )}
        {editMode ? (
          <UndoRedoKeyListeners onUndo={handleCtrlZ} onRedo={handleCtrlY} />
        ) : (
          <div css={actionButtonsStyle}>
            {NavExtension && <NavExtension />}
            {userCanEdit && !isEmbedded && !isMobile && (
              <Button
                buttonStyle="secondary"
                onClick={handleEnterEditMode}
                data-test="edit-dashboard-button"
                className="action-button"
                css={editButtonStyle}
                aria-label={t('Edit dashboard')}
              >
                {t('Edit dashboard')}
              </Button>
            )}
          </div>
        )}
      </div>
    ),
    [
      NavExtension,
      boundActionCreators.onRedo,
      boundActionCreators.onUndo,
      editMode,
      emphasizeRedo,
      emphasizeUndo,
      handleCtrlY,
      handleCtrlZ,
      handleEnterEditMode,
      hasUnsavedChanges,
      isEmbedded,
      isMobile,
      overwriteDashboard,
      redoLength,
      undoLength,
      userCanEdit,
      userCanSaveAs,
    ],
  );

  const handleReportDelete = async (report: AlertObject) => {
    await dispatch(deleteActiveReport(report as unknown as DeletableReport));
    setCurrentReportDeleting(null);
  };

  const [menu, isDropdownVisible, setIsDropdownVisible] = useHeaderActionsMenu({
    addSuccessToast: boundActionCreators.addSuccessToast,
    addDangerToast: boundActionCreators.addDangerToast,
    dashboardInfo,
    dashboardId: dashboardInfo.id,
    dashboardTitle,
    layout,
    expandedSlices,
    customCss,
    colorNamespace,
    colorScheme,
    onSave: boundActionCreators.onSave,
    forceRefreshAllCharts: forceRefresh,
    refreshFrequency,
    autoRefreshAllowed,
    shouldPersistRefreshFrequency,
    editMode,
    hasUnsavedChanges,
    userCanEdit,
    userCanShare,
    userCanSave: userCanSaveAs,
    userCanCurate,
    userCanExport,
    isLoading,
    isMobile,
    isStarred,
    isPublished,
    saveFaveStar: boundActionCreators.saveFaveStar,
    showReportModal,
    showPropertiesModal,
    showRefreshModal,
    setCurrentReportDeleting,
    manageEmbedded: showEmbedModal,
    userCanConvertToCanvas,
    showConvertToCanvasModal,
    lastModifiedTime: actualLastModifiedTime,
    logEvent: boundActionCreators.logEvent,
  });
  return (
    <div
      css={headerContainerStyle}
      data-test="dashboard-header-container"
      data-test-id={dashboardInfo.id}
      className="dashboard-header-container"
    >
      <VisuallyHidden as="h1">
        {editableTitleProps.title || t('Dashboard')}
      </VisuallyHidden>
      <PageHeaderWithActions
        editableTitleProps={editableTitleProps}
        certificatiedBadgeProps={certifiedBadgeProps}
        faveStarProps={faveStarProps}
        leftPanelItems={
          onOpenMobileFilters && (
            <Button
              buttonStyle="link"
              aria-label={t('Open filters')}
              onClick={onOpenMobileFilters}
              data-test="mobile-filters-trigger"
            >
              <Icons.FilterOutlined
                iconColor={theme.colorPrimary}
                iconSize="l"
              />
            </Button>
          )
        }
        titlePanelAdditionalItems={titlePanelAdditionalItems}
        rightPanelAdditionalItems={rightPanelAdditionalItems}
        menuDropdownProps={{
          open: isDropdownVisible,
          onOpenChange: setIsDropdownVisible,
          disabled: isVersionPreviewActive && !dashboardInfo.restorePending,
        }}
        additionalActionsMenu={menu}
        actionsTriggerId={VERSION_HISTORY_TRIGGER_IDS.dashboard}
        showFaveStar={!!(user?.userId && dashboardInfo?.id && !isMobile)}
        showTitlePanelItems
      />
      {showingPropertiesModal && (
        <PropertiesModal
          dashboardId={dashboardInfo.id}
          dashboardInfo={dashboardInfo}
          dashboardTitle={dashboardTitle}
          show={showingPropertiesModal}
          onHide={hidePropertiesModal}
          colorScheme={colorScheme}
          onSubmit={handleOnPropertiesChange}
          onlyApply
          initialSection={propertiesSection}
        />
      )}
      {showingRefreshModal && autoRefreshAllowed && (
        <RefreshIntervalModal
          show={showingRefreshModal}
          onHide={hideRefreshModal}
          refreshFrequency={effectiveFrequency}
          onChange={handleRefreshChange}
          editMode={editMode}
          addSuccessToast={boundActionCreators.addSuccessToast}
          pauseOnInactiveTab={autoRefreshPauseOnInactiveTab}
          onPauseOnInactiveTabChange={setPauseOnInactiveTab}
          options={hasRefreshPolicy ? allowedRefreshOptions : undefined}
          policy={
            hasRefreshPolicy
              ? dashboardInfo.metadata?.auto_refresh_policy
              : undefined
          }
        />
      )}

      {showingConvertToCanvasModal && (
        <ConvertToCanvasModal
          dashboardId={dashboardInfo.id}
          dashboardTitle={dashboardTitle}
          show={showingConvertToCanvasModal}
          onHide={hideConvertToCanvasModal}
        />
      )}
      <ReportModal
        show={showingReportModal}
        onHide={hideReportModal}
        userEmail={user.email}
        dashboardId={dashboardInfo.id}
        creationMethod="dashboards"
      />

      {currentReportDeleting && (
        <DeleteModal
          description={t(
            'This action will permanently delete %s.',
            currentReportDeleting?.name,
          )}
          onConfirm={() => {
            if (currentReportDeleting) {
              handleReportDelete(currentReportDeleting);
            }
          }}
          onHide={() => setCurrentReportDeleting(null)}
          open
          title={t('Delete Report?')}
        />
      )}

      <OverwriteConfirm />
      <CopyRefreshAdjustConfirm />
      <CopyAdjustConfirm />

      {userCanCurate && (
        <DashboardEmbedModal
          show={showingEmbedModal}
          onHide={hideEmbedModal}
          dashboardId={String(dashboardInfo.id)}
        />
      )}
      <Global
        styles={css`
          .ant-menu-vertical {
            border-right: none;
          }
        `}
      />

      <UnsavedChangesModal
        title={t('Save changes to your dashboard?')}
        body={t("If you don't save, changes will be lost.")}
        showModal={showUnsavedChangesModal}
        onHide={() => setShowUnsavedChangesModal(false)}
        onConfirmNavigation={handleConfirmNavigation}
        handleSave={handleSaveAndCloseModal}
      />
    </div>
  );
};

export default Header;

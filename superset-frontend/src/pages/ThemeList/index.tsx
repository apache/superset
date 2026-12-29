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

import { useCallback, useMemo, useState, useEffect } from 'react';
import { useSelector } from 'react-redux';
import { t } from '@apache-superset/core/translation';
import { SupersetClient } from '@superset-ui/core';
import { Alert } from '@apache-superset/core/components';
import { styled } from '@apache-superset/core/theme';
import {
  Tag,
  DeleteModal,
  ConfirmStatusChange,
  Loading,
  Tooltip,
  Space,
} from '@superset-ui/core/components';

import rison from 'rison';
import { useListViewResource } from 'src/views/CRUD/hooks';
import { createErrorHandler, createFetchRelated } from 'src/views/CRUD/utils';
import withToasts from 'src/components/MessageToasts/withToasts';
import { useThemeContext } from 'src/theme/ThemeProvider';
import SubMenu, { SubMenuProps } from 'src/features/home/SubMenu';
import handleResourceExport from 'src/utils/export';
import getBootstrapData from 'src/utils/getBootstrapData';
import {
  ModifiedInfo,
  ListView,
  type ListViewColumn,
  ListViewActionsBar,
  ListViewFilterOperator as FilterOperator,
  ImportModal as ImportModelsModal,
  type ListViewProps,
  type ListViewActionProps,
  type ListViewFilters,
  ListViewTitleCell,
} from 'src/components';

import ThemeModal from 'src/features/themes/ThemeModal';
import { ThemeObject } from 'src/features/themes/types';
import {
  hasConflictingAlgorithm,
  isDarkTheme,
} from 'src/features/themes/utils';
import { QueryObjectColumns } from 'src/views/CRUD/types';
import { Icons } from '@superset-ui/core/components/Icons';
import { useConfirmModal } from 'src/hooks/useConfirmModal';
import { SubjectPile } from 'src/features/subjects/SubjectPile';
import {
  isUserAdmin,
  isUserEditorOrAdmin,
} from 'src/dashboard/util/permissionUtils';
import { UserWithPermissionsAndRoles } from 'src/types/bootstrapTypes';
import {
  setSystemDefaultTheme,
  setSystemDarkTheme,
  unsetSystemDefaultTheme,
  unsetSystemDarkTheme,
} from 'src/features/themes/api';

const PAGE_SIZE = 25;

const IconTag = styled(Tag)`
  display: inline-flex;
  align-items: center;
`;

const CONFIRM_OVERWRITE_MESSAGE = t(
  'You are importing one or more themes that already exist. ' +
    'Overwriting might cause you to lose some of your work. Are you ' +
    'sure you want to overwrite?',
);

// Defined at module scope so the cells keep a stable component type across
// renders; nested definitions would remount the cells on every render
// (see #45312).
function ThemeNameCell({
  theme: original,
  hasDevOverride,
  appliedThemeId,
  darkModeAvailable,
}: {
  theme: ThemeObject;
  hasDevOverride: () => boolean;
  appliedThemeId: number | null;
  darkModeAvailable: boolean;
}) {
  const isCurrentTheme =
    hasDevOverride() && appliedThemeId && original.id === appliedThemeId;

  return (
    <ListViewTitleCell
      trailing={
        <>
          {isCurrentTheme && (
            <Tooltip title={t('This theme is set locally for your session')}>
              <Tag color="success">{t('Local')}</Tag>
            </Tooltip>
          )}
          {original.is_system && (
            <Tooltip title={t('Defined through system configuration.')}>
              <Tag color="processing">{t('System')}</Tag>
            </Tooltip>
          )}
          {original.is_system_default && (
            <Tooltip title={t('This is the default light theme')}>
              <IconTag color="warning" icon={<Icons.SunOutlined />}>
                {t('Default')}
              </IconTag>
            </Tooltip>
          )}
          {original.is_system_dark && (
            <Tooltip
              title={
                darkModeAvailable
                  ? t('This is the default dark theme')
                  : t(
                      'This is the default dark theme, which has no effect while dark mode is turned off for this deployment',
                    )
              }
            >
              <IconTag color="default" icon={<Icons.MoonOutlined />}>
                {darkModeAvailable ? t('Dark') : t('Dark (inactive)')}
              </IconTag>
            </Tooltip>
          )}
        </>
      }
    >
      {original.theme_name}
    </ListViewTitleCell>
  );
}

function ThemeModifiedCell({
  row: {
    original: { changed_on_delta_humanized: changedOn, changed_by: changedBy },
  },
}: any) {
  return <ModifiedInfo date={changedOn} user={changedBy} />;
}

function ThemeEditorsCell({
  row: {
    original: { editors = [] },
  },
}: any) {
  return <SubjectPile subjects={editors} />;
}

function ThemeActionsCell({
  theme: original,
  currentUser,
  canEdit,
  canDelete,
  canApply,
  canExport,
  canSetSystemThemes,
  darkModeAvailable,
  addDangerToast,
  onEdit,
  onApply,
  onExport,
  onDelete,
  onSetSystemDefault,
  onUnsetSystemDefault,
  onSetSystemDark,
  onUnsetSystemDark,
}: {
  theme: ThemeObject;
  currentUser: UserWithPermissionsAndRoles;
  canEdit: boolean;
  canDelete: boolean;
  canApply: boolean;
  canExport: boolean;
  canSetSystemThemes?: boolean;
  darkModeAvailable: boolean;
  addDangerToast: (msg: string) => void;
  onEdit: (theme: ThemeObject) => void;
  onApply: (theme: ThemeObject) => void;
  onExport: (theme: ThemeObject) => void;
  onDelete: (theme: ThemeObject) => void;
  onSetSystemDefault: (theme: ThemeObject) => void;
  onUnsetSystemDefault: () => void;
  onSetSystemDark: (theme: ThemeObject) => void;
  onUnsetSystemDark: () => void;
}) {
  const handleEdit = () => onEdit(original);
  const handleDelete = () => {
    if (original.is_system_default || original.is_system_dark) {
      addDangerToast(
        t('Cannot delete theme that is set as system default or dark theme'),
      );
      return;
    }
    onDelete(original);
  };
  const handleApply = () => onApply(original);
  const handleExport = () => onExport(original);

  // A user may edit or delete a non-system theme only if they are an
  // editor (or an admin), including editorship granted indirectly
  // via EXTRA_EDITORS_RESOLVER. The active system default/dark theme
  // slot may only be edited or deleted by an admin, even by a user
  // who is otherwise an editor of that theme, matching the server's
  // UpdateThemeCommand/DeleteThemeCommand checks. Everyone else gets
  // a read-only view.
  const isProtectedSystemTheme = Boolean(
    original.is_system_default || original.is_system_dark,
  );
  const canManageTheme =
    !original.is_system &&
    (isProtectedSystemTheme
      ? isUserAdmin(currentUser)
      : isUserEditorOrAdmin(
          currentUser,
          original.editors,
          original.extra_editors,
        ));

  const actions = [
    canEdit
      ? {
          label: 'edit-action',
          tooltip: canManageTheme ? t('Edit') : t('View'),
          placement: 'bottom',
          icon: canManageTheme ? 'EditOutlined' : 'EyeOutlined',
          onClick: handleEdit,
        }
      : null,
    canApply
      ? {
          label: 'apply-action',
          tooltip:
            darkModeAvailable || !isDarkTheme(original.json_data)
              ? t('Set local theme for testing')
              : t(
                  'Dark mode is turned off for this deployment, so a dark theme cannot be applied',
                ),
          placement: 'bottom',
          icon: 'ThunderboltOutlined',
          disabled: !darkModeAvailable && isDarkTheme(original.json_data),
          onClick: handleApply,
        }
      : null,
    canExport
      ? {
          label: 'export-action',
          tooltip: t('Export'),
          placement: 'bottom',
          icon: 'DownloadOutlined',
          onClick: handleExport,
        }
      : null,
    canSetSystemThemes && !original.is_system_default
      ? {
          label: 'set-default-action',
          tooltip: t('Set as default light theme'),
          placement: 'bottom',
          icon: 'SunOutlined',
          onClick: () => onSetSystemDefault(original),
        }
      : null,
    canSetSystemThemes && original.is_system_default
      ? {
          label: 'unset-default-action',
          tooltip: t('Clear default light theme'),
          placement: 'bottom',
          icon: 'StopOutlined',
          onClick: () => onUnsetSystemDefault(),
        }
      : null,
    canSetSystemThemes && !original.is_system_dark
      ? {
          label: 'set-dark-action',
          tooltip: darkModeAvailable
            ? t('Set as default dark theme')
            : t(
                'Dark mode is turned off for this deployment, so a system dark theme would have no effect',
              ),
          placement: 'bottom',
          icon: 'MoonOutlined',
          disabled: !darkModeAvailable,
          onClick: () => onSetSystemDark(original),
        }
      : null,
    canSetSystemThemes && original.is_system_dark
      ? {
          label: 'unset-dark-action',
          tooltip: t('Clear default dark theme'),
          placement: 'bottom',
          icon: 'StopOutlined',
          onClick: () => onUnsetSystemDark(),
        }
      : null,
    canDelete && canManageTheme
      ? {
          label: 'delete-action',
          tooltip: t('Delete theme'),
          placement: 'bottom',
          icon: 'DeleteOutlined',
          onClick: handleDelete,
        }
      : null,
  ].filter(item => !!item);

  return <ListViewActionsBar actions={actions as ListViewActionProps[]} />;
}

interface ThemesListProps {
  addDangerToast: (msg: string) => void;
  addSuccessToast: (msg: string) => void;
  user: {
    userId: string | number;
    firstName: string;
    lastName: string;
  };
}

function ThemesList({
  addDangerToast,
  addSuccessToast,
  user,
}: ThemesListProps) {
  const {
    state: {
      loading,
      resourceCount: themesCount,
      resourceCollection: themes,
      bulkSelectEnabled,
    },
    hasPerm,
    fetchData,
    refreshData,
    toggleBulkSelect,
  } = useListViewResource<ThemeObject>('theme', t('Themes'), addDangerToast);
  const currentUser = useSelector<any, UserWithPermissionsAndRoles>(
    state => state.user,
  );
  const {
    setTemporaryTheme,
    hasDevOverride,
    getAppliedThemeId,
    refreshSystemThemes,
    canSetMode,
  } = useThemeContext();
  const [themeModalOpen, setThemeModalOpen] = useState<boolean>(false);
  const [currentTheme, setCurrentTheme] = useState<ThemeObject | null>(null);
  const [preparingExport, setPreparingExport] = useState<boolean>(false);
  const [importingTheme, showImportModal] = useState<boolean>(false);
  const [appliedThemeId, setLocalAppliedThemeId] = useState<number | null>(
    null,
  );

  const { showConfirm, ConfirmModal } = useConfirmModal();

  useEffect(() => {
    if (hasDevOverride()) {
      const storedThemeId = getAppliedThemeId();
      setLocalAppliedThemeId(storedThemeId);
    } else {
      setLocalAppliedThemeId(null);
    }
  }, [hasDevOverride, getAppliedThemeId]);

  const canCreate = hasPerm('can_write');
  const canEdit = hasPerm('can_write');
  const canDelete = hasPerm('can_write');
  const canExport = hasPerm('can_export');
  const canImport = hasPerm('can_write');
  const canApply = hasPerm('can_write'); // Only users with write permission can apply themes

  // Get theme settings from bootstrap data
  const bootstrapData = getBootstrapData();
  const themeData = bootstrapData?.common?.theme || {};

  // The API only lets admins change the system themes, even though other roles
  // (Alpha, for one) can hold write access to themes.
  const canSetSystemThemes =
    canEdit &&
    isUserAdmin(currentUser) &&
    (themeData as any)?.enableUiThemeAdministration;

  // No dark theme in the configuration means no dark mode at all, so a theme
  // designated as the system dark theme would never be served.
  const darkModeAvailable = canSetMode();

  const [themeCurrentlyDeleting, setThemeCurrentlyDeleting] =
    useState<ThemeObject | null>(null);

  const handleThemeDelete = ({ id, theme_name }: ThemeObject) => {
    SupersetClient.delete({
      endpoint: `/api/v1/theme/${id}`,
    }).then(
      () => {
        refreshData();
        setThemeCurrentlyDeleting(null);
        addSuccessToast(t('Deleted: %s', theme_name));
      },
      createErrorHandler(errMsg =>
        addDangerToast(
          t('There was an issue deleting %s: %s', theme_name, errMsg),
        ),
      ),
    );
  };

  const handleBulkThemeDelete = (themesToDelete: ThemeObject[]) => {
    // Filter out system themes and themes that are set as system themes
    const deletableThemes = themesToDelete.filter(
      theme =>
        !theme.is_system && !theme.is_system_default && !theme.is_system_dark,
    );

    if (deletableThemes.length === 0) {
      addDangerToast(t('Cannot delete system themes'));
      return;
    }

    if (deletableThemes.length !== themesToDelete.length) {
      addDangerToast(
        t(
          'Skipped %d system themes that cannot be deleted',
          themesToDelete.length - deletableThemes.length,
        ),
      );
    }

    SupersetClient.delete({
      endpoint: `/api/v1/theme/?q=${rison.encode(
        deletableThemes.map(({ id }) => id),
      )}`,
    }).then(
      ({ json = {} }) => {
        refreshData();
        addSuccessToast(json.message);
      },
      createErrorHandler(errMsg =>
        addDangerToast(
          t('There was an issue deleting the selected themes: %s', errMsg),
        ),
      ),
    );
  };

  const handleThemeEdit = useCallback((themeObj: ThemeObject) => {
    setCurrentTheme(themeObj);
    setThemeModalOpen(true);
  }, []);

  const handleThemeApply = useCallback(
    (themeObj: ThemeObject) => {
      if (themeObj.json_data) {
        try {
          const themeConfig = JSON.parse(themeObj.json_data);
          const themeId = themeObj.id || null;

          if (!setTemporaryTheme(themeConfig, themeId)) {
            addDangerToast(
              t(
                'Dark mode is turned off for this deployment, so a dark theme cannot be applied',
              ),
            );
            return;
          }
          setLocalAppliedThemeId(themeId);

          addSuccessToast(t('Local theme set to "%s"', themeObj.theme_name));
        } catch (error) {
          addDangerToast(
            t('Failed to set local theme: Invalid JSON configuration'),
          );
        }
      }
    },
    [setTemporaryTheme, addSuccessToast, addDangerToast],
  );

  function handleThemeModalApply() {
    // Clear any previously applied theme ID when applying from modal
    // since the modal theme might not have an ID yet (unsaved theme)
    setLocalAppliedThemeId(null);
  }

  const handleBulkThemeExport = useCallback(
    async (themesToExport: ThemeObject[]) => {
      const ids = themesToExport
        .map(({ id }) => id)
        .filter((id): id is number => id !== undefined);
      setPreparingExport(true);
      try {
        await handleResourceExport('theme', ids, () => {
          setPreparingExport(false);
        });
      } catch (error) {
        setPreparingExport(false);
        addDangerToast(t('There was an issue exporting the selected themes'));
      }
    },
    [addDangerToast],
  );

  const openThemeImportModal = () => {
    showImportModal(true);
  };

  const closeThemeImportModal = () => {
    showImportModal(false);
  };

  const handleThemeImport = () => {
    showImportModal(false);
    refreshData();
    addSuccessToast(t('Theme imported'));
  };

  const handleSetSystemDefault = useCallback(
    (theme: ThemeObject) => {
      showConfirm({
        title: t('Set System Default Theme'),
        body: (
          <Space direction="vertical">
            {t(
              'Are you sure you want to set "%s" as the system default theme? This will apply to all users who haven\'t set a personal preference.',
              theme.theme_name,
            )}
            {hasConflictingAlgorithm(theme.json_data, false) && (
              <Alert
                type="warning"
                showIcon
                message={t(
                  'This theme uses the dark algorithm. It will be rendered with the light algorithm instead, so its colors may not look as designed.',
                )}
              />
            )}
          </Space>
        ),
        onConfirm: async () => {
          try {
            await setSystemDefaultTheme(theme.id!);
            refreshData();
            addSuccessToast(
              t('"%s" is now the system default theme', theme.theme_name),
            );
            // Re-apply the new system theme live in the background. Not awaited
            // (and non-throwing) so a slow /system request never blocks the
            // confirm modal from closing, the list refresh, or the toast.
            refreshSystemThemes();
          } catch (err: any) {
            await createErrorHandler(errMsg =>
              addDangerToast(
                t('Failed to set system default theme: %s', errMsg),
              ),
            )(err);
          }
        },
      });
    },
    [
      showConfirm,
      refreshData,
      refreshSystemThemes,
      addSuccessToast,
      addDangerToast,
    ],
  );

  const handleSetSystemDark = useCallback(
    (theme: ThemeObject) => {
      showConfirm({
        title: t('Set System Dark Theme'),
        body: (
          <Space direction="vertical">
            {t(
              'Are you sure you want to set "%s" as the system dark theme? This will apply to all users who haven\'t set a personal preference.',
              theme.theme_name,
            )}
            {hasConflictingAlgorithm(theme.json_data, true) && (
              <Alert
                type="warning"
                showIcon
                message={t(
                  'This theme uses the light algorithm. It will be rendered with the dark algorithm instead, so its colors may not look as designed.',
                )}
              />
            )}
          </Space>
        ),
        onConfirm: async () => {
          try {
            await setSystemDarkTheme(theme.id!);
            refreshData();
            addSuccessToast(
              t('"%s" is now the system dark theme', theme.theme_name),
            );
            // Re-apply the new system theme live in the background. Not awaited
            // (and non-throwing) so a slow /system request never blocks the
            // confirm modal from closing, the list refresh, or the toast.
            refreshSystemThemes();
          } catch (err: any) {
            await createErrorHandler(errMsg =>
              addDangerToast(t('Failed to set system dark theme: %s', errMsg)),
            )(err);
          }
        },
      });
    },
    [
      showConfirm,
      refreshData,
      refreshSystemThemes,
      addSuccessToast,
      addDangerToast,
    ],
  );

  const handleUnsetSystemDefault = useCallback(() => {
    showConfirm({
      title: t('Remove System Default Theme'),
      body: t(
        'Are you sure you want to remove the system default theme? The application will fall back to the configuration file default.',
      ),
      onConfirm: async () => {
        try {
          await unsetSystemDefaultTheme();
          refreshData();
          addSuccessToast(t('System default theme removed'));
          // Revert to the fallback theme live in the background. Not awaited
          // (and non-throwing) so a slow /system request never blocks the
          // confirm modal from closing, the list refresh, or the toast.
          refreshSystemThemes();
        } catch (err: any) {
          await createErrorHandler(errMsg =>
            addDangerToast(
              t('Failed to remove system default theme: %s', errMsg),
            ),
          )(err);
        }
      },
    });
  }, [
    showConfirm,
    refreshData,
    refreshSystemThemes,
    addSuccessToast,
    addDangerToast,
  ]);

  const handleUnsetSystemDark = useCallback(() => {
    showConfirm({
      title: t('Remove System Dark Theme'),
      body: t(
        'Are you sure you want to remove the system dark theme? The application will fall back to the configuration file dark theme.',
      ),
      onConfirm: async () => {
        try {
          await unsetSystemDarkTheme();
          refreshData();
          addSuccessToast(t('System dark theme removed'));
          // Revert to the fallback theme live in the background. Not awaited
          // (and non-throwing) so a slow /system request never blocks the
          // confirm modal from closing, the list refresh, or the toast.
          refreshSystemThemes();
        } catch (err: any) {
          await createErrorHandler(errMsg =>
            addDangerToast(t('Failed to remove system dark theme: %s', errMsg)),
          )(err);
        }
      },
    });
  }, [
    showConfirm,
    refreshData,
    refreshSystemThemes,
    addSuccessToast,
    addDangerToast,
  ]);

  const renderNameCell = useCallback(
    ({ row: { original } }: any) => (
      <ThemeNameCell
        theme={original}
        hasDevOverride={hasDevOverride}
        appliedThemeId={appliedThemeId}
        darkModeAvailable={darkModeAvailable}
      />
    ),
    [hasDevOverride, appliedThemeId, darkModeAvailable],
  );

  const renderActionsCell = useCallback(
    ({ row: { original } }: any) => (
      <ThemeActionsCell
        theme={original}
        currentUser={currentUser}
        canEdit={canEdit}
        canDelete={canDelete}
        canApply={canApply}
        canExport={canExport}
        canSetSystemThemes={canSetSystemThemes}
        darkModeAvailable={darkModeAvailable}
        addDangerToast={addDangerToast}
        onEdit={handleThemeEdit}
        onApply={handleThemeApply}
        onExport={theme => handleBulkThemeExport([theme])}
        onDelete={setThemeCurrentlyDeleting}
        onSetSystemDefault={handleSetSystemDefault}
        onUnsetSystemDefault={handleUnsetSystemDefault}
        onSetSystemDark={handleSetSystemDark}
        onUnsetSystemDark={handleUnsetSystemDark}
      />
    ),
    [
      currentUser,
      canEdit,
      canDelete,
      canApply,
      canExport,
      canSetSystemThemes,
      darkModeAvailable,
      addDangerToast,
      handleThemeEdit,
      handleThemeApply,
      handleBulkThemeExport,
      handleSetSystemDefault,
      handleUnsetSystemDefault,
      handleSetSystemDark,
      handleUnsetSystemDark,
    ],
  );

  const initialSort = [{ id: 'theme_name', desc: true }];
  const columns = useMemo<ListViewColumn<ThemeObject>[]>(
    () => [
      {
        Cell: renderNameCell,
        Header: t('Name'),
        accessor: 'theme_name',
        id: 'theme_name',
        layout: 'title',
      },
      {
        Cell: ThemeModifiedCell,
        Header: t('Last modified'),
        accessor: 'changed_on_delta_humanized',
        layout: 'dateRelative',
        disableSortBy: true,
        id: 'changed_on_delta_humanized',
      },
      {
        Cell: ThemeEditorsCell,
        Header: t('Editors'),
        accessor: 'editors',
        disableSortBy: true,
        id: 'editors',
        layout: 'people',
      },
      {
        Cell: renderActionsCell,
        Header: t('Actions'),
        id: 'actions',
        disableSortBy: true,
        hidden: !canEdit && !canDelete && !canApply && !canExport,
        layout: 'actionsWide',
      },
      {
        accessor: QueryObjectColumns.ChangedBy,
        hidden: true,
        id: QueryObjectColumns.ChangedBy,
      },
    ],
    [
      canEdit,
      canDelete,
      canApply,
      canExport,
      renderNameCell,
      renderActionsCell,
    ],
  );

  const menuData: SubMenuProps = {
    name: t('Themes'),
  };

  const subMenuButtons: SubMenuProps['buttons'] = [];

  if (canImport) {
    subMenuButtons.push({
      name: (
        <Tooltip
          id="import-tooltip"
          title={t('Import themes')}
          placement="bottomRight"
        >
          <Icons.Import
            iconSize="l"
            data-test="import-button"
            aria-label={t('Import themes')}
          />
        </Tooltip>
      ),
      buttonStyle: 'link',
      onClick: openThemeImportModal,
    });
  }

  if (canDelete || canExport) {
    subMenuButtons.push({
      name: t('Bulk select'),
      onClick: toggleBulkSelect,
      buttonStyle: 'secondary',
    });
  }

  if (canCreate) {
    subMenuButtons.push({
      name: <>{t('Theme')}</>,
      buttonStyle: 'primary',
      icon: <Icons.PlusOutlined iconSize="m" />,
      onClick: () => {
        setCurrentTheme(null);
        setThemeModalOpen(true);
      },
    });
  }

  menuData.buttons = subMenuButtons;

  const filters: ListViewFilters = useMemo(
    () => [
      {
        Header: t('Name'),
        key: 'search',
        id: 'theme_name',
        input: 'search',
        operator: FilterOperator.Contains,
      },
      {
        Header: t('Modified by'),
        key: 'changed_by',
        id: 'changed_by',
        input: 'select',
        operator: FilterOperator.RelationOneMany,
        unfilteredLabel: t('All'),
        fetchSelects: createFetchRelated(
          'theme',
          'changed_by',
          createErrorHandler(errMsg =>
            t(
              'An error occurred while fetching theme datasource values: %s',
              errMsg,
            ),
          ),
          user,
        ),
        paginate: true,
      },
    ],
    [user],
  );

  return (
    <>
      <SubMenu {...menuData} />
      <ThemeModal
        addDangerToast={addDangerToast}
        theme={currentTheme}
        onThemeAdd={async () => {
          // Refresh the list row first so it is decoupled from the live
          // re-apply below (a slow /system request must not block it).
          refreshData();
          // If the edited theme is the current system default/dark, re-apply it
          // live so JSON edits take effect without a full page reload.
          if (currentTheme?.is_system_default || currentTheme?.is_system_dark) {
            await refreshSystemThemes();
          }
        }}
        onThemeApply={handleThemeModalApply}
        onHide={() => setThemeModalOpen(false)}
        show={themeModalOpen}
        canDevelop={canEdit}
      />
      <ImportModelsModal
        resourceName="theme"
        resourceLabel={t('theme')}
        passwordsNeededMessage=""
        confirmOverwriteMessage={CONFIRM_OVERWRITE_MESSAGE}
        addDangerToast={addDangerToast}
        addSuccessToast={addSuccessToast}
        onModelImport={handleThemeImport}
        show={importingTheme}
        onHide={closeThemeImportModal}
      />
      {themeCurrentlyDeleting && (
        <DeleteModal
          description={
            <Space direction="vertical" size="middle" style={{ width: '100%' }}>
              <div>{t('This action will permanently delete the theme.')}</div>
              <Alert
                type="warning"
                showIcon
                closable={false}
                message={t(
                  'Any dashboards using this theme will be automatically dissociated from it.',
                )}
              />
            </Space>
          }
          onConfirm={() => {
            if (themeCurrentlyDeleting) {
              handleThemeDelete(themeCurrentlyDeleting);
            }
          }}
          onHide={() => setThemeCurrentlyDeleting(null)}
          open
          title={t('Delete Theme?')}
        />
      )}
      <ConfirmStatusChange
        title={t('Please confirm')}
        description={
          <Space direction="vertical" size="middle" style={{ width: '100%' }}>
            <div>
              {t('Are you sure you want to delete the selected themes?')}
            </div>
            <Alert
              type="warning"
              showIcon
              closable={false}
              message={t(
                'Any dashboards using these themes will be automatically dissociated from them.',
              )}
            />
          </Space>
        }
        onConfirm={handleBulkThemeDelete}
      >
        {confirmDelete => {
          const bulkActions: ListViewProps['bulkActions'] = [];
          if (canDelete) {
            bulkActions.push({
              key: 'delete',
              name: t('Delete'),
              onSelect: confirmDelete,
              type: 'danger',
            });
          }
          if (canExport) {
            bulkActions.push({
              key: 'export',
              name: t('Export'),
              type: 'primary',
              onSelect: handleBulkThemeExport,
            });
          }

          return (
            <ListView<ThemeObject>
              className="themes-list-view"
              columns={columns}
              count={themesCount}
              data={themes}
              fetchData={fetchData}
              filters={filters}
              initialSort={initialSort}
              loading={loading}
              pageSize={PAGE_SIZE}
              bulkActions={bulkActions}
              bulkSelectEnabled={bulkSelectEnabled}
              disableBulkSelect={toggleBulkSelect}
              addDangerToast={addDangerToast}
              addSuccessToast={addSuccessToast}
              refreshData={refreshData}
            />
          );
        }}
      </ConfirmStatusChange>
      {preparingExport && <Loading />}
      {ConfirmModal}
    </>
  );
}

export default withToasts(ThemesList);

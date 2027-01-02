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
  useState,
  useEffect,
  FC,
  useMemo,
  ReactNode,
  Component,
  ErrorInfo,
} from 'react';
import rison from 'rison';
import { useSelector } from 'react-redux';
import { Link } from 'react-router-dom';
import { useQueryParams, BooleanParam } from 'use-query-params';
import { isEmpty } from 'lodash-es';
import { t } from '@apache-superset/core/translation';
import {
  SupersetClient,
  getExtensionsRegistry,
  isFeatureEnabled,
  FeatureFlag,
  CACHE_KEY,
} from '@superset-ui/core';
import {
  styled,
  css,
  SupersetTheme,
  useTheme,
} from '@apache-superset/core/theme';
import {
  Tag,
  Tooltip,
  Menu,
  Icons,
  Typography,
  TelemetryPixel,
  Drawer,
  Button,
} from '@superset-ui/core/components';
import type { ItemType, MenuItem } from '@superset-ui/core/components/Menu';
import {
  ensureAppRoot,
  navigateTo,
  stripAppRoot,
} from 'src/utils/navigationUtils';
import { useIsMobile } from 'src/hooks/useIsMobile';
import { isEmbedded } from 'src/dashboard/util/isEmbedded';
import { findPermission } from 'src/utils/findPermission';
import { isUserAdmin } from 'src/dashboard/util/permissionUtils';
import {
  MenuObjectProps,
  UserWithPermissionsAndRoles,
  MenuObjectChildProps,
} from 'src/types/bootstrapTypes';
import { RootState } from 'src/dashboard/types';
import DatabaseModal from 'src/features/databases/DatabaseModal';
import { canConnectSemanticLayers } from 'src/features/semanticLayers/label';
import UploadDataModal from 'src/features/databases/UploadDataModel';
import { uploadUserPerms } from 'src/views/CRUD/utils';
import { useThemeContext } from 'src/theme/ThemeProvider';
import { useThemeMenuItems } from 'src/hooks/useThemeMenuItems';
import ViewListExtension from 'src/components/ViewListExtension';
import { ViewLocations } from 'src/core/viewLocations';
import { useLanguageMenuItems } from './LanguagePicker';
import {
  ExtensionConfigs,
  GlobalMenuDataOptions,
  RightMenuProps,
} from './types';
import { asIcon, NAVBAR_MENU_POPUP_OFFSET } from './commonMenuData';
import { clearSavedDashboardFilters } from 'src/dashboard/util/dashboardFilterPersistence';

const extensionsRegistry = getExtensionsRegistry();

const StyledDiv = styled.div<{ align: string }>`
  display: flex;
  height: 100%;
  flex-direction: row;
  justify-content: ${({ align }) => align};
  align-items: center;
`;

const StyledMenuItemWithIcon = styled.div`
  display: flex;
  flex-direction: row;
  justify-content: space-between;
  align-items: center;
`;

const StyledAnchor = styled.a`
  padding-right: ${({ theme }) => theme.sizeUnit}px;
  padding-left: ${({ theme }) => theme.sizeUnit}px;
`;

const StyledMenuItem = styled.div<{ disabled?: boolean }>`
  ${({ theme, disabled }) => css`
    &&:hover {
      color: ${!disabled && theme.colorPrimary};
      cursor: ${!disabled ? 'pointer' : 'not-allowed'};
    }
    ${
      disabled &&
      css`
        color: ${theme.colorTextDisabled};
      `
    }
  `}
`;

const RightMenu = ({
  align,
  settings,
  navbarRight,
  isFrontendRoute,
  environmentTag,
  menu,
  setQuery,
}: RightMenuProps & {
  setQuery: ({
    databaseAdded,
    datasetAdded,
  }: {
    databaseAdded?: boolean;
    datasetAdded?: boolean;
  }) => void;
}) => {
  const theme = useTheme();
  const isMobile = useIsMobile();
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);
  const user = useSelector<any, UserWithPermissionsAndRoles>(
    state => state.user,
  );
  const dashboardId = useSelector<RootState, number | undefined>(
    state => state.dashboardInfo?.id,
  );
  const userValues = user || {};
  const { roles } = userValues;
  const {
    CSV_EXTENSIONS,
    COLUMNAR_EXTENSIONS,
    EXCEL_EXTENSIONS,
    ALLOWED_EXTENSIONS,
    HAS_GSHEETS_INSTALLED,
    SCARF_ANALYTICS,
  } = useSelector<any, ExtensionConfigs>(state => state.common.conf);
  const [showDatabaseModal, setShowDatabaseModal] = useState<boolean>(false);
  const [showCSVUploadModal, setShowCSVUploadModal] = useState<boolean>(false);
  const [showExcelUploadModal, setShowExcelUploadModal] =
    useState<boolean>(false);
  const [showColumnarUploadModal, setShowColumnarUploadModal] =
    useState<boolean>(false);
  const [engine, setEngine] = useState<string>('');
  const canSql = findPermission('can_sqllab', 'Superset', roles);
  const canDashboard = findPermission('can_write', 'Dashboard', roles);
  const canChart = findPermission('can_write', 'Chart', roles);
  const canDatabase = findPermission('can_write', 'Database', roles);
  // With semantic layers on, the engine list needs can_read too, as on the
  // database list page.
  const canConnectDatabase =
    canDatabase &&
    (!isFeatureEnabled('SEMANTIC_LAYERS' as FeatureFlag) ||
      findPermission('can_read', 'Database', roles));
  const canWriteLayer = canConnectSemanticLayers(roles);
  const canDataset = findPermission('can_write', 'Dataset', roles);

  const { canUploadData, canUploadCSV, canUploadColumnar, canUploadExcel } =
    uploadUserPerms(
      roles,
      CSV_EXTENSIONS,
      COLUMNAR_EXTENSIONS,
      EXCEL_EXTENSIONS,
      ALLOWED_EXTENSIONS,
    );

  const showActionDropdown = canSql || canChart || canDashboard;
  const [allowUploads, setAllowUploads] = useState<boolean>(false);
  const [nonExamplesDBConnected, setNonExamplesDBConnected] =
    useState<boolean>(false);
  const isAdmin = isUserAdmin(user);
  const showUploads = allowUploads || isAdmin;
  const {
    setThemeMode,
    themeMode,
    clearLocalOverrides,
    hasDevOverride,
    canSetMode,
    canDetectOSPreference,
  } = useThemeContext();
  const dropdownItems: MenuObjectProps[] = [
    {
      label: t('Data'),
      icon: <Icons.DatabaseOutlined data-test={`menu-item-${t('Data')}`} />,
      childs: [
        // With semantic layers, one item opens a picker that lists databases
        // and semantic layers, and stays available after the first database.
        canWriteLayer
          ? {
              label: t('Connect data'),
              name: GlobalMenuDataOptions.DbConnection,
              perm: true,
            }
          : {
              label: t('Connect database'),
              name: GlobalMenuDataOptions.DbConnection,
              perm: canConnectDatabase && !nonExamplesDBConnected,
            },
        {
          label: t('Create dataset'),
          name: GlobalMenuDataOptions.DatasetCreation,
          url: '/dataset/add/',
          perm: canDataset && nonExamplesDBConnected,
        },
        {
          label: t('Connect Google Sheet'),
          name: GlobalMenuDataOptions.GoogleSheets,
          perm: canDatabase && HAS_GSHEETS_INSTALLED,
        },
        {
          label: t('Upload CSV to database'),
          name: GlobalMenuDataOptions.CSVUpload,
          perm: canUploadCSV && showUploads,
          disable: isAdmin && !allowUploads,
        },
        {
          label: t('Upload Excel to database'),
          name: GlobalMenuDataOptions.ExcelUpload,
          perm: canUploadExcel && showUploads,
          disable: isAdmin && !allowUploads,
        },
        {
          label: t('Upload Columnar file to database'),
          name: GlobalMenuDataOptions.ColumnarUpload,
          perm: canUploadColumnar && showUploads,
          disable: isAdmin && !allowUploads,
        },
      ],
    },
    {
      label: t('SQL query'),
      // Keep the URL relative so isFrontendRoute() matches and Link navigates
      // via React Router; the <Typography.Link> fallback applies ensureAppRoot
      // exactly once for non-frontend routes.
      url: '/sqllab?new=true',
      icon: <Icons.SearchOutlined data-test={`menu-item-${t('SQL query')}`} />,
      perm: 'can_sqllab',
      view: 'Superset',
    },
    {
      label: t('Chart'),
      url: Number.isInteger(dashboardId)
        ? `/chart/add?dashboard_id=${dashboardId}`
        : '/chart/add',
      icon: <Icons.BarChartOutlined data-test={`menu-item-${t('Chart')}`} />,
      perm: 'can_write',
      view: 'Chart',
    },
    {
      label: t('Dashboard'),
      url: '/dashboard/new/',
      icon: (
        <Icons.DashboardOutlined data-test={`menu-item-${t('Dashboard')}`} />
      ),
      perm: 'can_write',
      view: 'Dashboard',
    },
  ];

  const checkAllowUploads = () => {
    const payload = {
      filters: [
        { col: 'allow_file_upload', opr: 'upload_is_enabled', value: true },
      ],
    };
    SupersetClient.get({
      endpoint: `/api/v1/database/?q=${rison.encode(payload)}`,
    }).then(({ json }: Record<string, any>) => {
      // There might be some existing Gsheets and Clickhouse DBs
      // with allow_file_upload set as True which is not possible from now on
      const allowedDatabasesWithFileUpload =
        json?.result?.filter(
          (database: any) => database?.engine_information?.supports_file_upload,
        ) || [];
      setAllowUploads(allowedDatabasesWithFileUpload?.length >= 1);
    });
  };

  const existsNonExamplesDatabases = () => {
    const payload = {
      filters: [{ col: 'database_name', opr: 'neq', value: 'examples' }],
    };
    SupersetClient.get({
      endpoint: `/api/v1/database/?q=${rison.encode(payload)}`,
    }).then(({ json }: Record<string, any>) => {
      setNonExamplesDBConnected(json.count >= 1);
    });
  };

  useEffect(() => {
    if (canUploadData) {
      checkAllowUploads();
    }
  }, [canUploadData]);

  useEffect(() => {
    if (canDatabase || canDataset) {
      existsNonExamplesDatabases();
    }
  }, [canDatabase, canDataset]);

  const handleMenuSelection = (itemChose: any) => {
    if (itemChose.key === GlobalMenuDataOptions.DbConnection) {
      setShowDatabaseModal(true);
    } else if (itemChose.key === GlobalMenuDataOptions.GoogleSheets) {
      setShowDatabaseModal(true);
      setEngine('Google Sheets');
    } else if (itemChose.key === GlobalMenuDataOptions.CSVUpload) {
      setShowCSVUploadModal(true);
    } else if (itemChose.key === GlobalMenuDataOptions.ExcelUpload) {
      setShowExcelUploadModal(true);
    } else if (itemChose.key === GlobalMenuDataOptions.ColumnarUpload) {
      setShowColumnarUploadModal(true);
    }
  };

  const handleOnHideModal = () => {
    setEngine('');
    setShowDatabaseModal(false);
  };

  const tooltipText = t(
    "Enable 'Allow file uploads to database' in any database's settings",
  );

  const buildMenuItem = (item: MenuObjectChildProps): MenuItem => ({
    key: item.name || item.label,
    label: item.disable ? (
      <StyledMenuItem disabled>
        <Tooltip placement="top" title={tooltipText}>
          {item.label}
        </Tooltip>
      </StyledMenuItem>
    ) : item.url ? (
      <Typography.Link href={ensureAppRoot(item.url)}>
        {item.label}
      </Typography.Link>
    ) : (
      item.label
    ),
    disabled: item.disable,
  });

  const onMenuOpen = (openKeys: string[]) => {
    // We should query the API only if opening Data submenus
    // because the rest don't need this information. Not using
    // "Data" directly since we might change the label later on?
    if (
      openKeys.length > 1 &&
      !isEmpty(
        openKeys?.filter((key: string) =>
          key.includes(`sub2_${dropdownItems?.[0]?.label}`),
        ),
      )
    ) {
      if (canUploadData) checkAllowUploads();
      if (canDatabase || canDataset) existsNonExamplesDatabases();
    }
    return null;
  };
  const RightMenuExtension = extensionsRegistry.get('navbar.right');
  const RightMenuItemIconExtension = extensionsRegistry.get(
    'navbar.right-menu.item.icon',
  );

  const handleDatabaseAdd = () => setQuery({ databaseAdded: true });

  const handleLogout = () => {
    try {
      window.localStorage.removeItem('redux');
      window.sessionStorage.removeItem('login_attempted');
      // Saved dashboard filter selections can be business-sensitive, so they
      // must not stay behind for the next person using this browser. Startup
      // also clears them (see preamble.ts) for logouts that skip this handler.
      clearSavedDashboardFilters();
      // Purge the namespaced Cache API store so cached GET responses are not
      // retained on the device after the session ends. Best-effort: the
      // returned promise is not awaited since logout navigates away.
      if (typeof caches !== 'undefined') {
        caches.delete(CACHE_KEY).catch(() => {
          /* best-effort: ignore cache deletion failures */
        });
      }
    } catch (error) {
      console.warn('Failed to clear storage on logout:', error);
    }
  };

  // Use the theme menu hook
  const themeMenuItem = useThemeMenuItems({
    setThemeMode,
    themeMode,
    hasLocalOverride: hasDevOverride(),
    onClearLocalSettings: clearLocalOverrides,
    allowOSPreference: canDetectOSPreference(),
    allowModeSelection: canSetMode(),
  });

  const languageMenuItem = useLanguageMenuItems({
    locale: navbarRight.locale || 'en',
    languages: navbarRight.languages || {},
  });

  // Build main menu items
  const menuItems = useMemo(() => {
    // Build menu items for the new dropdown
    const buildNewDropdownItems = (): MenuItem[] => {
      const items: MenuItem[] = [];

      dropdownItems?.forEach(menu => {
        const canShowChild = menu.childs?.some(
          item => typeof item === 'object' && !!item.perm,
        );

        if (menu.childs) {
          if (canShowChild) {
            const childItems: MenuItem[] = [];
            menu.childs.forEach((item, idx) => {
              if (typeof item !== 'string' && item.name && item.perm) {
                if (idx === 3) {
                  childItems.push({ type: 'divider', key: `divider-${idx}` });
                }
                childItems.push(buildMenuItem(item));
              }
            });

            items.push({
              key: `sub2_${menu.label}`,
              label: menu.label,
              icon: menu.icon,
              children: childItems,
              popupOffset: NAVBAR_MENU_POPUP_OFFSET,
            });
          } else if (menu.url) {
            if (
              findPermission(menu.perm as string, menu.view as string, roles)
            ) {
              items.push({
                key: menu.label,
                label: isFrontendRoute(menu.url) ? (
                  <Link to={stripAppRoot(menu.url || '')}>{menu.label}</Link>
                ) : (
                  <Typography.Link href={ensureAppRoot(menu.url || '')}>
                    {menu.label}
                  </Typography.Link>
                ),
                icon: menu.icon,
              });
            }
          }
        } else if (
          findPermission(menu.perm as string, menu.view as string, roles)
        ) {
          items.push({
            key: menu.label,
            label: isFrontendRoute(menu.url) ? (
              <Link to={stripAppRoot(menu.url || '')}>{menu.label}</Link>
            ) : (
              <Typography.Link href={ensureAppRoot(menu.url || '')}>
                {menu.label}
              </Typography.Link>
            ),
            icon: menu.icon,
          });
        }
      });

      return items;
    };

    // Build settings menu items
    const buildSettingsMenuItems = (): MenuItem[] => {
      const items: MenuItem[] = [];

      settings?.forEach((section, index) => {
        const sectionItems: MenuItem[] = [];

        section.childs?.forEach(child => {
          if (typeof child !== 'string') {
            const menuItemDisplay = RightMenuItemIconExtension ? (
              <StyledMenuItemWithIcon>
                {child.label}
                <RightMenuItemIconExtension menuChild={child} />
              </StyledMenuItemWithIcon>
            ) : (
              child.label
            );

            sectionItems.push({
              // `name` where there is one, because an extension-contributed
              // entry carries a unique one and its label is the author's to
              // choose: a page labelled like a host entry would otherwise
              // give two children the same key.
              key: child.name ?? child.label,
              icon: asIcon(child.icon),
              // An item that runs a command has a handler and no address.
              // Without this branch it rendered as `href=""`, which reloads
              // the dropdown's own page and never runs the command. This
              // menu is built here and not by `Menu.tsx`'s `buildMenuItem`,
              // so the branch has to exist in both places.
              ...(child.onClick && !child.url
                ? { label: menuItemDisplay, onClick: child.onClick }
                : {
                    label: isFrontendRoute(child.url) ? (
                      <Link to={stripAppRoot(child.url || '')}>
                        {menuItemDisplay}
                      </Link>
                    ) : (
                      <Typography.Link
                        href={child.url || ''}
                        css={css`
                          display: flex;
                          align-items: center;
                          line-height: ${theme.sizeUnit * 10}px;
                        `}
                      >
                        {menuItemDisplay}
                      </Typography.Link>
                    ),
                  }),
            });
          }
        });

        items.push({
          type: 'group',
          label: section.label,
          // `name` where there is one, for the same reason as the children
          // above: the trailing group that holds contributed items naming no
          // section carries no label, so it needs a key of its own.
          key: section.name ?? section.label,
          children: sectionItems,
        });

        if (index < settings.length - 1) {
          items.push({ type: 'divider', key: `divider_${index}` });
        }
      });

      if (!navbarRight.user_is_anonymous) {
        items.push({ type: 'divider', key: 'user-divider' });

        const userItems: MenuItem[] = [];
        const hasArchiveEntry = settings?.some(section =>
          section.childs?.some(
            child =>
              typeof child !== 'string' && child.name === 'Recently Archived',
          ),
        );
        if (navbarRight.can_access_recently_archived && !hasArchiveEntry) {
          userItems.push({
            key: 'recently-archived',
            label: (
              <Typography.Link href={ensureAppRoot('/archived/')}>
                {t('Recently Archived')}
              </Typography.Link>
            ),
          });
        }
        if (navbarRight.user_info_url) {
          userItems.push({
            key: 'info',
            label: (
              <Typography.Link href={ensureAppRoot(navbarRight.user_info_url)}>
                {t('Info')}
              </Typography.Link>
            ),
          });
        }
        const showLogout =
          !isEmbedded() ||
          !isFeatureEnabled(FeatureFlag.DisableEmbeddedSupersetLogout);
        if (showLogout) {
          userItems.push({
            key: 'logout',
            label: (
              <Typography.Link href={navbarRight.user_logout_url}>
                {t('Logout')}
              </Typography.Link>
            ),
            onClick: handleLogout,
          });
        }

        items.push({
          type: 'group',
          label: t('User'),
          key: 'user-section',
          children: userItems,
        });
      }

      // Each of these puts at least one line in the group, so it is never
      // rendered empty. The watermark line needs no version details.
      if (
        navbarRight.show_watermark ||
        navbarRight.version_string ||
        navbarRight.version_sha
      ) {
        items.push({ type: 'divider', key: 'version-info-divider' });

        const aboutItem: ItemType = {
          type: 'group',
          label: t('About'),
          key: 'about-section',
          children: [
            {
              key: 'about-info',
              style: { height: 'auto', minHeight: 'auto' },
              label: (
                <div
                  css={(themeArg: SupersetTheme) => css`
                    font-size: ${themeArg.fontSizeSM}px;
                    color: ${themeArg.colorTextSecondary || themeArg.colorText};
                    white-space: pre-wrap;
                    padding: ${themeArg.sizeUnit}px ${themeArg.sizeUnit * 2}px;
                  `}
                >
                  {[
                    navbarRight.show_watermark &&
                      t('Powered by Apache Superset'),
                    navbarRight.version_string &&
                      `${t('Version')}: ${navbarRight.version_string}`,
                    navbarRight.version_sha &&
                      `${t('SHA')}: ${navbarRight.version_sha}`,
                    navbarRight.build_number &&
                      `${t('Build')}: ${navbarRight.build_number}`,
                  ]
                    .filter(Boolean)
                    .join('\n')}
                </div>
              ),
            },
          ],
        };
        items.push(aboutItem);
      }
      return items;
    };

    const items: MenuItem[] = [];

    if (RightMenuExtension) {
      items.push({
        key: 'extension',
        label: <RightMenuExtension />,
      });
    }

    if (!navbarRight.user_is_anonymous && showActionDropdown) {
      items.push({
        key: 'new-dropdown',
        label: <Icons.PlusOutlined data-test="new-dropdown-icon" />,
        className: 'submenu-with-caret',
        icon: <Icons.DownOutlined iconSize="xs" />,
        children: buildNewDropdownItems(),
        popupOffset: NAVBAR_MENU_POPUP_OFFSET,
      });
    }

    // Without a dark theme there is no mode to pick, but a user still holding
    // a local theme needs the menu to clear it.
    if (canSetMode() || hasDevOverride()) {
      items.push(themeMenuItem);
    }

    if (navbarRight.show_language_picker && languageMenuItem) {
      items.push(languageMenuItem);
    }

    items.push({
      key: 'settings',
      label: t('Settings'),
      icon: <Icons.DownOutlined iconSize="xs" />,
      children: buildSettingsMenuItems(),
      className: 'submenu-with-caret',
      popupOffset: NAVBAR_MENU_POPUP_OFFSET,
    });

    return items;
  }, [
    RightMenuExtension,
    navbarRight,
    showActionDropdown,
    canSetMode,
    hasDevOverride,
    theme.colorPrimary,
    themeMenuItem,
    languageMenuItem,
    dropdownItems,
    roles,
    settings,
    RightMenuItemIconExtension,
    buildMenuItem,
    handleLogout,
  ]);

  // Build mobile menu items - consumption only (no create/admin actions)
  const mobileMenuItems = useMemo(() => {
    const items: MenuItem[] = [];

    // Add Dashboards link at top (from main menu)
    // Match on the FAB-internal `name`, which is stable across locales
    // (`label` is translated and would break in non-English deployments)
    const dashboardsMenu = menu?.find(item => item.name === 'Dashboards');
    if (dashboardsMenu) {
      const dashboardUrl = dashboardsMenu.url || '/dashboard/list/';
      items.push({
        key: 'dashboards',
        label: isFrontendRoute(dashboardUrl) ? (
          <Link to={stripAppRoot(dashboardUrl)}>{t('Dashboards')}</Link>
        ) : (
          <Typography.Link href={ensureAppRoot(dashboardUrl)}>
            {t('Dashboards')}
          </Typography.Link>
        ),
        icon: <Icons.DashboardOutlined />,
      });
    }

    // Add theme menu (flatten children directly)
    menuItems.forEach(item => {
      if (!item || !('key' in item)) return;

      // Only include theme-sub-menu and language picker
      if (item.key === 'theme-sub-menu' || item.key === 'language-submenu') {
        items.push({ type: 'divider', key: `divider-before-${item.key}` });

        if ('children' in item && item.children) {
          // Theme menu already has a nested group, so just add its children directly
          item.children.forEach(child => {
            items.push(child);
          });
        } else {
          items.push(item);
        }
      }

      // Extract user-related items from settings
      if (item.key === 'settings' && 'children' in item && item.children) {
        item.children.forEach(child => {
          if (!child || !('key' in child)) return;

          // Only include user-section and about-section
          if (child.key === 'user-section' || child.key === 'about-section') {
            items.push({ type: 'divider', key: `divider-before-${child.key}` });
            items.push(child);
          }
        });
      }
    });

    return items;
  }, [menu, menuItems, isFrontendRoute]);

  return (
    <StyledDiv align={align}>
      <ViewListExtension viewId={ViewLocations.navbar.right} />
      {(canDatabase || canWriteLayer) && (
        <DatabaseModal
          kind="connection"
          canConnectDatabase={canConnectDatabase}
          canConnectSemanticLayer={canWriteLayer}
          onHide={handleOnHideModal}
          show={showDatabaseModal}
          dbEngine={engine}
          onDatabaseAdd={handleDatabaseAdd}
          onSemanticLayerChange={handleDatabaseAdd}
        />
      )}
      {canUploadCSV && (
        <UploadDataModal
          onHide={() => setShowCSVUploadModal(false)}
          show={showCSVUploadModal}
          allowedExtensions={CSV_EXTENSIONS}
          type="csv"
        />
      )}
      {canUploadExcel && (
        <UploadDataModal
          onHide={() => setShowExcelUploadModal(false)}
          show={showExcelUploadModal}
          allowedExtensions={EXCEL_EXTENSIONS}
          type="excel"
        />
      )}
      {canUploadColumnar && (
        <UploadDataModal
          onHide={() => setShowColumnarUploadModal(false)}
          show={showColumnarUploadModal}
          allowedExtensions={COLUMNAR_EXTENSIONS}
          type="columnar"
        />
      )}
      {environmentTag?.text &&
        (() => {
          // Map color values to Ant Design semantic colors
          const validAntDesignColors = [
            'error',
            'warning',
            'success',
            'processing',
            'default',
          ];

          const tagColor = validAntDesignColors.includes(environmentTag.color)
            ? environmentTag.color
            : 'default';

          return (
            <Tag
              color={tagColor}
              css={css`
                border-radius: ${theme.sizeUnit * 125}px;
              `}
            >
              {environmentTag.text}
            </Tag>
          );
        })()}
      {/* Mobile: hamburger menu with drawer */}
      {isMobile && (
        <>
          <Button
            buttonStyle="link"
            onClick={() => setMobileMenuOpen(true)}
            aria-label={t('Menu')}
          >
            <Icons.MenuOutlined iconSize="l" />
          </Button>
          <Drawer
            title={null}
            placement="right"
            onClose={() => setMobileMenuOpen(false)}
            open={mobileMenuOpen}
            width={280}
            styles={{
              header: { display: 'none' },
              body: { padding: 0 },
            }}
          >
            <Menu
              mode="inline"
              selectable={false}
              onOpenChange={onMenuOpen}
              onClick={info => {
                handleMenuSelection(info);
                // The reused desktop items navigate via anchors that only
                // span their label text, but the drawer's tap target is the
                // full menu row — navigate explicitly so row taps work.
                if (info.key === 'info' && navbarRight.user_info_url) {
                  navigateTo(navbarRight.user_info_url);
                  return;
                }
                if (info.key === 'logout' && navbarRight.user_logout_url) {
                  navigateTo(navbarRight.user_logout_url);
                  return;
                }
                setMobileMenuOpen(false);
              }}
              items={mobileMenuItems}
              css={css`
                border-inline-end: none !important;
              `}
            />
          </Drawer>
        </>
      )}
      {/* Desktop: horizontal menu */}
      {!isMobile && (
        <Menu
          css={css`
            display: flex;
            flex-direction: row;
            align-items: center;
            height: 100%;
            border-bottom: none !important;

            /* Remove the underline from menu items */
            .ant-menu-item:after,
            .ant-menu-submenu:after {
              content: none !important;
            }

            .submenu-with-caret {
              height: 100%;
              padding: 0;
              .ant-menu-submenu-title {
                align-items: center;
                display: flex;
                gap: ${theme.sizeUnit * 2}px;
                flex-direction: row-reverse;
                height: 100%;
              }
              [data-icon='down'] {
                color: ${theme.colorIcon};
                /* sizeXS (an antd token, always computed) rather than
                   fontSizeXS (a Superset custom token seeded only via
                   THEME_DEFAULT in config.py) so this stays small in
                   contexts that construct a theme without that seed, e.g.
                   Storybook and Jest. Both resolve to the same 8px in the
                   app's default theme. */
                font-size: ${theme.sizeXS}px;
              }
              &.ant-menu-submenu::after {
                inset-inline: ${theme.sizeUnit}px;
              }
              &.ant-menu-submenu:hover,
              &.ant-menu-submenu-active {
                .ant-menu-title-content {
                  color: ${theme.colorPrimary};
                }
              }
            }
          `}
          selectable={false}
          mode="horizontal"
          onClick={handleMenuSelection}
          onOpenChange={onMenuOpen}
          disabledOverflow
          items={menuItems}
        />
      )}
      {navbarRight.documentation_url && (
        <>
          <StyledAnchor
            href={navbarRight.documentation_url}
            target="_blank"
            rel="noreferrer"
            title={navbarRight.documentation_text || t('Documentation')}
            aria-label={navbarRight.documentation_text || t('Documentation')}
          >
            {navbarRight.documentation_icon ? (
              <Icons.BookOutlined />
            ) : (
              <Icons.QuestionCircleOutlined />
            )}
          </StyledAnchor>
          <span>&nbsp;</span>
        </>
      )}
      {navbarRight.bug_report_url && (
        <>
          <StyledAnchor
            href={navbarRight.bug_report_url}
            target="_blank"
            rel="noreferrer"
            title={navbarRight.bug_report_text || t('Report a bug')}
            aria-label={navbarRight.bug_report_text || t('Report a bug')}
          >
            {navbarRight.bug_report_icon ? (
              <i className={navbarRight.bug_report_icon} />
            ) : (
              <Icons.BugOutlined />
            )}
          </StyledAnchor>
          <span>&nbsp;</span>
        </>
      )}
      {navbarRight.user_is_anonymous && (
        <StyledAnchor href={navbarRight.user_login_url}>
          <Icons.LoginOutlined /> {t('Sign in')}
        </StyledAnchor>
      )}
      <TelemetryPixel
        // Version details may be blank (the version string for signed-out
        // users, build details for non-admins); fall back to the component's
        // "unknown" defaults instead of emitting empty values in the Scarf
        // pixel URL.
        version={navbarRight.version_string || undefined}
        sha={navbarRight.version_sha || undefined}
        build={navbarRight.build_number || undefined}
        enabled={SCARF_ANALYTICS !== false}
      />
    </StyledDiv>
  );
};

const RightMenuWithQueryWrapper: FC<RightMenuProps> = props => {
  const [, setQuery] = useQueryParams({
    databaseAdded: BooleanParam,
    datasetAdded: BooleanParam,
  });

  return <RightMenu setQuery={setQuery} {...props} />;
};

// Query param manipulation requires that, during the setup, the
// QueryParamProvider is present and configured.
// Superset still has multiple entry points, and not all of them have
// the same setup, and critically, not all of them have the QueryParamProvider.
// This wrapper ensures the RightMenu renders regardless of the provider being present.
// Note: Error boundaries require class components in React - there is no hooks equivalent
// for getDerivedStateFromError and componentDidCatch.
interface RightMenuErrorWrapperState {
  hasError: boolean;
}

// eslint-disable-next-line react-prefer-function-component/react-prefer-function-component -- componentDidCatch requires class component
class RightMenuErrorWrapper extends Component<
  RightMenuProps & { children?: ReactNode },
  RightMenuErrorWrapperState
> {
  constructor(props: RightMenuProps & { children?: ReactNode }) {
    super(props);
    this.state = { hasError: false };
  }

  static getDerivedStateFromError(): RightMenuErrorWrapperState {
    return { hasError: true };
  }

  componentDidCatch(error: Error, errorInfo: ErrorInfo): void {
    console.error('RightMenu error caught:', error, errorInfo);
  }

  noop = () => {};

  render() {
    const { children, ...rightMenuProps } = this.props;
    if (this.state.hasError) {
      return <RightMenu setQuery={this.noop} {...rightMenuProps} />;
    }

    return children;
  }
}

const RightMenuWrapper: FC<RightMenuProps> = props => (
  <RightMenuErrorWrapper {...props}>
    <RightMenuWithQueryWrapper {...props} />
  </RightMenuErrorWrapper>
);

export default RightMenuWrapper;

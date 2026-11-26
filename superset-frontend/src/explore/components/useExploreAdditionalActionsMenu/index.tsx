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
import React, {
  ReactElement,
  useCallback,
  useDeferredValue,
  useMemo,
  useState,
  Dispatch,
  SetStateAction,
} from 'react';
import { useDispatch, useSelector } from 'react-redux';
import type { AppDispatch } from 'src/views/store';
import {
  isFeatureEnabled,
  FeatureFlag,
  VizType,
  JsonObject,
  LatestQueryFormData,
  QueryFormData,
  DatasourceType,
  Behavior,
  getChartMetadataRegistry,
  stringifyWithBigInt,
} from '@superset-ui/core';
import { css, styled, useTheme } from '@apache-superset/core/theme';
import { t } from '@apache-superset/core/translation';
import { isTreeQueryMode } from '@superset-ui/plugin-chart-ag-grid-table';
import {
  Icons,
  ModalTrigger,
  Button,
  Input,
} from '@superset-ui/core/components';
import { Menu, MenuProps } from '@superset-ui/core/components/Menu';
import { useToasts } from 'src/components/MessageToasts/withToasts';
import { exportChart, getChartKey } from 'src/explore/exploreUtils';
import downloadAsImage from 'src/utils/downloadAsImage';
import downloadAsPdf from 'src/utils/downloadAsPdf';
import isImageOnlyExportViz from 'src/utils/isImageOnlyExportViz';
import { getChartPermalink } from 'src/utils/urlUtils';
import copyTextToClipboard from 'src/utils/copy';
import { useHeaderReportMenuItems } from 'src/features/reports/ReportModal/HeaderReportDropdown';
import { MenuItemTooltip } from 'src/components/Chart/DisabledMenuItemTooltip';
import { logEvent } from 'src/logger/actions';
import {
  isDownloadReasonRequired,
  requestDownloadReason,
} from 'src/utils/downloadReason';
import { openVersionHistoryPanel } from 'src/features/versionHistory/reducer';
import { UserWithPermissionsAndRoles } from 'src/types/bootstrapTypes';
import { findPermission } from 'src/utils/findPermission';
import { canOverwriteSlice } from 'src/explore/exploreUtils/canOverwriteSlice';
import {
  LOG_ACTIONS_CHART_DOWNLOAD_AS_IMAGE,
  LOG_ACTIONS_CHART_DOWNLOAD_AS_PNG,
  LOG_ACTIONS_CHART_DOWNLOAD_AS_PDF,
  LOG_ACTIONS_CHART_DOWNLOAD_AS_JSON,
  LOG_ACTIONS_CHART_DOWNLOAD_AS_CSV,
  LOG_ACTIONS_CHART_DOWNLOAD_AS_CSV_PIVOTED,
  LOG_ACTIONS_CHART_DOWNLOAD_AS_XLS,
} from 'src/logger/LogUtils';
import exportPivotExcel from 'src/utils/downloadAsPivotExcel';
import { StreamingProgress } from 'src/components/StreamingExportModal';
import { Slice } from 'src/types/Chart';
import { ChartState, ExplorePageInitialData } from 'src/explore/types';
import { ReportObject } from 'src/features/reports/types';
import ViewQueryModal from '../controls/ViewQueryModal';
import EmbedCodeContent from '../EmbedCodeContent';
import { useDashboardsMenuItems } from './DashboardsSubMenu';
import { useExploreDataExport } from './useExploreDataExport';

export const SEARCH_THRESHOLD = 10;

// Hoisted out of the `return` in escapeCsvValue below rather than inlined:
// the pybabel JavaScript lexer that builds superset/translations/messages.pot
// reads a `/` following a `return` as division, so an inline regex literal
// containing a double quote opens a phantom string that swallows the rest of
// the file — silently dropping every translatable string in this module from
// the extraction template. See scripts/translations/check_pot_drift.py.
const CSV_NEEDS_QUOTING = /[",\r\n]/;

/**
 * Escape a single CSV cell value.
 *
 * Mirrors the server-side chokepoint (superset/utils/csv.py escape_value):
 * values starting with a spreadsheet formula prefix (=, +, -, @, |, %, or a
 * leading tab/carriage return, optionally behind leading whitespace) are
 * neutralized with a leading single quote so exported cells cannot execute
 * as formulas when opened in Excel/LibreOffice/Google Sheets. Plain negative
 * numbers are left untouched. RFC-4180 quoting is applied afterwards.
 */
export const escapeCsvValue = (v: unknown): string => {
  if (v === null || v === undefined) return '';
  let s = String(v);
  if (s.length > 0) {
    const stripped = s.replace(/^\s+/, '');
    const startsLikeFormula =
      s[0] === '\t' ||
      s[0] === '\r' ||
      (stripped.length > 0 && '-@+|=%'.includes(stripped[0]));
    const isNegativeNumber = s.length > 1 && /^-[0-9.]+$/.test(s);
    if (startsLikeFormula && !isNegativeNumber) {
      // Escape pipe to be extra safe (DDE payloads), then prefix with a
      // single quote to prevent formula evaluation. Existing backslashes
      // must be escaped first so the resulting `\|`/`\\` sequences are
      // unambiguous to a downstream unescaper.
      s = `'${s.replace(/\\/g, '\\\\').replace(/\|/g, '\\|')}`;
    }
  }
  return CSV_NEEDS_QUOTING.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
};

const MENU_KEYS = {
  EDIT_PROPERTIES: 'edit_properties',
  DASHBOARDS_ADDED_TO: 'dashboards_added_to',
  DOWNLOAD_SUBMENU: 'download_submenu',
  DATA_EXPORT_OPTIONS: 'data_export_options',
  EXPORT_ALL_DATA_GROUP: 'export_all_data_group',
  EXPORT_CURRENT_VIEW_GROUP: 'export_current_view_group',
  EXPORT_TO_CSV_PIVOTED: 'export_to_csv_pivoted',
  EXPORT_TO_PIVOT_XLSX: 'export_to_pivot_xlsx',
  EXPORT_TO_CSV: 'export_to_csv',
  EXPORT_TO_JSON: 'export_to_json',
  EXPORT_TO_XLSX: 'export_to_xlsx',
  EXPORT_FULL_DATA: 'export_full_data',
  EXPORT_FULL_DATA_XLSX: 'export_full_data_xlsx',
  EXPORT_ALL_SCREENSHOT: 'export_all_screenshot',
  EXPORT_ALL_PNG_TRANSPARENT: 'export_all_png_transparent',
  EXPORT_ALL_PNG_SOLID: 'export_all_png_solid',
  EXPORT_ALL_PDF: 'export_all_pdf',
  EXPORT_CURRENT_TO_CSV: 'export_current_to_csv',
  EXPORT_CURRENT_TO_JSON: 'export_current_to_json',
  EXPORT_CURRENT_SCREENSHOT: 'export_current_screenshot',
  EXPORT_CURRENT_PNG_TRANSPARENT: 'export_current_png_transparent',
  EXPORT_CURRENT_PNG_SOLID: 'export_current_png_solid',
  EXPORT_CURRENT_PDF: 'export_current_pdf',
  EXPORT_CURRENT_XLSX: 'export_current_xlsx',
  SHARE_SUBMENU: 'share_submenu',
  COPY_PERMALINK: 'copy_permalink',
  EMBED_CODE: 'embed_code',
  SHARE_BY_EMAIL: 'share_by_email',
  REPORT_SUBMENU: 'report_submenu',
  SET_UP_REPORT: 'set_up_report',
  SET_REPORT_ACTIVE: 'set_report_active',
  EDIT_REPORT: 'edit_report',
  DELETE_REPORT: 'delete_report',
  VIEW_QUERY: 'view_query',
  RUN_IN_SQL_LAB: 'run_in_sql_lab',
  VERSION_HISTORY: 'version_history',
};

const VIZ_TYPES_PIVOTABLE = [VizType.PivotTable];

// Data and PDF exports, dropped from the menu of image-only charts (see isImageOnlyExportViz).
const DATA_AND_PDF_EXPORT_KEYS: string[] = [
  MENU_KEYS.EXPORT_TO_CSV,
  MENU_KEYS.EXPORT_TO_CSV_PIVOTED,
  MENU_KEYS.EXPORT_TO_JSON,
  MENU_KEYS.EXPORT_TO_XLSX,
  MENU_KEYS.EXPORT_FULL_DATA,
  MENU_KEYS.EXPORT_FULL_DATA_XLSX,
  MENU_KEYS.EXPORT_ALL_PDF,
  MENU_KEYS.EXPORT_CURRENT_TO_CSV,
  MENU_KEYS.EXPORT_CURRENT_TO_JSON,
  MENU_KEYS.EXPORT_CURRENT_XLSX,
  MENU_KEYS.EXPORT_CURRENT_PDF,
];

const CHART_EXPORT_SELECTOR = '.panel-body .chart-container';

export function getExportScreenshotMenuItems({
  chartSelector,
  sliceName,
  chartId,
  theme,
  setIsDropdownVisible,
  dispatch,
  submenuKey,
  transparentKey,
  solidKey,
  pdfKey,
  addWarningToast,
}: {
  chartSelector: string;
  sliceName: string;
  chartId?: number;
  theme: ReturnType<typeof useTheme>;
  setIsDropdownVisible: (visible: boolean) => void;
  dispatch: Dispatch<any>;
  submenuKey: string;
  transparentKey: string;
  solidKey: string;
  pdfKey: string;
  addWarningToast?: (message: string) => void;
}) {
  return [
    {
      type: 'submenu' as const,
      key: submenuKey,
      label: t('Export screenshot (png)'),
      icon: <Icons.FileImageOutlined />,
      children: [
        {
          key: transparentKey,
          label: t('Transparent background'),
          onClick: (e: {
            domEvent: React.MouseEvent | React.KeyboardEvent;
          }) => {
            downloadAsImage(
              chartSelector,
              sliceName,
              true,
              theme,
              { format: 'png', backgroundType: 'transparent' },
              addWarningToast,
            )(e.domEvent);
            setIsDropdownVisible(false);
            dispatch(
              logEvent(LOG_ACTIONS_CHART_DOWNLOAD_AS_PNG, {
                chartId,
                chartName: sliceName,
                backgroundType: 'transparent',
              }),
            );
          },
        },
        {
          key: solidKey,
          label: t('Solid background'),
          onClick: (e: {
            domEvent: React.MouseEvent | React.KeyboardEvent;
          }) => {
            downloadAsImage(
              chartSelector,
              sliceName,
              true,
              theme,
              { format: 'png', backgroundType: 'solid' },
              addWarningToast,
            )(e.domEvent);
            setIsDropdownVisible(false);
            dispatch(
              logEvent(LOG_ACTIONS_CHART_DOWNLOAD_AS_PNG, {
                chartId,
                chartName: sliceName,
                backgroundType: 'solid',
              }),
            );
          },
        },
      ],
    },
    {
      key: pdfKey,
      label: t('Export as PDF'),
      icon: <Icons.FileOutlined />,
      onClick: (e: { domEvent: React.MouseEvent | React.KeyboardEvent }) => {
        downloadAsPdf(
          chartSelector,
          sliceName,
          true,
          addWarningToast,
        )(e.domEvent);
        setIsDropdownVisible(false);
        dispatch(
          logEvent(LOG_ACTIONS_CHART_DOWNLOAD_AS_PDF, {
            chartId,
            chartName: sliceName,
          }),
        );
      },
    },
  ];
}

export const MenuItemWithCheckboxContainer = styled.div`
  ${({ theme }) => css`
    display: flex;
    align-items: center;

    & svg {
      width: ${theme.sizeUnit * 3}px;
      height: ${theme.sizeUnit * 3}px;
    }

    & span[role='checkbox'] {
      display: inline-flex;
      margin-right: ${theme.sizeUnit}px;
    }
  `}
`;

export const MenuTrigger = styled(Button)`
  ${({ theme }) => css`
    width: ${theme.sizeUnit * 8}px;
    height: ${theme.sizeUnit * 8}px;
    padding: 0;
    border: 1px solid ${theme.colorPrimary};

    &.ant-btn > span.anticon {
      line-height: 0;
      transition: inherit;
    }

    &:hover:not(:focus) > span.anticon {
      color: ${theme.colorPrimary};
    }
  `}
`;

interface ClientViewColumn {
  key: string;
  label?: string;
}

interface ClientViewRow {
  [key: string]: unknown;
}

interface OwnStateWithClientView extends JsonObject {
  clientView?: {
    rows?: ClientViewRow[];
    columns?: ClientViewColumn[];
  };
}

export interface StreamingExportState {
  isVisible: boolean;
  progress: StreamingProgress;
  onCancel: () => void;
  onRetry: () => void;
  onDownload: () => void;
}

interface ExploreSlice {
  slice?: Slice | null;
  form_data?: Partial<QueryFormData>;
}

interface ExploreState {
  charts?: Record<number, ChartState>;
  explore?: ExploreSlice & {
    chartStates?: Record<number, JsonObject>;
    can_export_image?: boolean;
    can_overwrite?: boolean;
    can_add?: boolean;
  };
  common?: {
    conf?: {
      CSV_STREAMING_ROW_THRESHOLD?: number;
    };
  };
  user?: UserWithPermissionsAndRoles;
}

export type UseExploreAdditionalActionsMenuReturn = [
  ReactElement,
  boolean,
  Dispatch<SetStateAction<boolean>>,
  StreamingExportState,
];

export const useExploreAdditionalActionsMenu = (
  latestQueryFormData: LatestQueryFormData,
  canDownloadCSV: boolean,
  slice: Slice | null | undefined,
  onOpenInEditor: (
    formData: LatestQueryFormData,
    openNewWindow?: boolean,
  ) => void,
  onOpenPropertiesModal: () => void,
  ownState: OwnStateWithClientView | undefined,
  dashboards:
    | NonNullable<ExplorePageInitialData['metadata']>['dashboards']
    | undefined,
  showReportModal: () => void,
  setCurrentReportDeleting: Dispatch<SetStateAction<ReportObject | null>>,
  ...rest: MenuProps[]
): UseExploreAdditionalActionsMenuReturn => {
  const theme = useTheme();
  const { addDangerToast, addSuccessToast, addWarningToast } = useToasts();
  const dispatch = useDispatch<AppDispatch>();
  const [isDropdownVisible, setIsDropdownVisible] = useState(false);
  const [dashboardSearchTerm, setDashboardSearchTerm] = useState('');
  const deferredDashboardSearchTerm = useDeferredValue(dashboardSearchTerm);
  // `chart.id` is the key Explore renders the chart under
  // (`#chart-id-<key>`), which also covers unsaved charts with no slice.
  const chart = useSelector<ExploreState, ChartState | undefined>(state =>
    state.explore ? state.charts?.[getChartKey(state.explore)] : undefined,
  );
  const exploreChartState = useSelector<ExploreState, JsonObject | undefined>(
    state => {
      const chartKey = state.explore ? getChartKey(state.explore) : undefined;
      return chartKey != null
        ? state.explore?.chartStates?.[chartKey]
        : undefined;
    },
  );
  const canExportImage = useSelector<ExploreState, boolean>(
    state => state.explore?.can_export_image ?? false,
  );
  const canOverwrite = useSelector<ExploreState, boolean>(
    state => state.explore?.can_overwrite ?? false,
  );
  // Mirrors the `can_write` permission on the `Chart` view, the same
  // permission `ChartRestApi.put` (and `restore_version`) require. An editor
  // who satisfies `canOverwriteSlice` but lacks it would still be turned away
  // by the API, so the properties editor stays hidden for them too.
  const canWriteChart = useSelector<ExploreState, boolean>(
    state => state.explore?.can_add ?? false,
  );
  const user = useSelector<
    ExploreState,
    UserWithPermissionsAndRoles | undefined
  >(state => state.user);
  // `can_overwrite` alone hides version history (and edit-properties) on any
  // chart without explicit editors — every seeded chart — even from admins.
  // Same predicate SaveModal uses, so a user who can save a chart can also
  // see its history and edit its properties.
  const canModifySlice = useMemo(
    () => canOverwriteSlice({ slice, user, canOverwrite }),
    [slice, user, canOverwrite],
  );
  // `canModifySlice` alone governs version history, whose own read-only
  // listing needs no write permission (only its restore action does, and
  // that's gated server-side). Editing properties, however, always PUTs the
  // chart, so it additionally needs the write permission above.
  const canEditProperties = canModifySlice && canWriteChart;
  // The generated SQL is returned only to roles with "can view query on
  // Dashboard". Without it "View query" would open an empty modal and "Run in
  // SQL Lab" would find no SQL to open, so both entries are left out.
  const canViewQuery = findPermission(
    'can_view_query',
    'Dashboard',
    user?.roles,
  );

  const dataExportDisabled = !canDownloadCSV;
  const imageExportDisabled = !canExportImage;

  const dataExportLabel = (text: string) =>
    dataExportDisabled ? (
      <span>
        {text}
        <MenuItemTooltip
          title={t("You don't have permission to export data")}
        />
      </span>
    ) : (
      text
    );

  const imageExportLabel = (text: string) =>
    imageExportDisabled ? (
      <span>
        {text}
        <MenuItemTooltip
          title={t("You don't have permission to export images")}
        />
      </span>
    ) : (
      text
    );

  // Streaming export state and handlers
  const {
    exportCSV,
    exportCSVPivoted,
    exportJson,
    exportExcel,
    exportFullData,
    isFullDataExportAvailable,
    isExportingFullData,
    handleExportError,
    streamingExportState,
  } = useExploreDataExport({
    latestQueryFormData,
    canDownloadCSV,
    slice,
    ownState,
  });

  // Use the updated report menu items hook
  const reportMenuItem = useHeaderReportMenuItems({
    chart,
    showReportModal,
    setCurrentReportDeleting,
  });

  const { datasource } = latestQueryFormData;

  // Get dashboard menu items using the hook
  const dashboardMenuItems = useDashboardsMenuItems({
    chartId: slice?.slice_id,
    dashboards,
    searchTerm: deferredDashboardSearchTerm,
  });

  const showDashboardSearch = (dashboards?.length ?? 0) > SEARCH_THRESHOLD;
  const vizType = latestQueryFormData?.viz_type;
  const imageOnlyExport = isImageOnlyExportViz(vizType);
  const meta = vizType ? getChartMetadataRegistry().get(vizType) : undefined;

  // Detect if the chart plugin exposes the export-current-view behavior
  const hasExportCurrentView =
    !isTreeQueryMode(latestQueryFormData) &&
    !!meta?.behaviors?.includes('EXPORT_CURRENT_VIEW' as Behavior);

  const permalinkChartState = (exploreChartState as { state?: JsonObject })
    ?.state;

  const shareByEmail = useCallback(async () => {
    try {
      const subject = t('Superset Chart');
      if (!latestQueryFormData?.datasource) {
        throw new Error('No datasource available');
      }
      const result = await getChartPermalink(
        latestQueryFormData as Pick<QueryFormData, 'datasource'>,
        undefined,
        permalinkChartState,
      );
      if (!result?.url) {
        throw new Error('Failed to generate permalink');
      }
      const body = encodeURIComponent(
        t('%s%s', 'Check out this chart: ', result.url),
      );
      window.location.href = `mailto:?Subject=${subject}%20&Body=${body}`;
    } catch (error) {
      addDangerToast(t('Sorry, something went wrong. Try again later.'));
    }
  }, [addDangerToast, latestQueryFormData, permalinkChartState]);

  const copyLink = useCallback(async () => {
    try {
      if (!latestQueryFormData?.datasource) {
        throw new Error('No datasource available');
      }
      await copyTextToClipboard(async () => {
        const result = await getChartPermalink(
          latestQueryFormData as Pick<QueryFormData, 'datasource'>,
          undefined,
          permalinkChartState,
        );
        if (!result?.url) {
          throw new Error('Failed to generate permalink');
        }
        return result.url;
      });
      addSuccessToast(t('Copied to clipboard!'));
    } catch (error) {
      addDangerToast(t('Sorry, something went wrong. Try again later.'));
    }
  }, [
    addDangerToast,
    addSuccessToast,
    latestQueryFormData,
    permalinkChartState,
  ]);

  // Minimal client-side CSV builder used for "Current View" when pagination is disabled.
  // `rows` may legitimately be empty (a filter that matches nothing) -- only
  // `columns` is required to produce a valid header-only export.
  const downloadClientCSV = (
    rows: ClientViewRow[],
    columns: ClientViewColumn[],
    filename: string,
  ) => {
    if (!columns?.length) return;
    const header = columns
      .map(c => escapeCsvValue(c.label ?? c.key ?? ''))
      .join(',');
    const body = rows
      .map(r => columns.map(c => escapeCsvValue(r[c.key])).join(','))
      .join('\n');
    const csv = `${header}\n${body}`;
    const blob = new Blob([csv], { type: 'text/csv;charset=utf-8;' });
    const link = document.createElement('a');
    link.href = URL.createObjectURL(blob);
    link.download = `${filename || 'current_view'}.csv`;
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(link.href);
  };

  // Robust client-side JSON for "Current View". `rows` may legitimately be
  // empty (a filter that matches nothing) -- only `columns` is required to
  // produce a valid header-only export.
  const downloadClientJSON = (
    rows: ClientViewRow[],
    columns: ClientViewColumn[],
    filename: string,
  ) => {
    if (!columns?.length) return;

    const norm = (v: unknown): unknown => {
      if (v instanceof Date) return v.toISOString();
      if (v && typeof v === 'object' && 'input' in v && 'formatter' in v) {
        const typedV = v as {
          input?: unknown;
          value?: unknown;
          toString?: () => string;
        };
        const dv = typedV.input ?? typedV.value ?? typedV.toString?.() ?? '';
        return dv instanceof Date ? dv.toISOString() : dv;
      }
      return v;
    };

    const data = rows.map(r => {
      const out: Record<string, unknown> = {};
      columns.forEach(c => {
        out[c.key] = norm(r[c.key]);
      });
      return out;
    });

    const meta = {
      columns: columns.map(c => ({
        key: c.key,
        label: c.label ?? c.key,
      })),
      count: rows.length,
    };

    const payload = { meta, data };
    // Rows can hold BigInt values (json-bigint) for large integer columns.
    const blob = new Blob([stringifyWithBigInt(payload, 2)], {
      type: 'application/json;charset=utf-8;',
    });
    const link = document.createElement('a');
    link.href = URL.createObjectURL(blob);
    link.download = `${filename || 'current_view'}.json`;
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(link.href);
  };

  // Client-side XLSX for "Current View" (uses 'xlsx' already in deps).
  // `rows` may legitimately be empty (a filter that matches nothing) -- only
  // `columns` is required to produce a valid header-only export.
  const downloadClientXLSX = async (
    rows: ClientViewRow[],
    columns: ClientViewColumn[],
    filename: string,
  ) => {
    if (!columns?.length) return;
    try {
      const XLSX = (await import(/* webpackChunkName: "xlsx" */ 'xlsx'))
        .default;

      // Build a flat array of objects keyed by backend column key
      const data = rows.map(r => {
        const o: Record<string, unknown> = {};
        columns.forEach(c => {
          const v = r[c.key];
          if (v && typeof v === 'object' && 'input' in v && 'formatter' in v) {
            const typedV = v as { input?: unknown; value?: unknown };
            o[c.label ?? c.key] =
              typedV.input instanceof Date
                ? typedV.input.toISOString()
                : (typedV.input ?? typedV.value ?? '');
          } else if (v instanceof Date) {
            o[c.label ?? c.key] = v.toISOString();
          } else {
            o[c.label ?? c.key] = v;
          }
        });
        return o;
      });

      // json_to_sheet infers headers from the first data object's keys, so
      // with zero rows it would emit a completely blank sheet -- pass the
      // column labels explicitly so an empty filtered view still exports a
      // header-only sheet instead of nothing.
      const headers = columns.map(c => c.label ?? c.key);
      const ws = XLSX.utils.json_to_sheet(data, {
        header: headers,
        skipHeader: false,
      });
      const wb = XLSX.utils.book_new();
      XLSX.utils.book_append_sheet(wb, ws, 'Current View');

      // Autosize columns (roughly) by header length
      const colWidths = headers.map(h => ({
        wch: Math.max(10, String(h).length + 2),
      }));
      ws['!cols'] = colWidths;

      XLSX.writeFile(wb, `${filename || 'current_view'}.xlsx`);
    } catch {
      // If xlsx isn't available for some reason, fall back to CSV
      downloadClientCSV(rows, columns, filename || 'current_view');
      addDangerToast?.(
        t('Falling back to CSV; Excel export library not available.'),
      );
    }
  };

  /**
   * Reason for client-side exports: '' when the flag is off, undefined when
   * the user cancels (the caller aborts), otherwise the reason to log.
   */
  const requestClientDownloadReason = async (): Promise<string | undefined> => {
    if (!isDownloadReasonRequired()) return '';
    const reason = await requestDownloadReason();
    return reason === null ? undefined : reason;
  };

  const menu = useMemo(() => {
    const menuItems = [];

    // Edit chart properties
    if (slice && canEditProperties) {
      menuItems.push({
        key: MENU_KEYS.EDIT_PROPERTIES,
        label: t('Edit chart properties'),
        onClick: () => {
          onOpenPropertiesModal();
          setIsDropdownVisible(false);
        },
      });
    }

    // On dashboards submenu
    const dashboardsChildren = [];

    // Add search input if needed
    if (showDashboardSearch) {
      dashboardsChildren.push({
        key: 'dashboard-search',
        label: (
          <Input
            allowClear
            placeholder={t('Search')}
            prefix={<Icons.SearchOutlined iconSize="l" />}
            css={css`
              width: 220px;
              margin: ${theme.sizeUnit * 2}px ${theme.sizeUnit * 3}px;
            `}
            value={dashboardSearchTerm}
            onChange={e => setDashboardSearchTerm(e.currentTarget.value)}
            onClick={e => e.stopPropagation()}
          />
        ),
        disabled: true, // Prevent clicks on the search input from closing menu
      });
    }

    // Add dashboard items
    dashboardMenuItems.forEach(item => {
      dashboardsChildren.push(item);
    });

    menuItems.push({
      key: MENU_KEYS.DASHBOARDS_ADDED_TO,
      type: 'submenu' as const,
      label: t('On dashboards'),
      children: dashboardsChildren,
      popupStyle: {
        maxHeight: '300px',
        overflow: 'auto',
      },
    });

    // Divider
    menuItems.push({ type: 'divider' as const });

    // Download submenu
    const allDataChildren = [];

    if (
      latestQueryFormData.viz_type &&
      VIZ_TYPES_PIVOTABLE.includes(latestQueryFormData.viz_type as VizType)
    ) {
      allDataChildren.push(
        {
          key: MENU_KEYS.EXPORT_TO_CSV,
          label: dataExportLabel(t('Export to original .CSV')),
          icon: <Icons.FileOutlined />,
          disabled: !canDownloadCSV,
          onClick: () => {
            exportCSV();
            setIsDropdownVisible(false);
            dispatch(
              logEvent(LOG_ACTIONS_CHART_DOWNLOAD_AS_CSV, {
                chartId: slice?.slice_id,
                chartName: slice?.slice_name,
              }),
            );
          },
        },
        {
          key: MENU_KEYS.EXPORT_TO_CSV_PIVOTED,
          label: dataExportLabel(t('Export to pivoted .CSV')),
          icon: <Icons.FileOutlined />,
          disabled: !canDownloadCSV,
          onClick: () => {
            exportCSVPivoted();
            setIsDropdownVisible(false);
            dispatch(
              logEvent(LOG_ACTIONS_CHART_DOWNLOAD_AS_CSV_PIVOTED, {
                chartId: slice?.slice_id,
                chartName: slice?.slice_name,
              }),
            );
          },
        },
        {
          key: MENU_KEYS.EXPORT_TO_PIVOT_XLSX,
          label: dataExportLabel(t('Export to Pivoted Excel')),
          icon: <Icons.FileOutlined />,
          disabled: !canDownloadCSV,
          onClick: () => {
            const sliceSelector = `#chart-id-${chart?.id ?? slice?.slice_id}`;
            exportPivotExcel(
              `${sliceSelector} .pvtTable`,
              slice?.slice_name ?? t('pivoted_xlsx'),
              addWarningToast,
            );
            setIsDropdownVisible(false);
            dispatch(
              logEvent(LOG_ACTIONS_CHART_DOWNLOAD_AS_XLS, {
                chartId: slice?.slice_id,
                chartName: slice?.slice_name,
              }),
            );
          },
        },
      );
    } else {
      allDataChildren.push({
        key: MENU_KEYS.EXPORT_TO_CSV,
        label: dataExportLabel(t('Export to .CSV')),
        icon: <Icons.FileOutlined />,
        disabled: !canDownloadCSV,
        onClick: () => {
          exportCSV();
          setIsDropdownVisible(false);
          dispatch(
            logEvent(LOG_ACTIONS_CHART_DOWNLOAD_AS_CSV, {
              chartId: slice?.slice_id,
              chartName: slice?.slice_name,
            }),
          );
        },
      });
    }

    allDataChildren.push(
      {
        key: MENU_KEYS.EXPORT_TO_JSON,
        label: dataExportLabel(t('Export to .JSON')),
        icon: <Icons.FileOutlined />,
        disabled: !canDownloadCSV,
        onClick: () => {
          exportJson();
          setIsDropdownVisible(false);
          dispatch(
            logEvent(LOG_ACTIONS_CHART_DOWNLOAD_AS_JSON, {
              chartId: slice?.slice_id,
              chartName: slice?.slice_name,
            }),
          );
        },
      },
      {
        key: MENU_KEYS.EXPORT_ALL_SCREENSHOT,
        label: imageExportLabel(t('Export screenshot (jpeg)')),
        icon: <Icons.FileImageOutlined />,
        disabled: imageExportDisabled,
        onClick: (e: { domEvent: React.MouseEvent | React.KeyboardEvent }) => {
          downloadAsImage(
            CHART_EXPORT_SELECTOR,
            slice?.slice_name ?? t('New chart'),
            true,
            theme,
            undefined,
            addWarningToast,
          )(e.domEvent);
          setIsDropdownVisible(false);
          dispatch(
            logEvent(LOG_ACTIONS_CHART_DOWNLOAD_AS_IMAGE, {
              chartId: slice?.slice_id,
              chartName: slice?.slice_name,
            }),
          );
        },
      },
      ...getExportScreenshotMenuItems({
        chartSelector: CHART_EXPORT_SELECTOR,
        sliceName: slice?.slice_name ?? t('New chart'),
        chartId: slice?.slice_id,
        theme,
        setIsDropdownVisible,
        dispatch,
        submenuKey: 'export_all_png_submenu',
        transparentKey: MENU_KEYS.EXPORT_ALL_PNG_TRANSPARENT,
        solidKey: MENU_KEYS.EXPORT_ALL_PNG_SOLID,
        pdfKey: MENU_KEYS.EXPORT_ALL_PDF,
        addWarningToast,
      }),
      {
        key: MENU_KEYS.EXPORT_TO_XLSX,
        label: dataExportLabel(t('Export to Excel')),
        icon: <Icons.FileOutlined />,
        disabled: !canDownloadCSV,
        onClick: () => {
          exportExcel();
          setIsDropdownVisible(false);
          dispatch(
            logEvent(LOG_ACTIONS_CHART_DOWNLOAD_AS_XLS, {
              chartId: slice?.slice_id,
              chartName: slice?.slice_name,
            }),
          );
        },
      },
    );

    // Only where the deployment can deliver one: the backend reports the
    // feature flag and the storage/worker setup as a single value, so this
    // never offers an action whose request would be refused.
    if (isFullDataExportAvailable) {
      allDataChildren.push(
        {
          key: MENU_KEYS.EXPORT_FULL_DATA,
          label: dataExportLabel(t('Export all rows to .CSV (emailed link)')),
          icon: <Icons.FileOutlined />,
          disabled: !canDownloadCSV || isExportingFullData,
          onClick: () => {
            exportFullData('csv');
            setIsDropdownVisible(false);
            dispatch(
              logEvent(LOG_ACTIONS_CHART_DOWNLOAD_AS_CSV, {
                chartId: slice?.slice_id,
                chartName: slice?.slice_name,
              }),
            );
          },
        },
        {
          key: MENU_KEYS.EXPORT_FULL_DATA_XLSX,
          label: dataExportLabel(t('Export all rows to Excel (emailed link)')),
          icon: <Icons.FileOutlined />,
          disabled: !canDownloadCSV || isExportingFullData,
          onClick: () => {
            exportFullData('xlsx');
            setIsDropdownVisible(false);
            dispatch(
              logEvent(LOG_ACTIONS_CHART_DOWNLOAD_AS_XLS, {
                chartId: slice?.slice_id,
                chartName: slice?.slice_name,
              }),
            );
          },
        },
      );
    }

    const currentViewChildren = [
      {
        key: MENU_KEYS.EXPORT_CURRENT_TO_CSV,
        label: dataExportLabel(t('Export to .CSV')),
        icon: <Icons.FileOutlined />,
        disabled: !canDownloadCSV,
        onClick: async () => {
          // Use 'results' to export the *current view* (as opposed to 'full').
          // Pass ownState so client/UI state (e.g., filters) can be respected when supported.
          let downloadReason: string | undefined;
          if (
            !latestQueryFormData?.server_pagination &&
            ownState?.clientView &&
            ownState.clientView.columns?.length
          ) {
            // Client-side export never reaches the backend, so collect the
            // reason here and record it through the frontend event log.
            downloadReason = await requestClientDownloadReason();
            if (downloadReason === undefined) return;
            const { rows = [], columns = [] } = ownState.clientView;
            downloadClientCSV(
              rows,
              columns,
              slice?.slice_name || 'current_view',
            );
          } else {
            try {
              await exportChart({
                formData: latestQueryFormData as QueryFormData,
                ownState,
                resultType: 'results',
                resultFormat: 'csv',
              });
            } catch (error) {
              handleExportError(error);
            }
          }
          setIsDropdownVisible(false);
          dispatch(
            logEvent(LOG_ACTIONS_CHART_DOWNLOAD_AS_CSV, {
              chartId: slice?.slice_id,
              chartName: slice?.slice_name,
              ...(downloadReason && { download_reason: downloadReason }),
            }),
          );
        },
      },
      {
        key: MENU_KEYS.EXPORT_CURRENT_TO_JSON,
        label: dataExportLabel(t('Export to .JSON')),
        icon: <Icons.FileOutlined />,
        disabled: !canDownloadCSV,
        onClick: () => {
          if (
            !latestQueryFormData?.server_pagination &&
            ownState?.clientView &&
            ownState.clientView.columns?.length
          ) {
            const { rows = [], columns = [] } = ownState.clientView;
            downloadClientJSON(
              rows,
              columns,
              slice?.slice_name || 'current_view',
            );
          } else {
            exportJson();
          }
          setIsDropdownVisible(false);
          dispatch(
            logEvent(LOG_ACTIONS_CHART_DOWNLOAD_AS_JSON, {
              chartId: slice?.slice_id,
              chartName: slice?.slice_name,
            }),
          );
        },
      },
      {
        key: MENU_KEYS.EXPORT_CURRENT_SCREENSHOT,
        label: imageExportLabel(t('Export screenshot (jpeg)')),
        icon: <Icons.FileImageOutlined />,
        disabled: imageExportDisabled,
        onClick: (e: { domEvent: React.MouseEvent | React.KeyboardEvent }) => {
          downloadAsImage(
            CHART_EXPORT_SELECTOR,
            slice?.slice_name ?? t('New chart'),
            true,
            theme,
            undefined,
            addWarningToast,
          )(e.domEvent);
          setIsDropdownVisible(false);
          dispatch(
            logEvent(LOG_ACTIONS_CHART_DOWNLOAD_AS_IMAGE, {
              chartId: slice?.slice_id,
              chartName: slice?.slice_name,
            }),
          );
        },
      },
      ...getExportScreenshotMenuItems({
        chartSelector: CHART_EXPORT_SELECTOR,
        sliceName: slice?.slice_name ?? t('New chart'),
        chartId: slice?.slice_id,
        theme,
        setIsDropdownVisible,
        dispatch,
        submenuKey: 'export_current_png_submenu',
        transparentKey: MENU_KEYS.EXPORT_CURRENT_PNG_TRANSPARENT,
        solidKey: MENU_KEYS.EXPORT_CURRENT_PNG_SOLID,
        pdfKey: MENU_KEYS.EXPORT_CURRENT_PDF,
        addWarningToast,
      }),
      {
        key: MENU_KEYS.EXPORT_CURRENT_XLSX,
        label: dataExportLabel(t('Export to Excel')),
        icon: <Icons.FileOutlined />,
        disabled: !canDownloadCSV,
        onClick: async () => {
          let downloadReason: string | undefined;
          if (
            !latestQueryFormData?.server_pagination &&
            ownState?.clientView &&
            ownState.clientView.columns?.length
          ) {
            // Client-side filtered view → XLSX. It never reaches the backend,
            // so collect the reason here and record it via the frontend event log.
            downloadReason = await requestClientDownloadReason();
            if (downloadReason === undefined) return;
            const { rows = [], columns = [] } = ownState.clientView;
            await downloadClientXLSX(
              rows,
              columns,
              slice?.slice_name || 'current_view',
            );
          } else {
            // Server path (respects backend filters/pagination)
            await exportExcel();
          }
          setIsDropdownVisible(false);
          dispatch(
            logEvent(LOG_ACTIONS_CHART_DOWNLOAD_AS_XLS, {
              chartId: slice?.slice_id,
              chartName: slice?.slice_name,
              ...(downloadReason && { download_reason: downloadReason }),
            }),
          );
        },
      },
    ];

    menuItems.push({
      key: MENU_KEYS.DATA_EXPORT_OPTIONS,
      type: 'submenu' as const,
      label: t('Data Export Options'),
      children: [
        {
          key: MENU_KEYS.EXPORT_ALL_DATA_GROUP,
          type: 'submenu' as const,
          label: t('Export All Data'),
          children: imageOnlyExport
            ? allDataChildren.filter(
                item => !DATA_AND_PDF_EXPORT_KEYS.includes(item.key),
              )
            : allDataChildren,
        },
        ...(hasExportCurrentView
          ? [
              {
                key: MENU_KEYS.EXPORT_CURRENT_VIEW_GROUP,
                type: 'submenu' as const,
                label: t('Export Current View'),
                children: imageOnlyExport
                  ? currentViewChildren.filter(
                      item => !DATA_AND_PDF_EXPORT_KEYS.includes(item.key),
                    )
                  : currentViewChildren,
              },
            ]
          : []),
      ],
    });

    // Share submenu
    const shareChildren: Array<{
      key: string;
      label: React.ReactNode;
      onClick: () => void;
    }> = [
      {
        key: MENU_KEYS.COPY_PERMALINK,
        label: t('Copy permalink to clipboard'),
        onClick: () => {
          copyLink();
          setIsDropdownVisible(false);
        },
      },
      {
        key: MENU_KEYS.SHARE_BY_EMAIL,
        label: t('Share chart by email'),
        onClick: () => {
          shareByEmail();
          setIsDropdownVisible(false);
        },
      },
    ];

    if (isFeatureEnabled(FeatureFlag.EmbeddableCharts)) {
      shareChildren.push({
        key: MENU_KEYS.EMBED_CODE,
        label: (
          <ModalTrigger
            triggerNode={
              <div data-test="embed-code-button">{t('Embed code')}</div>
            }
            modalTitle={t('Embed code')}
            modalBody={
              <EmbedCodeContent
                formData={latestQueryFormData}
                addDangerToast={addDangerToast}
              />
            }
            maxWidth={`${theme.sizeUnit * 100}px`}
            destroyOnHidden
            responsive
          />
        ),
        onClick: () => setIsDropdownVisible(false),
      });
    }

    menuItems.push({
      key: MENU_KEYS.SHARE_SUBMENU,
      type: 'submenu' as const,
      label: t('Share'),
      children: shareChildren,
    });

    // Divider
    menuItems.push({ type: 'divider' as const });

    // Report menu item
    if (reportMenuItem) {
      menuItems.push(reportMenuItem);
    }

    if (
      isFeatureEnabled(FeatureFlag.VersionHistory) &&
      canModifySlice &&
      slice?.slice_id
    ) {
      menuItems.push({
        key: MENU_KEYS.VERSION_HISTORY,
        label: t('View version history'),
        onClick: () => {
          dispatch(
            openVersionHistoryPanel('chart', { focusCloseOnOpen: true }),
          );
          setIsDropdownVisible(false);
        },
      });
    }

    // View query
    if (canViewQuery) {
      menuItems.push({
        key: MENU_KEYS.VIEW_QUERY,
        label: (
          <ModalTrigger
            triggerNode={
              <div data-test="view-query-menu-item">{t('View query')}</div>
            }
            modalTitle={t('View query')}
            modalBody={
              <ViewQueryModal
                chartId={slice?.slice_id}
                latestQueryFormData={latestQueryFormData as QueryFormData}
                ownState={ownState}
              />
            }
            draggable
            resizable
            responsive
          />
        ),
        onClick: () => setIsDropdownVisible(false),
      });
    }

    // Run in SQL Lab
    if (
      canViewQuery &&
      datasource &&
      !datasource.endsWith(`__${DatasourceType.SemanticView}`)
    ) {
      menuItems.push({
        key: MENU_KEYS.RUN_IN_SQL_LAB,
        label: t('Run in SQL Lab'),
        onClick: (e: { domEvent?: React.MouseEvent | React.KeyboardEvent }) => {
          onOpenInEditor(
            latestQueryFormData,
            !!(e.domEvent as React.MouseEvent | undefined)?.metaKey,
          );
          setIsDropdownVisible(false);
        },
      });
    }

    return <Menu selectable={false} items={menuItems} {...rest} />;
  }, [
    addDangerToast,
    canDownloadCSV,
    canEditProperties,
    canModifySlice,
    canViewQuery,
    chart?.id,
    copyLink,
    dashboards,
    dashboardMenuItems,
    dashboardSearchTerm,
    deferredDashboardSearchTerm,
    datasource,
    dispatch,
    exportCSV,
    exportCSVPivoted,
    exportExcel,
    exportJson,
    handleExportError,
    latestQueryFormData,
    onOpenInEditor,
    onOpenPropertiesModal,
    reportMenuItem,
    shareByEmail,
    showDashboardSearch,
    slice,
    theme.sizeUnit,
    ownState,
    hasExportCurrentView,
    canExportImage,
  ]);

  return [menu, isDropdownVisible, setIsDropdownVisible, streamingExportState];
};

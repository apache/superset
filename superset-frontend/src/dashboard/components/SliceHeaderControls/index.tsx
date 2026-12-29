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
  MouseEvent,
  Key,
  KeyboardEvent,
  useState,
  useRef,
  useEffect,
  RefObject,
} from 'react';

import { RouteComponentProps, useHistory } from 'react-router-dom';
import { extendedDayjs } from '@superset-ui/core/utils/dates';
import { t } from '@apache-superset/core/translation';
import { resolveView, useViews } from 'src/core/views';
import { ViewLocations } from 'src/core/viewLocations';
import {
  Behavior,
  isFeatureEnabled,
  FeatureFlag,
  getChartMetadataRegistry,
  getExtensionsRegistry,
  VizType,
  BinaryQueryObjectFilterClause,
  JsonObject,
  QueryData,
  QueryFormData,
} from '@superset-ui/core';
import { logging } from '@apache-superset/core/utils';
import { css, useTheme, styled } from '@apache-superset/core/theme';
import { useSelector } from 'react-redux';
import { Menu, MenuItem } from '@superset-ui/core/components/Menu';
import {
  NoAnimationDropdown,
  Tooltip,
  Button,
  Input,
  ModalTrigger,
} from '@superset-ui/core/components';
import { useShareMenuItems } from 'src/dashboard/components/menu/ShareMenuItems';
import downloadAsImage from 'src/utils/downloadAsImage';
import downloadAsPdf from 'src/utils/downloadAsPdf';
import isImageOnlyExportViz from 'src/utils/isImageOnlyExportViz';
import { getSliceHeaderTooltip } from 'src/dashboard/util/getSliceHeaderTooltip';
import { Icons } from '@superset-ui/core/components/Icons';
import ViewQueryModal from 'src/explore/components/controls/ViewQueryModal';
import { ResultsPaneOnDashboard } from 'src/explore/components/DataTablesPane';
import { useDrillDetailMenuItems } from 'src/components/Chart/useDrillDetailMenuItems';
import {
  LOG_ACTIONS_CHART_DOWNLOAD_AS_IMAGE,
  LOG_ACTIONS_CHART_DOWNLOAD_AS_PNG,
  LOG_ACTIONS_CHART_DOWNLOAD_AS_PDF,
} from 'src/logger/LogUtils';
import { MenuKeys, RootState } from 'src/dashboard/types';
import DrillDetailModal from 'src/components/Chart/DrillDetail/DrillDetailModal';
import { openInNewTab } from 'src/utils/navigationUtils';
import { usePermissions } from 'src/hooks/usePermissions';
import { MenuItemTooltip } from 'src/components/Chart/DisabledMenuItemTooltip';
import { useDatasetDrillInfo } from 'src/hooks/apiResources/datasets';
import { ResourceStatus } from 'src/hooks/apiResources/apiResources';
import { useCrossFiltersScopingModal } from '../nativeFilters/FilterBar/CrossFilters/ScopingModal/useCrossFiltersScopingModal';
import { ViewResultsModalTrigger } from './ViewResultsModalTrigger';
import { Global } from '@emotion/react';
import { fullscreenStyles } from './Styles';
import {
  FilterMetadata,
  getCsvFilterMetadataItems,
} from 'src/utils/exportFilterMetadata';

const RefreshTooltip = styled.div`
  ${({ theme }) => css`
    height: auto;
    margin: ${theme.sizeUnit}px 0;
    color: ${theme.colorTextLabel};
    line-height: 1.5;
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    justify-content: flex-start;
  `}
`;

const getScreenshotNodeSelector = (chartId: string | number) =>
  `.dashboard-chart-id-${chartId}`;

// Owns its value because the open submenu popup does not re-render with the
// parent, which would leave a parent-controlled input stuck on a stale value.
const DownloadFilenameInput = ({
  onChange,
}: {
  onChange: (filename: string) => void;
}) => {
  const [value, setValue] = useState('');
  return (
    <Input
      data-test="download-filename-input"
      aria-label={t('File name')}
      placeholder={t('File name (optional)')}
      value={value}
      onChange={e => {
        const filename = e.target.value.replace(/\s/g, '');
        setValue(filename);
        onChange(filename);
      }}
      onClick={e => e.stopPropagation()}
      onKeyDown={e => {
        if (e.key !== 'Escape') {
          e.stopPropagation();
        }
      }}
    />
  );
};

// A bare button around the exit icon, so it keeps the icon's footprint and
// inherited color while staying focusable and keyboard-operable.
const ExitFullscreenButton = styled.button`
  appearance: none;
  border: none;
  background: none;
  padding: 0;
  color: inherit;
  cursor: pointer;
  display: inline-flex;
  line-height: 0;
`;

const VerticalDotsTrigger = () => (
  <Icons.EllipsisOutlined
    css={css`
      transform: rotate(90deg);
      &:hover {
        cursor: pointer;
      }
    `}
    iconSize="xl"
    className="dot"
  />
);

export interface SliceHeaderControlsProps {
  chartHolderRef?: RefObject<HTMLDivElement>;
  slice: {
    description: string;
    viz_type: string;
    slice_name: string;
    // The name as rendered in the header: the localized value, or the panel's
    // own title override. Used for strings the viewer reads; slice_name stays
    // the canonical value for edits, filenames and extension payloads.
    // Kept in step with the copy of this interface in ./types.ts.
    display_name?: string;
    slice_id: number;
    slice_description: string;
    datasource: string;
  };

  defaultOpen?: boolean;
  componentId: string;
  dashboardId: number;
  chartStatus: string;
  isCached: boolean[];
  cachedDttm: string[] | null;
  /** Resolved cache TTL in seconds for each query; 0 means it never expires. */
  cacheTimeout?: (number | null)[] | null;
  queriedDttm?: string | null;
  isExpanded?: boolean;
  updatedDttm: number | null;
  isFullSize?: boolean;
  isDescriptionExpanded?: boolean;
  formData: QueryFormData;
  exploreUrl: string;

  forceRefresh: (sliceId: number, dashboardId: number) => void;
  logExploreChart?: (sliceId: number) => void;
  logEvent?: (eventName: string, eventData?: object) => void;
  toggleExpandSlice?: (sliceId: number) => void;
  exportCSV?: (
    sliceId: number,
    filterMetadata?: FilterMetadata,
    filename?: string,
  ) => void;
  exportPivotCSV?: (
    sliceId: number,
    filterMetadata?: FilterMetadata,
    filename?: string,
  ) => void;
  exportFullCSV?: (
    sliceId: number,
    filterMetadata?: FilterMetadata,
    filename?: string,
  ) => void;
  /** The CSV export will stream, so it cannot include a separate filters file. */
  csvWillStream?: boolean;
  /** The full CSV export will stream, so it cannot include a filters file. */
  fullCsvWillStream?: boolean;
  exportXLSX?: (sliceId: number, filename?: string) => void;
  exportFullXLSX?: (sliceId: number, filename?: string) => void;
  handleToggleFullSize: () => void;
  exportPivotExcel?: (tableSelector: string, sliceName: string) => void;

  addDangerToast: (message: string) => void;
  addSuccessToast: (message: string) => void;
  addWarningToast?: (message: string) => void;

  supersetCanExplore?: boolean;
  supersetCanShare?: boolean;
  supersetCanDownload?: boolean;

  crossFiltersEnabled?: boolean;

  ownState?: JsonObject;
  queriesResponse?: QueryData[] | null;
  chartUpdateStartTime?: number;
  chartUpdateEndTime?: number | null;
}
type SliceHeaderControlsPropsWithRouter = SliceHeaderControlsProps &
  RouteComponentProps;

const dropdownIconsStyles = css`
  &&.anticon > .anticon:first-of-type {
    margin-right: 0;
    vertical-align: 0;
  }
`;

const queueChartResize = () => {
  window.setTimeout(() => {
    window.dispatchEvent(new Event('resize'));
  }, 300);
};

const extensionsRegistry = getExtensionsRegistry();

const SliceHeaderControls = (
  props: SliceHeaderControlsPropsWithRouter | SliceHeaderControlsProps,
) => {
  const [drillModalIsOpen, setDrillModalIsOpen] = useState(false);
  // setting openKeys undefined falls back to uncontrolled behaviour
  const [isDropdownVisible, setIsDropdownVisible] = useState(false);
  const downloadFilenameRef = useRef('');
  const [openScopingModal, scopingModal] = useCrossFiltersScopingModal(
    props.slice.slice_id,
  );
  const history = useHistory();

  const queryMenuRef: RefObject<any> = useRef(null);
  const resultsMenuRef: RefObject<any> = useRef(null);

  const [modalFilters, setFilters] = useState<BinaryQueryObjectFilterClause[]>(
    [],
  );
  const theme = useTheme();

  const canEditCrossFilters =
    useSelector<RootState, boolean>(
      ({ dashboardInfo }) => dashboardInfo.dash_edit_perm,
    ) &&
    getChartMetadataRegistry()
      .get(props.slice.viz_type)
      ?.behaviors?.includes(Behavior.InteractiveChart);
  const canExplore = props.supersetCanExplore;
  const {
    canDrillToDetail,
    canGetDrillInfo,
    canViewQuery,
    canViewTable,
    canExportImage: canExportImageGranular,
  } = usePermissions();
  // Data exports (CSV, Excel) follow `supersetCanDownload`. With
  // GRANULAR_EXPORT_CONTROLS on, screenshot and PDF exports follow
  // `can_export_image` instead. Without the flag one permission covers both,
  // so they keep following `supersetCanDownload`.
  const canExportData = !!props.supersetCanDownload;
  const canExportImage = isFeatureEnabled(FeatureFlag.GranularExportControls)
    ? canExportImageGranular
    : canExportData;

  const canViewResultsTable = canExplore || canViewTable;

  // The dataset's verbose map feeds the drill-to-detail pane only (the results
  // grid reads `collabels` from the chart data response), and the drill_info
  // endpoint is gated by `can_get_drill_info` on Dataset.
  const datasetResource = useDatasetDrillInfo(
    props.slice.datasource,
    props.dashboardId,
    props.formData,
    !canGetDrillInfo || !canDrillToDetail,
  );

  const datasetWithVerboseMap =
    datasetResource.status === ResourceStatus.Complete
      ? datasetResource.result
      : undefined;

  const refreshChart = () => {
    if (props.updatedDttm) {
      props.forceRefresh(props.slice.slice_id, props.dashboardId);
    }
  };

  const requestChartFullscreen = () => {
    const chartHolder = props.chartHolderRef?.current;

    if (!chartHolder?.requestFullscreen) {
      props.addDangerToast(t('Fullscreen is not supported in this browser.'));
      return;
    }

    chartHolder.requestFullscreen().catch(error => {
      const reason =
        error instanceof Error ? error.message : t('Unknown error');
      props.addDangerToast(t('Error enabling fullscreen: %s', reason));
    });
  };

  const exitChartFullscreen = () => {
    if (!document.exitFullscreen) {
      props.handleToggleFullSize();
      queueChartResize();
      return;
    }

    document.exitFullscreen().catch(error => {
      const reason =
        error instanceof Error ? error.message : t('Unknown error');
      props.addDangerToast(t('Error disabling fullscreen: %s', reason));
    });
  };

  // Undefined when the field is blank, so each export keeps its own default name.
  const getDownloadFilename = () => downloadFilenameRef.current || undefined;

  const handleMenuClick = ({
    key,
    domEvent,
  }: {
    key: Key;
    domEvent: MouseEvent<HTMLElement> | KeyboardEvent<HTMLElement>;
  }) => {
    switch (key) {
      case MenuKeys.ForceRefresh:
        refreshChart();
        props.addSuccessToast(t('Data refreshed'));
        break;
      case MenuKeys.ToggleChartDescription:
        // eslint-disable-next-line no-unused-expressions
        props.toggleExpandSlice?.(props.slice.slice_id);
        break;
      case MenuKeys.ExploreChart:
        // eslint-disable-next-line no-unused-expressions
        props.logExploreChart?.(props.slice.slice_id);
        if (domEvent.metaKey || domEvent.ctrlKey) {
          domEvent.preventDefault();
          openInNewTab(props.exploreUrl);
        } else {
          history.push(props.exploreUrl);
        }
        break;
      case MenuKeys.ExportCsv: {
        const filename = getDownloadFilename();
        if (filename) {
          props.exportCSV?.(
            props.slice.slice_id,
            FilterMetadata.None,
            filename,
          );
        } else {
          props.exportCSV?.(props.slice.slice_id, FilterMetadata.None);
        }
        break;
      }
      case MenuKeys.ExportPivotCsv: {
        const filename = getDownloadFilename();
        if (filename) {
          props.exportPivotCSV?.(
            props.slice.slice_id,
            FilterMetadata.None,
            filename,
          );
        } else {
          props.exportPivotCSV?.(props.slice.slice_id, FilterMetadata.None);
        }
        break;
      }
      case MenuKeys.Fullscreen: {
        if (props.isFullSize) {
          if (document.fullscreenElement) {
            exitChartFullscreen();
          } else {
            props.handleToggleFullSize();
            queueChartResize();
          }
        } else {
          requestChartFullscreen();
        }
        break;
      }
      case MenuKeys.ExportFullCsv: {
        const filename = getDownloadFilename();
        if (filename) {
          props.exportFullCSV?.(
            props.slice.slice_id,
            FilterMetadata.None,
            filename,
          );
        } else {
          props.exportFullCSV?.(props.slice.slice_id, FilterMetadata.None);
        }
        break;
      }
      case MenuKeys.ExportFullXlsx:
        // eslint-disable-next-line no-unused-expressions
        props.exportFullXLSX?.(props.slice.slice_id, getDownloadFilename());
        break;
      case MenuKeys.ExportXlsx:
        // eslint-disable-next-line no-unused-expressions
        props.exportXLSX?.(props.slice.slice_id, getDownloadFilename());
        break;
      case MenuKeys.DownloadAsImage: {
        // Hide the dropdown menu so it is not captured in the screenshot
        const menu = document.querySelector(
          '.ant-dropdown:not(.ant-dropdown-hidden)',
        ) as HTMLElement | null;
        if (menu) {
          menu.style.visibility = 'hidden';
        }
        Promise.resolve(
          downloadAsImage(
            getScreenshotNodeSelector(props.slice.slice_id),
            props.slice.slice_name,
            true,
            theme,
            { filename: getDownloadFilename() },
            props.addWarningToast,
          )(domEvent),
        ).finally(() => {
          if (menu) {
            menu.style.visibility = 'visible';
          }
        });
        // eslint-disable-next-line no-unused-expressions
        props.logEvent?.(LOG_ACTIONS_CHART_DOWNLOAD_AS_IMAGE, {
          chartId: props.slice.slice_id,
        });
        break;
      }
      case MenuKeys.DownloadAsPngTransparent:
      case MenuKeys.DownloadAsPngSolid: {
        const menu = document.querySelector(
          '.ant-dropdown:not(.ant-dropdown-hidden)',
        ) as HTMLElement | null;
        if (menu) {
          menu.style.visibility = 'hidden';
        }

        const backgroundType =
          key === MenuKeys.DownloadAsPngTransparent ? 'transparent' : 'solid';

        Promise.resolve(
          downloadAsImage(
            getScreenshotNodeSelector(props.slice.slice_id),
            props.slice.slice_name,
            true,
            theme,
            { format: 'png', backgroundType, filename: getDownloadFilename() },
            props.addWarningToast,
          )(domEvent),
        ).finally(() => {
          if (menu) {
            menu.style.visibility = 'visible';
          }
        });

        // eslint-disable-next-line no-unused-expressions
        props.logEvent?.(LOG_ACTIONS_CHART_DOWNLOAD_AS_PNG, {
          chartId: props.slice.slice_id,
          backgroundType,
        });
        break;
      }
      case MenuKeys.DownloadAsPdf: {
        const menu = document.querySelector(
          '.ant-dropdown:not(.ant-dropdown-hidden)',
        ) as HTMLElement | null;
        if (menu) {
          menu.style.visibility = 'hidden';
        }

        Promise.resolve(
          downloadAsPdf(
            getScreenshotNodeSelector(props.slice.slice_id),
            props.slice.slice_name,
            true,
            props.addWarningToast,
            undefined,
            getDownloadFilename(),
          )(domEvent),
        ).finally(() => {
          if (menu) {
            menu.style.visibility = 'visible';
          }
        });

        // eslint-disable-next-line no-unused-expressions
        props.logEvent?.(LOG_ACTIONS_CHART_DOWNLOAD_AS_PDF, {
          chartId: props.slice.slice_id,
        });
        break;
      }
      case MenuKeys.ExportPivotXlsx: {
        const sliceSelector = `#chart-id-${props.slice.slice_id}`;
        props.exportPivotExcel?.(
          `${sliceSelector} .pvtTable`,
          getDownloadFilename() ?? props.slice.slice_name,
        );
        break;
      }
      case MenuKeys.CrossFilterScoping: {
        openScopingModal();
        break;
      }
      case MenuKeys.ViewResults: {
        if (resultsMenuRef.current && !resultsMenuRef.current.showModal) {
          resultsMenuRef.current.open(domEvent);
        }
        break;
      }
      case MenuKeys.DrillToDetail: {
        setDrillModalIsOpen(!drillModalIsOpen);
        break;
      }
      case MenuKeys.ViewQuery: {
        if (queryMenuRef.current && !queryMenuRef.current.showModal) {
          queryMenuRef.current.open(domEvent);
        }
        break;
      }
      default:
        break;
    }
    setIsDropdownVisible(false);
  };

  const {
    componentId,
    dashboardId,
    slice,
    isFullSize,
    cachedDttm = [],
    cacheTimeout = [],
    queriedDttm = null,
    updatedDttm = null,
    addSuccessToast = () => {},
    addDangerToast = () => {},
    supersetCanShare = false,
    isCached = [],
  } = props;
  const isTable =
    slice.viz_type === VizType.Table || slice.viz_type === VizType.TableAgGrid;
  const isPivotTable = slice.viz_type === VizType.PivotTable;
  const isImageOnlyExport = isImageOnlyExportViz(slice.viz_type);
  const cachedWhen = (cachedDttm || []).map(itemCachedDttm =>
    (extendedDayjs.utc(itemCachedDttm) as any).fromNow(),
  );
  const updatedWhen = updatedDttm
    ? (extendedDayjs.utc(updatedDttm) as any).fromNow()
    : '';
  // A TTL of 0 sets no expiry; an unknown, negative or already elapsed TTL
  // leaves the plain "Cached ..." text.
  const getCachedHitTitle = (index: number): string => {
    const ttl = cacheTimeout?.[index];
    const cachedAt = cachedDttm?.[index];
    if (ttl === 0 && cachedAt) {
      return t('Cached %s, no expiry set', cachedWhen[index]);
    }
    if (ttl != null && ttl > 0 && cachedAt) {
      const expiresAt = extendedDayjs.utc(cachedAt).add(ttl, 'second');
      if (expiresAt.isAfter(extendedDayjs())) {
        return t(
          'Cached %s, expires %s',
          cachedWhen[index],
          extendedDayjs.utc(expiresAt.valueOf()).fromNow(),
        );
      }
    }
    return t('Cached %s', cachedWhen[index]);
  };
  const getCachedTitle = (itemCached: boolean, index: number) => {
    if (itemCached) {
      return getCachedHitTitle(index);
    }
    if (updatedWhen) {
      return t('Fetched %s', updatedWhen);
    }
    return '';
  };
  const refreshTooltipData = (() => {
    const titles = isCached.map((itemCached, index) =>
      getCachedTitle(itemCached, index),
    );
    // Collapse to a single entry only when every query shares the same
    // cache/fetch time; otherwise keep the per-query list so the "Query N"
    // numbering stays aligned with the original query order.
    return new Set(titles).size === 1 ? [titles[0]] : titles;
  })();
  const refreshTooltip = refreshTooltipData.map((item, index) => (
    <div key={`tooltip-${index}`}>
      {refreshTooltipData.length > 1
        ? t('Query %s: %s', index + 1, item)
        : item}
    </div>
  ));

  const queriedLabel = queriedDttm
    ? extendedDayjs.utc(queriedDttm).local().format('L LTS')
    : null;
  const fullscreenLabel = isFullSize
    ? t('Exit fullscreen')
    : t('Enter fullscreen');

  // Use theme.zIndexPopupBase to keep dropdown above fullscreen (+1) or below dashboard header (-1)
  const dropdownOverlayStyle = {
    zIndex: isFullSize ? theme.zIndexPopupBase + 1 : theme.zIndexPopupBase - 1,
    animationDuration: '0s',
  };

  // Subscribed, not read once: an extension may register later.
  const contributedItems = useViews(ViewLocations.dashboard.chartActions);

  const newMenuItems: MenuItem[] = [
    {
      key: MenuKeys.ForceRefresh,
      label: (
        <Tooltip
          title={queriedLabel ? `${t('Last queried at')}: ${queriedLabel}` : ''}
          overlayStyle={{ maxWidth: 'none' }}
        >
          <div>
            {t('Force refresh')}
            <RefreshTooltip data-test="dashboard-slice-refresh-tooltip">
              {refreshTooltip}
            </RefreshTooltip>
          </div>
        </Tooltip>
      ),
      disabled: props.chartStatus === 'loading',
      style: { height: 'auto', lineHeight: 'initial' },
      'data-test': 'refresh-chart-menu-item', // Typescript hack to get around MenuItem type
    } as any,
    {
      key: MenuKeys.Fullscreen,
      label: fullscreenLabel,
    },
    {
      type: 'divider',
    },
  ];

  const sliceHeaderMenuExtension = extensionsRegistry.get(
    'dashboard.slice.header.menu',
  );
  if (sliceHeaderMenuExtension) {
    // Isolate the extension: a bad registration (throwing, or returning a
    // non-array) must not take down the whole dashboard render.
    try {
      const extensionItems = sliceHeaderMenuExtension({
        sliceId: slice.slice_id,
        sliceName: slice.slice_name,
        dashboardId,
      });
      if (Array.isArray(extensionItems) && extensionItems.length) {
        newMenuItems.unshift(...extensionItems, { type: 'divider' });
      }
    } catch (error) {
      logging.error('dashboard.slice.header.menu extension failed', error);
    }
  }

  if (slice.description) {
    newMenuItems.push({
      key: MenuKeys.ToggleChartDescription,
      label: props.isDescriptionExpanded
        ? t('Hide chart description')
        : t('Show chart description'),
    });
  }

  if (canExplore) {
    newMenuItems.push({
      key: MenuKeys.ExploreChart,
      label: (
        <Tooltip
          title={getSliceHeaderTooltip(
            props.slice.display_name ?? props.slice.slice_name,
          )}
        >
          {t('Edit chart')}
        </Tooltip>
      ),
      'data-test-edit-chart-name': slice.slice_name,
    } as any);
  }

  if (canEditCrossFilters) {
    newMenuItems.push({
      key: MenuKeys.CrossFilterScoping,
      label: t('Cross-filtering scoping'),
    });
  }

  if (canExplore || canEditCrossFilters) {
    newMenuItems.push({ type: 'divider' });
  }

  // The generated SQL is returned only to roles with "can view query on
  // Dashboard", so the entry is offered on that permission alone; without it
  // the modal would open empty.
  if (canViewQuery) {
    newMenuItems.push({
      key: MenuKeys.ViewQuery,
      label: (
        <ModalTrigger
          triggerNode={
            <div data-test="view-query-menu-item">{t('Query inspector')}</div>
          }
          modalTitle={t('Query inspector')}
          modalBody={
            <ViewQueryModal
              chartId={props.slice.slice_id}
              latestQueryFormData={props.formData}
              ownState={props.ownState}
              queriesResponse={props.queriesResponse}
              chartUpdateStartTime={props.chartUpdateStartTime}
              chartUpdateEndTime={
                props.chartStatus === 'stopped'
                  ? null
                  : props.chartUpdateEndTime
              }
              showResponse={canViewResultsTable}
            />
          }
          draggable
          resizable
          responsive
          ref={queryMenuRef}
        />
      ),
    });
  }

  if (canViewResultsTable) {
    newMenuItems.push({
      key: MenuKeys.ViewResults,
      label: (
        <ViewResultsModalTrigger
          canExplore={props.supersetCanExplore}
          exploreUrl={props.exploreUrl}
          triggerNode={
            <div data-test="view-query-menu-item">{t('View as table')}</div>
          }
          modalRef={resultsMenuRef}
          modalTitle={t(
            'Chart Data: %s',
            slice.display_name ?? slice.slice_name,
          )}
          modalBody={
            <ResultsPaneOnDashboard
              queryFormData={props.formData}
              queryForce={false}
              dataSize={20}
              isRequest
              isVisible
              canDownload={canExportData}
            />
          }
        />
      ),
    });
  }

  const drillDetailMenuItems = useDrillDetailMenuItems({
    formData: props.formData,
    filters: modalFilters,
    setFilters,
    setShowModal: setDrillModalIsOpen,
    key: MenuKeys.DrillToDetail,
  });

  const shareMenuItems = useShareMenuItems({
    dashboardId,
    dashboardComponentId: componentId,
    copyMenuItemTitle: t('Copy permalink to clipboard'),
    emailMenuItemTitle: t('Share chart by email'),
    emailSubject: t('Superset chart'),
    emailBody: t('Check out this chart: '),
    addSuccessToast,
    addDangerToast,
    title: t('Share'),
    latestQueryFormData: props.formData,
    maxWidth: `${theme.sizeUnit * 100}px`,
  });

  if (isFeatureEnabled(FeatureFlag.DrillToDetail) && canDrillToDetail) {
    newMenuItems.push(...drillDetailMenuItems);
  }

  if (slice.description || canExplore) {
    newMenuItems.push({ type: 'divider' });
  }

  if (supersetCanShare) {
    newMenuItems.push(shareMenuItems);
  }

  const showDataExports = canExportData && !isImageOnlyExport;
  const imageExportLabel = (text: string) =>
    canExportImage ? (
      text
    ) : (
      <span>
        {text}
        <MenuItemTooltip
          title={t("You don't have permission to export images")}
        />
      </span>
    );

  if (canExportData || canExportImage) {
    newMenuItems.push({
      type: 'submenu',
      key: MenuKeys.Download,
      label: t('Download'),
      children: [
        // The filename only applies to exports the viewer can run.
        ...(showDataExports || canExportImage
          ? [
              {
                key: 'download_filename',
                label: (
                  <DownloadFilenameInput
                    onChange={filename => {
                      downloadFilenameRef.current = filename;
                    }}
                  />
                ),
                style: { height: 'auto', lineHeight: 'initial' },
              },
            ]
          : []),
        ...(showDataExports
          ? [
              {
                key: MenuKeys.ExportCsv,
                label: t('Export to .CSV'),
                icon: (
                  <Icons.FileOutlined css={dropdownIconsStyles} aria-hidden />
                ),
                children: getCsvFilterMetadataItems({
                  keyPrefix: MenuKeys.ExportCsv,
                  separateDisabled: props.csvWillStream,
                  onSelect: option => {
                    const filename = getDownloadFilename();
                    if (filename) {
                      props.exportCSV?.(props.slice.slice_id, option, filename);
                    } else {
                      props.exportCSV?.(props.slice.slice_id, option);
                    }
                  },
                }),
              },
            ]
          : []),
        ...(canExportData && isPivotTable
          ? [
              {
                key: MenuKeys.ExportPivotCsv,
                label: t('Export to Pivoted .CSV'),
                icon: (
                  <Icons.FileOutlined css={dropdownIconsStyles} aria-hidden />
                ),
                // A pivoted CSV never streams, so the separate file stays
                // available.
                children: getCsvFilterMetadataItems({
                  keyPrefix: MenuKeys.ExportPivotCsv,
                  onSelect: option => {
                    const filename = getDownloadFilename();
                    if (filename) {
                      props.exportPivotCSV?.(
                        props.slice.slice_id,
                        option,
                        filename,
                      );
                    } else {
                      props.exportPivotCSV?.(props.slice.slice_id, option);
                    }
                  },
                }),
              },
              {
                key: MenuKeys.ExportPivotXlsx,
                label: t('Export to Pivoted Excel'),
                icon: (
                  <Icons.FileOutlined css={dropdownIconsStyles} aria-hidden />
                ),
              },
            ]
          : []),
        ...(showDataExports
          ? [
              {
                key: MenuKeys.ExportXlsx,
                label: t('Export to Excel'),
                icon: (
                  <Icons.FileOutlined css={dropdownIconsStyles} aria-hidden />
                ),
              },
            ]
          : []),
        ...(isFeatureEnabled(FeatureFlag.AllowFullCsvExport) &&
        canExportData &&
        isTable
          ? [
              {
                key: MenuKeys.ExportFullCsv,
                label: t('Export to full .CSV'),
                icon: (
                  <Icons.FileOutlined css={dropdownIconsStyles} aria-hidden />
                ),
                children: getCsvFilterMetadataItems({
                  keyPrefix: MenuKeys.ExportFullCsv,
                  separateDisabled: props.fullCsvWillStream,
                  onSelect: option => {
                    const filename = getDownloadFilename();
                    if (filename) {
                      props.exportFullCSV?.(
                        props.slice.slice_id,
                        option,
                        filename,
                      );
                    } else {
                      props.exportFullCSV?.(props.slice.slice_id, option);
                    }
                  },
                }),
              },
              {
                key: MenuKeys.ExportFullXlsx,
                label: t('Export to full Excel'),
                icon: (
                  <Icons.FileOutlined css={dropdownIconsStyles} aria-hidden />
                ),
              },
            ]
          : []),
        {
          key: MenuKeys.DownloadAsImage,
          label: imageExportLabel(t('Export screenshot (jpeg)')),
          disabled: !canExportImage,
          icon: (
            <Icons.FileImageOutlined css={dropdownIconsStyles} aria-hidden />
          ),
        },
        {
          type: 'submenu',
          key: 'download_as_png_submenu',
          label: imageExportLabel(t('Export screenshot (png)')),
          disabled: !canExportImage,
          icon: (
            <Icons.FileImageOutlined css={dropdownIconsStyles} aria-hidden />
          ),
          children: [
            {
              key: MenuKeys.DownloadAsPngTransparent,
              label: t('Transparent background'),
            },
            {
              key: MenuKeys.DownloadAsPngSolid,
              label: t('Solid background'),
            },
          ],
        },
        ...(isImageOnlyExport
          ? []
          : [
              {
                key: MenuKeys.DownloadAsPdf,
                label: imageExportLabel(t('Export as PDF')),
                disabled: !canExportImage,
                icon: (
                  <Icons.FileOutlined css={dropdownIconsStyles} aria-hidden />
                ),
              },
            ]),
      ],
    });
  }

  // The contributed component is the item's label, so it owns its own click
  // handling without this menu knowing what it does.
  if (contributedItems?.length) {
    newMenuItems.push({ type: 'divider' });
    contributedItems.forEach(view => {
      newMenuItems.push({
        key: view.id,
        label: resolveView(view.id, { assetId: props.slice.slice_id }),
      });
    });
  }

  useEffect(() => {
    const handleFullscreenChange = () => {
      const isChartFullscreen =
        document.fullscreenElement === props.chartHolderRef?.current;

      if (isChartFullscreen !== Boolean(isFullSize)) {
        props.handleToggleFullSize();
        queueChartResize();
      }
    };

    document.addEventListener('fullscreenchange', handleFullscreenChange);
    return () => {
      document.removeEventListener('fullscreenchange', handleFullscreenChange);
    };
  }, [isFullSize, props.chartHolderRef, props.handleToggleFullSize]);

  const sliceMenu = (
    <Menu
      onClick={handleMenuClick}
      data-test={`slice_${slice.slice_id}-menu`}
      id={`slice_${slice.slice_id}-menu`}
      selectable={false}
      items={newMenuItems}
    />
  );

  return (
    <>
      {isFullSize && (
        <ExitFullscreenButton
          type="button"
          aria-label={t('Exit fullscreen')}
          onClick={() => {
            if (document.fullscreenElement) {
              exitChartFullscreen();
            } else {
              props.handleToggleFullSize();
              queueChartResize();
            }
          }}
        >
          <Icons.FullscreenExitOutlined
            style={{ fontSize: `${theme.fontSizeXL / theme.fontSize}em` }}
            aria-hidden
          />
        </ExitFullscreenButton>
      )}
      <NoAnimationDropdown
        popupRender={() => sliceMenu}
        overlayStyle={dropdownOverlayStyle}
        trigger={['click']}
        placement="bottomRight"
        open={isDropdownVisible}
        onOpenChange={visible => setIsDropdownVisible(visible)}
      >
        <Button
          id={`slice_${slice.slice_id}-controls`}
          buttonStyle="link"
          aria-label={t('More Options')}
          aria-haspopup="true"
          css={theme => css`
            width: ${theme.sizeUnit * 8}px;
            height: ${theme.sizeUnit * 8}px;
            padding: 0;
            margin-right: -${theme.sizeUnit * 2}px;
          `}
        >
          <VerticalDotsTrigger />
        </Button>
      </NoAnimationDropdown>
      <DrillDetailModal
        formData={props.formData}
        initialFilters={[]}
        onHideModal={() => {
          setDrillModalIsOpen(false);
        }}
        chartId={slice.slice_id}
        showModal={drillModalIsOpen}
        dataset={datasetWithVerboseMap}
      />
      {canEditCrossFilters && scopingModal}
      {isFullSize && <Global styles={fullscreenStyles(theme)} />}
    </>
  );
};

export default SliceHeaderControls;

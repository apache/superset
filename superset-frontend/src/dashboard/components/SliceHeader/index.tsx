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
  forwardRef,
  ReactNode,
  RefObject,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
} from 'react';
import { t } from '@apache-superset/core/translation';
import {
  getExtensionsRegistry,
  handleKeyboardActivation,
  JsonObject,
  QueryData,
  VizType,
} from '@superset-ui/core';
import {
  css,
  styled,
  SupersetTheme,
  useTheme,
} from '@apache-superset/core/theme';
import { useUiConfig } from 'src/components/UiConfigContext';
import { isEmbedded } from 'src/dashboard/util/isEmbedded';
import {
  Tooltip,
  EditableTitle,
  Icons,
  Popover,
} from '@superset-ui/core/components';
import {
  flagTitleUnsavedChanges,
  resetTitleDirtyFlag,
} from 'src/dashboard/util/flagTitleUnsavedChanges';
import { useSelector } from 'react-redux';
import { useDataMaskValue } from 'src/dataMask/hooks';
import SliceHeaderControls from 'src/dashboard/components/SliceHeaderControls';
import ViewListExtension from 'src/components/ViewListExtension';
import { ViewLocations } from 'src/core/viewLocations';
import { useIsMobile } from 'src/hooks/useIsMobile';
import { SliceHeaderControlsProps } from 'src/dashboard/components/SliceHeaderControls/types';
import MemoizedFiltersBadge from 'src/dashboard/components/FiltersBadge';
import MemoizedCustomizationsBadge from 'src/dashboard/components/CustomizationsBadge';
import { RootState } from 'src/dashboard/types';
import { useCrossFiltersEnabled } from 'src/dashboard/stores';
import { getSliceHeaderTooltip } from 'src/dashboard/util/getSliceHeaderTooltip';
import { DashboardPageIdContext } from 'src/dashboard/containers/DashboardPage';
import RowCountLabel from 'src/components/RowCountLabel';
import { Link } from 'react-router-dom';
import SliceInfo from './SliceInfo';

const extensionsRegistry = getExtensionsRegistry();

type SliceHeaderProps = SliceHeaderControlsProps & {
  updateSliceName?: (arg0: string) => void;
  editMode?: boolean;
  annotationQuery?: object;
  annotationError?: object;
  sliceName?: string;
  // Display-only localized name. Shown when not editing; editing always
  // operates on the canonical sliceName.
  localizedName?: string | null;
  filters: object;
  handleToggleFullSize: () => void;
  formData: object;
  ownState?: JsonObject;
  width: number;
  height: number;
  queriedDttm?: string | null;
  exportPivotExcel?: (arg0: string) => void;
  chartHolderRef?: RefObject<HTMLDivElement>;
};

const annotationsLoading = t('Annotation layers are still loading.');
const annotationsError = t('One or more annotation layers failed loading.');
const CrossFilterIcon = styled(Icons.ApartmentOutlined)`
  ${({ theme }) => `
    cursor: default;
    color: ${theme.colorPrimary};
    line-height: 1.8;
  `}
`;

const ChartHeaderStyles = styled.div`
  ${({ theme }) => css`
    font-size: ${theme.fontSizeLG}px;
    font-weight: ${theme.fontWeightStrong};
    margin-bottom: ${theme.sizeUnit}px;
    display: flex;
    max-width: 100%;
    align-items: flex-start;
    min-height: 0;

    & > .header-title {
      overflow: hidden;
      text-overflow: ellipsis;
      max-width: calc(100% - ${theme.sizeUnit * 4}px);
      flex-grow: 1;
      display: -webkit-box;
      -webkit-line-clamp: 2;
      -webkit-box-orient: vertical;

      & > span.ant-tooltip-open {
        display: inline;
      }
    }

    & > .header-controls {
      display: flex;
      align-items: center;
      min-height: 24px;
    }

    .dropdown.btn-group {
      pointer-events: none;
      vertical-align: top;
      & > * {
        pointer-events: auto;
      }
    }

    .dropdown-toggle.btn.btn-default {
      background: none;
      border: none;
      box-shadow: none;
    }

    .dropdown-menu.dropdown-menu-right {
      top: ${theme.sizeUnit * 5}px;
    }

    .divider {
      margin: ${theme.sizeUnit}px 0;
    }

    .refresh-tooltip {
      display: block;
      height: ${theme.sizeUnit * 4}px;
      margin: ${theme.sizeUnit}px 0;
      color: ${theme.colorTextLabel};
    }
  `}
`;

const SliceHeader = forwardRef<HTMLDivElement, SliceHeaderProps>(
  (
    {
      forceRefresh = () => ({}),
      updateSliceName = () => ({}),
      toggleExpandSlice = () => ({}),
      logExploreChart = () => ({}),
      logEvent,
      exportCSV = () => ({}),
      exportXLSX = () => ({}),
      editMode = false,
      annotationQuery = {},
      annotationError = {},
      cachedDttm = null,
      cacheTimeout = null,
      queriedDttm = null,
      updatedDttm = null,
      isCached = [],
      isExpanded = false,
      sliceName = '',
      localizedName,
      supersetCanExplore = false,
      supersetCanShare = false,
      supersetCanDownload = false,
      exportPivotCSV,
      exportFullCSV,
      exportFullXLSX,
      slice,
      componentId,
      dashboardId,
      addSuccessToast,
      addDangerToast,
      addWarningToast,
      handleToggleFullSize,
      isFullSize,
      chartStatus,
      formData,
      width,
      height,
      exportPivotExcel = () => ({}),
      chartHolderRef,
      ownState,
    },
    ref,
  ) => {
    const SliceHeaderExtension = extensionsRegistry.get(
      'dashboard.slice.header',
    );
    const uiConfig = useUiConfig();
    const shouldShowRowLimitWarning =
      !isEmbedded() || uiConfig.showRowLimitWarning;
    const dashboardPageId = useContext(DashboardPageIdContext);
    const [headerTooltip, setHeaderTooltip] = useState<ReactNode | null>(null);
    const headerRef = useRef<HTMLDivElement>(null);
    const titleDirtyRef = useRef<boolean | undefined>(undefined);
    const handleTitleChange = useCallback(
      (value: string) =>
        flagTitleUnsavedChanges(sliceName ?? '', value, titleDirtyRef),
      [sliceName],
    );
    const handleTitleEditingChange = useCallback((isEditing: boolean) => {
      if (!isEditing) {
        resetTitleDirtyFlag(titleDirtyRef);
      }
    }, []);
    // TODO: change to indicator field after it will be implemented
    const crossFilterValue = useDataMaskValue(slice?.slice_id);
    const isCrossFiltersEnabled = useCrossFiltersEnabled();

    const firstQueryResponse = useSelector<RootState, QueryData | undefined>(
      state => state.charts[slice.slice_id].queriesResponse?.[0],
    );

    const secondQueryResponse = useSelector<RootState, QueryData | undefined>(
      state => state.charts[slice.slice_id].queriesResponse?.[1],
    );

    const queriesResponse = useSelector<RootState, QueryData[] | null>(
      state => state.charts[slice.slice_id].queriesResponse,
    );

    const chartUpdateStartTime = useSelector<RootState, number>(
      state => state.charts[slice.slice_id].chartUpdateStartTime,
    );

    const chartUpdateEndTime = useSelector<RootState, number | null>(
      state => state.charts[slice.slice_id].chartUpdateEndTime,
    );

    const [isDescriptionOpen, setIsDescriptionOpen] = useState(false);

    const theme = useTheme();

    const rowLimit = Number(formData.row_limit ?? 0);

    const isTableChart =
      formData.viz_type === VizType.Table ||
      formData.viz_type === VizType.TableAgGrid;
    const countFromSecondQuery = isTableChart
      ? secondQueryResponse?.data?.[0]?.rowcount
      : undefined;

    const sqlRowCount =
      countFromSecondQuery != null
        ? countFromSecondQuery
        : Number(
            firstQueryResponse?.sql_rowcount ??
              firstQueryResponse?.rowcount ??
              0,
          );

    // Consumption-only mobile mode: no explore link, no chart controls
    const isMobile = useIsMobile();
    const canExplore = !editMode && supersetCanExplore && !isMobile;
    const showRowLimitWarning =
      shouldShowRowLimitWarning && sqlRowCount >= rowLimit && rowLimit > 0;

    // Editing operates on the canonical name; display localizes. The tooltip
    // describes what is on screen, so it follows the displayed value too --
    // and re-measures when that value changes, not just when slice_name does.
    const displayName = editMode ? sliceName : (localizedName ?? sliceName);

    useEffect(() => {
      const headerElement = headerRef.current;
      if (canExplore) {
        setHeaderTooltip(getSliceHeaderTooltip(displayName));
      } else if (
        headerElement &&
        (headerElement.scrollWidth > headerElement.offsetWidth ||
          headerElement.scrollHeight > headerElement.offsetHeight)
      ) {
        setHeaderTooltip(displayName ?? null);
      } else {
        setHeaderTooltip(null);
      }
    }, [displayName, width, height, canExplore]);

    const exploreUrl = `/explore/?dashboard_page_id=${dashboardPageId}&slice_id=${slice.slice_id}`;

    const renderExploreLink = (title: string) => (
      <Link
        to={exploreUrl}
        css={(theme: SupersetTheme) => css`
          color: ${theme.colorText};
          text-decoration: none;
          :hover {
            text-decoration: underline;
          }
          display: inline-block;
        `}
      >
        {title}
      </Link>
    );

    return (
      <ChartHeaderStyles
        className="slice-header"
        data-test="slice-header"
        ref={ref}
      >
        <div className="header-title" ref={headerRef}>
          <Tooltip title={headerTooltip}>
            {/* this div ensures the hover event triggers correctly and prevents flickering */}
            <div>
              <EditableTitle
                title={
                  displayName ||
                  (editMode
                    ? '---' // this makes an empty title clickable
                    : '')
                }
                canEdit={editMode}
                onSaveTitle={updateSliceName}
                onChange={handleTitleChange}
                onEditingChange={handleTitleEditingChange}
                showTooltip={false}
                renderLink={
                  canExplore && exploreUrl ? renderExploreLink : undefined
                }
              />
            </div>
          </Tooltip>
          <ViewListExtension
            viewId={ViewLocations.dashboard.chartNameCell}
            viewProps={{ assetId: slice.slice_id }}
          />
          {!!Object.values(annotationQuery).length && (
            <Tooltip
              id="annotations-loading-tooltip"
              placement="top"
              title={annotationsLoading}
            >
              <Icons.ReloadOutlined
                className="warning"
                aria-label={annotationsLoading}
              />
            </Tooltip>
          )}
          {!!Object.values(annotationError).length && (
            <Tooltip
              id="annotation-errors-tooltip"
              placement="top"
              title={annotationsError}
            >
              <Icons.ExclamationCircleOutlined
                className="danger"
                aria-label={annotationsError}
              />
            </Tooltip>
          )}
        </div>
        <div className="header-controls">
          {!editMode && (
            <>
              {SliceHeaderExtension && (
                <SliceHeaderExtension
                  sliceId={slice.slice_id}
                  dashboardId={dashboardId}
                />
              )}
              {crossFilterValue && (
                <Tooltip
                  placement="top"
                  title={t(
                    'This chart applies cross-filters to charts whose datasets contain columns with the same name.',
                  )}
                >
                  <CrossFilterIcon iconSize="m" />
                </Tooltip>
              )}
              {slice.description && !isExpanded && (
                <Popover
                  trigger={['hover', 'click']}
                  content={<SliceInfo slice={slice} />}
                  placement="leftBottom"
                  open={isDescriptionOpen}
                  onOpenChange={setIsDescriptionOpen}
                >
                  <Icons.InfoCircleOutlined
                    iconSize="m"
                    // eslint-disable-next-line jsx-a11y/prefer-tag-over-role
                    role="button"
                    tabIndex={0}
                    aria-label={t('Chart description')}
                    data-test="chart-description-info-icon"
                    onKeyDown={handleKeyboardActivation(() =>
                      setIsDescriptionOpen(open => !open),
                    )}
                  />
                </Popover>
              )}
              {!uiConfig.hideChartControls && (
                <MemoizedCustomizationsBadge chartId={slice.slice_id} />
              )}

              {!uiConfig.hideChartControls && (
                <MemoizedFiltersBadge chartId={slice.slice_id} />
              )}

              {showRowLimitWarning && (
                <RowCountLabel
                  rowcount={sqlRowCount}
                  limit={rowLimit}
                  label={
                    <Icons.WarningOutlined
                      iconSize="l"
                      iconColor={theme.colorWarning}
                      css={theme => css`
                        padding: ${theme.sizeUnit}px;
                      `}
                    />
                  }
                />
              )}
              {!uiConfig.hideChartControls && !isMobile && (
                <SliceHeaderControls
                  slice={slice}
                  isCached={isCached}
                  isExpanded={isExpanded}
                  cachedDttm={cachedDttm}
                  cacheTimeout={cacheTimeout}
                  queriedDttm={queriedDttm}
                  updatedDttm={updatedDttm}
                  toggleExpandSlice={toggleExpandSlice}
                  forceRefresh={forceRefresh}
                  logExploreChart={logExploreChart}
                  logEvent={logEvent}
                  exportCSV={exportCSV}
                  exportPivotCSV={exportPivotCSV}
                  exportFullCSV={exportFullCSV}
                  exportXLSX={exportXLSX}
                  exportFullXLSX={exportFullXLSX}
                  supersetCanExplore={supersetCanExplore}
                  supersetCanShare={supersetCanShare}
                  supersetCanDownload={supersetCanDownload}
                  componentId={componentId}
                  dashboardId={dashboardId}
                  addSuccessToast={addSuccessToast}
                  addDangerToast={addDangerToast}
                  addWarningToast={addWarningToast}
                  handleToggleFullSize={handleToggleFullSize}
                  isFullSize={isFullSize}
                  isDescriptionExpanded={isExpanded}
                  chartStatus={chartStatus}
                  formData={formData}
                  exploreUrl={exploreUrl}
                  crossFiltersEnabled={isCrossFiltersEnabled}
                  exportPivotExcel={exportPivotExcel}
                  chartHolderRef={chartHolderRef}
                  ownState={ownState}
                  queriesResponse={queriesResponse}
                  chartUpdateStartTime={chartUpdateStartTime}
                  chartUpdateEndTime={chartUpdateEndTime}
                />
              )}
            </>
          )}
        </div>
      </ChartHeaderStyles>
    );
  },
);

export default SliceHeader;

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
import { useAppSelector } from 'src/views/store';
import { useCallback, useEffect, useMemo, useRef, useState, memo } from 'react';

import { shallowEqual, useDispatch, useSelector } from 'react-redux';
import { selectChartDatasources } from 'src/dashboard/util/charts/getIgnoredDashboardFilterIds';
import { isEqual, uniqWith } from 'lodash-es';
import cx from 'classnames';
import { t } from '@apache-superset/core/translation';
import {
  DataMaskStateWithId,
  DatasourceType,
  Filters,
  JsonObject,
  usePrevious,
} from '@superset-ui/core';
import { styled } from '@apache-superset/core/theme';
import { Icons } from '@superset-ui/core/components/Icons';
import { setDirectPathToChild } from 'src/dashboard/actions/dashboardState';
import { useChartLayoutItems } from 'src/dashboard/util/useChartLayoutItems';
import { Badge } from '@superset-ui/core/components';
import { useViewerLockedFilterIds } from '../nativeFilters/hiddenFilters';
import {
  dataMaskAppliesValue,
  getHiddenFiltersNoteText,
} from '../nativeFilters/hiddenFilterUtils';
import DetailsPanelPopover from './DetailsPanel';
import {
  Indicator,
  IndicatorStatus,
  selectIndicatorsForChart,
  selectNativeIndicatorsForChart,
} from '../nativeFilters/selectors';
import { Chart, RootState } from '../../types';
import { useIsAutoRefreshing } from '../../contexts/AutoRefreshContext';

export interface FiltersBadgeProps {
  chartId: number;
}

const StyledFilterCount = styled.button`
  ${({ theme }) => `
    appearance: none;
    border: none;
    font: inherit;
    display: flex;
    justify-items: center;
    align-items: center;
    cursor: pointer;
    margin-right: ${theme.sizeUnit}px;
    padding-left: ${theme.sizeUnit * 2}px;
    padding-right: ${theme.sizeUnit * 2}px;
    background: ${theme.colorBgContainer};
    border-radius: 4px;
    height: 100%;
    .anticon {
      vertical-align: middle;
      color: ${theme.colorIcon};
      &:hover {
        color: ${theme.colorIconHover};
      }
    }

    .incompatible-count {
      font-size: ${theme.fontSizeSM}px;
    }
    &:focus-visible {
      outline: 2px solid ${theme.colorPrimary};
    }
  `}
`;

const StyledBadge = styled(Badge)`
  ${({ theme }) => `
    margin-left: ${theme.sizeUnit * 2}px;
  `}
`;

const sortByStatus = (indicators: Indicator[]): Indicator[] => {
  const statuses = [
    IndicatorStatus.Applied,
    IndicatorStatus.Unset,
    IndicatorStatus.Incompatible,
  ];
  return indicators.sort(
    (a, b) =>
      statuses.indexOf(a.status as IndicatorStatus) -
      statuses.indexOf(b.status as IndicatorStatus),
  );
};

const indicatorsInitialState: Indicator[] = [];

export const FiltersBadge = ({ chartId }: FiltersBadgeProps) => {
  const dispatch = useDispatch();
  const isAutoRefreshing = useIsAutoRefreshing();
  const datasources = useSelector<RootState, RootState['datasources']>(
    state => state.datasources,
  );
  const dashboardFilters = useSelector<
    RootState,
    RootState['dashboardFilters']
  >(state => state.dashboardFilters);
  const nativeFilters = useSelector<RootState, Filters>(
    state => state.nativeFilters?.filters,
  );
  const chartConfiguration = useSelector<RootState, JsonObject>(
    state => state.dashboardInfo.metadata?.chart_configuration,
  );
  const sourceDatasources = useAppSelector(
    selectChartDatasources,
    shallowEqual,
  );
  const chart = useSelector<RootState, Chart>(state => state.charts[chartId]);
  const chartLayoutItems = useChartLayoutItems();
  const dataMask = useSelector<RootState, DataMaskStateWithId>(
    state => state.dataMask,
  );

  // Viewers never see hidden filters here; they only learn how many of them
  // narrow this chart.
  const viewerLockedFilterIds = useViewerLockedFilterIds();
  const hiddenFiltersCount = useMemo(
    () =>
      [...viewerLockedFilterIds].filter(
        id =>
          nativeFilters?.[id]?.chartsInScope?.includes(chartId) &&
          dataMaskAppliesValue(dataMask?.[id]),
      ).length,
    [viewerLockedFilterIds, nativeFilters, dataMask, chartId],
  );

  const [nativeIndicators, setNativeIndicators] = useState<Indicator[]>(
    indicatorsInitialState,
  );
  const [dashboardIndicators, setDashboardIndicators] = useState<Indicator[]>(
    indicatorsInitialState,
  );
  const [popoverVisible, setPopoverVisible] = useState(false);
  const [popoverPinned, setPopoverPinned] = useState(false);
  const popoverTriggerRef = useRef<HTMLButtonElement>(null);

  const onHighlightFilterSource = useCallback(
    (path: string[]) => {
      dispatch(setDirectPathToChild(path));
    },
    [dispatch],
  );

  const handleClick = () => {
    if (!(popoverVisible && popoverPinned)) {
      setPopoverPinned(true);
      setPopoverVisible(true);
    }
  };

  const prevChart = usePrevious(chart);
  const prevChartStatus = prevChart?.chartStatus;
  const prevDashboardFilters = usePrevious(dashboardFilters);
  const prevDatasources = usePrevious(datasources);
  const showIndicators =
    chart?.chartStatus && ['rendered', 'success'].includes(chart.chartStatus);

  useEffect(() => {
    // During auto-refresh, don't clear indicators - preserve previous state
    if (
      !showIndicators &&
      dashboardIndicators.length > 0 &&
      !isAutoRefreshing
    ) {
      setDashboardIndicators(indicatorsInitialState);
    } else if (prevChartStatus !== 'success') {
      if (
        chart?.queriesResponse?.[0]?.rejected_filters !==
          prevChart?.queriesResponse?.[0]?.rejected_filters ||
        chart?.queriesResponse?.[0]?.applied_filters !==
          prevChart?.queriesResponse?.[0]?.applied_filters ||
        dashboardFilters !== prevDashboardFilters ||
        datasources !== prevDatasources
      ) {
        setDashboardIndicators(
          selectIndicatorsForChart(
            chartId,
            dashboardFilters,
            datasources,
            chart,
          ),
        );
      }
    }
  }, [
    chart,
    chartId,
    dashboardFilters,
    dashboardIndicators.length,
    datasources,
    isAutoRefreshing,
    prevChart?.queriesResponse,
    prevChartStatus,
    prevDashboardFilters,
    prevDatasources,
    showIndicators,
  ]);

  const prevNativeFilters = usePrevious(nativeFilters);
  const prevViewerLockedFilterIds = usePrevious(viewerLockedFilterIds);
  const prevChartLayoutItems = usePrevious(chartLayoutItems);
  const prevDataMask = usePrevious(dataMask);
  const prevChartConfig = usePrevious(chartConfiguration);
  const prevSourceDatasources = usePrevious(sourceDatasources);

  useEffect(() => {
    // During auto-refresh, don't clear indicators - preserve previous state
    // Clear indicators when chart is loading/not showing (unless auto-refreshing)
    const shouldReset =
      !showIndicators && nativeIndicators.length > 0 && !isAutoRefreshing;

    const shouldRecalculate =
      sourceDatasources !== prevSourceDatasources ||
      chart?.queriesResponse?.[0]?.rejected_filters !==
        prevChart?.queriesResponse?.[0]?.rejected_filters ||
      chart?.queriesResponse?.[0]?.applied_filters !==
        prevChart?.queriesResponse?.[0]?.applied_filters ||
      nativeFilters !== prevNativeFilters ||
      viewerLockedFilterIds !== prevViewerLockedFilterIds ||
      chartLayoutItems !== prevChartLayoutItems ||
      dataMask !== prevDataMask ||
      prevChartConfig !== chartConfiguration;

    if (shouldReset) {
      setNativeIndicators(indicatorsInitialState);
    } else if (
      showIndicators &&
      (shouldRecalculate || nativeIndicators.length === 0)
    ) {
      const newIndicators = selectNativeIndicatorsForChart(
        nativeFilters,
        dataMask,
        chartId,
        chart,
        chartLayoutItems,
        chartConfiguration,
        sourceDatasources,
        viewerLockedFilterIds,
      );
      setNativeIndicators(newIndicators);
    }
  }, [
    chart,
    chartId,
    chartConfiguration,
    dataMask,
    isAutoRefreshing,
    nativeFilters,
    nativeIndicators.length,
    prevChart?.queriesResponse,
    sourceDatasources,
    prevSourceDatasources,
    prevChartConfig,
    prevChartStatus,
    prevDataMask,
    prevNativeFilters,
    viewerLockedFilterIds,
    prevViewerLockedFilterIds,
    showIndicators,
    chartLayoutItems,
    prevChartLayoutItems,
  ]);

  const indicators = useMemo(
    () =>
      uniqWith(
        sortByStatus([...dashboardIndicators, ...nativeIndicators]),
        (ind1, ind2) =>
          ind1.column === ind2.column &&
          ind1.name === ind2.name &&
          isEqual(ind1.path, ind2.path) &&
          (ind1.status !== IndicatorStatus.Applied ||
            ind2.status !== IndicatorStatus.Applied),
      ),
    [dashboardIndicators, nativeIndicators],
  );

  const appliedCrossFilterIndicators = useMemo(
    () =>
      indicators.filter(
        indicator => indicator.status === IndicatorStatus.CrossFilterApplied,
      ),
    [indicators],
  );
  const appliedIndicators = useMemo(
    () =>
      indicators.filter(
        indicator => indicator.status === IndicatorStatus.Applied,
      ),
    [indicators],
  );
  const filterCount =
    appliedIndicators.length + appliedCrossFilterIndicators.length;
  const incompatibleIndicators = chart?.form_data?.datasource?.endsWith(
    `__${DatasourceType.SemanticView}`,
  )
    ? indicators.filter(
        indicator => indicator.status === IndicatorStatus.Incompatible,
      )
    : [];
  const totalFilterCount = filterCount + incompatibleIndicators.length;

  if (!totalFilterCount && !hiddenFiltersCount) {
    return null;
  }

  return (
    <DetailsPanelPopover
      appliedCrossFilterIndicators={appliedCrossFilterIndicators}
      appliedIndicators={appliedIndicators}
      incompatibleIndicators={incompatibleIndicators}
      hiddenFiltersCount={hiddenFiltersCount}
      onHighlightFilterSource={onHighlightFilterSource}
      setPopoverVisible={setPopoverVisible}
      popoverVisible={popoverVisible}
      popoverPinned={popoverPinned}
      setPopoverPinned={setPopoverPinned}
      popoverTriggerRef={popoverTriggerRef}
    >
      <StyledFilterCount
        type="button"
        aria-label={
          // Only hidden filters narrow this chart: viewers get the count of
          // them and no number badge.
          !totalFilterCount
            ? getHiddenFiltersNoteText(hiddenFiltersCount)
            : incompatibleIndicators.length
              ? t('Filters (%s)', totalFilterCount)
              : t('Applied filters (%s)', filterCount)
        }
        aria-haspopup="true"
        aria-expanded={popoverVisible}
        ref={popoverTriggerRef}
        className={cx(
          'filter-counts',
          !!appliedCrossFilterIndicators.length && 'has-cross-filters',
        )}
        onClick={handleClick}
      >
        <Icons.FilterOutlined iconSize="m" />
        {totalFilterCount > 0 && (
          <StyledBadge
            data-test="applied-filter-count"
            className="applied-count"
            count={totalFilterCount}
            size="small"
            showZero
          />
        )}
      </StyledFilterCount>
    </DetailsPanelPopover>
  );
};

export default memo(FiltersBadge);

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
import { useCallback, useEffect, useMemo, useState } from 'react';
import { useDispatch, useSelector } from 'react-redux';
import { isEqual, pickBy } from 'lodash-es';
import { t } from '@apache-superset/core/translation';
import {
  DataMask,
  fetchTimeRange,
  Filter,
  NO_TIME_RANGE,
} from '@superset-ui/core';
import { useTheme } from '@apache-superset/core/theme';
import {
  Badge,
  Button,
  Flex,
  Icons,
  Popover,
  Typography,
} from '@superset-ui/core/components';
import { RootState } from 'src/dashboard/types';
import { getUrlParam } from 'src/utils/urlUtils';
import { URL_PARAMS } from 'src/constants';
import { setChartFilterOverride } from 'src/dashboard/actions/dashboardState';
import { triggerQuery } from 'src/components/Chart/chartAction';
import applyChartFilterOverrides, {
  ChartFilterOverrides,
} from 'src/dashboard/util/applyChartFilterOverrides';
import FilterValue from '../nativeFilters/FilterBar/FilterControls/FilterValue';

const SUPPORTED_TYPES = ['filter_select', 'filter_range', 'filter_time'];

/** What a filter sends to the query, ignoring unset keys. */
const queryPart = (mask?: DataMask) =>
  pickBy(mask?.extraFormData ?? {}, value => value !== undefined);

/** The dashboard value as a viewer reads it, not as it was saved. */
function GlobalValue({ filter, mask }: { filter: Filter; mask?: DataMask }) {
  const { value, label } = mask?.filterState ?? {};
  const [dates, setDates] = useState<string>();
  const timeRange =
    filter.filterType === 'filter_time' && !label && value !== NO_TIME_RANGE
      ? value
      : undefined;
  useEffect(() => {
    let stale = false;
    setDates(undefined);
    if (timeRange) {
      fetchTimeRange(timeRange).then(response => {
        // "2026-01-01 ≤ col < 2026-02-01" names a column the viewer never sees
        if (!stale) setDates(response.value?.replace(' ≤ col < ', ' to '));
      });
    }
    return () => {
      stale = true;
    };
  }, [timeRange]);
  const text =
    label ?? dates ?? (Array.isArray(value) ? value.join(', ') : value);
  const noFilter = t('No filter');
  return (
    <Typography.Text type="secondary" ellipsis={{ tooltip: text }}>
      {t('Applied globally: %s', text || noFilter)}
    </Typography.Text>
  );
}

/**
 * Popover body, mounted only while open so every opening starts from what the
 * chart shows. Picks stay local until applied, like the filter bar.
 */
function ChartFiltersPanel({
  chartId,
  filters,
  onDone,
}: {
  chartId: number;
  filters: Filter[];
  onDone: () => void;
}) {
  const dispatch = useDispatch();
  const dataMask = useSelector((state: RootState) => state.dataMask);
  const overrides = useSelector(
    (state: RootState) => state.dashboardState.chartFilterOverrides?.[chartId],
  );
  const [drafts, setDrafts] = useState<ChartFilterOverrides>({});

  const applied = useMemo(
    () => applyChartFilterOverrides(dataMask, overrides),
    [dataMask, overrides],
  );
  // parent filters narrow their children by what is picked here
  const selected = useMemo(
    () => applyChartFilterOverrides(applied, drafts),
    [applied, drafts],
  );
  const changed = filters.filter(
    ({ id }) => !isEqual(queryPart(selected[id]), queryPart(applied[id])),
  );

  const setDraft = useCallback(
    ({ id }: { id: string }, mask: DataMask) =>
      setDrafts(current => ({
        ...current,
        [id]: { ...current[id], ...mask },
      })),
    [],
  );

  const commit = () => {
    dispatch(triggerQuery(true, chartId));
    onDone();
  };
  const apply = () => {
    changed.forEach(({ id }) => {
      const { extraFormData, filterState, ownState } = selected[id];
      const isGlobal = isEqual(
        queryPart(selected[id]),
        queryPart(dataMask[id]),
      );
      dispatch(
        setChartFilterOverride(
          chartId,
          id,
          isGlobal ? undefined : { extraFormData, filterState, ownState },
        ),
      );
    });
    commit();
  };

  return (
    <Flex vertical gap="middle" css={{ width: 300 }}>
      <Flex
        vertical
        gap="middle"
        css={{ maxHeight: '60vh', overflowY: 'auto' }}
      >
        {filters.map(filter => (
          <Flex vertical gap="small" key={filter.id}>
            <Typography.Text strong>{filter.name}</Typography.Text>
            <GlobalValue filter={filter} mask={dataMask[filter.id]} />
            <FilterValue
              filter={{ ...filter, dataMask: selected[filter.id] }}
              dataMaskSelected={selected}
              onFilterSelectionChange={setDraft}
            />
            {overrides?.[filter.id] && (
              <Button
                buttonStyle="link"
                buttonSize="small"
                onClick={() => {
                  dispatch(setChartFilterOverride(chartId, filter.id));
                  commit();
                }}
              >
                {t('Reset to dashboard value')}
              </Button>
            )}
          </Flex>
        ))}
      </Flex>
      <Button buttonSize="small" disabled={!changed.length} onClick={apply}>
        {t('Apply to this chart')}
      </Button>
    </Flex>
  );
}

/**
 * Header icon that lets a viewer give one chart its own value for the
 * dashboard filters that apply to it. Nothing is saved.
 */
export default function ChartFilters({ chartId }: { chartId: number }) {
  const theme = useTheme();
  const [open, setOpen] = useState(false);
  const nativeFilters = useSelector(
    (state: RootState) => state.nativeFilters?.filters,
  );
  const isOverridden = useSelector(
    (state: RootState) =>
      Object.keys(state.dashboardState.chartFilterOverrides?.[chartId] ?? {})
        .length > 0,
  );

  // with a single chart, the filter bar already does the same thing
  const hasOtherCharts = useSelector(
    (state: RootState) => Object.keys(state.charts ?? {}).length > 1,
  );

  const filters = Object.values(nativeFilters ?? {}).filter(
    (filter): filter is Filter =>
      'filterType' in filter &&
      SUPPORTED_TYPES.includes(filter.filterType ?? '') &&
      !!filter.chartsInScope?.includes(chartId),
  );
  if (
    // a host that hid the filter bar hid the filters: do not offer them here
    getUrlParam(URL_PARAMS.showFilters) === false ||
    !hasOtherCharts ||
    !filters.length
  ) {
    return null;
  }

  return (
    <Popover
      open={open}
      onOpenChange={setOpen}
      destroyOnHidden
      trigger="click"
      placement="bottomRight"
      content={
        <ChartFiltersPanel
          chartId={chartId}
          filters={filters}
          onDone={() => setOpen(false)}
        />
      }
    >
      <Button
        buttonStyle="link"
        buttonSize="xsmall"
        aria-label={
          isOverridden
            ? t('Chart filters (differs from dashboard)')
            : t('Chart filters')
        }
      >
        <Badge dot={isOverridden}>
          <Icons.FilterOutlined
            iconSize="m"
            iconColor={isOverridden ? theme.colorPrimary : undefined}
          />
        </Badge>
      </Button>
    </Popover>
  );
}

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
import { FC, useMemo } from 'react';
import { useSelector } from 'react-redux';
import { css, useTheme } from '@apache-superset/core/theme';
import { t, tn } from '@apache-superset/core/translation';
import { Tooltip } from '@superset-ui/core/components';
import { Icons } from '@superset-ui/core/components/Icons';
import { extendedDayjs } from '@superset-ui/core/utils/dates';
import { RootState } from 'src/dashboard/types';
import { useSliceIds } from 'src/dashboard/stores';
import { useCurrentTime } from '../../hooks/useCurrentTime';

// cached_dttm is UTC: newer cache entries end in +00:00, older ones carry no
// zone at all, which Date.parse would otherwise read as local time.
const parseUtcMs = (dttm: unknown): number =>
  typeof dttm === 'string'
    ? Date.parse(/(Z|[+-]\d{2}:?\d{2})$/i.test(dttm) ? dttm : `${dttm}Z`)
    : NaN;

export interface CacheFreshnessIndicatorProps {
  userCanEdit: boolean;
}

/**
 * Shows how old the cached chart data on this dashboard is. Renders nothing
 * unless at least one loaded chart was served from cache.
 */
export const CacheFreshnessIndicator: FC<CacheFreshnessIndicatorProps> = ({
  userCanEdit,
}) => {
  const theme = useTheme();
  const sliceIds = useSliceIds();
  const charts = useSelector((state: RootState) => state.charts);
  const { cachedCount, freshCount, oldestCachedMs, neverExpireCount } =
    useMemo(() => {
      let cached = 0;
      let fresh = 0;
      let neverExpire = 0;
      let oldest = Infinity;
      sliceIds.forEach(id => {
        const chart = charts[id];
        if (
          !chart?.queriesResponse ||
          (chart.chartStatus !== 'success' && chart.chartStatus !== 'rendered')
        ) {
          return;
        }
        let servedFromCache = false;
        let chartOldest = Infinity;
        chart.queriesResponse.forEach(q => {
          if (q.is_cached === true) {
            servedFromCache = true;
            const ms = parseUtcMs(q.cached_dttm);
            if (Number.isFinite(ms)) {
              chartOldest = Math.min(chartOldest, ms);
            }
          }
        });
        if (Number.isFinite(chartOldest)) {
          cached += 1;
          oldest = Math.min(oldest, chartOldest);
        } else if (!servedFromCache) {
          fresh += 1;
        }
        if (chart.queriesResponse.some(q => q.cache_timeout === 0)) {
          neverExpire += 1;
        }
      });
      return {
        cachedCount: cached,
        freshCount: fresh,
        oldestCachedMs: cached ? oldest : null,
        neverExpireCount: neverExpire,
      };
    }, [sliceIds, charts]);
  // The label reads in minutes or coarser, so tick once a minute and restart
  // the clock whenever the oldest cached chart changes.
  const now = useCurrentTime(cachedCount > 0, oldestCachedMs, 60_000);

  if (oldestCachedMs === null) {
    return null;
  }

  const label = t(
    'Cached data: up to %s old',
    extendedDayjs(oldestCachedMs).from(now, true),
  );
  const lines = [
    tn(
      '%s loaded chart served from cache',
      '%s loaded charts served from cache',
      cachedCount,
      cachedCount,
    ),
  ];
  if (freshCount > 0) {
    lines.push(
      tn(
        '%s loaded chart freshly queried',
        '%s loaded charts freshly queried',
        freshCount,
        freshCount,
      ),
    );
  }
  if (userCanEdit && neverExpireCount > 0) {
    lines.push(
      tn(
        '%s chart has a cache timeout of 0, so its cached data never expires.',
        '%s charts have a cache timeout of 0, so their cached data never expires.',
        neverExpireCount,
        neverExpireCount,
      ),
    );
  }

  return (
    <Tooltip
      title={lines.map(line => (
        <div key={line}>{line}</div>
      ))}
      placement="bottom"
      trigger={['hover', 'focus']}
    >
      {/* A plain button so keyboard users can focus it to read the tooltip;
          it has no click action of its own. */}
      <button
        type="button"
        data-test="cache-freshness-indicator"
        aria-label={[label, ...lines].join('. ')}
        css={css`
          display: inline-flex;
          align-items: center;
          column-gap: ${theme.marginXXS}px;
          padding: 0;
          border: none;
          background: transparent;
          cursor: default;
          color: ${theme.colorTextSecondary};
          font-size: ${theme.fontSizeSM}px;
          white-space: nowrap;
        `}
      >
        <Icons.ClockCircleOutlined iconSize="s" />
        {label}
      </button>
    </Tooltip>
  );
};

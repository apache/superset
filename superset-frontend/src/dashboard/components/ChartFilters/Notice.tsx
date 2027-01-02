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
import { useDispatch, useSelector } from 'react-redux';
import { t, tn } from '@apache-superset/core/translation';
import {
  Button,
  Flex,
  Tooltip,
  Typography,
} from '@superset-ui/core/components';
import { RootState } from 'src/dashboard/types';
import { setChartFilterOverride } from 'src/dashboard/actions/dashboardState';
import { triggerQuery } from 'src/components/Chart/chartAction';

/** Filter bar line saying how many charts have their own filter values. */
export default function ChartFiltersNotice() {
  const dispatch = useDispatch();
  const overrides = useSelector(
    (state: RootState) => state.dashboardState?.chartFilterOverrides,
  );
  const slices = useSelector((state: RootState) => state.sliceEntities?.slices);
  const charts = Object.entries(overrides ?? {}).filter(
    ([, filters]) => Object.keys(filters).length > 0,
  );
  if (!charts.length) return null;

  const resetAll = () =>
    charts.forEach(([chartId, filters]) => {
      Object.keys(filters).forEach(filterId => {
        dispatch(setChartFilterOverride(Number(chartId), filterId));
      });
      dispatch(triggerQuery(true, Number(chartId)));
    });
  const names = charts
    .map(([chartId]) => slices?.[Number(chartId)]?.slice_name ?? chartId)
    .join(', ');

  return (
    <Flex align="center" justify="center" gap="small" wrap>
      <Tooltip title={names}>
        <Typography.Text type="secondary">
          {tn(
            '%s chart differs from global',
            '%s charts differ from global',
            charts.length,
            charts.length,
          )}
        </Typography.Text>
      </Tooltip>
      <Button buttonStyle="link" buttonSize="small" onClick={resetAll}>
        {t('Reset all to global')}
      </Button>
    </Flex>
  );
}

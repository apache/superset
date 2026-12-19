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

import { t } from '@apache-superset/core/translation';
import { css, styled } from '@apache-superset/core/theme';
import {
  extendedDayjs as dayjs,
  fDuration,
} from '@superset-ui/core/utils/dates';
import { useCallback, useEffect, useMemo } from 'react';
import { Link, useParams } from 'react-router-dom';
import { Label, Tooltip } from '@superset-ui/core/components';
import { ListView, type ListViewColumn } from 'src/components';
import SubMenu from 'src/features/home/SubMenu';
import withToasts from 'src/components/MessageToasts/withToasts';
import AlertStatusIcon from 'src/features/alerts/components/AlertStatusIcon';
import {
  useListViewResource,
  useSingleViewResource,
} from 'src/views/CRUD/hooks';
import { AlertObject, LogObject } from 'src/features/alerts/types';
import { AnnotationObject } from 'src/features/annotations/types';

const PAGE_SIZE = 25;

// Defined at module scope so the cells keep a stable component type across
// renders; nested definitions would remount the cells on every render
// (see #45312).
function ExecutionLogStateCell({
  state,
  isReportEnabled,
}: {
  state: string;
  isReportEnabled: boolean;
}) {
  return <AlertStatusIcon state={state} isReportEnabled={isReportEnabled} />;
}

function ExecutionLogDurationCell({
  row: {
    original: { start_dttm: startDttm, end_dttm: endDttm },
  },
}: {
  row: { original: LogObject };
}) {
  return (
    <Label monospace>
      {fDuration(new Date(startDttm).getTime(), new Date(endDttm).getTime())}
    </Label>
  );
}

function ExecutionLogErrorCell({
  row: {
    original: { error_message = '' },
  },
}: {
  row: { original: LogObject };
}) {
  return (
    <Tooltip title={error_message} placement="topLeft">
      <span>{error_message}</span>
    </Tooltip>
  );
}

const StyledHeader = styled.div`
  ${({ theme }) => css`
    display: flex;
    flex-direction: row;

    a,
    Link {
      margin-left: ${theme.sizeUnit * 4}px;
      font-size: ${theme.fontSizeSM};
      font-weight: ${theme.fontWeightNormal};
      text-decoration: underline;
    }
  `}
`;

interface ExecutionLogProps {
  addDangerToast: (msg: string) => void;
  addSuccessToast: (msg: string) => void;
  isReportEnabled: boolean;
}

function ExecutionLog({
  addDangerToast,
  addSuccessToast,
  isReportEnabled,
}: ExecutionLogProps) {
  const { alertId }: any = useParams();
  const {
    state: { loading, resourceCount: logCount, resourceCollection: logs },
    fetchData,
  } = useListViewResource<LogObject>(
    `report/${alertId}/log`,
    t('log'),
    addDangerToast,
    false,
  );
  const {
    state: { loading: alertLoading, resource: alertResource },
    fetchResource,
  } = useSingleViewResource<AlertObject>(
    'report',
    t('reports'),
    addDangerToast,
  );

  useEffect(() => {
    if (alertId !== null && !alertLoading) {
      fetchResource(alertId);
    }
  }, [alertId]);

  // Stable across renders so the state cell is not recreated (see #45312).
  const renderStateCell = useCallback(
    ({
      row: {
        original: { state },
      },
    }: {
      row: { original: LogObject };
    }) => (
      <ExecutionLogStateCell state={state} isReportEnabled={isReportEnabled} />
    ),
    [isReportEnabled],
  );

  const initialSort = [{ id: 'start_dttm', desc: true }];
  const columns = useMemo<ListViewColumn<LogObject>[]>(
    () => [
      {
        Cell: renderStateCell,
        accessor: 'state',
        Header: t('State'),
        layout: 'statusIcon',
        disableSortBy: true,
        id: 'state',
      },
      {
        Cell: ({
          row: {
            original: { uuid: executionId },
          },
        }: any) => (executionId ? executionId.slice(0, 6) : 'none'),
        accessor: 'uuid',
        Header: t('Execution ID'),
        layout: 'text',
        disableSortBy: true,
        id: 'uuid',
      },
      {
        Cell: ({
          row: {
            original: { scheduled_dttm: scheduledDttm },
          },
        }: any) =>
          dayjs(new Date(scheduledDttm)).format('YYYY-MM-DD hh:mm:ss a'),
        accessor: 'scheduled_dttm',
        Header: t('Scheduled at (UTC)'),
        id: 'scheduled_dttm',
        layout: 'timestamp',
      },
      {
        Cell: ({
          row: {
            original: { start_dttm: startDttm },
          },
        }: {
          row: { original: AnnotationObject };
        }) => dayjs(new Date(startDttm)).format('YYYY-MM-DD hh:mm:ss a'),
        Header: t('Start at (UTC)'),
        accessor: 'start_dttm',
        id: 'start_dttm',
        layout: 'timestamp',
      },
      {
        Cell: ExecutionLogDurationCell,
        Header: t('Duration'),
        disableSortBy: true,
        id: 'duration',
        layout: 'timer',
      },
      {
        accessor: 'value',
        Header: t('Value'),
        id: 'value',
        layout: 'count',
      },
      {
        accessor: 'error_message',
        Header: t('Error message'),
        Cell: ExecutionLogErrorCell,
        id: 'error_message',
        layout: 'longtext',
      },
    ],
    [renderStateCell],
  );
  const path = `/${isReportEnabled ? 'report' : 'alert'}/list/`;
  const ALERT_TEXT = t('Alert');
  const REPORT_TEXT = t('Report');

  return (
    <>
      <SubMenu
        name={
          <StyledHeader>
            <span>
              {alertResource
                ? alertResource.type === 'Alert'
                  ? `${ALERT_TEXT}:`
                  : alertResource.type === 'Report'
                    ? `${REPORT_TEXT}:`
                    : null
                : null}{' '}
              {alertResource?.name}
            </span>
            <span>
              <Link to={path}>{t('Back to all')}</Link>
            </span>
            {!isReportEnabled && (
              <span>
                <Link to={`/alert/${alertId}/log/history/`}>
                  {t('Alert History Chart')}
                </Link>
              </span>
            )}
          </StyledHeader>
        }
      />
      <ListView<LogObject>
        className="execution-log-list-view"
        columns={columns}
        count={logCount}
        data={logs}
        fetchData={fetchData}
        initialSort={initialSort}
        loading={loading}
        addDangerToast={addDangerToast}
        addSuccessToast={addSuccessToast}
        refreshData={() => {}}
        pageSize={PAGE_SIZE}
      />
    </>
  );
}

export default withToasts(ExecutionLog);

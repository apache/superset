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
import { useMemo } from 'react';
import { t } from '@apache-superset/core/translation';
import { css, styled } from '@apache-superset/core/theme';
import SubMenu, { SubMenuProps } from 'src/features/home/SubMenu';
import { useListViewResource } from 'src/views/CRUD/hooks';
import { useToasts } from 'src/components/MessageToasts/withToasts';
import {
  ListView,
  type ListViewColumn,
  ListViewFilterOperator,
  type ListViewFilter,
} from 'src/components/ListView';
import { Typography } from '@superset-ui/core/components';
import { fetchUserOptions } from 'src/features/groups/utils';
import { JsonModal } from 'src/components/JsonModal';
import { safeJsonObjectParse } from 'src/components/JsonModal/utils';

export type ActionLogObject = {
  user: {
    username: string;
    first_name?: string;
    last_name?: string;
  };

  action: string;
  dttm: string | null;
  dashboard_id?: number;
  slice_id?: number;
  json?: string;
  duration_ms?: number;
  referrer?: string;
};

const PAGE_SIZE = 25;

const JsonCellTrigger = styled.div`
  > [role='button'] {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    cursor: pointer;
  }
`;

function ActionLogList() {
  const { addDangerToast, addSuccessToast } = useToasts();
  const initialSort = [{ id: 'dttm', desc: true }];
  const subMenuButtons: SubMenuProps['buttons'] = [];

  const {
    state: {
      loading,
      resourceCount: LogsCount,
      resourceCollection: Logs,
      bulkSelectEnabled,
    },
    fetchData,
    refreshData,
    toggleBulkSelect,
  } = useListViewResource<ActionLogObject>(
    'log',
    // i18n: the record of user actions listed in the Action Log view; not a
    // logarithm and not a login
    t('Log'),
    addDangerToast,
    false,
  );
  const filters: ListViewFilter[] = useMemo(
    () => [
      {
        Header: t('Users'),
        key: 'user',
        id: 'user',
        input: 'select',
        operator: ListViewFilterOperator.RelationOneMany,
        unfilteredLabel: t('All'),
        fetchSelects: async (
          filterValue: string,
          page: number,
          pageSize: number,
        ) => fetchUserOptions(filterValue, page, pageSize, addDangerToast),
      },
      {
        Header: t('Dashboard Id'),
        key: 'dashboard_id',
        id: 'dashboard_id',
        input: 'text',
        operator: ListViewFilterOperator.Equals,
        numeric: true,
      },
      {
        Header: t('Slice Id'),
        key: 'slice_id',
        id: 'slice_id',
        input: 'text',
        operator: ListViewFilterOperator.Equals,
        numeric: true,
      },
      {
        Header: t('Action'),
        key: 'action',
        id: 'action',
        input: 'text',
        operator: ListViewFilterOperator.Contains,
      },
      {
        Header: t('JSON'),
        key: 'json',
        id: 'json',
        input: 'text',
        operator: ListViewFilterOperator.Contains,
      },
      {
        Header: t('dttm'),
        key: 'dttm',
        id: 'dttm',
        input: 'datetime_range',
        operator: ListViewFilterOperator.Between,
        dateFilterValueType: 'iso',
      },
      {
        Header: t('Referrer'),
        key: 'referrer',
        id: 'referrer',
        input: 'text',
        operator: ListViewFilterOperator.Equals,
      },
      {
        Header: t('Duration Ms'),
        key: 'duration_ms',
        id: 'duration_ms',
        input: 'text',
        operator: ListViewFilterOperator.Equals,
        numeric: true,
      },
    ],
    [],
  );

  const columns = useMemo<ListViewColumn<ActionLogObject>[]>(
    () => [
      {
        accessor: 'action',
        Header: t('Action'),
        layout: 'text',
        Cell: ({
          row: {
            original: { action },
          },
        }: any) => <span>{action}</span>,
      },
      {
        accessor: 'user',
        Header: t('User'),
        layout: 'text',
        // The log API only orders by scalar fields (e.g. `user.username`),
        // not the `user` relationship itself.
        disableSortBy: true,
        Cell: ({
          row: {
            original: { user },
          },
        }: any) => {
          const username = user?.username ?? '';
          const fullName = [user?.first_name, user?.last_name]
            .filter(Boolean)
            .join(' ');

          const displayName = fullName || username;

          return (
            <Typography.Text
              ellipsis={fullName ? { tooltip: { title: username } } : true}
            >
              {displayName}
            </Typography.Text>
          );
        },
      },

      {
        accessor: 'duration_ms',
        Header: t('Duration Ms'),
        layout: 'count',

        Cell: ({
          row: {
            original: { duration_ms },
          },
        }: any) => <span>{duration_ms}</span>,
      },
      {
        accessor: 'dashboard_id',
        Header: t('Dashboard Id'),
        layout: 'count',
        hidden: false,
        Cell: ({
          row: {
            original: { dashboard_id },
          },
        }: any) => <span>{dashboard_id}</span>,
      },
      {
        accessor: 'slice_id',
        Header: t('Slice Id'),
        layout: 'count',
        hidden: false,
        Cell: ({
          row: {
            original: { slice_id },
          },
        }: any) => <span>{slice_id}</span>,
      },
      {
        accessor: 'json',
        Header: t('JSON'),
        layout: 'longtext',

        Cell: ({
          row: {
            original: { json },
          },
        }: any) => {
          const jsonObject = safeJsonObjectParse(json);
          if (jsonObject) {
            return (
              <JsonCellTrigger>
                <JsonModal
                  modalTitle={t('JSON')}
                  jsonObject={jsonObject}
                  jsonValue={json}
                  wrapContent={false}
                />
              </JsonCellTrigger>
            );
          }
          return (
            <Typography.Text
              css={css`
                .ant-typography-copy {
                  visibility: hidden;
                }
                &:hover .ant-typography-copy {
                  visibility: visible;
                }
              `}
              copyable={!!json}
              ellipsis={{
                tooltip: {
                  styles: { root: { maxWidth: '900px' } },
                  title: json,
                },
              }}
            >
              {json}
            </Typography.Text>
          );
        },
      },

      {
        accessor: 'referrer',
        Header: t('Referrer'),
        layout: 'text',

        Cell: ({
          row: {
            original: { referrer },
          },
        }: any) => (
          <Typography.Text
            css={css`
              .ant-typography-copy {
                visibility: hidden;
              }
              &:hover .ant-typography-copy {
                visibility: visible;
              }
            `}
            copyable={!!referrer}
            ellipsis={{
              tooltip: {
                styles: { root: { maxWidth: '580px' } },
                title: referrer,
              },
            }}
          >
            {referrer}
          </Typography.Text>
        ),
      },
      {
        accessor: 'dttm',
        Header: t('Dttm'),
        layout: 'timestamp',
        Cell: ({
          row: {
            original: { dttm },
          },
        }: any) => <span>{dttm}</span>,
      },
    ],
    [],
  );

  const emptyState = {
    title: t('No Logs yet'),
    image: 'filter-results.svg',
  };

  return (
    <>
      <SubMenu name={t('Action Logs')} buttons={subMenuButtons} />
      <ListView<ActionLogObject>
        className="action-log-view"
        columns={columns}
        count={LogsCount}
        data={Logs}
        fetchData={fetchData}
        filters={filters}
        initialSort={initialSort}
        loading={loading}
        pageSize={PAGE_SIZE}
        bulkSelectEnabled={bulkSelectEnabled}
        disableBulkSelect={toggleBulkSelect}
        addDangerToast={addDangerToast}
        addSuccessToast={addSuccessToast}
        emptyState={emptyState}
        refreshData={refreshData}
      />
    </>
  );
}

export default ActionLogList;

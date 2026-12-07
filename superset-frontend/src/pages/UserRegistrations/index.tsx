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

import { useCallback, useMemo, useState } from 'react';
import { t } from '@apache-superset/core/translation';
import { SupersetClient } from '@superset-ui/core';
import { useListViewResource } from 'src/views/CRUD/hooks';
import { useToasts } from 'src/components/MessageToasts/withToasts';
import {
  ListViewFilters,
  ListViewFilterOperator,
  ListView,
  type ListViewColumn,
} from 'src/components';
import { DeleteModal } from '@superset-ui/core/components';
import { ActionProps, ActionsBar } from 'src/components/ListView/ActionsBar';
import SubMenu from 'src/features/home/SubMenu';

const PAGE_SIZE = 25;

export type UserRegistration = {
  id: number;
  username: string;
  first_name: string;
  last_name: string;
  email: string;
  registration_date: string;
};

// Defined at module scope so the actions cell keeps a stable component type
// across renders; a nested definition would remount the cell on every render
// (see #45312).
function UserRegistrationActionsCell({
  registration,
  onDelete,
}: {
  registration: UserRegistration;
  onDelete: (registration: UserRegistration) => void;
}) {
  const actions = [
    {
      label: 'registrations-list-delete-action',
      tooltip: t('Delete user registration'),
      placement: 'bottom',
      icon: 'DeleteOutlined',
      onClick: () => {
        onDelete(registration);
      },
    },
  ];
  return <ActionsBar actions={actions as ActionProps[]} />;
}

export default function UserRegistrations() {
  const { addSuccessToast, addDangerToast } = useToasts();
  const [
    userRegistrationCurrentlyDeleting,
    setUserRegistrationCurrentlyDeleting,
  ] = useState<UserRegistration | null>(null);

  const {
    state: {
      loading,
      resourceCount: registrationsCount,
      resourceCollection: registrations,
    },
    refreshData,
    fetchData,
  } = useListViewResource<UserRegistration>(
    'security/user_registrations',
    t('User Registrations'),
    addDangerToast,
  );

  const handleUserRegistrationDelete = async ({
    id,
    username,
  }: UserRegistration) => {
    try {
      await SupersetClient.delete({
        endpoint: `/api/v1/security/user_registrations/${id}`,
      });
      refreshData();
      setUserRegistrationCurrentlyDeleting(null);
      addSuccessToast(t('Deleted user registration for user: %s', username));
    } catch (error) {
      addDangerToast(
        t('There was an issue deleting registration for user: %s', username),
      );
    }
  };

  const initialSort = [{ id: 'registration_date', desc: true }];

  // Stable across renders so the actions cell is not recreated (see #45312).
  const renderActionsCell = useCallback(
    ({ row: { original } }: any) => (
      <UserRegistrationActionsCell
        registration={original}
        onDelete={setUserRegistrationCurrentlyDeleting}
      />
    ),
    [],
  );

  const columns = useMemo<ListViewColumn<UserRegistration>[]>(
    () => [
      {
        accessor: 'username',
        id: 'username',
        Header: t('Username'),
        layout: 'title',
        Cell: ({ row: { original } }: any) => original.username,
      },
      {
        accessor: 'first_name',
        id: 'first_name',
        Header: t('First name'),
        layout: 'text',
        Cell: ({ row: { original } }: any) => original.first_name,
      },
      {
        accessor: 'last_name',
        id: 'last_name',
        Header: t('Last name'),
        layout: 'text',
        Cell: ({ row: { original } }: any) => original.last_name,
      },
      {
        accessor: 'email',
        id: 'email',
        Header: t('Email'),
        layout: 'text',
        Cell: ({ row: { original } }: any) => original.email,
      },
      {
        accessor: 'registration_date',
        id: 'registration_date',
        Header: t('Registration date'),
        layout: 'timestamp',
        Cell: ({ row: { original } }: any) => original.registration_date,
      },
      {
        id: 'actions',
        Header: t('Actions'),
        Cell: renderActionsCell,
        hidden: false,
        disableSortBy: true,
        layout: 'actions',
      },
    ],
    [],
  );

  const filters: ListViewFilters = useMemo(
    () => [
      {
        Header: t('Search'),
        key: 'search',
        id: 'username',
        input: 'search',
        operator: ListViewFilterOperator.UserRegistrationAllText,
        placeholder: t('Search'),
        toolTipDescription: t(
          'Searches username, first name, last name and email',
        ),
      },
      {
        Header: t('Registration date'),
        key: 'registration_date',
        id: 'registration_date',
        input: 'datetime_range',
        operator: ListViewFilterOperator.Between,
        dateFilterValueType: 'iso',
      },
    ],
    [],
  );

  const emptyState = {
    title: t('No user registrations yet'),
    image: 'filter-results.svg',
  };

  return (
    <>
      <SubMenu name={t('User registrations')} />
      {userRegistrationCurrentlyDeleting && (
        <DeleteModal
          description={t(
            'This action will permanently delete the user registration.',
          )}
          onConfirm={() => {
            if (userRegistrationCurrentlyDeleting) {
              handleUserRegistrationDelete(userRegistrationCurrentlyDeleting);
            }
          }}
          onHide={() => setUserRegistrationCurrentlyDeleting(null)}
          open
          title={t('Delete user registration?')}
        />
      )}
      <ListView<UserRegistration>
        className="user-registrations-list-view"
        columns={columns}
        count={registrationsCount}
        data={registrations}
        fetchData={fetchData}
        refreshData={refreshData}
        addDangerToast={addDangerToast}
        addSuccessToast={addSuccessToast}
        filters={filters}
        initialSort={initialSort}
        loading={loading}
        pageSize={PAGE_SIZE}
        emptyState={emptyState}
      />
    </>
  );
}

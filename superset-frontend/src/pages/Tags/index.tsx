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
import { styled } from '@apache-superset/core/theme';
import { isFeatureEnabled, FeatureFlag } from '@superset-ui/core';
import {
  Actions,
  createErrorHandler,
  createFetchRelated,
} from 'src/views/CRUD/utils';
import { useListViewResource, useFavoriteStatus } from 'src/views/CRUD/hooks';
import {
  ActionButton,
  ConfirmStatusChange,
  FaveStar,
} from '@superset-ui/core/components';
import {
  Tag as AntdTag,
  ListView,
  type ListViewColumn,
  ModifiedInfo,
  ListViewFilterOperator as FilterOperator,
  type ListViewFilter,
  type ListViewFilters,
  type ListViewProps,
} from 'src/components';
import SubMenu, { SubMenuProps } from 'src/features/home/SubMenu';
import { dangerouslyGetItemDoNotUse } from 'src/utils/localStorageHelpers';
import withToasts from 'src/components/MessageToasts/withToasts';
import { Icons } from '@superset-ui/core/components/Icons';
import { Link } from 'react-router-dom';
import { deleteTags } from 'src/features/tags/tags';
import { QueryObjectColumns, Tag } from 'src/views/CRUD/types';
import TagModal from 'src/features/tags/TagModal';

const PAGE_SIZE = 25;

// A long tag name ellipsizes inside its pill instead of clipping the pill.
const TitleTag = styled(AntdTag)`
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  vertical-align: middle;
`;

// The cell components below live at module scope so each column keeps a
// stable component type across renders; a definition nested in TagList would
// remount the cells on every render (see #45312).
function TagNameCell({ row: { original } }: { row: { original: Tag } }) {
  return (
    <TitleTag>
      <Link to={`/all_entities/?id=${original.id}`}>{original.name}</Link>
    </TitleTag>
  );
}

function TagModifiedCell({ row: { original } }: { row: { original: Tag } }) {
  return (
    <ModifiedInfo
      date={original.changed_on_delta_humanized}
      user={original.changed_by}
    />
  );
}

function TagActionsCell({
  tag,
  canDelete,
  canEdit,
  onDelete,
  onEdit,
}: {
  tag: Tag;
  canDelete: boolean;
  canEdit: boolean;
  onDelete: (tags: Tag[]) => void;
  onEdit: (tag: Tag) => void;
}) {
  return (
    <Actions className="actions">
      {canDelete && (
        <ConfirmStatusChange
          title={t('Please confirm')}
          description={
            <>
              {t('Are you sure you want to delete')} <b>{tag.name}</b>?
            </>
          }
          onConfirm={() => onDelete([tag])}
        >
          {confirmDelete => (
            <ActionButton
              label={t('Delete')}
              tooltip={t('Delete')}
              placement="bottom"
              icon={
                <Icons.DeleteOutlined
                  data-test="dashboard-list-trash-icon"
                  iconSize="l"
                />
              }
              onClick={confirmDelete}
            />
          )}
        </ConfirmStatusChange>
      )}
      {canEdit && (
        <ActionButton
          label={t('Edit')}
          tooltip={t('Edit')}
          placement="bottom"
          icon={<Icons.EditOutlined data-test="edit-alt" iconSize="l" />}
          onClick={() => onEdit(tag)}
        />
      )}
    </Actions>
  );
}

interface TagListProps {
  addDangerToast: (msg: string) => void;
  addSuccessToast: (msg: string) => void;
  user: {
    userId: string | number;
    firstName: string;
    lastName: string;
  };
}

function TagList(props: TagListProps) {
  const { addDangerToast, addSuccessToast, user } = props;
  const { userId } = user;

  const initialFilters = useMemo(
    () => [
      {
        id: 'type',
        operator: 'custom_tag',
        value: true,
      },
    ],
    [],
  );

  const {
    state: {
      loading,
      resourceCount: tagCount,
      resourceCollection: tags,
      bulkSelectEnabled,
    },
    hasPerm,
    fetchData,
    toggleBulkSelect,
    refreshData,
  } = useListViewResource<Tag>(
    'tag',
    t('tag'),
    addDangerToast,
    undefined,
    undefined,
    initialFilters,
  );

  const [showTagModal, setShowTagModal] = useState<boolean>(false);
  const [tagToEdit, setTagToEdit] = useState<Tag | null>(null);
  const tagIds = useMemo(() => tags.map(c => c.id), [tags]);
  const [saveFavoriteStatus, favoriteStatus] = useFavoriteStatus(
    'tag',
    tagIds,
    addDangerToast,
  );

  // TODO: Fix usage of localStorage keying on the user id
  const userKey = dangerouslyGetItemDoNotUse(userId?.toString(), null);

  const canDelete = hasPerm('can_write');
  const canEdit = hasPerm('can_write');

  const initialSort = [{ id: 'changed_on_delta_humanized', desc: true }];

  const handleTagsDelete = useCallback(
    (tags: Tag[]) => {
      deleteTags(
        tags,
        (msg: string) => {
          addSuccessToast(msg);
          refreshData();
        },
        msg => {
          addDangerToast(msg);
          refreshData();
        },
      );
    },
    [addSuccessToast, addDangerToast, refreshData],
  );

  const handleTagEdit = useCallback((tag: Tag) => {
    setShowTagModal(true);
    setTagToEdit(tag);
  }, []);

  const emptyState = {
    title: t('No Tags created'),
    image: 'dashboard.svg',
    description: t(
      'Create a new tag and assign it to existing entities like charts or dashboards',
    ),
    buttonAction: () => setShowTagModal(true),
    buttonIcon: <Icons.PlusOutlined iconSize="m" data-test="add-rule-empty" />,
    buttonText: t('Create a new Tag'),
  };

  // Stable renderers so the columns do not define components during render.
  const renderFaveStarCell = useCallback(
    ({ row: { original } }: { row: { original: Tag } }) =>
      userId && (
        <FaveStar
          itemId={original.id}
          saveFaveStar={saveFavoriteStatus}
          isStarred={favoriteStatus[original.id]}
        />
      ),
    [userId, saveFavoriteStatus, favoriteStatus],
  );

  const renderActionsCell = useCallback(
    ({ row: { original } }: { row: { original: Tag } }) => (
      <TagActionsCell
        tag={original}
        canDelete={canDelete}
        canEdit={canEdit}
        onDelete={handleTagsDelete}
        onEdit={handleTagEdit}
      />
    ),
    [canDelete, canEdit, handleTagsDelete, handleTagEdit],
  );

  const columns = useMemo<ListViewColumn<Tag>[]>(
    () => [
      {
        Cell: renderFaveStarCell,
        Header: '',
        id: 'id',
        disableSortBy: true,
        layout: 'icon',
        hidden: !userId,
      },
      {
        Cell: TagNameCell,
        Header: t('Name'),
        accessor: 'name',
        layout: 'title',
        id: 'name',
      },
      {
        Cell: TagModifiedCell,
        Header: t('Last modified'),
        accessor: 'changed_on_delta_humanized',
        layout: 'dateRelative',
        id: 'changed_on_delta_humanized',
      },
      {
        Cell: renderActionsCell,
        Header: t('Actions'),
        id: 'actions',
        layout: 'actions',
        hidden: !canDelete,
        disableSortBy: true,
      },
      {
        accessor: QueryObjectColumns.ChangedBy,
        hidden: true,
        id: QueryObjectColumns.ChangedBy,
      },
    ],
    [userId, canDelete, renderFaveStarCell, renderActionsCell],
  );

  const favoritesFilter: ListViewFilter = useMemo(
    () => ({
      Header: t('Favorite'),
      key: 'favorite',
      id: 'id',
      urlDisplay: 'favorite',
      input: 'select',
      operator: FilterOperator.TagIsFav,
      unfilteredLabel: t('Any'),
      selects: [
        { label: t('Yes'), value: true },
        { label: t('No'), value: false },
      ],
    }),
    [],
  );

  const filters: ListViewFilters = useMemo(() => {
    const filters_list = [
      {
        Header: t('Name'),
        id: 'name',
        input: 'search',
        operator: FilterOperator.Contains,
        inputName: 'tag_list_search',
      },
      ...(userId ? [favoritesFilter] : []),
      {
        Header: t('Modified by'),
        key: 'changed_by',
        id: 'changed_by',
        input: 'select',
        operator: FilterOperator.RelationOneMany,
        unfilteredLabel: t('All'),
        fetchSelects: createFetchRelated(
          'tag',
          'changed_by',
          createErrorHandler(errMsg =>
            t(
              'An error occurred while fetching dataset datasource values: %s',
              errMsg,
            ),
          ),
          user,
        ),
        paginate: true,
      },
    ] as ListViewFilters;
    return filters_list;
  }, [addDangerToast, props.user, userId, favoritesFilter]);

  const sortTypes = [
    {
      desc: false,
      id: 'name',
      label: t('Alphabetical'),
      value: 'alphabetical',
    },
    {
      desc: true,
      id: 'changed_on_delta_humanized',
      label: t('Recently modified'),
      value: 'recently_modified',
    },
    {
      desc: false,
      id: 'changed_on_delta_humanized',
      label: t('Least recently modified'),
      value: 'least_recently_modified',
    },
  ];

  const subMenuButtons: SubMenuProps['buttons'] = [];

  if (canDelete) {
    subMenuButtons.push({
      name: t('Bulk select'),
      buttonStyle: 'secondary',
      'data-test': 'bulk-select',
      onClick: toggleBulkSelect,
    });
  }

  // render new 'New Tag' btn
  subMenuButtons.push({
    icon: <Icons.PlusOutlined iconSize="m" />,
    name: t('Tag'),
    buttonStyle: 'primary',
    'data-test': 'bulk-select',
    onClick: () => setShowTagModal(true),
  });

  const handleBulkDelete = (tagsToDelete: Tag[]) =>
    handleTagsDelete(tagsToDelete);

  return (
    <>
      <TagModal
        show={showTagModal}
        onHide={() => {
          setShowTagModal(false);
          setTagToEdit(null);
        }}
        editTag={tagToEdit}
        refreshData={refreshData}
        addSuccessToast={addSuccessToast}
        addDangerToast={addDangerToast}
        clearOnHide
      />
      <SubMenu name={t('Tags')} buttons={subMenuButtons} />
      <ConfirmStatusChange
        title={t('Please confirm')}
        description={t('Are you sure you want to delete the selected tags?')}
        onConfirm={handleBulkDelete}
      >
        {confirmDelete => {
          const bulkActions: ListViewProps['bulkActions'] = [];
          if (canDelete) {
            bulkActions.push({
              key: 'delete',
              name: t('Delete'),
              type: 'danger',
              onSelect: confirmDelete,
            });
          }
          return (
            <>
              <ListView<Tag>
                bulkActions={bulkActions}
                bulkSelectEnabled={bulkSelectEnabled}
                cardSortSelectOptions={sortTypes}
                className="tags-list-view"
                columns={columns}
                count={tagCount}
                data={tags}
                disableBulkSelect={toggleBulkSelect}
                refreshData={refreshData}
                emptyState={emptyState}
                fetchData={fetchData}
                filters={filters}
                initialSort={initialSort}
                loading={loading}
                addDangerToast={addDangerToast}
                addSuccessToast={addSuccessToast}
                pageSize={PAGE_SIZE}
                showThumbnails={
                  userKey
                    ? userKey.thumbnails
                    : isFeatureEnabled(FeatureFlag.Thumbnails)
                }
                defaultViewMode={
                  isFeatureEnabled(FeatureFlag.ListviewsDefaultCardView)
                    ? 'card'
                    : 'table'
                }
              />
            </>
          );
        }}
      </ConfirmStatusChange>
    </>
  );
}

export default withToasts(TagList);

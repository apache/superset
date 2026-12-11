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
import { type RefObject, useState } from 'react';
import { t } from '@apache-superset/core/translation';
import { css, useTheme } from '@apache-superset/core/theme';
import { getClientErrorObject, type Filters } from '@superset-ui/core';
import {
  Button,
  Flex,
  Input,
  Modal,
  Popconfirm,
  Table,
  TableSize,
  Tooltip,
  Typography,
} from '@superset-ui/core/components';
import { Icons } from '@superset-ui/core/components/Icons';
import type { SavedView } from './types';
import { isNameTaken, summarizeSelections, trimName } from './utils';
import { VIEW_NAME_MAX_LENGTH } from './SaveViewModal';

type ManageViewsModalProps = {
  show: boolean;
  openerRef?: RefObject<HTMLButtonElement>;
  dashboardTitle: string;
  views: SavedView[];
  filters: Filters;
  onHide: () => void;
  onRename: (viewId: string, name: string) => Promise<unknown>;
  onDelete: (viewId: string) => Promise<unknown>;
  onToggleDefault: (viewId: string, isDefault: boolean) => Promise<unknown>;
};

export default function ManageViewsModal({
  show,
  openerRef,
  dashboardTitle,
  views,
  filters,
  onHide,
  onRename,
  onDelete,
  onToggleDefault,
}: ManageViewsModalProps) {
  const theme = useTheme();
  const [renaming, setRenaming] = useState<{ id: string; name: string } | null>(
    null,
  );
  const [error, setError] = useState<string | null>(null);

  const run = async (action: () => Promise<unknown>) => {
    setError(null);
    try {
      await action();
      return true;
    } catch (response) {
      const { error: message } = await getClientErrorObject(response);
      setError(message || t('The change could not be saved.'));
      return false;
    }
  };

  const submitRename = async () => {
    if (!renaming) return;
    const name = trimName(renaming.name);
    if (!name) return;
    if (isNameTaken(views, name, renaming.id)) {
      setError(t('You already have a view with this name.'));
      return;
    }
    if (await run(() => onRename(renaming.id, name))) setRenaming(null);
  };

  const columns = [
    {
      title: t('Name'),
      key: 'name',
      render: (_: unknown, view: SavedView) =>
        renaming?.id === view.id ? (
          <Input
            aria-label={t('View name')}
            data-test="saved-view-rename-input"
            value={renaming.name}
            maxLength={VIEW_NAME_MAX_LENGTH}
            autoFocus
            onChange={event =>
              setRenaming({ id: view.id, name: event.target.value })
            }
            onPressEnter={submitRename}
            onBlur={submitRename}
          />
        ) : (
          view.name
        ),
    },
    {
      title: t('Filters'),
      key: 'filters',
      render: (_: unknown, view: SavedView) =>
        summarizeSelections(view.data_mask, filters, view.filter_names),
    },
    {
      title: t('Default'),
      key: 'default',
      width: 80,
      render: (_: unknown, view: SavedView) => (
        <Tooltip
          title={
            view.is_default
              ? t('Stop opening the dashboard with this view')
              : t('Open the dashboard with this view')
          }
        >
          <Button
            buttonStyle="link"
            aria-label={
              view.is_default
                ? t('Unset %s as default', view.name)
                : t('Set %s as default', view.name)
            }
            aria-pressed={view.is_default}
            data-test="saved-view-default-toggle"
            onClick={() =>
              run(() => onToggleDefault(view.id, !view.is_default))
            }
          >
            {view.is_default ? (
              <Icons.StarFilled iconColor={theme.colorWarning} />
            ) : (
              <Icons.StarOutlined iconColor={theme.colorTextTertiary} />
            )}
          </Button>
        </Tooltip>
      ),
    },
    {
      title: '',
      key: 'actions',
      width: 150,
      render: (_: unknown, view: SavedView) => (
        <Flex gap="small">
          <Button
            buttonStyle="link"
            buttonSize="xsmall"
            onClick={() => setRenaming({ id: view.id, name: view.name })}
          >
            {t('Rename')}
          </Button>
          <Popconfirm
            title={t('Delete the view "%s"?', view.name)}
            okText={t('Delete')}
            cancelText={t('Cancel')}
            onConfirm={() => run(() => onDelete(view.id))}
          >
            <Button buttonStyle="link" buttonSize="xsmall">
              {t('Delete')}
            </Button>
          </Popconfirm>
        </Flex>
      ),
    },
  ];

  return (
    <Modal
      show={show}
      openerRef={openerRef}
      name="manage-dashboard-views"
      title={t('My views on %s', dashboardTitle)}
      onHide={onHide}
      width="720px"
      footer={
        <Button buttonStyle="primary" onClick={onHide}>
          {t('Done')}
        </Button>
      }
    >
      <Table
        data={views}
        rowKey="id"
        columns={columns}
        size={TableSize.Small}
        usePagination={false}
        sticky={false}
        locale={{ emptyText: t('You have no saved views on this dashboard.') }}
      />
      {error && (
        <Typography.Text type="danger" role="alert">
          {error}
        </Typography.Text>
      )}
      <Typography.Paragraph
        type="secondary"
        css={css`
          margin-top: ${theme.sizeUnit * 3}px;
        `}
      >
        {t(
          'To share one, open it and use Share › Copy link with current filters. Views are never visible to anyone else.',
        )}
      </Typography.Paragraph>
    </Modal>
  );
}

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
import { useCallback, useMemo, useState, type ReactNode } from 'react';
import { t } from '@apache-superset/core/translation';
import { css, styled, useTheme } from '@apache-superset/core/theme';
import {
  Button,
  Dropdown,
  Tooltip,
  Typography,
  type MenuProps,
} from '@superset-ui/core/components';
import { Icons } from '@superset-ui/core/components/Icons';
import { addDangerToast } from 'src/components/MessageToasts/actions';
import {
  applyDashboardDefault,
  applySavedView,
  createSavedView,
  deleteSavedView,
  renameSavedView,
  setDefaultSavedView,
  updateSavedViewFilters,
} from 'src/dashboard/actions/savedViews';
import { FilterBarOrientation } from 'src/dashboard/types';
import ManageViewsModal from './ManageViewsModal';
import SaveViewModal from './SaveViewModal';
import { useSavedViews } from './useSavedViews';
import {
  getNativeFilters,
  getNativeFilterSelections,
  summarizeSelections,
} from './utils';

export const DASHBOARD_DEFAULT_KEY = 'dashboard-default';
const VIEW_KEY_PREFIX = 'view:';
const SAVE_KEY = 'save';
const UPDATE_KEY = 'update';
const MANAGE_KEY = 'manage';

const ChangedDot = styled.span`
  ${({ theme }) => css`
    display: inline-block;
    width: ${theme.sizeUnit * 2}px;
    height: ${theme.sizeUnit * 2}px;
    border-radius: 50%;
    background: ${theme.colorWarning};
    flex-shrink: 0;
  `}
`;

const MenuEntry = styled.div`
  ${({ theme }) => css`
    display: flex;
    align-items: flex-start;
    gap: ${theme.sizeUnit * 2}px;
    max-width: ${theme.sizeUnit * 80}px;

    .saved-view-text {
      display: flex;
      flex-direction: column;
      min-width: 0;
      flex: 1;
    }

    .saved-view-summary {
      font-size: ${theme.fontSizeSM}px;
      color: ${theme.colorTextSecondary};
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }
  `}
`;

const VerticalWrapper = styled.div`
  ${({ theme }) => css`
    display: flex;
    flex-direction: column;
    gap: ${theme.sizeUnit}px;
    padding: ${theme.sizeUnit * 2}px ${theme.sizeUnit * 4}px
      ${theme.sizeUnit * 3}px;
    border-bottom: 1px solid ${theme.colorSplit};
  `}
`;

const PickerButton = styled(Button)`
  ${({ theme }) => css`
    && {
      width: 100%;
      justify-content: space-between;
      gap: ${theme.sizeUnit * 2}px;
      font-weight: ${theme.fontWeightNormal};
    }

    .saved-view-name {
      flex: 1;
      text-align: left;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }
  `}
`;

const HorizontalTrigger = styled(Button)`
  ${({ theme }) => css`
    && {
      margin-left: ${theme.sizeUnit * 2}px;
      gap: ${theme.sizeUnit}px;
      max-width: ${theme.sizeUnit * 50}px;
      flex-shrink: 0;
    }

    .saved-view-name {
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }
  `}
`;

type SavedViewsControlProps = {
  orientation: FilterBarOrientation;
};

export default function SavedViewsControl({
  orientation,
}: SavedViewsControlProps) {
  const theme = useTheme();
  const {
    available,
    dashboardId,
    dashboardTitle,
    filters,
    dataMask,
    views,
    maxCount,
    activeView,
    isDirty,
    dispatch,
  } = useSavedViews();
  const [saveOpen, setSaveOpen] = useState(false);
  const [manageOpen, setManageOpen] = useState(false);

  const showError = useCallback(
    (message: string) => dispatch(addDangerToast(message)),
    [dispatch],
  );
  const currentSummary = useMemo(
    () =>
      summarizeSelections(
        getNativeFilterSelections(filters, dataMask),
        filters,
      ),
    [filters, dataMask],
  );
  const atLimit = views.length >= maxCount;

  const handleMenuClick: MenuProps['onClick'] = ({ key }) => {
    if (key === DASHBOARD_DEFAULT_KEY) {
      dispatch(applyDashboardDefault(dashboardId));
    } else if (key.startsWith(VIEW_KEY_PREFIX)) {
      dispatch(
        applySavedView(dashboardId, key.slice(VIEW_KEY_PREFIX.length)),
      ).catch(() => showError(t('The view could not be applied.')));
    } else if (key === SAVE_KEY) {
      setSaveOpen(true);
    } else if (key === UPDATE_KEY && activeView) {
      dispatch(updateSavedViewFilters(dashboardId, activeView.id)).catch(() =>
        showError(t('The view could not be updated.')),
      );
    } else if (key === MANAGE_KEY) {
      setManageOpen(true);
    }
  };

  const star = (filled: boolean) =>
    filled ? (
      <Icons.StarFilled
        iconSize="m"
        iconColor={theme.colorWarning}
        aria-label={t('Your default view')}
      />
    ) : (
      <Icons.StarOutlined iconSize="m" iconColor={theme.colorTextQuaternary} />
    );

  const check = (selected: boolean) =>
    selected ? (
      <Icons.CheckOutlined
        iconSize="m"
        iconColor={theme.colorPrimary}
        aria-label={t('Selected')}
      />
    ) : null;

  const menuItems: MenuProps['items'] = [
    {
      key: DASHBOARD_DEFAULT_KEY,
      label: (
        <MenuEntry data-test="saved-views-dashboard-default">
          <Icons.DashboardOutlined
            iconSize="m"
            iconColor={theme.colorPrimary}
          />
          <span className="saved-view-text">
            <span>{t('Dashboard default')}</span>
            <span className="saved-view-summary">
              {t('What the dashboard editor set up')}
            </span>
          </span>
          {check(!activeView)}
        </MenuEntry>
      ),
    },
    ...(views.length
      ? ([
          { type: 'divider' },
          {
            type: 'group',
            label: t('My views'),
            children: views.map(view => ({
              key: `${VIEW_KEY_PREFIX}${view.id}`,
              label: (
                <MenuEntry data-test="saved-views-menu-view">
                  {star(view.is_default)}
                  <span className="saved-view-text">
                    <span>{view.name}</span>
                    <span className="saved-view-summary">
                      {summarizeSelections(
                        view.data_mask,
                        filters,
                        view.filter_names,
                      )}
                    </span>
                  </span>
                  {check(activeView?.id === view.id)}
                </MenuEntry>
              ),
            })),
          },
        ] as MenuProps['items'])!
      : []),
    { type: 'divider' },
    ...(activeView && isDirty
      ? [
          {
            key: UPDATE_KEY,
            icon: <Icons.SyncOutlined iconSize="m" />,
            label: t('Update "%s"', activeView.name),
          },
          {
            key: SAVE_KEY,
            icon: <Icons.PlusOutlined iconSize="m" />,
            label: t('Save as new view…'),
            disabled: atLimit,
          },
        ]
      : [
          {
            key: SAVE_KEY,
            icon: <Icons.PlusOutlined iconSize="m" />,
            label: t('Save current filters as a view…'),
            disabled: atLimit,
          },
        ]),
    ...(views.length
      ? [
          {
            key: MANAGE_KEY,
            icon: <Icons.SettingOutlined iconSize="m" />,
            label: t('Manage my views'),
          },
        ]
      : []),
  ];

  const renderPopup = (menu: ReactNode) => (
    <div>
      {menu}
      <Typography.Text
        type="secondary"
        css={css`
          display: block;
          padding: ${theme.sizeUnit * 2}px ${theme.sizeUnit * 3}px;
          font-size: ${theme.fontSizeSM}px;
          background: ${theme.colorBgElevated};
        `}
      >
        {atLimit
          ? t('You can save up to %s views on a dashboard.', maxCount)
          : t('★ = opens by default for you. Only you see your views.')}
      </Typography.Text>
    </div>
  );

  if (!available || !dashboardId || !getNativeFilters(filters).length) {
    return null;
  }

  const viewLabel = activeView ? activeView.name : t('Dashboard default');
  const dropdown = (trigger: ReactNode) => (
    <Dropdown
      menu={{
        items: menuItems,
        onClick: handleMenuClick,
        selectedKeys: [
          activeView
            ? `${VIEW_KEY_PREFIX}${activeView.id}`
            : DASHBOARD_DEFAULT_KEY,
        ],
      }}
      trigger={['click']}
      popupRender={renderPopup}
    >
      {trigger}
    </Dropdown>
  );

  const modals = (
    <>
      <SaveViewModal
        show={saveOpen}
        views={views}
        summary={currentSummary}
        onHide={() => setSaveOpen(false)}
        onSave={(name, isDefault) =>
          dispatch(createSavedView(dashboardId, name, isDefault))
        }
      />
      <ManageViewsModal
        show={manageOpen}
        dashboardTitle={dashboardTitle}
        views={views}
        filters={filters}
        onHide={() => setManageOpen(false)}
        onRename={(viewId, name) =>
          dispatch(renameSavedView(dashboardId, viewId, name))
        }
        onDelete={viewId => dispatch(deleteSavedView(dashboardId, viewId))}
        onToggleDefault={(viewId, isDefault) =>
          dispatch(setDefaultSavedView(dashboardId, viewId, isDefault))
        }
      />
    </>
  );

  if (orientation === FilterBarOrientation.Horizontal) {
    return (
      <>
        {dropdown(
          activeView ? (
            <HorizontalTrigger
              buttonStyle="secondary"
              buttonSize="small"
              data-test="saved-views-trigger"
              aria-label={t('View: %s', viewLabel)}
            >
              {activeView.is_default && star(true)}
              <span className="saved-view-name">{activeView.name}</span>
              {isDirty && <ChangedDot aria-label={t('Filters changed')} />}
              <Icons.DownOutlined iconSize="s" />
            </HorizontalTrigger>
          ) : (
            <Tooltip title={t('Saved views')}>
              <HorizontalTrigger
                buttonStyle="link"
                buttonSize="small"
                data-test="saved-views-trigger"
                aria-label={t('Saved views')}
              >
                <Icons.MoreOutlined iconSize="l" />
                {isDirty && <ChangedDot aria-label={t('Filters changed')} />}
              </HorizontalTrigger>
            </Tooltip>
          ),
        )}
        {modals}
      </>
    );
  }

  return (
    <VerticalWrapper data-test="saved-views-picker">
      <Typography.Text
        type="secondary"
        css={css`
          font-size: ${theme.fontSizeSM}px;
          text-transform: uppercase;
          letter-spacing: 0.05em;
        `}
      >
        {t('View')}
      </Typography.Text>
      {dropdown(
        <PickerButton
          buttonStyle="secondary"
          data-test="saved-views-trigger"
          aria-label={t('View: %s', viewLabel)}
        >
          {activeView ? (
            activeView.is_default && star(true)
          ) : (
            <Icons.DashboardOutlined
              iconSize="m"
              iconColor={theme.colorTextTertiary}
            />
          )}
          <span className="saved-view-name">{viewLabel}</span>
          {isDirty && <ChangedDot aria-label={t('Filters changed')} />}
          <Icons.DownOutlined iconSize="s" />
        </PickerButton>,
      )}
      {isDirty && (
        <Typography.Text
          type="warning"
          data-test="saved-views-changed"
          css={css`
            font-size: ${theme.fontSizeSM}px;
          `}
        >
          {t('Filters changed')} ·{' '}
          <Button
            buttonStyle="link"
            buttonSize="xsmall"
            disabled={atLimit}
            onClick={() => setSaveOpen(true)}
            css={css`
              padding: 0;
              height: auto;
              font-size: ${theme.fontSizeSM}px;
            `}
          >
            {t('Save view')}
          </Button>
        </Typography.Text>
      )}
      {modals}
    </VerticalWrapper>
  );
}

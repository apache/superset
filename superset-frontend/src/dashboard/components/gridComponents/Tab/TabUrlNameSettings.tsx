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
import { useState, type ReactElement, type SyntheticEvent } from 'react';
import { useSelector } from 'react-redux';
import { t } from '@apache-superset/core/translation';
import { styled } from '@apache-superset/core/theme';
import {
  Button,
  FormItem,
  Input,
  Popover,
  Space,
} from '@superset-ui/core/components';
import { Typography } from '@superset-ui/core/components/Typography';
import { Icons } from '@superset-ui/core/components/Icons';
import type { LayoutItem, RootState } from 'src/dashboard/types';
import {
  getTabPathIds,
  getTabUrlNameError,
  getTabUrlNames,
  TAB_PATH_SEPARATOR,
  TAB_URL_NAME_MAX_LENGTH,
  withTabUrlName,
} from 'src/dashboard/util/tabUrlNames';

export interface TabUrlNameSettingsProps {
  component: LayoutItem;
  updateComponents: (components: Record<string, LayoutItem>) => void;
}

const stopPropagation = (event: SyntheticEvent) => event.stopPropagation();

const SettingsContent = styled.div`
  width: ${({ theme }) => theme.sizeUnit * 70}px;
`;

const SettingsActions = styled(Space)`
  display: flex;
  justify-content: flex-end;
  margin-top: ${({ theme }) => theme.sizeUnit * 3}px;
`;

export default function TabUrlNameSettings({
  component,
  updateComponents,
}: TabUrlNameSettingsProps): ReactElement {
  const layout = useSelector(
    (state: RootState) => state.dashboardLayout.present,
  );
  const currentName = getTabUrlNames(layout)[component.id] ?? '';
  const [open, setOpen] = useState(false);
  const [value, setValue] = useState(currentName);
  const nextName = value.trim();
  const error =
    nextName === currentName
      ? null
      : getTabUrlNameError(layout, component.id, nextName);
  const parentNames = getTabPathIds(layout, component.id)
    .slice(0, -1)
    .map(id => getTabUrlNames(layout)[id]);
  const preview = [...parentNames, nextName || currentName].join(
    TAB_PATH_SEPARATOR,
  );

  const onOpenChange = (nextOpen: boolean) => {
    if (nextOpen) {
      setValue(currentName);
    }
    setOpen(nextOpen);
  };

  const onApply = () => {
    if (error || !nextName) {
      return;
    }
    if (nextName !== currentName) {
      updateComponents({
        [component.id]: {
          ...component,
          meta: withTabUrlName(component.meta, currentName, nextName),
        },
      });
    }
    setOpen(false);
  };

  const content = (
    // eslint-disable-next-line jsx-a11y/no-static-element-interactions
    <SettingsContent
      data-test="tab-url-name-settings"
      onClick={stopPropagation}
      onKeyDown={stopPropagation}
      onMouseDown={stopPropagation}
    >
      <FormItem
        layout="vertical"
        label={t('URL name')}
        validateStatus={error ? 'error' : undefined}
        help={
          error === 'format'
            ? t(
                'Use lowercase letters, numbers and single hyphens, up to %s characters.',
                TAB_URL_NAME_MAX_LENGTH,
              )
            : error === 'taken'
              ? t('Another tab at this level already uses this URL name.')
              : t('Links to this tab use ?active_tabs=%s', preview)
        }
      >
        <Input
          aria-label={t('URL name')}
          value={value}
          maxLength={TAB_URL_NAME_MAX_LENGTH}
          onChange={event => setValue(event.target.value)}
          onPressEnter={onApply}
        />
      </FormItem>
      <Typography.Text type="secondary">
        {t(
          'Renaming the tab keeps its URL name. Links that use a previous URL name keep working.',
        )}
      </Typography.Text>
      <SettingsActions>
        <Button buttonStyle="secondary" onClick={() => setOpen(false)}>
          {t('Cancel')}
        </Button>
        <Button
          buttonStyle="primary"
          onClick={onApply}
          disabled={Boolean(error) || !nextName}
        >
          {t('Apply')}
        </Button>
      </SettingsActions>
    </SettingsContent>
  );

  return (
    <Popover
      trigger="click"
      open={open}
      onOpenChange={onOpenChange}
      title={t('Tab settings')}
      content={content}
      destroyOnHidden
    >
      <Button
        buttonStyle="link"
        tabIndex={0}
        aria-label={t('Tab settings')}
        data-test="tab-url-name-settings-trigger"
        icon={<Icons.SettingOutlined iconSize="s" />}
        onClick={stopPropagation}
        onMouseDown={stopPropagation}
      />
    </Popover>
  );
}

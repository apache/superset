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
import { t } from '@apache-superset/core/translation';
import { styled } from '@apache-superset/core/theme';
import {
  Button,
  FormItem,
  Input,
  Popover,
  Space,
} from '@superset-ui/core/components';
import { Icons } from '@superset-ui/core/components/Icons';
import type { LayoutItem } from 'src/dashboard/types';
import {
  getCssClassError,
  getCssIdError,
  normalizeCssHooks,
} from 'src/dashboard/util/cssHooks';
import { useGetUsedCssIds } from 'src/dashboard/util/useUsedCssIds';

export interface CssHooksSettingsProps {
  component: LayoutItem;
  updateComponents: (components: Record<string, LayoutItem>) => void;
}

// React events bubble through the popover's portal to the grid and the tab bar
const stopPropagation = (event: SyntheticEvent) => event.stopPropagation();

const SettingsContent = styled.div`
  width: ${({ theme }) => theme.sizeUnit * 70}px;
`;

const SettingsActions = styled(Space)`
  display: flex;
  justify-content: flex-end;
`;

/** Sets the CSS ID and classes of a chart or tab in the dashboard layout. */
export default function CssHooksSettings({
  component,
  updateComponents,
}: CssHooksSettingsProps): ReactElement {
  const getUsedCssIds = useGetUsedCssIds(component.id);
  const [open, setOpen] = useState(false);
  const [cssId, setCssId] = useState('');
  const [cssClass, setCssClass] = useState('');
  const idError = getCssIdError(cssId, getUsedCssIds());
  const classError = getCssClassError(cssClass);
  const hasError = Boolean(idError || classError);

  const onOpenChange = (nextOpen: boolean) => {
    if (nextOpen) {
      setCssId(component.meta.cssId ?? '');
      setCssClass(component.meta.cssClass ?? '');
    }
    setOpen(nextOpen);
  };

  const onApply = () => {
    if (hasError) {
      return;
    }
    const { cssId: _cssId, cssClass: _cssClass, ...meta } = component.meta;
    updateComponents({
      [component.id]: {
        ...component,
        meta: { ...meta, ...normalizeCssHooks({ cssId, cssClass }) },
      },
    });
    setOpen(false);
  };

  const content = (
    // eslint-disable-next-line jsx-a11y/no-static-element-interactions
    <SettingsContent
      data-test="css-hooks-settings"
      onClick={stopPropagation}
      onFocus={stopPropagation}
      onKeyDown={stopPropagation}
      onMouseDown={stopPropagation}
    >
      <FormItem
        layout="vertical"
        label={t('CSS ID')}
        validateStatus={idError ? 'error' : undefined}
        help={idError}
      >
        <Input
          aria-label={t('CSS ID')}
          value={cssId}
          onChange={event => setCssId(event.target.value)}
          onPressEnter={onApply}
        />
      </FormItem>
      <FormItem
        layout="vertical"
        label={t('CSS classes')}
        validateStatus={classError ? 'error' : undefined}
        help={classError}
      >
        <Input
          aria-label={t('CSS classes')}
          value={cssClass}
          onChange={event => setCssClass(event.target.value)}
          onPressEnter={onApply}
        />
      </FormItem>
      <SettingsActions>
        <Button buttonStyle="secondary" onClick={() => setOpen(false)}>
          {t('Cancel')}
        </Button>
        <Button buttonStyle="primary" onClick={onApply} disabled={hasError}>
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
      title={t('CSS ID and classes')}
      content={content}
      destroyOnHidden
    >
      <Button
        buttonStyle="link"
        tabIndex={0}
        aria-label={t('CSS ID and classes')}
        data-test="css-hooks-settings-trigger"
        icon={<Icons.TagOutlined iconSize="s" />}
        onClick={stopPropagation}
        onMouseDown={stopPropagation}
      />
    </Popover>
  );
}

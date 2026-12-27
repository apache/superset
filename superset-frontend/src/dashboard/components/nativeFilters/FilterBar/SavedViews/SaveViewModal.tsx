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
import { type RefObject, useEffect, useState } from 'react';
import { t } from '@apache-superset/core/translation';
import { css, styled } from '@apache-superset/core/theme';
import { getClientErrorObject } from '@superset-ui/core';
import {
  Checkbox,
  Input,
  Modal,
  Typography,
} from '@superset-ui/core/components';
import type { SavedView } from './types';
import { isNameTaken, trimName } from './utils';

export const VIEW_NAME_MAX_LENGTH = 250;

const Field = styled.div`
  ${({ theme }) => css`
    display: flex;
    flex-direction: column;
    gap: ${theme.sizeUnit}px;
    margin-bottom: ${theme.sizeUnit * 4}px;
  `}
`;

type SaveViewModalProps = {
  show: boolean;
  openerRef?: RefObject<HTMLButtonElement>;
  views: SavedView[];
  /** What the view will keep, e.g. "Region: EMEA · Quarter: Q4". */
  summary: string;
  onHide: () => void;
  onSave: (name: string, isDefault: boolean) => Promise<unknown>;
};

export default function SaveViewModal({
  show,
  openerRef,
  views,
  summary,
  onHide,
  onSave,
}: SaveViewModalProps) {
  const [name, setName] = useState('');
  const [isDefault, setIsDefault] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (show) {
      setName('');
      setIsDefault(false);
      setError(null);
    }
  }, [show]);

  const trimmed = trimName(name);
  const nameError = isNameTaken(views, trimmed)
    ? t('You already have a view with this name.')
    : null;

  const handleSave = async () => {
    if (!trimmed || nameError || saving) return;
    setSaving(true);
    setError(null);
    try {
      await onSave(trimmed, isDefault);
      onHide();
    } catch (response) {
      const { error: message } = await getClientErrorObject(response);
      setError(message || t('The view could not be saved.'));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal
      show={show}
      openerRef={openerRef}
      name="save-dashboard-view"
      title={t('Save view')}
      onHide={onHide}
      onHandledPrimaryAction={handleSave}
      primaryButtonName={t('Save')}
      primaryButtonLoading={saving}
      disablePrimaryButton={!trimmed || !!nameError}
      width="480px"
      destroyOnHidden
    >
      <Field>
        <label htmlFor="saved-view-name">
          <Typography.Text strong>{t('Name')}</Typography.Text>
        </label>
        <Input
          id="saved-view-name"
          data-test="saved-view-name-input"
          value={name}
          maxLength={VIEW_NAME_MAX_LENGTH}
          autoFocus
          status={nameError || error ? 'error' : undefined}
          onChange={event => setName(event.target.value)}
          onPressEnter={handleSave}
        />
        {(nameError || error) && (
          <Typography.Text type="danger">{nameError || error}</Typography.Text>
        )}
        <Typography.Text type="secondary" data-test="saved-view-summary">
          {t('Saves: %s', summary)}
        </Typography.Text>
      </Field>
      <Field>
        <Checkbox
          data-test="saved-view-default-checkbox"
          checked={isDefault}
          onChange={event => setIsDefault(event.target.checked)}
        >
          {t('Open this dashboard with this view by default')}
        </Checkbox>
        <Typography.Text type="secondary">
          {t('Only affects you. Shared links still open exactly as sent.')}
        </Typography.Text>
      </Field>
    </Modal>
  );
}

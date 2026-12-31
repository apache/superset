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
import { useState, useEffect, useRef, FC } from 'react';
import { ModalTitleWithIcon } from 'src/components/ModalTitleWithIcon';
import { t, tn } from '@apache-superset/core/translation';
import { SupersetClient } from '@superset-ui/core';
import { styled } from '@apache-superset/core/theme';
import {
  FormLabel,
  AsyncSelect,
  Button,
  Modal,
} from '@superset-ui/core/components';
import { loadTags } from 'src/components/Tag/utils';
import { TaggableResourceOption } from 'src/features/tags/TagModal';

const BulkTagModalContainer = styled.div`
  .bulk-tag-text {
    margin-bottom: ${({ theme }) => theme.sizeUnit * 2.5}px;
  }
`;

interface BulkTagModalProps {
  onHide: () => void;
  refreshData: () => void;
  addSuccessToast: (msg: string) => void;
  addDangerToast: (msg: string) => void;
  show: boolean;
  selected: any[];
  resourceName: string;
}

/** A count with the type of the selected objects, such as "2 saved queries". */
const objectCount = (resourceName: string, count: number) => {
  switch (resourceName) {
    case 'chart':
      return tn('%s chart', '%s charts', count, count);
    case 'dashboard':
      return tn('%s dashboard', '%s dashboards', count, count);
    case 'query':
      return tn('%s saved query', '%s saved queries', count, count);
    default:
      return tn('%s item', '%s items', count, count);
  }
};

const BulkTagModal: FC<BulkTagModalProps> = ({
  show,
  selected = [],
  onHide,
  refreshData,
  resourceName,
  addSuccessToast,
  addDangerToast,
}) => {
  useEffect(() => {}, []);
  const [tags, setTags] = useState<TaggableResourceOption[]>([]);
  // The server commits each tag separately, so a failed save may still have
  // applied some. Refresh on close: doing it earlier drops the row selection.
  const saveFailed = useRef(false);
  const [saving, setSaving] = useState(false);

  const onSave = async () => {
    setSaving(true);
    await SupersetClient.post({
      endpoint: `/api/v1/tag/bulk_create`,
      jsonPayload: {
        tags: tags.map(tag => ({
          name: tag.label,
          objects_to_tag: selected.map(item => [
            resourceName,
            +item.original.id,
          ]),
        })),
      },
    })
      .then(({ json = {} }) => {
        const skipped = json.result.objects_skipped;
        const tagged = json.result.objects_tagged;
        if (skipped.length > 0) {
          addDangerToast(
            t(
              '%s could not be tagged because you don’t have edit permissions to all selected objects.',
              objectCount(resourceName, skipped.length),
            ),
          );
        }
        if (tagged.length > 0) {
          addSuccessToast(
            // i18n: %s is a count with a type, such as "2 charts"
            t('Tagged %s', objectCount(resourceName, tagged.length)),
          );
        }
        saveFailed.current = false;
        refreshData();
        onHide();
        setTags([]);
      })
      .catch(() => {
        saveFailed.current = true;
        addDangerToast(t('Failed to tag items'));
      })
      .finally(() => setSaving(false));
  };

  const handleHide = () => {
    // Closing during a save that then fails would leave the list stale.
    if (saving) return;
    if (saveFailed.current) {
      saveFailed.current = false;
      refreshData();
    }
    setTags([]);
    onHide();
  };

  return (
    <Modal
      title={<ModalTitleWithIcon title={t('Bulk tag')} />}
      show={show}
      onHide={handleHide}
      footer={
        <div>
          <Button
            data-test="modal-save-dashboard-button"
            buttonStyle="secondary"
            disabled={saving}
            onClick={handleHide}
          >
            {t('Cancel')}
          </Button>
          <Button
            data-test="modal-save-dashboard-button"
            buttonStyle="primary"
            loading={saving}
            onClick={onSave}
          >
            {t('Save')}
          </Button>
        </div>
      }
    >
      <BulkTagModalContainer>
        <div className="bulk-tag-text">
          {t(
            'You are adding tags to %s',
            objectCount(resourceName, selected.length),
          )}
        </div>
        <FormLabel>{t('Tags')}</FormLabel>
        <AsyncSelect
          ariaLabel="tags"
          disabled={saving}
          // @ts-expect-error
          value={tags}
          options={loadTags}
          onHide={onHide}
          // @ts-expect-error
          onChange={tags => setTags(tags)}
          getPopupContainer={() => document.body}
          placeholder={t('Select Tags')}
          mode="multiple"
        />
      </BulkTagModalContainer>
    </Modal>
  );
};

export default BulkTagModal;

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
import { useState } from 'react';
import { t } from '@apache-superset/core/translation';
import {
  FeatureFlag,
  isFeatureEnabled,
  SupersetClient,
} from '@superset-ui/core';
import { Modal } from '@superset-ui/core/components';
import { ModalFormField } from 'src/components/Modal';
import { createErrorHandler } from 'src/views/CRUD/utils';
import type Subject from 'src/types/Subject';
import SubjectPicker, {
  mapSubjectPickerValuesToIds,
  mapSubjectsToPickerValues,
  type SubjectPickerValue,
} from 'src/features/subjects/SubjectPicker';

export interface CanvasShareModalProps {
  canvasId: number;
  canvasTitle: string;
  editors?: Subject[];
  viewers?: Subject[];
  show: boolean;
  onHide: () => void;
  /** Raised once the canvas' subjects have been persisted. */
  onSaved?: () => void;
  addDangerToast: (msg: string) => void;
  addSuccessToast?: (msg: string) => void;
}

/**
 * Grants view or edit access to a canvas.
 *
 * The canvas API already carries both sets of subjects, so this only has to
 * read them in and put them back: editorship itself is enforced on the
 * stored canvas, which is why a non-editor cannot reach this at all.
 *
 * Viewers follow the same feature flag as the dashboard's access section, so
 * a deployment that hides viewers there hides them here too.
 */
export default function CanvasShareModal({
  canvasId,
  canvasTitle,
  editors,
  viewers,
  show,
  onHide,
  onSaved,
  addDangerToast,
  addSuccessToast,
}: CanvasShareModalProps) {
  const enableViewers = isFeatureEnabled(FeatureFlag.EnableViewers);
  // Whether the caller could tell us the canvas' viewers at all. An absent
  // list is not an empty one: a caller that never had them must not save a
  // cleared set over whatever the canvas actually holds.
  const viewersKnown = viewers !== undefined;
  // Seeded once, from what the canvas carries: callers mount this per canvas
  // rather than leaving it mounted, so reopening starts from the stored
  // subjects rather than from edits that were abandoned last time.
  const [editorValues, setEditorValues] = useState<SubjectPickerValue[]>(() =>
    mapSubjectsToPickerValues(editors || []),
  );
  const [viewerValues, setViewerValues] = useState<SubjectPickerValue[]>(() =>
    mapSubjectsToPickerValues(viewers || []),
  );
  const [saving, setSaving] = useState(false);

  const onSave = () => {
    setSaving(true);
    SupersetClient.put({
      endpoint: `/api/v1/canvas/${canvasId}`,
      jsonPayload: {
        editors: mapSubjectPickerValuesToIds(editorValues),
        // Left out entirely unless this form both showed viewers and knew
        // what they were: the update preserves any field the payload omits,
        // so omitting is how saving avoids clearing a set it never held.
        ...(enableViewers && viewersKnown
          ? { viewers: mapSubjectPickerValuesToIds(viewerValues) }
          : {}),
      },
    }).then(
      () => {
        setSaving(false);
        addSuccessToast?.(t('Changed access to: %s', canvasTitle));
        onSaved?.();
        onHide();
      },
      createErrorHandler(errMsg => {
        setSaving(false);
        addDangerToast(
          t(
            'There was an issue changing access to %s: %s',
            canvasTitle,
            errMsg,
          ),
        );
      }),
    );
  };

  return (
    <Modal
      show={show}
      onHide={onHide}
      onHandledPrimaryAction={onSave}
      primaryButtonName={t('Save')}
      primaryButtonLoading={saving}
      title={t('Share canvas')}
      name={t('Share canvas')}
      responsive
    >
      <ModalFormField
        label={t('Editors')}
        testId="canvas-editors-field"
        helperText={t(
          'Editors is a list of subjects who can alter the canvas. Searchable by name.',
        )}
      >
        <SubjectPicker
          relatedUrl="/api/v1/canvas/related/editors"
          dataTest="canvas-editors-select"
          allowClear
          ariaLabel={t('Editors')}
          disabled={saving}
          onChange={setEditorValues}
          value={editorValues}
          placeholder={t('Search editors')}
        />
      </ModalFormField>
      {enableViewers && viewersKnown && (
        <ModalFormField
          label={t('Viewers')}
          testId="canvas-viewers-field"
          helperText={t(
            'Viewers is a list of subjects who can view the canvas. If no viewers are defined, the canvas is accessible to all users with appropriate datasource permissions.',
          )}
          bottomSpacing={false}
        >
          <SubjectPicker
            relatedUrl="/api/v1/canvas/related/viewers"
            dataTest="canvas-viewers-select"
            allowClear
            ariaLabel={t('Viewers')}
            disabled={saving}
            onChange={setViewerValues}
            value={viewerValues}
            placeholder={t('Search viewers')}
          />
        </ModalFormField>
      )}
    </Modal>
  );
}

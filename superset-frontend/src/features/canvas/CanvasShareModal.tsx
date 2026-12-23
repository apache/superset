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
import { useEffect, useState } from 'react';
import { t } from '@apache-superset/core/translation';
import {
  FeatureFlag,
  isFeatureEnabled,
  SupersetClient,
} from '@superset-ui/core';
import { Modal } from '@superset-ui/core/components';
import { Alert } from '@apache-superset/core/components';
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
  // The caller's copy is only a first paint: it may have been loaded long
  // ago, and a row from the list cannot carry everything. What the canvas
  // holds is read below, and that is what gets saved.
  const [editorValues, setEditorValues] = useState<SubjectPickerValue[]>(() =>
    mapSubjectsToPickerValues(editors || []),
  );
  const [viewerValues, setViewerValues] = useState<SubjectPickerValue[]>(() =>
    mapSubjectsToPickerValues(viewers || []),
  );
  // Until the canvas has been read, this form does not know its subjects
  // well enough to write them back: saving a set it never held would undo
  // whatever changed in the meantime.
  const [loaded, setLoaded] = useState(false);
  // A canvas that could not be read leaves the form on the caller's copy
  // rather than stranded: it says what it is showing, and still writes the
  // fields it does know.
  const [loadFailed, setLoadFailed] = useState(false);
  const [saving, setSaving] = useState(false);
  // Ready to be used at all -- either the canvas was read, or reading it
  // failed and the caller's copy is what there is.
  const ready = loaded || loadFailed;
  // Viewers are only safe to write back when their current value is known:
  // from the canvas itself, or from a caller that carried them.
  const viewersKnown = loaded || viewers !== undefined;

  // Mirrors what `createErrorHandler` hands its callback: a parsed error is
  // not always a plain string.
  const addDangerViewersToast = (
    errMsg?: string | Record<string, string[] | string>,
  ) =>
    addDangerToast(
      t('There was an issue loading access for %s: %s', canvasTitle, errMsg),
    );

  useEffect(() => {
    let current = true;
    SupersetClient.get({ endpoint: `/api/v1/canvas/${canvasId}` }).then(
      ({ json }) => {
        if (!current) return;
        setEditorValues(mapSubjectsToPickerValues(json?.result?.editors || []));
        setViewerValues(mapSubjectsToPickerValues(json?.result?.viewers || []));
        setLoaded(true);
      },
      createErrorHandler(errMsg => {
        if (!current) return;
        setLoadFailed(true);
        addDangerViewersToast(errMsg);
      }),
    );
    return () => {
      current = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [canvasId]);

  const onSave = () => {
    setSaving(true);
    SupersetClient.put({
      endpoint: `/api/v1/canvas/${canvasId}`,
      jsonPayload: {
        editors: mapSubjectPickerValuesToIds(editorValues),
        // Left out entirely while viewers are hidden: the update preserves
        // any field the payload omits, so omitting is how saving avoids
        // clearing a set this form never showed.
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
      disablePrimaryButton={!ready}
      title={t('Share canvas')}
      name={t('Share canvas')}
      responsive
    >
      {loadFailed && (
        <Alert
          type="warning"
          showIcon
          data-test="canvas-share-stale"
          message={t('Showing access as it was last loaded')}
          description={t(
            "The canvas' current access could not be read, so this may be out of date. Reopen to try again.",
          )}
        />
      )}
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
          disabled={saving || !ready}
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
            'Viewers is a list of subjects who can view the canvas. Editors and admins can always view it.',
          )}
          bottomSpacing={false}
        >
          <SubjectPicker
            relatedUrl="/api/v1/canvas/related/viewers"
            dataTest="canvas-viewers-select"
            allowClear
            ariaLabel={t('Viewers')}
            disabled={saving || !ready}
            onChange={setViewerValues}
            value={viewerValues}
            placeholder={t('Search viewers')}
          />
        </ModalFormField>
      )}
    </Modal>
  );
}

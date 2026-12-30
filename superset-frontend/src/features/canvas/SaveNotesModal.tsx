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
import { css, styled } from '@apache-superset/core/theme';
import { t } from '@apache-superset/core/translation';
import { Modal } from '@superset-ui/core/components';
import type { DraftSaveNotes } from './types';

const Notes = styled.dl`
  ${({ theme }) => css`
    margin: 0;

    dt {
      font-weight: ${theme.fontWeightStrong};
    }

    dd {
      margin: 0 0 ${theme.sizeUnit * 3}px;
    }

    ul {
      margin: 0;
      padding-left: ${theme.sizeUnit * 5}px;
    }
  `}
`;

interface SaveNotesModalProps {
  /** The notes to read before saving; the dialog is open while set. */
  notes?: DraftSaveNotes[];
  /** Whether the draft can't be saved at this moment. */
  disabled: boolean;
  loading: boolean;
  onHide: () => void;
  onSave: () => void;
}

/** What the widgets being saved ask the editor to read first. */
export default function SaveNotesModal({
  notes,
  disabled,
  loading,
  onHide,
  onSave,
}: SaveNotesModalProps) {
  return (
    <Modal
      show={notes !== undefined}
      title={t('Before you save')}
      primaryButtonName={t('Save')}
      onHide={onHide}
      disablePrimaryButton={disabled}
      primaryButtonLoading={loading}
      onHandledPrimaryAction={onSave}
      name="canvas-save-notes"
      // A closed dialog keeps its last contents otherwise, so the notes of
      // a save already made would linger in the page.
      destroyOnHidden
    >
      <p>{t('Widgets you changed say this about what they ask of viewers.')}</p>
      <Notes data-test="canvas-save-notes">
        {notes?.map(entry => (
          <div key={entry.widgetId}>
            <dt>{entry.name}</dt>
            <dd>
              <ul>
                {entry.notes.map((note, index) => (
                  // A widget may give the same note twice; both are shown.
                  // eslint-disable-next-line react/no-array-index-key
                  <li key={index}>{note}</li>
                ))}
              </ul>
            </dd>
          </div>
        ))}
      </Notes>
    </Modal>
  );
}

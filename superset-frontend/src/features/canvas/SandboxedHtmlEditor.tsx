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
import { Alert } from '@apache-superset/core/components';
import { SupersetClient } from '@superset-ui/core';
import {
  Button,
  Checkbox,
  Input,
  Modal,
  Space,
} from '@superset-ui/core/components';
import { DRAFT_TOKEN_HEADER } from './useCanvasDefinition';
import type { CanvasDefinitionResult } from './types';

interface EditorProps {
  result: CanvasDefinitionResult;
  draftToken: string;
  selectedId?: string;
  disabled: boolean;
  onSaved: (revision: number) => void;
}

interface Edit {
  revision: number;
  id?: string;
  description: string;
  source: string;
  bindings: string;
  emitsFilter: boolean;
}

const widgetType = 'superset.sandboxed_html';

export default function SandboxedHtmlEditor({
  result,
  draftToken,
  selectedId,
  disabled,
  onSaved,
}: EditorProps) {
  const [edit, setEdit] = useState<Edit>();
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string>();
  const selected =
    selectedId && result.widgetTypes[selectedId] === widgetType
      ? result.definition.nodes[selectedId]?.widgetId
      : undefined;
  const props = selected ? result.widgets?.[selected]?.props : undefined;

  function open() {
    setError(undefined);
    setEdit({
      revision: result.revision,
      id: props ? selectedId : undefined,
      description: String(props?.description ?? ''),
      source: String(
        props?.source ?? '<!doctype html>\n<html><body>\n\n</body></html>',
      ),
      bindings: JSON.stringify(props?.bindings ?? {}, null, 2),
      emitsFilter:
        Array.isArray(props?.emits) && props.emits.includes('filter'),
    });
  }

  async function apply() {
    if (!edit || saving || disabled) return;
    let bindings: unknown;
    try {
      bindings = JSON.parse(edit.bindings);
    } catch {
      setError(t('Enter valid JSON for the named bindings.'));
      return;
    }
    if (!edit.description.trim() || !edit.source.trim()) {
      setError(t('Enter a description and an HTML document.'));
      return;
    }
    const values = {
      description: edit.description,
      source: edit.source,
      bindings,
      emits: edit.emitsFilter ? ['filter'] : [],
    };
    const op = edit.id
      ? { op: 'set_props', id: edit.id, props: values }
      : { op: 'add', widgetType, props: values };
    setSaving(true);
    try {
      const { json } = await SupersetClient.request({
        method: 'PATCH',
        endpoint: '/api/v1/canvas/draft',
        headers: { [DRAFT_TOKEN_HEADER]: draftToken },
        jsonPayload: { revision: edit.revision, ops: [op] },
      });
      onSaved(json.result.revision);
      setEdit(undefined);
    } catch {
      setError(
        t(
          'Could not update the draft. Check the bindings, widget permissions and draft revision.',
        ),
      );
    } finally {
      setSaving(false);
    }
  }

  return (
    <>
      <Button disabled={disabled} onClick={open}>
        {props ? t('Edit sandboxed HTML') : t('Add sandboxed HTML')}
      </Button>
      {edit && (
        <Modal
          show
          name="sandboxed-html-editor"
          title={edit.id ? t('Edit sandboxed HTML') : t('Add sandboxed HTML')}
          onHide={() => {
            if (!saving) setEdit(undefined);
          }}
          onHandledPrimaryAction={apply}
          primaryButtonName={t('Apply to draft')}
          primaryButtonLoading={saving}
          width="760px"
        >
          <Space direction="vertical" css={{ width: '100%' }}>
            {error && <Alert type="error" message={error} />}
            <label>
              {t('Description')}
              <Input
                maxLength={1024}
                value={edit.description}
                onChange={event =>
                  setEdit({ ...edit, description: event.target.value })
                }
              />
            </label>
            <label>
              {t('HTML document')}
              <Input.TextArea
                rows={12}
                spellCheck={false}
                value={edit.source}
                onChange={event =>
                  setEdit({ ...edit, source: event.target.value })
                }
              />
            </label>
            <label>
              {t('Named bindings (JSON)')}
              <Input.TextArea
                rows={5}
                spellCheck={false}
                value={edit.bindings}
                onChange={event =>
                  setEdit({ ...edit, bindings: event.target.value })
                }
              />
            </label>
            <Checkbox
              checked={edit.emitsFilter}
              onChange={event =>
                setEdit({ ...edit, emitsFilter: event.target.checked })
              }
            >
              {t('Allow this widget to publish filters')}
            </Checkbox>
            <p>
              {t(
                'Apply to preview on the draft canvas. Publishing changes a shared widget everywhere it appears.',
              )}
            </p>
          </Space>
        </Modal>
      )}
    </>
  );
}

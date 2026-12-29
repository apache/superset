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
import { useCallback, useState } from 'react';
import { t } from '@apache-superset/core/translation';
import { getClientErrorObject, SupersetClient } from '@superset-ui/core';
import { useToasts } from 'src/components/MessageToasts/withToasts';
import { DRAFT_TOKEN_HEADER } from './useCanvasDefinition';
import type { WidgetEdit } from './WidgetEditModal';

/**
 * Renaming a widget and changing its props by hand, as draft operations: the
 * same `rename` and `set_props` an agent sends, so the draft lists the change
 * and undo takes it back.
 */
export function useWidgetEdit(
  draftToken: string | undefined,
  revision: number,
  adopt: (revision: number) => void,
  reload?: () => void,
) {
  const { addDangerToast } = useToasts();
  const [saving, setSaving] = useState(false);

  const apply = useCallback(
    async (nodeId: string, edit: WidgetEdit): Promise<boolean> => {
      const ops: Record<string, unknown>[] = [];
      if (edit.name !== undefined) {
        ops.push({ op: 'rename', id: nodeId, name: edit.name });
      }
      if (edit.props !== undefined) {
        ops.push({ op: 'set_props', id: nodeId, props: edit.props });
      }
      if (ops.length === 0) return true;
      // The draft was discarded or published elsewhere while the modal was
      // open; closing it as saved would drop the edit without a word.
      if (!draftToken) {
        addDangerToast(t('The widget could not be changed.'));
        return false;
      }
      setSaving(true);
      try {
        const { json } = await SupersetClient.request({
          method: 'PATCH',
          endpoint: '/api/v1/canvas/draft',
          headers: { [DRAFT_TOKEN_HEADER]: draftToken },
          jsonPayload: { revision, ops },
        });
        const written = json?.result?.revision;
        if (typeof written === 'number') adopt(written);
        reload?.();
        return true;
      } catch (response) {
        const { message, error } = await getClientErrorObject(response);
        addDangerToast(
          message || error || t('The widget could not be changed.'),
        );
        return false;
      } finally {
        setSaving(false);
      }
    },
    [draftToken, revision, adopt, reload, addDangerToast],
  );

  return { apply, saving };
}

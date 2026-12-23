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
import { css, styled } from '@apache-superset/core/theme';
import { t } from '@apache-superset/core/translation';
import {
  Button,
  ConfirmModal,
  Dropdown,
  Icons,
  Tooltip,
} from '@superset-ui/core/components';
import { Menu, MenuItem } from '@superset-ui/core/components/Menu';
import { chat, useChat } from 'src/core';
import ChangeCount from './ChangeCount';
import SaveNotesModal from './SaveNotesModal';
import type { DraftActions } from './useDraftActions';
import type { DraftHistory } from './useDraftHistory';
import type { DraftChange, DraftSaveNotes } from './types';

const Bar = styled.div`
  ${({ theme }) => css`
    display: flex;
    align-items: center;
    justify-content: flex-end;
    gap: ${theme.sizeUnit * 2}px;

    @media (prefers-reduced-motion: no-preference) {
      animation: canvas-toolbar-in ${theme.motionDurationMid} ease-out;
    }

    @keyframes canvas-toolbar-in {
      from {
        opacity: 0;
      }
    }
  `}
`;

const TIDY = 'tidy';

export interface CanvasToolbarProps {
  /** Whether this user may edit at all. */
  canEdit: boolean;
  /** Whether this user already has a draft of the canvas, which Edit resumes. */
  openDraft?: boolean;
  /** Set while a draft is open. */
  draftToken?: string;
  /** Start a draft and show it. */
  onEnter: () => void;
  /** Whether a layout write is still in flight. */
  saving: boolean;
  history: DraftHistory;
  actions: DraftActions;
  /** Whether a draft is being started. */
  starting?: boolean;
  /** What the draft holds, newest first. */
  changes?: DraftChange[];
  /** Whether the draft holds nothing, so there is nothing to save. */
  empty?: boolean;
  /** Node id -> its name, for the change list. */
  titles?: Record<string, string>;
  /** The page's own entries for the `…` menu while viewing. */
  menuItems?: MenuItem[];
  /** Compacts the layout and evens out its rows, as one step. */
  onTidy?: () => void;
}

/**
 * The canvas's header actions, in the dashboard header's order. Viewing:
 * Edit, AI assistant, `…`. Editing: Undo, Redo, the change count, Discard,
 * Save, `…`.
 */
export default function CanvasToolbar({
  canEdit,
  openDraft = false,
  draftToken,
  onEnter,
  saving,
  history,
  actions,
  starting = false,
  changes = [],
  empty,
  titles,
  menuItems = [],
  onTidy,
}: CanvasToolbarProps) {
  const editing = Boolean(draftToken);
  const { chat: registeredChat, open: chatOpen } = useChat();
  const [confirming, setConfirming] = useState(false);
  // What the widgets being saved asked the editor to read, while they read it.
  const [review, setReview] = useState<DraftSaveNotes[]>();
  // Either action ends the draft, so neither should run twice.
  const busy = actions.busy || history.busy || starting;
  const settling = Boolean(history.settling);
  // A step is held while a layout write is in flight: it replays the draft
  // from its op log, and a drop still on its way there is not in that log.
  const steppable = editing && !saving && !busy && !settling;
  const canUndo = steppable && history.canUndo;
  const canRedo = steppable && history.canRedo;
  // Only when the server has said so: an older server leaves it undefined.
  const nothingToSave = empty === true;

  // The toolbar outlives the draft, and the notes are that draft's alone.
  useEffect(() => setReview(undefined), [draftToken]);

  useEffect(() => {
    if (!editing) return undefined;
    const onKeyDown = (event: KeyboardEvent) => {
      if (!(event.ctrlKey || event.metaKey)) return;
      const key = event.key.toLowerCase();
      // event.code too: on a non-Latin layout event.key is another glyph.
      const isZ = key === 'z' || event.code === 'KeyZ';
      const isY = key === 'y' || event.code === 'KeyY';
      const undoing = isZ && !event.shiftKey;
      const redoing = isY || (isZ && event.shiftKey);
      if (!undoing && !redoing) return;
      // Inside a text field the shortcut belongs to the field.
      const target = event.target as HTMLElement | null;
      if (
        target?.isContentEditable ||
        target?.tagName === 'INPUT' ||
        target?.tagName === 'TEXTAREA'
      ) {
        return;
      }
      if (undoing ? !canUndo : !canRedo) return;
      event.preventDefault();
      if (undoing) history.undo();
      else history.redo();
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [editing, canUndo, canRedo, history.undo, history.redo]);

  const openAssistant = () => {
    chat.setDisplayMode('panel');
    chat.open();
    if (canEdit && !editing) onEnter();
  };

  const items: MenuItem[] = editing
    ? onTidy
      ? [
          {
            key: TIDY,
            label: t('Tidy up layout'),
            disabled: !steppable,
            onClick: onTidy,
          },
        ]
      : []
    : menuItems;
  // A plain element, not a nested component: creating it inline in
  // `popupRender` would remount the menu on every render (see #45312).
  // It must stay a bare `Menu` element -- antd clones the popup element
  // with a ref it calls `focus()` on for autoFocus, and a wrapper
  // component would swallow that ref.
  const toolbarMenu = <Menu selectable={false} items={items} />;
  const menu = items.length > 0 && (
    <Dropdown
      trigger={['click']}
      placement="bottomRight"
      popupRender={() => toolbarMenu}
    >
      <Button
        buttonStyle="tertiary"
        aria-label={t('More actions')}
        data-test="canvas-actions-trigger"
        icon={<Icons.EllipsisOutlined iconSize="l" />}
      />
    </Dropdown>
  );

  if (!editing) {
    return (
      <Bar data-test="canvas-toolbar">
        {canEdit && (
          <Button
            buttonStyle="tertiary"
            icon={<Icons.EditOutlined iconSize="m" />}
            loading={starting}
            disabled={busy}
            onClick={onEnter}
            tooltip={
              openDraft
                ? t('You have unsaved changes to this canvas.')
                : undefined
            }
            data-test="canvas-edit"
          >
            {openDraft ? t('Resume editing') : t('Edit')}
          </Button>
        )}
        {registeredChat && (!chatOpen || canEdit) && (
          <Button
            buttonStyle="primary"
            icon={<Icons.ThunderboltOutlined iconSize="m" />}
            disabled={busy}
            onClick={openAssistant}
            data-test="canvas-ai"
          >
            {t('AI assistant')}
          </Button>
        )}
        {menu}
      </Bar>
    );
  }

  const discard = () => {
    setConfirming(false);
    actions.discard();
  };
  const unsavable = saving || busy || settling || nothingToSave;
  const save = async () => {
    const notes = (await actions.saveNotes?.()) ?? [];
    if (notes.length > 0) {
      setReview(notes);
    } else {
      await actions.publish();
    }
  };
  return (
    <Bar data-test="canvas-toolbar">
      <Tooltip title={t('Undo')}>
        <Button
          buttonStyle="link"
          aria-label={t('Undo')}
          disabled={!canUndo}
          onClick={history.undo}
          icon={<Icons.Undo iconSize="l" />}
          data-test="canvas-undo"
        />
      </Tooltip>
      <Tooltip title={t('Redo')}>
        <Button
          buttonStyle="link"
          aria-label={t('Redo')}
          disabled={!canRedo}
          onClick={history.redo}
          icon={<Icons.Redo iconSize="l" />}
          data-test="canvas-redo"
        />
      </Tooltip>
      <ChangeCount changes={changes} titles={titles} />
      <Button
        buttonStyle="tertiary"
        disabled={saving || busy}
        // Asked first unless the server has said the draft holds nothing: a
        // draft reopened from another tab holds changes this tab never saw.
        onClick={nothingToSave ? actions.discard : () => setConfirming(true)}
        tooltip={saving ? t('Saving your changes…') : undefined}
        data-test="canvas-draft-discard"
      >
        {t('Discard')}
      </Button>
      <Button
        buttonStyle="primary"
        loading={actions.busy}
        disabled={unsavable || Boolean(review)}
        onClick={save}
        tooltip={
          (saving && t('Saving your changes…')) ||
          (nothingToSave && t('Nothing to save yet')) ||
          undefined
        }
        data-test="canvas-draft-publish"
      >
        {t('Save')}
      </Button>
      {menu}
      <ConfirmModal
        show={confirming}
        onHide={() => setConfirming(false)}
        onConfirm={discard}
        title={
          changes.length > 0
            ? t('Discard %s change(s)?', changes.length)
            : t('Discard changes?')
        }
        body={t("You can't undo this.")}
        cancelText={t('Keep editing')}
        confirmText={t('Discard')}
        confirmButtonStyle="danger"
      />
      <SaveNotesModal
        notes={review}
        // The button's guards again: undo still works behind the dialog, so
        // a Save that skipped them would commit the revision the dialog
        // opened on and be rejected.
        disabled={unsavable}
        loading={actions.busy}
        onHide={() => setReview(undefined)}
        onSave={async () => {
          await actions.publish();
          setReview(undefined);
        }}
      />
    </Bar>
  );
}

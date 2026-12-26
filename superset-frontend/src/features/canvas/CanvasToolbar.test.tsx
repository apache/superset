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
import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from 'spec/helpers/testing-library';
import { chat } from 'src/core';
import CanvasToolbar, { type CanvasToolbarProps } from './CanvasToolbar';
import type { DraftChange } from './types';

const history = {
  canUndo: false,
  canRedo: false,
  undo: jest.fn(),
  redo: jest.fn(),
  rebase: jest.fn().mockResolvedValue(undefined),
  busy: false,
};

const actions = {
  publish: jest.fn().mockResolvedValue(undefined),
  discard: jest.fn().mockResolvedValue(undefined),
  busy: false,
};

const onEnter = jest.fn();

beforeEach(() => jest.clearAllMocks());

const renderToolbar = (props: Partial<CanvasToolbarProps> = {}) =>
  render(
    <CanvasToolbar
      canEdit
      draftToken="tok-123"
      onEnter={onEnter}
      saving={false}
      history={history}
      actions={actions}
      {...props}
    />,
    { useRedux: true },
  );

test('the keyboard steps the draft too', () => {
  renderToolbar({ history: { ...history, canUndo: true, canRedo: true } });

  fireEvent.keyDown(document, { key: 'z', code: 'KeyZ', ctrlKey: true });
  expect(history.undo).toHaveBeenCalled();

  fireEvent.keyDown(document, {
    key: 'z',
    code: 'KeyZ',
    ctrlKey: true,
    shiftKey: true,
  });
  expect(history.redo).toHaveBeenCalledTimes(1);

  fireEvent.keyDown(document, { key: 'y', code: 'KeyY', ctrlKey: true });
  expect(history.redo).toHaveBeenCalledTimes(2);
});

test('the shortcut does nothing on a published canvas', () => {
  // There is no draft to step, and the browser's own undo should keep it.
  renderToolbar({
    draftToken: undefined,
    history: { ...history, canUndo: true },
  });

  fireEvent.keyDown(document, { key: 'z', code: 'KeyZ', metaKey: true });

  expect(history.undo).not.toHaveBeenCalled();
});

test('the shortcut leaves text fields alone', () => {
  renderToolbar({ history: { ...history, canUndo: true } });
  const field = document.createElement('input');
  document.body.appendChild(field);

  fireEvent.keyDown(field, { key: 'z', code: 'KeyZ', metaKey: true });

  // In a widget title, Cmd+Z belongs to the title.
  expect(history.undo).not.toHaveBeenCalled();
  field.remove();
});

const editButton = () => screen.queryByTestId('canvas-edit');

test('a canvas you may edit offers a way in', () => {
  renderToolbar({ draftToken: undefined });

  fireEvent.click(editButton() as HTMLElement);

  expect(onEnter).toHaveBeenCalled();
});

test('the way in goes once it has been taken', () => {
  // Editing is left with Save or Discard, which take its place.
  renderToolbar();

  expect(editButton()).not.toBeInTheDocument();
});

test('someone who may not edit is not offered the way in', () => {
  renderToolbar({ canEdit: false, draftToken: undefined });

  expect(editButton()).not.toBeInTheDocument();
});

test('someone who may not edit is told why nothing moves', async () => {
  renderToolbar({ canEdit: false, draftToken: undefined });

  fireEvent.mouseEnter(screen.getByText('View only'));

  expect(
    await screen.findByText('You can view this canvas but not edit it.'),
  ).toBeInTheDocument();
});

test('an editor sees no view-only mark', () => {
  renderToolbar({ draftToken: undefined });

  expect(screen.queryByText('View only')).not.toBeInTheDocument();
});

test('the assistant is there for someone who may not edit', () => {
  // A canvas is read through the assistant as much as it is built with it.
  chat.registerChat(
    { id: 'acme.chat', name: 'Acme Chat' },
    () => <button type="button">Bubble</button>,
    () => <div>Panel</div>,
  );
  renderToolbar({ canEdit: false, draftToken: undefined });

  expect(
    screen.getByRole('button', { name: /AI assistant/ }),
  ).toBeInTheDocument();
});

test('and steps aside once the assistant is already open', () => {
  // The button exists to open the assistant, so it has nothing to do while
  // the assistant is open -- and a canvas that loads with the chat showing
  // would otherwise carry a button that does nothing from the start.
  chat.registerChat(
    { id: 'acme.chat', name: 'Acme Chat' },
    () => <button type="button">Bubble</button>,
    () => <div>Panel</div>,
  );
  chat.open();
  try {
    renderToolbar({ canEdit: false, draftToken: undefined });

    expect(
      screen.queryByRole('button', { name: /AI assistant/ }),
    ).not.toBeInTheDocument();
  } finally {
    // A singleton: left open it would hide the button in every later test.
    chat.close();
  }
});

test('and comes back when the assistant is closed again', () => {
  chat.registerChat(
    { id: 'acme.chat', name: 'Acme Chat' },
    () => <button type="button">Bubble</button>,
    () => <div>Panel</div>,
  );
  chat.open();
  chat.close();
  renderToolbar({ canEdit: false, draftToken: undefined });

  expect(
    screen.getByRole('button', { name: /AI assistant/ }),
  ).toBeInTheDocument();
});

const changes: DraftChange[] = [
  { kind: 'resized', nodeId: 'rv', by: 'user' },
  { kind: 'edited', nodeId: 'ps', by: 'ai' },
];

test('the count says how much the draft holds', () => {
  renderToolbar({ changes });

  expect(screen.getByTestId('canvas-draft-changes')).toHaveTextContent('2');
});

test('a draft nobody has written to counts nothing', () => {
  // Empty is the state a draft starts in; a "0 changes" label would be noise
  // beside a sentence that already says what is going on.
  renderToolbar({ changes: [] });

  expect(screen.queryByTestId('canvas-draft-changes')).not.toBeInTheDocument();
});

test('the list names each change, its widget, and who made it', () => {
  renderToolbar({
    changes,
    titles: { rv: 'Revenue by month', ps: 'Pipeline by stage' },
  });

  fireEvent.click(screen.getByTestId('canvas-draft-changes'));

  const listed = screen.getByTestId('canvas-change-list');
  expect(listed).toHaveTextContent('Resized');
  expect(listed).toHaveTextContent('Revenue by month');
  expect(listed).toHaveTextContent('You');
  // The agent's own changes are attributed to it, not to whoever's rights it
  // was acting with.
  expect(listed).toHaveTextContent('Pipeline by stage');
  expect(listed).toHaveTextContent('AI');
});

test('a change to a widget with no title falls back to its node', () => {
  // A removed widget has no title left to look up.
  renderToolbar({ changes: [{ kind: 'removed', nodeId: 'ad', by: 'user' }] });

  fireEvent.click(screen.getByTestId('canvas-draft-changes'));

  expect(screen.getByTestId('canvas-change-list')).toHaveTextContent('ad');
});

test('undo and redo follow what the draft says is available', () => {
  renderToolbar({ history: { ...history, canUndo: true } });

  const undo = screen.getByRole('button', { name: 'Undo' });
  expect(undo).toBeEnabled();
  expect(screen.getByRole('button', { name: 'Redo' })).toBeDisabled();

  fireEvent.click(undo);

  expect(history.undo).toHaveBeenCalled();
});

test('stepping is held while a layout change is still saving', () => {
  // An undo replays the draft from its op log; a drop still in flight is not
  // in that log yet, so stepping now would rebuild a draft without it and
  // then have the write land on top.
  renderToolbar({ saving: true, history: { ...history, canUndo: true } });

  expect(screen.getByRole('button', { name: 'Undo' })).toBeDisabled();
});

test('publishing is held while a layout change is still saving', () => {
  renderToolbar({ saving: true });

  const publish = screen.getByRole('button', { name: 'Save' });
  expect(publish).toBeDisabled();

  fireEvent.click(publish);

  // Committing now would publish the revision before that change landed and
  // then delete the draft, losing it.
  expect(actions.publish).not.toHaveBeenCalled();
});

test('discarding is held while a layout change is still saving', () => {
  // A discard landing between a save's read and its write-back would delete
  // the draft and then have it recreated by that save, so the token still
  // opens changes the user was told were discarded.
  renderToolbar({ saving: true });

  const discard = screen.getByRole('button', { name: 'Discard' });
  expect(discard).toBeDisabled();

  fireEvent.click(discard);

  expect(actions.discard).not.toHaveBeenCalled();
});

test('a step not yet on screen holds the next step and Save, but not Discard', () => {
  // Both would name the revision on screen, which the step has moved past;
  // a discard names none. Held here whatever the history offers.
  renderToolbar({
    history: { ...history, canUndo: true, canRedo: true, settling: true },
  });

  expect(screen.getByRole('button', { name: 'Undo' })).toBeDisabled();
  expect(screen.getByRole('button', { name: 'Redo' })).toBeDisabled();
  expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
  expect(screen.getByRole('button', { name: 'Discard' })).toBeEnabled();
});

test('each kind of change is named and coloured in the list', () => {
  // Every kind has its own colour, so a glance down the list separates them.
  renderToolbar({
    changes: [
      { kind: 'new', nodeId: 'a', by: 'ai' },
      { kind: 'edited', nodeId: 'b', by: 'user' },
      { kind: 'moved', nodeId: 'c', by: 'user' },
      { kind: 'resized', nodeId: 'd', by: 'user' },
      { kind: 'removed', nodeId: 'e', by: 'user' },
    ],
  });

  fireEvent.click(screen.getByTestId('canvas-draft-changes'));
  const listed = screen.getByTestId('canvas-change-list');

  ['New', 'Edited', 'Moved', 'Resized', 'Removed'].forEach(word =>
    expect(listed).toHaveTextContent(word),
  );
  // Five kinds, five colours, each used once.
  const coloured = [
    'success',
    'processing',
    'warning',
    'purple',
    'error',
  ].flatMap(colour => [...listed.querySelectorAll(`.ant-tag-${colour}`)]);
  expect(coloured).toHaveLength(5);
});

test('there is nothing to save until the draft holds something', () => {
  // A draft opens empty, and undoing back to the start empties it again.
  renderToolbar({ empty: true });

  expect(screen.getByTestId('canvas-draft-publish')).toBeDisabled();
});

test('and the button comes alive as soon as it does', () => {
  renderToolbar({ empty: false, changes });

  expect(screen.getByTestId('canvas-draft-publish')).toBeEnabled();
});

test('a draft that lists no changes can still have something to save', () => {
  // A canvas setting has no node to name it after, so it takes effect and
  // lists nothing. Reading the list instead of the draft would make that
  // change the one kind nobody could keep.
  renderToolbar({ empty: false, changes: [] });

  expect(screen.getByTestId('canvas-draft-publish')).toBeEnabled();
});

test('a server that says nothing either way leaves saving alone', () => {
  // An older server. Disabling the one way to keep the work on the strength
  // of a missing field is the worse way to be wrong.
  renderToolbar();

  expect(screen.getByTestId('canvas-draft-publish')).toBeEnabled();
});

test('discarding stays available with nothing to discard', () => {
  // Save and Discard are the only ways out of editing, so if Save is off this
  // has to be on or the draft cannot be left at all.
  renderToolbar({ empty: true });

  expect(screen.getByTestId('canvas-draft-discard')).toBeEnabled();
});

test('the change list lines its columns up across rows', () => {
  // The list is the grid, not each row: three columns sized once for the
  // whole list, so every name begins at the same place. Laid out a row at a
  // time, each tag sized to its own word and "Resized" pushed its name
  // further right than "Moved" did.
  //
  // Asserted as the two declarations that make it work, because jsdom lays
  // nothing out and so cannot be asked where anything ended up; the real
  // check is in a browser.
  renderToolbar({ empty: false, changes });
  fireEvent.click(screen.getByTestId('canvas-draft-changes'));

  const list = screen.getByTestId('canvas-change-list');
  expect(getComputedStyle(list).gridTemplateColumns).toBe('auto 1fr auto');
  expect(getComputedStyle(list.firstElementChild as Element).display).toBe(
    'contents',
  );
});

test('discarding a draft with changes asks first', async () => {
  renderToolbar({ empty: false, changes });

  fireEvent.click(screen.getByTestId('canvas-draft-discard'));

  expect(await screen.findByText('Discard 2 change(s)?')).toBeInTheDocument();
  expect(actions.discard).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: 'Keep editing' }));
  expect(actions.discard).not.toHaveBeenCalled();
});

test('confirming the discard throws the draft away', async () => {
  renderToolbar({ empty: false, changes });

  fireEvent.click(screen.getByTestId('canvas-draft-discard'));
  const dialog = await screen.findByRole('dialog');
  fireEvent.click(within(dialog).getByRole('button', { name: 'Discard' }));

  expect(actions.discard).toHaveBeenCalledTimes(1);
});

test('discarding an empty draft does not ask', () => {
  renderToolbar({ empty: true, changes: [] });

  fireEvent.click(screen.getByTestId('canvas-draft-discard'));

  expect(actions.discard).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
});

test('discarding asks first until the server says the draft holds nothing', async () => {
  // A draft reopened from another tab holds changes this tab never listed.
  renderToolbar({ empty: undefined, changes: [] });

  fireEvent.click(screen.getByTestId('canvas-draft-discard'));

  expect(await screen.findByText('Discard changes?')).toBeInTheDocument();
  expect(actions.discard).not.toHaveBeenCalled();
});

test('the way in says it resumes a draft that is already open', () => {
  renderToolbar({ draftToken: undefined, openDraft: true });

  expect(editButton()).toHaveTextContent('Resume editing');
});

test('editing swaps Edit for Discard and Save, with Save the only primary', () => {
  renderToolbar();

  const save = screen.getByRole('button', { name: 'Save' });
  const discard = screen.getByRole('button', { name: 'Discard' });
  expect(save).toHaveClass('ant-btn-variant-solid');
  expect(discard).not.toHaveClass('ant-btn-variant-solid');
  expect(discard).not.toHaveClass('ant-btn-variant-filled');
});

test('the assistant also opens editing for someone who may edit', () => {
  chat.registerChat(
    { id: 'acme.chat', name: 'Acme Chat' },
    () => null,
    () => null,
  );
  try {
    renderToolbar({ draftToken: undefined });

    fireEvent.click(screen.getByRole('button', { name: /AI assistant/ }));

    expect(chat.isOpen()).toBe(true);
    expect(onEnter).toHaveBeenCalledTimes(1);
  } finally {
    chat.close();
  }
});

test('the assistant only opens the chat for someone who may not edit', () => {
  chat.registerChat(
    { id: 'acme.chat', name: 'Acme Chat' },
    () => null,
    () => null,
  );
  try {
    renderToolbar({ canEdit: false, draftToken: undefined });

    fireEvent.click(screen.getByRole('button', { name: /AI assistant/ }));

    expect(chat.isOpen()).toBe(true);
    expect(onEnter).not.toHaveBeenCalled();
  } finally {
    chat.close();
  }
});

test('the edit menu tidies the layout', async () => {
  const onTidy = jest.fn();
  renderToolbar({ onTidy });

  fireEvent.click(screen.getByRole('button', { name: 'More actions' }));
  fireEvent.click(await screen.findByText('Tidy up layout'));

  expect(onTidy).toHaveBeenCalledTimes(1);
});

test("the viewing menu holds the page's own entries", async () => {
  const onClick = jest.fn();
  renderToolbar({
    draftToken: undefined,
    menuItems: [{ key: 'history', label: 'Version history', onClick }],
  });

  fireEvent.click(screen.getByRole('button', { name: 'More actions' }));
  fireEvent.click(await screen.findByText('Version history'));

  expect(onClick).toHaveBeenCalled();
});

test('saving with no notes publishes straight away', async () => {
  const saveNotes = jest.fn().mockResolvedValue([]);
  renderToolbar({ actions: { ...actions, saveNotes } });

  fireEvent.click(screen.getByTestId('canvas-draft-publish'));

  await waitFor(() => expect(actions.publish).toHaveBeenCalledTimes(1));
  expect(screen.queryByTestId('canvas-save-notes')).not.toBeInTheDocument();
});

test('notes from the changed widgets are read before the save goes ahead', async () => {
  const saveNotes = jest.fn().mockResolvedValue([
    {
      widgetId: 'app-1',
      name: 'Sales app',
      notes: ['Loads code from cdn.example.org'],
    },
  ]);
  renderToolbar({ actions: { ...actions, saveNotes } });

  fireEvent.click(screen.getByTestId('canvas-draft-publish'));

  const notes = await screen.findByTestId('canvas-save-notes');
  expect(notes).toHaveTextContent('Sales app');
  expect(notes).toHaveTextContent('Loads code from cdn.example.org');
  expect(actions.publish).not.toHaveBeenCalled();

  fireEvent.click(screen.getByTestId('modal-confirm-button'));
  await waitFor(() => expect(actions.publish).toHaveBeenCalledTimes(1));
});

test('the notes dialog saves under the same guards as the button', async () => {
  const saveNotes = jest
    .fn()
    .mockResolvedValue([
      { widgetId: 'app-1', name: 'Sales app', notes: ['Loads code'] },
    ]);
  const { rerender } = renderToolbar({ actions: { ...actions, saveNotes } });

  fireEvent.click(screen.getByTestId('canvas-draft-publish'));
  await screen.findByTestId('canvas-save-notes');
  // Undo still works behind the dialog, so the draft can move on while it
  // is open: a step still settling holds this Save back like the button's.
  rerender(
    <CanvasToolbar
      canEdit
      draftToken="tok-123"
      onEnter={onEnter}
      history={{ ...history, settling: true }}
      actions={{ ...actions, saveNotes }}
      saving={false}
    />,
  );

  expect(screen.getByTestId('modal-confirm-button')).toBeDisabled();
});

test('the notes dialog stays open until the save is done', async () => {
  let finish = () => {};
  const publish = jest.fn(
    () =>
      new Promise<void>(resolve => {
        finish = resolve;
      }),
  );
  const saveNotes = jest
    .fn()
    .mockResolvedValue([
      { widgetId: 'app-1', name: 'Sales app', notes: ['Loads code'] },
    ]);
  renderToolbar({ actions: { ...actions, publish, saveNotes } });

  fireEvent.click(screen.getByTestId('canvas-draft-publish'));
  await screen.findByTestId('canvas-save-notes');
  fireEvent.click(screen.getByTestId('modal-confirm-button'));

  expect(publish).toHaveBeenCalledTimes(1);
  expect(screen.getByTestId('canvas-save-notes')).toBeInTheDocument();
  finish();
  await waitFor(() =>
    expect(screen.queryByTestId('canvas-save-notes')).not.toBeInTheDocument(),
  );
});

test('closing the notes saves nothing', async () => {
  const saveNotes = jest
    .fn()
    .mockResolvedValue([
      { widgetId: 'app-1', name: 'Sales app', notes: ['Loads code'] },
    ]);
  renderToolbar({ actions: { ...actions, saveNotes } });

  fireEvent.click(screen.getByTestId('canvas-draft-publish'));
  await screen.findByTestId('canvas-save-notes');
  fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));

  expect(actions.publish).not.toHaveBeenCalled();
});

test('notes left open do not carry over to the next draft', async () => {
  const saveNotes = jest
    .fn()
    .mockResolvedValue([
      { widgetId: 'app-1', name: 'Sales app', notes: ['Loads code'] },
    ]);
  const toolbar = (draftToken?: string) => (
    <CanvasToolbar
      canEdit
      draftToken={draftToken}
      onEnter={onEnter}
      history={history}
      actions={{ ...actions, saveNotes }}
      saving={false}
    />
  );
  const { rerender } = render(toolbar('tok-123'), { useRedux: true });
  fireEvent.click(screen.getByTestId('canvas-draft-publish'));
  await screen.findByTestId('canvas-save-notes');

  rerender(toolbar());
  rerender(toolbar('tok-456'));

  expect(screen.queryByTestId('canvas-save-notes')).not.toBeInTheDocument();
});

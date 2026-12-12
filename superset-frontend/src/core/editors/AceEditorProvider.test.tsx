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
import { useState, ReactElement, type Ref } from 'react';
import {
  render as rtlRender,
  screen,
  waitFor,
  cleanup,
} from '@testing-library/react';
import '@testing-library/jest-dom';
import userEvent from '@testing-library/user-event';
import { ThemeProvider, supersetTheme } from '@apache-superset/core/theme';
import type { editors } from '@apache-superset/core';
import AceEditorProvider from './AceEditorProvider';

type EditorProps = editors.EditorProps;
type EditorHandle = editors.EditorHandle;

const mockEventHandlers: Record<string, (() => void) | undefined> = {};

// Captures the latest props passed to the mocked editor component so tests
// can drive the onChange contract the way react-ace fires it.
type MockEditorProps = {
  value?: string;
  onChange?: (value: string) => void;
  onBlur?: () => void;
  onLoad?: () => void;
};
let mockEditorProps: MockEditorProps = {};

// Imperative edits go through the real editor API, which makes react-ace
// fire its onChange synchronously; mirror that so handle edits reach the
// provider's batching the way they do in the app.
let mockDocument = '';
const emitMockDocument = (nextDocument: string) => {
  mockDocument = nextDocument;
  mockEditorProps.onChange?.(nextDocument);
};

const mockEditor = {
  focus: jest.fn(),
  setValue: jest.fn((nextValue: string) => emitMockDocument(nextValue)),
  insert: jest.fn((text: string) => emitMockDocument(`${mockDocument}${text}`)),
  getCursorPosition: jest.fn(() => ({ row: 1, column: 5 })),
  getSelection: jest.fn(() => ({
    getRange: () => ({
      start: { row: 0, column: 0 },
      end: { row: 0, column: 10 },
    }),
  })),
  commands: {
    addCommand: jest.fn(),
    exec: jest.fn((name: string) => {
      if (name === 'removeline') emitMockDocument('');
    }),
  },
  selection: {
    on: jest.fn((event: string, handler: () => void) => {
      mockEventHandlers[event] = handler;
    }),
  },
};

let mockOnLoadCallback: ((editor: typeof mockEditor) => void) | undefined;

jest.mock('@superset-ui/core/components', () => {
  const { forwardRef, useImperativeHandle } = jest.requireActual('react');
  return {
    __esModule: true,
    // forwardRef so the provider's imperative handle reaches mockEditor
    // through `ref.current.editor`, as it reaches Ace through react-ace.
    FullSQLEditor: forwardRef(
      (props: MockEditorProps, ref: Ref<{ editor: typeof mockEditor }>) => {
        useImperativeHandle(ref, () => ({ editor: mockEditor }));
        mockEditorProps = props;
        mockOnLoadCallback = props.onLoad;
        return <div data-test="sql-editor" />;
      },
    ),
    JsonEditor: () => <div data-test="json-editor" />,
    MarkdownEditor: () => <div data-test="markdown-editor" />,
    CssEditor: () => <div data-test="css-editor" />,
    ConfigEditor: () => <div data-test="config-editor" />,
  };
});

const render = (ui: ReactElement) =>
  rtlRender(<ThemeProvider theme={supersetTheme}>{ui}</ThemeProvider>);

afterEach(() => {
  cleanup();
  jest.clearAllMocks();
  mockOnLoadCallback = undefined;
  mockEditorProps = {};
  mockDocument = '';
  Object.keys(mockEventHandlers).forEach(key => delete mockEventHandlers[key]);
});

const defaultProps: EditorProps = {
  id: 'test-editor',
  value: 'SELECT * FROM table',
  onChange: jest.fn(),
  language: 'sql',
};

const renderEditor = (props: Partial<EditorProps> = {}) => {
  const result = render(<AceEditorProvider {...defaultProps} {...props} />);
  if (mockOnLoadCallback) {
    mockOnLoadCallback(mockEditor);
  }
  return result;
};

test('onSelectionChange uses latest callback after prop change', async () => {
  const firstCallback = jest.fn();
  const secondCallback = jest.fn();

  const CallbackSwitcher = () => {
    const [useSecond, setUseSecond] = useState(false);
    return (
      <>
        <button type="button" onClick={() => setUseSecond(true)}>
          Switch
        </button>
        <AceEditorProvider
          {...defaultProps}
          onSelectionChange={useSecond ? secondCallback : firstCallback}
        />
      </>
    );
  };

  render(<CallbackSwitcher />);

  if (mockOnLoadCallback) {
    mockOnLoadCallback(mockEditor);
  }

  await waitFor(() => expect(mockEventHandlers.changeSelection).toBeDefined());

  mockEventHandlers.changeSelection!();
  expect(firstCallback).toHaveBeenCalled();
  expect(secondCallback).not.toHaveBeenCalled();
  firstCallback.mockClear();

  await userEvent.click(screen.getByRole('button', { name: /switch/i }));
  mockEventHandlers.changeSelection!();

  expect(secondCallback).toHaveBeenCalled();
  expect(firstCallback).not.toHaveBeenCalled();
});

test('onCursorPositionChange uses latest callback after prop change', async () => {
  const firstCallback = jest.fn();
  const secondCallback = jest.fn();

  const CallbackSwitcher = () => {
    const [useSecond, setUseSecond] = useState(false);
    return (
      <>
        <button type="button" onClick={() => setUseSecond(true)}>
          Switch
        </button>
        <AceEditorProvider
          {...defaultProps}
          onCursorPositionChange={useSecond ? secondCallback : firstCallback}
        />
      </>
    );
  };

  render(<CallbackSwitcher />);

  if (mockOnLoadCallback) {
    mockOnLoadCallback(mockEditor);
  }

  await waitFor(() => expect(mockEventHandlers.changeCursor).toBeDefined());

  mockEventHandlers.changeCursor!();
  expect(firstCallback).toHaveBeenCalled();
  expect(secondCallback).not.toHaveBeenCalled();
  firstCallback.mockClear();

  await userEvent.click(screen.getByRole('button', { name: /switch/i }));
  mockEventHandlers.changeCursor!();

  expect(secondCallback).toHaveBeenCalled();
  expect(firstCallback).not.toHaveBeenCalled();
});

test('cursor position callback receives correct position format', async () => {
  const onCursorPositionChange = jest.fn();
  renderEditor({ onCursorPositionChange });

  await waitFor(() => expect(mockEventHandlers.changeCursor).toBeDefined());
  mockEventHandlers.changeCursor!();

  expect(onCursorPositionChange).toHaveBeenCalledWith({ line: 1, column: 5 });
});

test('selection callback receives correct range format', async () => {
  const onSelectionChange = jest.fn();
  renderEditor({ onSelectionChange });

  await waitFor(() => expect(mockEventHandlers.changeSelection).toBeDefined());
  mockEventHandlers.changeSelection!();

  expect(onSelectionChange).toHaveBeenCalledWith([
    { start: { line: 0, column: 0 }, end: { line: 0, column: 10 } },
  ]);
});

test('onChange emits once per task with the final value when the editor fires several change events', async () => {
  // With several cursors Ace applies a keystroke per selection, so react-ace
  // reports an intermediate document value (first cursor applied) and then
  // the final one within the same task. The provider must coalesce them:
  // an intermediate value rendered back into the controlled `value` prop
  // makes react-ace call editor.setValue() mid-keystroke, which collapses
  // the multi-selection and moves a cursor to the document end.
  const onChange = jest.fn();
  renderEditor({ onChange });

  const editorOnChange = mockEditorProps.onChange!;
  expect(editorOnChange).toBeDefined();

  editorOnChange('abcX');
  editorOnChange('abcX\ndefX');

  expect(onChange).not.toHaveBeenCalled();

  await waitFor(() => expect(onChange).toHaveBeenCalledTimes(1));
  expect(onChange).toHaveBeenCalledWith('abcX\ndefX');

  // The scheduling flag must reset after a flush, or every later keystroke
  // would be buffered without ever reaching the consumer.
  editorOnChange('abcXY\ndefXY');

  await waitFor(() => expect(onChange).toHaveBeenCalledTimes(2));
  expect(onChange).toHaveBeenLastCalledWith('abcXY\ndefXY');
});

test('a re-render before the flush keeps the controlled value on the pending edit', async () => {
  // Backspace moves the cursor before it changes the document, so SQL Lab's
  // cursor-position update can re-render the editor before the flush while
  // the `value` prop still holds the previous SQL. Handing that stale value
  // to react-ace would replace the edited document with it.
  const onChange = jest.fn();
  const { rerender } = renderEditor({ onChange, value: 'SELECT 12' });

  mockEditorProps.onChange!('SELECT 1');
  rerender(
    <ThemeProvider theme={supersetTheme}>
      <AceEditorProvider
        {...defaultProps}
        onChange={onChange}
        value="SELECT 12"
      />
    </ThemeProvider>,
  );

  expect(onChange).not.toHaveBeenCalled();
  expect(mockEditorProps.value).toBe('SELECT 1');

  await waitFor(() => expect(onChange).toHaveBeenCalledWith('SELECT 1'));
});

test('blur before the flush delivers the pending value to onChange and onBlur', async () => {
  const onChange = jest.fn();
  const onBlur = jest.fn();
  renderEditor({ onChange, onBlur, value: 'SELECT 1' });

  mockEditorProps.onChange!('SELECT 12');
  mockEditorProps.onBlur!();

  expect(onChange).toHaveBeenCalledTimes(1);
  expect(onChange).toHaveBeenCalledWith('SELECT 12');
  expect(onBlur).toHaveBeenCalledWith('SELECT 12');

  // The microtask queued by the change finds nothing left to deliver.
  await Promise.resolve();
  expect(onChange).toHaveBeenCalledTimes(1);
});

test('a pending value is delivered when the editor unmounts mid-keystroke', async () => {
  const onChange = jest.fn();
  const { unmount } = renderEditor({ onChange });

  const editorOnChange = mockEditorProps.onChange!;
  editorOnChange('abcX');

  unmount();

  await waitFor(() => expect(onChange).toHaveBeenCalledWith('abcX'));
});

test('imperative edits reach onChange before returning, so edit-then-run sees the new SQL', async () => {
  // SQL Lab's executeQuery reads the SQL from Redux, which this onChange
  // feeds. `editor.setValue(sql); sqlLab.executeQuery()` must not run the
  // previous SQL because the change was still waiting for the batched flush.
  let storedSql = 'SELECT 1';
  const onChange = jest.fn((sql: string) => {
    storedSql = sql;
  });
  const onReady = jest.fn();
  renderEditor({ onChange, onReady, value: storedSql });
  const handle: EditorHandle = onReady.mock.calls[0][0];

  handle.setValue('SELECT 2');
  expect(storedSql).toBe('SELECT 2');

  handle.insertText(' + 1');
  expect(storedSql).toBe('SELECT 2 + 1');

  handle.executeCommand('removeline');
  expect(storedSql).toBe('');

  // The microtasks the edits queued find nothing left to deliver.
  await Promise.resolve();
  expect(onChange).toHaveBeenCalledTimes(3);
});

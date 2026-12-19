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

/**
 * @fileoverview Default Ace Editor provider implementation.
 *
 * This module wraps the existing Ace editor components to implement the
 * standard EditorProps interface, serving as the default editor when no
 * extension provides a custom implementation.
 */

import {
  useRef,
  useEffect,
  useCallback,
  useImperativeHandle,
  forwardRef,
  useMemo,
  type Ref,
} from 'react';
import type AceEditor from 'react-ace';
import type { editors } from '@apache-superset/core';
import {
  FullSQLEditor,
  JsonEditor,
  MarkdownEditor,
  CssEditor,
  ConfigEditor,
  JSEditor,
  type AceCompleterKeyword,
} from '@superset-ui/core/components';
import { Disposable } from '../models';

type EditorKeyword = editors.EditorKeyword;
type EditorProps = editors.EditorProps;
type EditorHandle = editors.EditorHandle;
type Position = editors.Position;
type Range = editors.Range;
type Selection = editors.Selection;
type EditorAnnotation = editors.EditorAnnotation;
type CompletionProvider = editors.CompletionProvider;
type ContentChange = editors.ContentChange;
type ContentChangeEvent = editors.ContentChangeEvent;

/**
 * Maps EditorLanguage to the corresponding Ace editor component.
 */
const getEditorComponent = (language: string) => {
  switch (language) {
    case 'sql':
      return FullSQLEditor;
    case 'json':
      return JsonEditor;
    case 'markdown':
      return MarkdownEditor;
    case 'css':
      return CssEditor;
    case 'yaml':
      return ConfigEditor;
    case 'javascript':
      return JSEditor;
    default:
      console.warn(
        `Unknown editor language "${language}", falling back to SQL editor`,
      );
      return FullSQLEditor;
  }
};

/**
 * Converts EditorAnnotation to Ace annotation format.
 */
const toAceAnnotation = (annotation: EditorAnnotation) => ({
  row: annotation.line,
  column: annotation.column ?? 0,
  text: annotation.message,
  type: annotation.severity,
});

/**
 * Creates an EditorHandle implementation backed by an Ace editor instance.
 *
 * `flushPendingChange` delivers any document change the provider is still
 * holding for its batched onChange. Methods that edit the document call it
 * before returning, so a caller that edits and then reads consumer state
 * (e.g. `editor.setValue(sql)` followed by running the query) sees the edit.
 */
const createAceEditorHandle = (
  aceEditorRef: React.RefObject<AceEditor>,
  completionProviders: React.MutableRefObject<Map<string, CompletionProvider>>,
  flushPendingChange: () => void,
): EditorHandle => ({
  focus: () => {
    aceEditorRef.current?.editor?.focus();
  },

  getValue: () => aceEditorRef.current?.editor?.getValue() ?? '',

  setValue: (value: string) => {
    aceEditorRef.current?.editor?.setValue(value, -1);
    flushPendingChange();
  },

  getCursorPosition: (): Position => {
    const pos = aceEditorRef.current?.editor?.getCursorPosition();
    return {
      line: pos?.row ?? 0,
      column: pos?.column ?? 0,
    };
  },

  moveCursorToPosition: (position: Position) => {
    const editor = aceEditorRef.current?.editor;
    if (editor) {
      editor.clearSelection();
      editor.moveCursorToPosition({
        row: position.line,
        column: position.column,
      });
    }
  },

  getSelections: (): Selection[] => {
    const selection = aceEditorRef.current?.editor?.getSelection();
    if (!selection) return [];
    const range = selection.getRange();
    return [
      {
        start: { line: range.start.row, column: range.start.column },
        end: { line: range.end.row, column: range.end.column },
      },
    ];
  },

  setSelection: (range: Range) => {
    const editor = aceEditorRef.current?.editor;
    if (editor) {
      editor.selection.setSelectionRange({
        start: { row: range.start.line, column: range.start.column },
        end: { row: range.end.line, column: range.end.column },
      });
    }
  },

  getSelectedText: () => aceEditorRef.current?.editor?.getSelectedText() ?? '',

  insertText: (text: string) => {
    aceEditorRef.current?.editor?.insert(text);
    flushPendingChange();
  },

  executeCommand: (commandName: string) => {
    const editor = aceEditorRef.current?.editor;
    if (editor?.commands) {
      editor.commands.exec(commandName, editor, {});
      flushPendingChange();
    }
  },

  scrollToLine: (line: number) => {
    aceEditorRef.current?.editor?.scrollToLine(line, true, true);
  },

  setAnnotations: (annotations: EditorAnnotation[]) => {
    const session = aceEditorRef.current?.editor?.getSession();
    if (session) {
      session.setAnnotations(annotations.map(toAceAnnotation));
    }
  },

  clearAnnotations: () => {
    const session = aceEditorRef.current?.editor?.getSession();
    if (session) {
      session.clearAnnotations();
    }
  },

  registerCompletionProvider: (provider: CompletionProvider): Disposable => {
    completionProviders.current.set(provider.id, provider);
    return new Disposable(() => {
      completionProviders.current.delete(provider.id);
    });
  },

  resize: () => {
    aceEditorRef.current?.editor?.resize();
  },

  onDidChangeContent: (listener, thisArgs?) => {
    const editor = aceEditorRef.current?.editor;
    if (!editor) return new Disposable(() => {});
    const bound = (thisArgs ? listener.bind(thisArgs) : listener) as (
      e: ContentChangeEvent,
    ) => void;
    const handler = (delta: {
      action: 'insert' | 'remove';
      start: { row: number; column: number };
      lines: string[];
    }) => {
      const rangeOffset = editor.session.doc.positionToIndex(delta.start);
      const changeText = delta.lines.join(
        editor.session.doc.getNewLineCharacter(),
      );
      const change: ContentChange =
        delta.action === 'insert'
          ? { rangeOffset, rangeLength: 0, text: changeText }
          : { rangeOffset, rangeLength: changeText.length, text: '' };
      bound({ getValue: () => editor.getValue(), changes: [change] });
    };
    editor.session.on('change', handler);
    return new Disposable(() => {
      editor.session.off('change', handler);
    });
  },
});

/**
 * Converts generic EditorKeyword to Ace's AceCompleterKeyword format.
 *
 * `completer` and `caption` aren't part of the provider-agnostic
 * EditorKeyword contract (other editor providers have no notion of an Ace
 * completer), but this is specifically the Ace provider, and Ace-aware
 * producers such as SQL Lab's useKeywords already build AceCompleterKeyword
 * objects and pass them in as EditorKeyword. Carry those two fields through
 * when present so per-keyword selection behavior isn't silently dropped.
 */
export const toAceKeyword = (
  keyword: EditorKeyword &
    Partial<Pick<AceCompleterKeyword, 'completer' | 'caption'>>,
): AceCompleterKeyword => ({
  name: keyword.name,
  value: keyword.value ?? keyword.name,
  score: keyword.score ?? 0,
  meta: keyword.meta ?? '',
  docText: keyword.detail,
  docHTML: keyword.documentation,
  completer: keyword.completer,
  caption: keyword.caption,
});

/**
 * Default Ace-based editor provider component.
 * Implements the standard EditorProps interface while wrapping the existing
 * Ace editor components.
 */
const AceEditorProvider = forwardRef<EditorHandle, EditorProps>(
  (props, ref) => {
    const {
      id,
      value,
      onChange,
      onBlur,
      onCursorPositionChange,
      onSelectionChange,
      language,
      readOnly,
      tabSize,
      lineNumbers,
      wordWrap,
      annotations,
      hotkeys,
      keywords,
      height = '100%',
      width = '100%',
      fontSize,
      onReady,
    } = props;

    const aceEditorRef = useRef<AceEditor>(null);
    const completionProviders = useRef<Map<string, CompletionProvider>>(
      new Map(),
    );

    // Ace emits one session change event per cursor while several cursors are
    // active: a two-cursor keystroke produces an intermediate document value
    // (first cursor applied) followed by the final one. Each emission is a
    // candidate React state update; when React renders with an intermediate
    // value while the editor already holds the final one, react-ace's
    // componentDidUpdate sees getValue() !== props.value and calls
    // editor.setValue() mid-keystroke, collapsing the multi-selection and
    // moving a cursor to the document end. Buffer the latest value and flush
    // once per task so only the final document value reaches the consumer.
    // Edits made through the imperative handle flush before returning, since
    // their callers expect consumer state to reflect the edit straight away.
    const pendingValueRef = useRef<string | null>(null);
    const flushScheduledRef = useRef(false);
    const onChangeRef = useRef(onChange);

    useEffect(() => {
      onChangeRef.current = onChange;
    }, [onChange]);

    const flushPendingValue = useCallback(() => {
      flushScheduledRef.current = false;
      const pending = pendingValueRef.current;
      pendingValueRef.current = null;
      if (pending !== null) {
        onChangeRef.current(pending);
      }
    }, []);

    useEffect(
      () => () => {
        // A keystroke can be in flight when the editor unmounts (tab switch);
        // deliver its value rather than dropping it silently.
        if (flushScheduledRef.current) {
          if (typeof queueMicrotask === 'function') {
            queueMicrotask(flushPendingValue);
          } else {
            flushPendingValue();
          }
        }
      },
      [flushPendingValue],
    );

    const handleChange = useCallback(
      (nextValue: string) => {
        pendingValueRef.current = nextValue;
        if (!flushScheduledRef.current) {
          flushScheduledRef.current = true;
          queueMicrotask(flushPendingValue);
        }
      },
      [flushPendingValue],
    );

    // Use refs to store latest callbacks to avoid stale closures in event listeners
    const onCursorPositionChangeRef = useRef(onCursorPositionChange);
    const onSelectionChangeRef = useRef(onSelectionChange);

    // Keep refs up to date
    useEffect(() => {
      onCursorPositionChangeRef.current = onCursorPositionChange;
    }, [onCursorPositionChange]);

    useEffect(() => {
      onSelectionChangeRef.current = onSelectionChange;
    }, [onSelectionChange]);

    // Create the handle (memoized to prevent recreation on every render)
    const handle = useMemo(
      () =>
        createAceEditorHandle(
          aceEditorRef,
          completionProviders,
          flushPendingValue,
        ),
      [flushPendingValue],
    );

    // Expose handle via ref
    useImperativeHandle(ref, () => handle, [handle]);

    // Track if onReady has been called to prevent multiple calls
    const onReadyCalledRef = useRef(false);

    // Track if event listeners have been registered to prevent duplicates
    const listenersRegisteredRef = useRef(false);

    // Handle editor load
    const onEditorLoad = useCallback(
      (editor: AceEditor['editor']) => {
        // Register hotkeys
        if (hotkeys) {
          hotkeys.forEach(hotkey => {
            editor.commands.addCommand({
              name: hotkey.name,
              bindKey: { win: hotkey.key, mac: hotkey.key },
              exec: () => hotkey.exec(handle),
            });
          });
        }

        // Only register event listeners once to prevent duplicates
        if (!listenersRegisteredRef.current) {
          listenersRegisteredRef.current = true;

          // Set up cursor position change listener using ref to avoid stale closures
          editor.selection.on('changeCursor', () => {
            if (onCursorPositionChangeRef.current) {
              const cursor = editor.getCursorPosition();
              onCursorPositionChangeRef.current({
                line: cursor.row,
                column: cursor.column,
              });
            }
          });

          // Set up selection change listener using ref to avoid stale closures
          editor.selection.on('changeSelection', () => {
            if (onSelectionChangeRef.current) {
              const range = editor.getSelection().getRange();
              onSelectionChangeRef.current([
                {
                  start: { line: range.start.row, column: range.start.column },
                  end: { line: range.end.row, column: range.end.column },
                },
              ]);
            }
          });
        }

        // Notify when ready (only once) - must be done here after editor is loaded
        if (onReady && !onReadyCalledRef.current) {
          onReadyCalledRef.current = true;
          onReady(handle);
        }

        // Focus the editor
        editor.focus();
      },
      [hotkeys, handle, onReady],
    );

    // Handle blur. A keystroke still buffered for the microtask flush is newer
    // than the `value` prop, so deliver it first and hand onBlur that value.
    const handleBlur = useCallback(() => {
      const latestValue = pendingValueRef.current ?? value;
      flushPendingValue();
      if (onBlur) {
        onBlur(latestValue);
      }
    }, [flushPendingValue, onBlur, value]);

    // Some edits move the cursor before changing the document (Backspace
    // selects left, then removes), so a consumer re-render driven by the
    // cursor event can land before the flush with a `value` prop that lacks
    // the edit. Passing that stale value would make react-ace replace the
    // document with it, then replace it again once the flush arrives, adding
    // whole-document changes to the undo stack. While a value is buffered it
    // is the editor's own latest document, so keep the controlled value on it.
    const editorValue = pendingValueRef.current ?? value;

    // Get the appropriate editor component
    const EditorComponent = getEditorComponent(language);

    // Convert annotations to Ace format
    const aceAnnotations = annotations?.map(toAceAnnotation);

    // Convert generic keywords to Ace format
    const aceKeywords = keywords?.map(toAceKeyword);

    return (
      <EditorComponent
        ref={aceEditorRef as Ref<never>}
        name={id}
        mode={language}
        value={editorValue}
        onChange={handleChange}
        onBlur={handleBlur}
        onLoad={onEditorLoad}
        height={height}
        width={width}
        fontSize={fontSize}
        readOnly={readOnly}
        tabSize={tabSize}
        showGutter={lineNumbers !== false}
        wrapEnabled={wordWrap}
        annotations={aceAnnotations}
        keywords={aceKeywords}
        enableLiveAutocompletion
        editorProps={{ $blockScrolling: true }}
        showLoadingForImport
      />
    );
  },
);

AceEditorProvider.displayName = 'AceEditorProvider';

export default AceEditorProvider;

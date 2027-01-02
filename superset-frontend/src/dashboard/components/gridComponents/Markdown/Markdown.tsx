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
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { ErrorInfo } from 'react';
import {
  connect,
  shallowEqual,
  useDispatch,
  useSelector,
  useStore,
} from 'react-redux';
import cx from 'classnames';
import { isEmpty, isEqual, isPlainObject } from 'lodash-es';
import type { DataMaskWithId, Filter, JsonObject } from '@superset-ui/core';
import type { ResizeStartCallback, ResizeCallback } from 're-resizable';
import { ErrorBoundary } from 'src/components';

import { t } from '@apache-superset/core/translation';
import { css, styled } from '@apache-superset/core/theme';
import { SafeMarkdown } from '@superset-ui/core/components';
import { EditorHost } from 'src/core/editors';
import { URL_PARAMS } from 'src/constants';
import { updateDataMask } from 'src/dataMask/actions';
import { getInitialDataMask } from 'src/dataMask/reducer';
import { getUrlParam } from 'src/utils/urlUtils';
import { releaseFilterKeyPublish } from 'src/dashboard/util/sharedFilterStateHold';
import { Logger, LOG_ACTIONS_RENDER_CHART } from 'src/logger/LogUtils';

import DeleteComponentButton from 'src/dashboard/components/DeleteComponentButton';
import { Draggable } from 'src/dashboard/components/dnd/DragDroppable';
import HoverMenu from 'src/dashboard/components/menu/HoverMenu';
import ResizableContainer from 'src/dashboard/components/resizable/ResizableContainer';
import MarkdownModeDropdown from 'src/dashboard/components/menu/MarkdownModeDropdown';
import WithPopoverMenu from 'src/dashboard/components/menu/WithPopoverMenu';
import {
  getHiddenFilterIds,
  getHiddenFilterLinkMessage,
  isBlockedByHiddenFilters,
} from 'src/dashboard/components/nativeFilters/hiddenFilterUtils';
import { isEmbedded } from 'src/dashboard/util/isEmbedded';
import { addInfoToast } from 'src/components/MessageToasts/actions';
import { resolveTransitiveChildIds } from 'src/dashboard/components/nativeFilters/dependencyGraph';
import {
  getCascadeStagedState,
  isCascadeExempt,
  requestCascadeReinit,
  withNativeFilterProvenance,
} from 'src/dashboard/components/nativeFilters/utils';
import type { LayoutItem, RootState } from 'src/dashboard/types';
import type { DropResult } from 'src/dashboard/components/dnd/dragDroppableConfig';
import { ROW_TYPE, COLUMN_TYPE } from 'src/dashboard/util/componentTypes';
import {
  GRID_MIN_COLUMN_COUNT,
  GRID_MIN_ROW_UNITS,
  GRID_BASE_UNIT,
} from 'src/dashboard/util/constants';

export interface EditorInstance {
  resize?: (force: boolean) => void;
  getSession?: () => { setUseWrapMode: (wrap: boolean) => void };
  focus?: () => void;
}

export interface MarkdownOwnProps {
  id: string;
  parentId: string;
  component: LayoutItem;
  parentComponent: LayoutItem;
  index: number;
  depth: number;
  editMode: boolean;

  // grid related
  availableColumnCount: number;
  columnWidth: number;
  onResizeStart: ResizeStartCallback;
  onResize: ResizeCallback;
  onResizeStop: ResizeCallback;

  // dnd
  deleteComponent: (id: string, parentId: string) => void;
  handleComponentDrop: (dropResult: DropResult) => void;
  updateComponents: (components: Record<string, LayoutItem>) => void;
}

export interface MarkdownStateProps {
  logEvent: (eventName: string, eventData: JsonObject) => void;
  addDangerToast: (msg: string) => void;
  undoLength: number;
  redoLength: number;
  htmlSanitization?: boolean;
  htmlSchemaOverrides?: JsonObject;
}

export type MarkdownProps = MarkdownOwnProps & MarkdownStateProps;

// TODO: localize
const MARKDOWN_PLACE_HOLDER = `# ✨Header 1
## ✨Header 2
### ✨Header 3

<br />

Click here to learn more about [markdown formatting](https://bit.ly/1dQOfRK)`;

const MARKDOWN_ERROR_MESSAGE = t('This markdown component has an error.');

const MarkdownStyles = styled.div`
  ${({ theme }) => css`
    &.dashboard-markdown {
      overflow: hidden;
      color: ${theme.colorText};

      h4,
      h5,
      h6 {
        font-weight: ${theme.fontWeightNormal};
      }

      strong {
        font-weight: 600;
      }

      h6 {
        font-size: ${theme.fontSizeSM}px;
      }

      /* Baseline styling for raw HTML elements that used to come from
      Bootstrap's global stylesheet, which was removed. Without it, HTML
      written in the text box (blockquotes, code, tables, etc.) renders
      unstyled. */
      a {
        color: ${theme.colorLink};
      }

      blockquote {
        margin: 0 0 ${theme.sizeUnit * 5}px;
        padding: ${theme.sizeUnit * 2.5}px ${theme.sizeUnit * 5}px;
        border-inline-start: 5px solid ${theme.colorSplit};
      }

      code,
      kbd {
        padding: ${theme.sizeUnit / 2}px ${theme.sizeUnit}px;
        font-family: ${theme.fontFamilyCode};
        font-size: 90%;
        background-color: ${theme.colorBgLayout};
        border-radius: ${theme.borderRadius}px;
      }

      pre {
        display: block;
        margin: 0 0 ${theme.sizeUnit * 2.5}px;
        padding: ${theme.sizeUnit * 2}px;
        font-family: ${theme.fontFamilyCode};
        font-size: ${theme.fontSizeSM}px;
        word-break: break-all;
        word-wrap: break-word;
        background-color: ${theme.colorBgLayout};
        border: 1px solid ${theme.colorBorder};
        border-radius: ${theme.borderRadius}px;

        code {
          padding: 0;
          font-size: inherit;
          white-space: pre-wrap;
          background-color: transparent;
          border-radius: 0;
        }
      }

      hr {
        margin: ${theme.sizeUnit * 5}px 0;
        border: 0;
        border-top: 1px solid ${theme.colorSplit};
      }

      table {
        width: 100%;
        max-width: 100%;
        margin-bottom: ${theme.sizeUnit * 5}px;

        th,
        td {
          padding: ${theme.sizeUnit * 2}px;
          border: 1px solid ${theme.colorBorder};
          text-align: start;
          vertical-align: top;
        }

        th {
          font-weight: ${theme.fontWeightStrong};
        }
      }

      .dashboard-component-chart-holder {
        overflow-y: auto;
        overflow-x: hidden;
        border-radius: ${theme.borderRadius}px;
      }

      .dashboard--editing & {
        cursor: move;
      }
    }
  `}
`;

interface DragChildProps {
  dragSourceRef: React.RefCallback<HTMLElement>;
}

function Markdown({
  id,
  parentId,
  component,
  parentComponent,
  index,
  depth,
  editMode,
  availableColumnCount,
  columnWidth,
  onResizeStart,
  onResize,
  onResizeStop,
  deleteComponent,
  handleComponentDrop,
  updateComponents,
  logEvent,
  addDangerToast,
  undoLength,
  redoLength,
  htmlSanitization,
  htmlSchemaOverrides,
}: MarkdownProps) {
  const [isFocused, setIsFocused] = useState(false);
  const [markdownSource, setMarkdownSource] = useState<string>(
    component.meta.code as string,
  );
  const [editor, setEditorState] = useState<EditorInstance | null>(null);
  const [editorMode, setEditorMode] = useState<'preview' | 'edit'>('preview');
  const [hasError, setHasError] = useState(false);
  const dispatch = useDispatch();
  const store = useStore<RootState>();
  const { dashboardId, dashboardSlug } = useSelector<
    { dashboardInfo: { id?: number; slug?: string | null } },
    { dashboardId?: number; dashboardSlug?: string | null }
  >(
    ({ dashboardInfo }) => ({
      dashboardId: dashboardInfo?.id,
      dashboardSlug: dashboardInfo?.slug,
    }),
    shallowEqual,
  );

  const renderStartTimeRef = useRef(Logger.getTimestamp());
  const prevUndoLengthRef = useRef(undoLength);
  const prevRedoLengthRef = useRef(redoLength);
  const prevComponentWidthRef = useRef(component.meta.width);
  const prevColumnWidthRef = useRef(columnWidth);

  // getDerivedStateFromProps equivalent for undo/redo. Run during render
  // (not in an effect) so the new markdownSource is applied before the commit,
  // avoiding a one-frame flash of the old content. React bails out of the
  // intermediate render without committing it.
  const isUndoRedo =
    undoLength !== prevUndoLengthRef.current ||
    redoLength !== prevRedoLengthRef.current;
  if (isUndoRedo) {
    setMarkdownSource(component.meta.code as string);
    setHasError(false);
    prevUndoLengthRef.current = undoLength;
    prevRedoLengthRef.current = redoLength;
  }

  // Sync external code changes (not from undo/redo) while in preview mode.
  useEffect(() => {
    if (
      !isUndoRedo &&
      !hasError &&
      editorMode === 'preview' &&
      component.meta.code !== markdownSource
    ) {
      setMarkdownSource(component.meta.code as string);
    }
  }, [isUndoRedo, component.meta.code, hasError, editorMode, markdownSource]);

  // componentDidMount equivalent: log render event
  useEffect(() => {
    logEvent(LOG_ACTIONS_RENDER_CHART, {
      viz_type: 'markdown',
      start_offset: renderStartTimeRef.current,
      ts: new Date().getTime(),
      duration: Logger.getTimestamp() - renderStartTimeRef.current,
    });
    // Only run on mount
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // componentDidUpdate equivalent: resize editor when width changes
  useEffect(() => {
    if (
      editor &&
      (prevComponentWidthRef.current !== component.meta.width ||
        prevColumnWidthRef.current !== columnWidth)
    ) {
      // Handle both Ace editor (resize method) and EditorHandle (no resize needed)
      if (typeof editor.resize === 'function') {
        editor.resize(true);
      }
    }
    prevComponentWidthRef.current = component.meta.width;
    prevColumnWidthRef.current = columnWidth;
  }, [editor, component.meta.width, columnWidth]);

  const updateMarkdownContent = useCallback((): void => {
    if (component.meta.code !== markdownSource) {
      updateComponents({
        [component.id]: {
          ...component,
          meta: {
            ...component.meta,
            code: markdownSource,
          },
        },
      });
    }
  }, [component, markdownSource, updateComponents]);

  const setEditor = useCallback((editorInstance: EditorInstance): void => {
    // EditorHandle or Ace editor instance
    // For Ace: editor.getSession().setUseWrapMode(true)
    // For EditorHandle: wrapEnabled is handled via options
    if (editorInstance?.getSession) {
      editorInstance.getSession!().setUseWrapMode(true);
    }
    setEditorState(editorInstance);
  }, []);

  const handleChangeEditorMode = useCallback(
    (mode: 'edit' | 'preview'): void => {
      if (mode === 'preview') {
        updateMarkdownContent();
        setHasError(false);
      }
      setEditorMode(mode);
    },
    [updateMarkdownContent],
  );

  const handleChangeFocus = useCallback(
    (nextFocus: boolean | number): void => {
      const nextFocused = !!nextFocus;
      const nextEditMode: 'edit' | 'preview' = nextFocused ? 'edit' : 'preview';
      setIsFocused(nextFocused);
      handleChangeEditorMode(nextEditMode);
    },
    [handleChangeEditorMode],
  );

  const handleMarkdownChange = useCallback((nextValue: string): void => {
    setMarkdownSource(nextValue);
  }, []);

  const handleDeleteComponent = useCallback((): void => {
    deleteComponent(id, parentId);
  }, [deleteComponent, id, parentId]);

  const handleResizeStart = useCallback(
    (...args: Parameters<ResizeStartCallback>): void => {
      const isEditing = editorMode === 'edit';
      onResizeStart(...args);
      if (editMode && isEditing) {
        updateMarkdownContent();
      }
    },
    [editorMode, editMode, onResizeStart, updateMarkdownContent],
  );

  const shouldFocusMarkdown = useCallback(
    (
      event: MouseEvent,
      container: HTMLElement | null,
      menuRef: HTMLElement | null,
    ): boolean => {
      if (container?.contains(event.target as Node)) return true;
      if (menuRef?.contains(event.target as Node)) return true;
      return false;
    },
    [],
  );

  const handleRenderError = useCallback(
    (_error: Error, _info: ErrorInfo): void => {
      setHasError(true);
      if (editorMode === 'preview') {
        addDangerToast(
          t(
            'This markdown component has an error. Please revert your recent changes.',
          ),
        );
      }
    },
    [addDangerToast, editorMode],
  );

  const renderEditMode = useMemo(
    () => (
      <EditorHost
        id={`markdown-editor-${id}`}
        onChange={handleMarkdownChange}
        width="100%"
        height="100%"
        value={
          // this allows "select all => delete" to give an empty editor
          typeof markdownSource === 'string'
            ? markdownSource
            : MARKDOWN_PLACE_HOLDER
        }
        language="markdown"
        readOnly={false}
        lineNumbers={false}
        wordWrap
        onReady={(handle: EditorInstance) => {
          // The handle provides access to the underlying editor for resize
          if (handle && typeof handle.focus === 'function') {
            setEditor(handle);
          }
        }}
        data-test="editor"
      />
    ),
    [id, markdownSource, handleMarkdownChange, setEditor],
  );

  const renderPreviewMode = useMemo(
    () => (
      <SafeMarkdown
        source={
          hasError
            ? MARKDOWN_ERROR_MESSAGE
            : markdownSource || MARKDOWN_PLACE_HOLDER
        }
        htmlSanitization={htmlSanitization}
        htmlSchemaOverrides={htmlSchemaOverrides}
      />
    ),
    [hasError, markdownSource, htmlSanitization, htmlSchemaOverrides],
  );

  // Links to this dashboard that carry native_filters update the filters in
  // place instead of reloading the page, so other filters keep their values.
  const handleLinkClick = useCallback(
    (event: React.MouseEvent<HTMLElement>) => {
      const anchor = (event.target as HTMLElement).closest?.('a');
      if (
        editMode ||
        !anchor ||
        // _blank, _top, _parent and named targets navigate another context.
        (anchor.target !== '' && anchor.target.toLowerCase() !== '_self') ||
        event.button !== 0 ||
        event.metaKey ||
        event.ctrlKey ||
        event.shiftKey ||
        event.altKey
      ) {
        return;
      }
      const url = new URL(anchor.href, window.location.href);
      const [, idOrSlug] = url.pathname.match(/\/dashboard\/([^/]+)\/?$/) ?? [];
      const filters = getUrlParam(URL_PARAMS.nativeFilters, url.search);
      if (
        url.origin !== window.location.origin ||
        // Tab anchors and in-page links need the browser's own navigation.
        url.hash !== '' ||
        // So do other params (standalone and the like), which only page load
        // applies.
        [...url.searchParams.keys()].some(
          key => key !== URL_PARAMS.nativeFilters.name,
        ) ||
        !idOrSlug ||
        ![String(dashboardId), dashboardSlug].includes(
          decodeURIComponent(idOrSlug),
        ) ||
        typeof filters !== 'object' ||
        filters === null
      ) {
        return;
      }
      const {
        nativeFilters,
        dataMask: appliedDataMask,
        dashboardInfo,
        dashboardState,
      } = store.getState();
      // Viewers keep a hidden filter's saved value, as on page load.
      const viewerLockedIds =
        !dashboardInfo?.dash_edit_perm || dashboardState?.previewAsViewer
          ? getHiddenFilterIds(Object.values(nativeFilters.filters))
          : new Set<string>();
      // Like page-load hydration, ignore ids this dashboard does not
      // configure, such as an old link to a deleted filter, and entries that
      // are not masks.
      let droppedHiddenCount = 0;
      const linked = Object.entries(filters).flatMap(([filterId, mask]) => {
        if (
          !Object.prototype.hasOwnProperty.call(
            nativeFilters.filters,
            filterId,
          ) ||
          !isPlainObject(mask)
        ) {
          return [];
        }
        if (viewerLockedIds.has(filterId)) {
          droppedHiddenCount += 1;
          return [];
        }
        const fields = Object.fromEntries(
          ['extraFormData', 'filterState', 'ownState']
            .filter(key => isPlainObject(mask[key]))
            .map(key => [key, mask[key]]),
        );
        // Like page load, read a pre-2021 link's currentState as filterState.
        if (!fields.filterState && isPlainObject(mask.currentState)) {
          fields.filterState = mask.currentState;
        }
        return [[filterId, fields] as const];
      });
      // A mask missing filterState or extraFormData, or with an empty
      // extraFormData (a cleared filter included), goes through page load:
      // in place, the filter bar and the charts could disagree, since the
      // plugins do not re-derive one from the other. So does a link with no
      // usable entries. Full masks replace the applied one, so nothing stale
      // from the old mask is left behind.
      if (isBlockedByHiddenFilters(droppedHiddenCount, linked.length)) {
        event.preventDefault();
        dispatch(addInfoToast(getHiddenFilterLinkMessage()));
        return;
      }
      if (
        !linked.length ||
        linked.some(
          ([, fields]) => !fields.filterState || isEmpty(fields.extraFormData),
        )
      ) {
        // A page load would take an embedded guest out of the dashboard.
        if (droppedHiddenCount > 0 && isEmbedded()) {
          event.preventDefault();
          dispatch(addInfoToast(getHiddenFilterLinkMessage()));
        }
        return;
      }
      event.preventDefault();
      releaseFilterKeyPublish();
      const linkedMasks = linked.map(
        ([filterId, fields]) =>
          [
            filterId,
            {
              ...getInitialDataMask(filterId),
              ...fields,
              id: filterId,
            } as DataMaskWithId,
          ] as const,
      );
      // Like FilterBar, a parent whose extraFormData changes re-initializes
      // its dependent filters, except time filters. The linked masks are
      // applied after, so a dependent the link sets still ends up with the
      // link's value.
      const clearedIds = new Set<string>();
      linkedMasks.forEach(([filterId, dataMask]) => {
        const applied = appliedDataMask[filterId]?.extraFormData;
        if (isEqual(applied ?? {}, dataMask.extraFormData)) return;
        resolveTransitiveChildIds(filterId, nativeFilters.filters).forEach(
          childId => {
            if (
              appliedDataMask[childId] &&
              !isCascadeExempt(nativeFilters.filters[childId])
            ) {
              clearedIds.add(childId);
            }
          },
        );
      });
      clearedIds.forEach(childId => {
        const child = nativeFilters.filters[childId] as Filter;
        dispatch(
          updateDataMask(childId, {
            extraFormData: withNativeFilterProvenance(
              { extraFormData: {} },
              child.filterType ?? '',
              child.targets?.[0],
            ).extraFormData,
            filterState: {
              ...appliedDataMask[childId].filterState,
              // extractLabel prefers a label over the value.
              label: undefined,
              ...getCascadeStagedState(child),
            },
          }),
        );
      });
      linkedMasks.forEach(([filterId, dataMask]) =>
        dispatch(updateDataMask(filterId, dataMask)),
      );
      // FilterBar re-initializes the cleared dependents the link does not set.
      const linkedIds = new Set(linkedMasks.map(([filterId]) => filterId));
      requestCascadeReinit(
        [...clearedIds].filter(childId => !linkedIds.has(childId)),
      );
    },
    [dashboardId, dashboardSlug, dispatch, editMode, store],
  );

  // inherit the size of parent columns
  const widthMultiple =
    parentComponent.type === COLUMN_TYPE
      ? parentComponent.meta.width || GRID_MIN_COLUMN_COUNT
      : component.meta.width || GRID_MIN_COLUMN_COUNT;

  const isEditing = editorMode === 'edit';

  const menuItems = useMemo(
    () => [
      <MarkdownModeDropdown
        key={`${component.id}-mode`}
        id={`${component.id}-mode`}
        value={editorMode}
        onChange={handleChangeEditorMode}
      />,
    ],
    [component.id, editorMode, handleChangeEditorMode],
  );

  return (
    <Draggable
      component={component}
      parentComponent={parentComponent}
      orientation={parentComponent.type === ROW_TYPE ? 'column' : 'row'}
      index={index}
      depth={depth}
      onDrop={handleComponentDrop}
      disableDragDrop={isFocused}
      editMode={editMode}
    >
      {({ dragSourceRef }: DragChildProps) => (
        <WithPopoverMenu
          onChangeFocus={handleChangeFocus}
          shouldFocus={shouldFocusMarkdown}
          menuItems={menuItems}
          editMode={editMode}
        >
          <MarkdownStyles
            data-test="dashboard-markdown-editor"
            className={cx(
              'dashboard-markdown',
              isEditing && 'dashboard-markdown--editing',
            )}
            id={component.id}
            onClick={handleLinkClick}
          >
            <ResizableContainer
              id={component.id}
              adjustableWidth={parentComponent.type === ROW_TYPE}
              adjustableHeight
              widthStep={columnWidth}
              widthMultiple={widthMultiple}
              heightStep={GRID_BASE_UNIT}
              heightMultiple={component.meta.height ?? GRID_MIN_ROW_UNITS}
              minWidthMultiple={GRID_MIN_COLUMN_COUNT}
              minHeightMultiple={GRID_MIN_ROW_UNITS}
              maxWidthMultiple={availableColumnCount + widthMultiple}
              onResizeStart={handleResizeStart}
              onResize={onResize}
              onResizeStop={onResizeStop}
              editMode={isFocused ? false : editMode}
            >
              <div
                ref={dragSourceRef}
                className="dashboard-component dashboard-component-chart-holder"
                data-test="dashboard-component-chart-holder"
              >
                {editMode && (
                  <HoverMenu position="top">
                    <DeleteComponentButton onDelete={handleDeleteComponent} />
                  </HoverMenu>
                )}
                <ErrorBoundary
                  key={hasError ? 'markdown-error' : 'markdown-ok'}
                  onError={handleRenderError}
                  showMessage={false}
                >
                  {editMode && isEditing ? renderEditMode : renderPreviewMode}
                </ErrorBoundary>
              </div>
            </ResizableContainer>
          </MarkdownStyles>
        </WithPopoverMenu>
      )}
    </Draggable>
  );
}

interface ReduxState {
  dashboardLayout: {
    past: unknown[];
    future: unknown[];
  };
  common: {
    conf: {
      HTML_SANITIZATION?: boolean;
      HTML_SANITIZATION_SCHEMA_EXTENSIONS?: JsonObject;
    };
  };
}

function mapStateToProps(
  state: ReduxState,
): Omit<MarkdownStateProps, 'logEvent' | 'addDangerToast'> {
  return {
    undoLength: state.dashboardLayout.past.length,
    redoLength: state.dashboardLayout.future.length,
    htmlSanitization: state.common.conf.HTML_SANITIZATION,
    htmlSchemaOverrides: state.common.conf.HTML_SANITIZATION_SCHEMA_EXTENSIONS,
  };
}
export default connect(mapStateToProps)(Markdown);

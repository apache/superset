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
  cloneElement,
  type ComponentProps,
  type HTMLAttributes,
  type PointerEvent as ReactPointerEvent,
  type ReactElement,
  useEffect,
  useCallback,
  useMemo,
  useRef,
  useState,
} from 'react';
import {
  type DragEndEvent,
  closestCenter,
  DndContext,
  PointerSensor,
  useSensor,
  useSensors,
} from '@dnd-kit/core';
import {
  horizontalListSortingStrategy,
  SortableContext,
  useSortable,
} from '@dnd-kit/sortable';
import { restrictToHorizontalAxis } from '@dnd-kit/modifiers';
import { EditableTabs } from '@superset-ui/core/components/Tabs';
import { connect } from 'react-redux';
import type { QueryEditor, SqlLabRootState } from 'src/SqlLab/types';
import { t } from '@apache-superset/core/translation';
import { FeatureFlag, isFeatureEnabled } from '@superset-ui/core';
import { logging } from '@apache-superset/core/utils';
import { styled, css } from '@apache-superset/core/theme';
import { Logger } from 'src/logger/LogUtils';
import { Dropdown, EmptyState, Tooltip } from '@superset-ui/core/components';
import { MenuItemType } from '@superset-ui/core/components/Menu';
import { ErrorBoundary } from 'src/components/ErrorBoundary';
import { detectOS } from 'src/utils/common';
import * as Actions from 'src/SqlLab/actions/sqlLab';
import { Icons } from '@superset-ui/core/components/Icons';
import { SQLLAB_TAB_OVERFLOW_POPUP_CLASS } from 'src/SqlLab/SqlLabGlobalStyles';
import { menus, commands } from 'src/core';
import { ViewLocations } from 'src/core/viewLocations';
import { useExtensionsReady } from 'src/extensions/useExtensionsReady';
import SqlEditor from '../SqlEditor';
import SqlEditorTabHeader from '../SqlEditorTabHeader';

const DEFAULT_PROPS = {
  queryEditors: [] as QueryEditor[],
  offline: false,
  saveQueryWarning: null as string | null,
  scheduleQueryWarning: null as string | null,
};

const StyledEditableTabs = styled(EditableTabs)`
  height: 100%;
  display: flex;
  flex-direction: column;
  && .ant-tabs-nav::before {
    border-color: ${({ theme }) => theme.colorBorder};
  }
  && .ant-tabs-nav-add {
    border-color: ${({ theme }) => theme.colorBorder};
    height: 34px;
  }
  && .ant-tabs-nav-list {
    align-items: end;
    padding-top: 1px;
    column-gap: ${({ theme }) => theme.sizeUnit}px;
  }
  && .ant-tabs-tab-active {
    border-left-color: ${({ theme }) => theme.colorPrimaryActive};
    border-top-color: ${({ theme }) => theme.colorPrimaryActive};
    border-right-color: ${({ theme }) => theme.colorPrimaryActive};
    box-shadow: 0 0 2px ${({ theme }) => theme.colorPrimaryActive};
    border-top: 2px;
  }
  && .ant-tabs-tab {
    border-radius: 2px 2px 0px 0px;
    padding: ${({ theme }) => theme.sizeUnit}px
      ${({ theme }) => theme.sizeUnit * 2}px;
    & + .ant-tabs-nav-add {
      margin-right: ${({ theme }) => theme.sizeUnit * 4}px;
    }
    &:not(.ant-tabs-tab-active) {
      border-color: ${({ theme }) => theme.colorBorder};
      box-shadow: inset 0 0 1px ${({ theme }) => theme.colorBorder};
    }
  }
  && .ant-tabs-nav-add {
    border-radius: 2px 2px 0px 0px;
    min-height: auto;
    align-self: flex-end;
  }
`;

const StyledTab = styled.span`
  line-height: 1.5;
`;

const TabTitle = styled.span`
  margin-right: ${({ theme }) => theme.sizeUnit * 2}px;
  text-transform: none;
`;

interface DraggableTabNodeProps extends HTMLAttributes<HTMLElement> {
  'data-node-key': string;
}

// Wraps one antd tab so it can be dragged sideways to a new place. The drag
// only starts from the tab itself: pointer events bubbling up through React
// portals opened from the tab (the rename modal, the actions menu) are
// ignored. The tab keeps antd's own role, focus and keyboard handling.
function DraggableTabNode({
  'data-node-key': nodeKey,
  children,
}: DraggableTabNodeProps) {
  const { listeners, setNodeRef, transform, transition, isDragging } =
    useSortable({ id: nodeKey });

  const child = children as ReactElement<HTMLAttributes<HTMLElement>>;
  return cloneElement(child, {
    ref: setNodeRef,
    'data-test': 'sqllab-draggable-tab',
    onPointerDown: (event: ReactPointerEvent<HTMLElement>) => {
      if (
        event.target instanceof Node &&
        event.currentTarget.contains(event.target)
      ) {
        listeners?.onPointerDown?.(event);
      }
    },
    style: {
      ...child.props.style,
      position: 'relative',
      transform: transform ? `translate3d(${transform.x}px, 0, 0)` : undefined,
      transition: isDragging ? 'none' : transition,
      zIndex: isDragging ? 1 : undefined,
    },
  } as HTMLAttributes<HTMLElement> & { 'data-test': string });
}

// Get the user's OS
const userOS = detectOS();

const PlusIcon = (
  <Icons.PlusOutlined
    iconSize="l"
    css={css`
      vertical-align: middle;
    `}
    data-test="add-tab-icon"
  />
);

// Shown in place of PlusIcon while extensions are still loading — see the
// extensionsReady guard in NewTabButton below.
const LoadingIcon = (
  <Icons.LoadingOutlined
    iconSize="l"
    css={css`
      vertical-align: middle;
    `}
    data-test="add-tab-icon"
  />
);

function NewTabButton({ onAddSqlEditor }: { onAddSqlEditor: () => void }) {
  const [open, setOpen] = useState(false);
  // Until this is true, menus.getMenu(sqllab.newTab) can't be trusted to
  // reflect the final set of contributions — an extension that hasn't
  // finished loading yet looks identical to "no extensions at all". Without
  // this, clicking "+" during that window fell back to adding a plain SQL
  // tab instead of waiting to show the real dropdown.
  const extensionsReady = useExtensionsReady();

  // Resolved at render time rather than module load so `t()` runs after the
  // translator has been configured.
  const newTabTooltip = !extensionsReady
    ? t('Loading...')
    : userOS === 'Windows'
      ? t('New tab (Ctrl + q)')
      : t('New tab (Ctrl + t)');

  const dropdownItems = useMemo<MenuItemType[]>(() => {
    if (!open) return [];
    const primaryItems =
      menus.getMenu(ViewLocations.sqllab.newTab)?.primary ?? [];
    return [
      {
        key: 'sql-editor',
        label: t('SQL Editor'),
        icon: <Icons.TableOutlined iconSize="m" />,
        onClick: () => {
          setOpen(false);
          onAddSqlEditor();
        },
      },
      ...primaryItems.flatMap(item => {
        const command = commands.getCommand(item.command);
        if (!command) {
          // An extension contributed this menu item but its command isn't
          // registered (load is still pending or failed). Skip it so clicking
          // can't throw "Command not found" and break the add-tab flow.
          return [];
        }
        const Icon = command.icon
          ? ((Icons as Record<string, typeof Icons.FileOutlined>)[
              command.icon
            ] ?? Icons.FileOutlined)
          : Icons.FileOutlined;
        return [
          {
            key: command.id,
            label: command.title ?? item.command,
            icon: <Icon iconSize="m" />,
            onClick: () => {
              setOpen(false);
              commands.executeCommand(item.command).catch(error => {
                logging.error(
                  `Failed to execute command ${item.command}`,
                  error,
                );
              });
            },
          } as MenuItemType,
        ];
      }),
    ];
  }, [open, onAddSqlEditor]);

  const activate = useCallback(() => {
    if (!extensionsReady) {
      // Still loading — ignore the click rather than guessing. The button
      // shows a spinner for this window (see the render below), so there's
      // no dropdown to open and no way yet to tell whether falling back to
      // a plain tab would be correct.
      return;
    }
    const primaryItems =
      menus.getMenu(ViewLocations.sqllab.newTab)?.primary ?? [];
    if (primaryItems.length === 0) {
      onAddSqlEditor();
    } else {
      setOpen(prev => !prev);
    }
  }, [extensionsReady, onAddSqlEditor]);

  const anchorRef = useRef<HTMLSpanElement>(null);
  const popupRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) {
      return undefined;
    }
    // `trigger={[]}` opts the Dropdown out of rc-trigger's own outside-click
    // handling (it derives that from the trigger actions), so provide the
    // equivalent here: a mousedown anywhere outside the "+" button and the
    // menu, or an Escape keypress, closes the dropdown. Mousedowns on the
    // button and on menu items are left to their click handlers.
    const handleMouseDown = (e: MouseEvent) => {
      const target = e.target as Node | null;
      const button = anchorRef.current?.closest('button') ?? anchorRef.current;
      if (
        target &&
        (button?.contains(target) || popupRef.current?.contains(target))
      ) {
        return;
      }
      setOpen(false);
    };
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setOpen(false);
      }
    };
    window.addEventListener('mousedown', handleMouseDown, true);
    window.addEventListener('keydown', handleKeyDown, true);
    return () => {
      window.removeEventListener('mousedown', handleMouseDown, true);
      window.removeEventListener('keydown', handleKeyDown, true);
    };
  }, [open]);

  useEffect(() => {
    // Antd's Tabs wraps addIcon in its own <button onClick={() => onEdit('add')}>,
    // and that button is the element that actually receives focus and activation.
    // Intercept on the button itself in the capture phase so the extension
    // dropdown is reached before antd's default add-tab path runs. A native button
    // synthesizes a click for both mouse and keyboard (Enter/Space) activation, so
    // a single capture-phase click listener keeps keyboard and mouse behavior in
    // sync — a handler on the inner span only fires when the span is the event
    // target and is bypassed when the button is activated via the keyboard.
    // In the empty state there is no antd add button around the anchor (the
    // Tabs are not editable-card), so fall back to the anchor itself and stop
    // the click before it bubbles to the tab's own plain-create handler.
    const button = anchorRef.current?.closest('button') ?? anchorRef.current;
    if (!button) {
      return undefined;
    }
    const handleActivate = (e: Event) => {
      e.preventDefault();
      e.stopPropagation();
      activate();
    };
    button.addEventListener('click', handleActivate, true);
    return () => {
      button.removeEventListener('click', handleActivate, true);
    };
  }, [activate]);

  return (
    <Tooltip id="add-tab" placement="left" title={newTabTooltip}>
      <Dropdown
        open={open}
        onOpenChange={setOpen}
        menu={{ items: dropdownItems }}
        trigger={[]}
        popupRender={node => (
          // The popup is DOM-portaled to document.body, but it's still a
          // React-tree descendant of this button — and antd's Tabs wraps
          // addIcon in its own <button onClick={() => onEdit('add')}>.
          // React's synthetic events bubble along the React tree (piercing
          // straight through the portal), so without this, clicking any
          // item here also fires that ancestor button's onEdit('add'),
          // creating an unwanted second plain tab alongside whatever was
          // actually picked.
          // Pure event-boundary wrapper: only stops the click from reaching
          // antd's ancestor add-tab button, not itself interactive.
          // eslint-disable-next-line jsx-a11y/no-static-element-interactions, jsx-a11y/click-events-have-key-events
          <div ref={popupRef} onClick={e => e.stopPropagation()}>
            {node}
          </div>
        )}
      >
        <span ref={anchorRef}>{extensionsReady ? PlusIcon : LoadingIcon}</span>
      </Dropdown>
    </Tooltip>
  );
}

type TabbedSqlEditorsProps = ReturnType<typeof mergeProps>;

function TabbedSqlEditors({
  actions,
  queryEditors = DEFAULT_PROPS.queryEditors,
  queries,
  tabHistory,
  displayLimit,
  offline = DEFAULT_PROPS.offline,
  defaultQueryLimit,
  maxRow,
  saveQueryWarning = DEFAULT_PROPS.saveQueryWarning,
  scheduleQueryWarning = DEFAULT_PROPS.scheduleQueryWarning,
}: TabbedSqlEditorsProps) {
  const activeQueryEditor = useMemo(() => {
    if (tabHistory.length === 0) {
      return queryEditors[0];
    }
    const qeid = tabHistory[tabHistory.length - 1];
    return queryEditors.find(qe => qe.id === qeid) || null;
  }, [tabHistory, queryEditors]);

  // Track the last persisted resultsKey we fetched, so the effect retries when
  // the active query editor resolves after mount (or its latest query changes)
  // but dedupes when the same resultsKey has already been fetched.
  const fetchedResultsKeyRef = useRef<string | null>(null);

  // Fetch query results for the active editor's latest query when its
  // persisted resultsKey changes (equivalent to componentDidMount, but resilient
  // to async hydration of activeQueryEditor).
  useEffect(() => {
    const latestQuery = queries[activeQueryEditor?.latestQueryId || ''];
    const resultsKey = latestQuery?.resultsKey;
    if (
      isFeatureEnabled(FeatureFlag.SqllabBackendPersistence) &&
      resultsKey &&
      fetchedResultsKeyRef.current !== resultsKey
    ) {
      fetchedResultsKeyRef.current = resultsKey;
      // when results are not stored in localStorage they need to be
      // fetched from the results backend (if configured)
      actions.fetchQueryResults(latestQuery, displayLimit);
    }
  }, [queries, activeQueryEditor, actions, displayLimit]);

  const newQueryEditor = useCallback(() => {
    // Mark the timing origin for add-tab performance telemetry. Centralized here
    // so every add-tab entry point (the "+" button, its dropdown, and antd's
    // onEdit) records it consistently.
    Logger.markTimeOrigin();
    actions.addNewQueryEditor();
  }, [actions]);

  const removeQueryEditor = useCallback(
    (qe: QueryEditor) => {
      actions.removeQueryEditor(qe);
    },
    [actions],
  );

  const handleSelect = useCallback(
    (key: string) => {
      const qeid = tabHistory[tabHistory.length - 1];
      if (key !== qeid) {
        const queryEditor = queryEditors.find(qe => qe.id === key);
        if (!queryEditor) {
          return;
        }
        actions.setActiveQueryEditor(queryEditor);
      }
    },
    [tabHistory, queryEditors, actions],
  );

  const handleEdit = useCallback(
    (key: string, action: string) => {
      if (action === 'remove') {
        const qe = queryEditors.find(qe => qe.id === key);
        if (qe) {
          removeQueryEditor(qe);
        }
      }
      if (action === 'add') {
        newQueryEditor();
      }
    },
    [queryEditors, removeQueryEditor, newQueryEditor],
  );

  const sensors = useSensors(
    // a small threshold keeps plain clicks and double-click rename working
    useSensor(PointerSensor, { activationConstraint: { distance: 5 } }),
  );

  const tabIds = useMemo(
    () => queryEditors.map(({ id }) => id),
    [queryEditors],
  );

  const onDragEnd = useCallback(
    ({ active, over }: DragEndEvent) => {
      if (over && active.id !== over.id) {
        actions.reorderQueryEditors(String(active.id), String(over.id));
      }
    },
    [actions],
  );

  const renderTabBar = useCallback<
    NonNullable<ComponentProps<typeof EditableTabs>['renderTabBar']>
  >(
    (tabBarProps, DefaultTabBar) => (
      <DndContext
        sensors={sensors}
        collisionDetection={closestCenter}
        modifiers={[restrictToHorizontalAxis]}
        onDragEnd={onDragEnd}
      >
        <SortableContext
          items={tabIds}
          strategy={horizontalListSortingStrategy}
        >
          <DefaultTabBar {...tabBarProps}>
            {(node: ReactElement) => (
              <DraggableTabNode
                {...(node as ReactElement<DraggableTabNodeProps>).props}
                key={node.key}
                data-node-key={node.key as string}
              >
                {node}
              </DraggableTabNode>
            )}
          </DefaultTabBar>
        </SortableContext>
      </DndContext>
    ),
    [sensors, onDragEnd, tabIds],
  );

  const onTabClicked = useCallback(() => {
    const noQueryEditors = queryEditors?.length === 0;
    if (noQueryEditors) {
      // newQueryEditor marks the timing origin itself.
      newQueryEditor();
    } else {
      Logger.markTimeOrigin();
    }
  }, [queryEditors, newQueryEditor]);

  const editors = useMemo(
    () =>
      queryEditors?.map(qe => ({
        key: qe.id,
        label: <SqlEditorTabHeader queryEditor={qe} />,
        children: (
          <ErrorBoundary>
            <SqlEditor
              queryEditor={qe}
              defaultQueryLimit={defaultQueryLimit}
              maxRow={maxRow}
              displayLimit={displayLimit}
              saveQueryWarning={saveQueryWarning}
              scheduleQueryWarning={scheduleQueryWarning}
            />
          </ErrorBoundary>
        ),
      })),
    [
      queryEditors,
      defaultQueryLimit,
      maxRow,
      displayLimit,
      saveQueryWarning,
      scheduleQueryWarning,
    ],
  );

  const emptyTab = (
    <StyledTab>
      <TabTitle>{t('Add a new tab')}</TabTitle>
      {/* Reuses the toolbar's own add-tab control (dropdown when an
          extension contributes to sqllab.newTab, plain create otherwise)
          instead of a bare icon, so this empty-state entry point offers the
          same choices as the "+" in the tab bar once tabs exist. */}
      <NewTabButton onAddSqlEditor={newQueryEditor} />
    </StyledTab>
  );

  const emptyTabState = {
    key: '0',
    label: emptyTab,
    children: (
      <EmptyState
        image="empty_sql_chart.svg"
        size="large"
        description={t('Add a new tab to create SQL Query')}
      />
    ),
  };

  const tabItems = queryEditors?.length > 0 ? editors : [emptyTabState];

  return (
    <StyledEditableTabs
      activeKey={tabHistory[tabHistory.length - 1]}
      id="a11y-query-editor-tabs"
      className="SqlEditorTabs"
      data-test="sql-editor-tabs"
      onChange={handleSelect}
      hideAdd={offline}
      onTabClick={onTabClicked}
      onEdit={handleEdit}
      popupClassName={SQLLAB_TAB_OVERFLOW_POPUP_CLASS}
      type={queryEditors?.length === 0 ? 'card' : 'editable-card'}
      addIcon={<NewTabButton onAddSqlEditor={newQueryEditor} />}
      items={tabItems}
      renderTabBar={queryEditors?.length > 0 ? renderTabBar : undefined}
    />
  );
}

export function mapStateToProps({ sqlLab, common }: SqlLabRootState) {
  return {
    queryEditors: sqlLab.queryEditors ?? DEFAULT_PROPS.queryEditors,
    queries: sqlLab.queries,
    tabHistory: sqlLab.tabHistory,
    defaultDbId: common.conf.SQLLAB_DEFAULT_DBID,
    displayLimit: common.conf.DISPLAY_MAX_ROW,
    offline: sqlLab.offline ?? DEFAULT_PROPS.offline,
    defaultQueryLimit: common.conf.DEFAULT_SQLLAB_LIMIT,
    maxRow: common.conf.SQL_MAX_ROW,
    saveQueryWarning:
      common.conf.SQLLAB_SAVE_WARNING_MESSAGE ?? DEFAULT_PROPS.saveQueryWarning,
    scheduleQueryWarning:
      common.conf.SQLLAB_SCHEDULE_WARNING_MESSAGE ??
      DEFAULT_PROPS.scheduleQueryWarning,
  };
}

const mapDispatchToProps = {
  ...Actions,
};

function mergeProps(
  stateProps: ReturnType<typeof mapStateToProps>,
  dispatchProps: typeof mapDispatchToProps,
) {
  return {
    ...stateProps,
    actions: dispatchProps,
  };
}

export default connect(
  mapStateToProps,
  mapDispatchToProps,
  mergeProps,
)(TabbedSqlEditors);

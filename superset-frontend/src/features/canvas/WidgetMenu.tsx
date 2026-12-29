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
  createContext,
  ReactNode,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { createPortal } from 'react-dom';
import type { canvas as canvasApi } from '@apache-superset/core';
import { t } from '@apache-superset/core/translation';
import { css, useTheme } from '@apache-superset/core/theme';
import { logging } from '@apache-superset/core/utils';
import {
  Button,
  ModalTrigger,
  NoAnimationDropdown,
} from '@superset-ui/core/components';
import type { ModalTriggerRef } from '@superset-ui/core/components/ModalTrigger';
import { Icons } from '@superset-ui/core/components/Icons';
import { Menu, MenuItem } from '@superset-ui/core/components/Menu';
import type { SupportedLanguage } from '@superset-ui/core/components/CodeSyntaxHighlighter';
import SemanticRequestView from 'src/explore/components/controls/SemanticRequestView';
import ViewQuery from 'src/explore/components/controls/ViewQuery';
import { commands, useCommands, useMenu } from 'src/core';
import { WIDGET_MENU_LOCATION } from 'src/core/canvas';
import { CanvasWidgetChromeContext } from './widgetChrome';

/** The query a data widget's rows came from, as the server ran it. */
export interface WidgetQuery {
  query: string;
  language?: string;
  /**
   * The widget's source: a dataset's `<id>__table`, for opening the query in
   * SQL Lab, or a semantic view's `<id>__semantic_view`.
   */
  datasource?: string;
}

/**
 * Where a widget's renderer reports its query, so the menu the canvas draws
 * for the widget can offer "View query". Null when nothing hosts a menu.
 */
export const WidgetQueryContext = createContext<
  ((query: WidgetQuery | undefined) => void) | null
>(null);

const LANGUAGES: SupportedLanguage[] = ['sql', 'htmlbars', 'markdown', 'json'];
const VIEW_QUERY = 'view_query';
const EDIT_WIDGET = 'edit_widget';
const GROUPS = ['primary', 'secondary', 'context'] as const;
const NO_KEYS: readonly string[] = Object.freeze([]);

interface ExtensionItem {
  key: string;
  command: string;
  title: string;
}

/**
 * The items extensions registered for `widgetType`, in menu order: those with
 * a `when` only while the widget holds that key among `contextKeys`.
 */
export function useExtensionItems(
  widgetType?: string,
  contextKeys: readonly string[] = NO_KEYS,
): ExtensionItem[][] {
  const menu = useMenu(WIDGET_MENU_LOCATION);
  const registered = useCommands();
  return useMemo(
    () =>
      widgetType === undefined
        ? []
        : GROUPS.map(group =>
            (menu?.[group] ?? []).flatMap((item, index) => {
              if (item.view !== widgetType && item.view !== '*') return [];
              if (item.when !== undefined && !contextKeys.includes(item.when)) {
                return [];
              }
              const command = registered.find(({ id }) => id === item.command);
              // An item whose command isn't registered has nothing to run.
              return command
                ? [
                    {
                      key: `${group}:${index}:${item.command}`,
                      command: item.command,
                      title: command.title,
                    },
                  ]
                : [];
            }),
          ).filter(group => group.length > 0),
    [menu, registered, widgetType, contextKeys],
  );
}

/** Who set a placement's keys: the widget type, and the renderer drawing it. */
interface MenuContextOwner {
  widgetType: string;
  renderer?: unknown;
}

type MenuContexts = Readonly<
  Record<string, MenuContextOwner & { keys: readonly string[] }>
>;

const sameOwner = (a: MenuContextOwner, b: MenuContextOwner) =>
  a.widgetType === b.widgetType && a.renderer === b.renderer;

const sameKeys = (a: readonly string[], b: readonly string[]) =>
  a.length === b.length && a.every((key, index) => key === b[index]);

/**
 * The context keys each widget's renderer set with `setMenuContext`, by
 * placement: each kept with the widget type and renderer it was set for, read
 * back only for that pair, and dropped once the placement leaves the canvas or
 * changes type, so that a placement id reused later starts with none.
 */
export function useMenuContexts(
  widgetTypes: Readonly<Record<string, string | undefined>>,
) {
  const [contexts, setContexts] = useState<MenuContexts>({});
  const setters = useRef(
    new Map<
      string,
      MenuContextOwner & { setter: (keys: readonly string[]) => void }
    >(),
  );
  useEffect(() => {
    setters.current.forEach(({ widgetType }, nodeId) => {
      if (widgetTypes[nodeId] !== widgetType) setters.current.delete(nodeId);
    });
    setContexts(previous => {
      const kept = Object.entries(previous).filter(
        ([nodeId, { widgetType }]) => widgetTypes[nodeId] === widgetType,
      );
      return kept.length === Object.keys(previous).length
        ? previous
        : Object.fromEntries(kept);
    });
  }, [widgetTypes]);
  const setterOf = useCallback(
    (nodeId: string, widgetType: string, renderer?: unknown) => {
      const owner = { widgetType, renderer };
      const held = setters.current.get(nodeId);
      if (held && sameOwner(held, owner)) return held.setter;
      const setter = (keys: readonly string[]) =>
        setContexts(previous => {
          const current = previous[nodeId];
          // Clearing never claims the id: the renderer that took the
          // placement over may already have set its keys.
          if (
            current && sameOwner(current, owner)
              ? sameKeys(current.keys, keys)
              : keys.length === 0
          ) {
            return previous;
          }
          return {
            ...previous,
            [nodeId]: { ...owner, keys: Object.freeze([...keys]) },
          };
        });
      setters.current.set(nodeId, { ...owner, setter });
      return setter;
    },
    [],
  );
  const keysOf = useCallback(
    (nodeId: string, widgetType: string, renderer?: unknown) => {
      const current = contexts[nodeId];
      return current && sameOwner(current, { widgetType, renderer })
        ? current.keys
        : NO_KEYS;
    },
    [contexts],
  );
  return { keysOf, setterOf };
}

/**
 * Wraps a widget's renderer so the context keys it set leave with it: a
 * renderer that is unmounted, by an error boundary or by another renderer
 * taking its place, sets none itself. Pass the setter from
 * `useMenuContexts().setterOf` for the renderer inside: each renderer gets its
 * own, so a replaced one's cleanup never clears its successor's keys, however
 * the two renderers' effects are ordered.
 *
 * A passive effect, not a layout one: React also runs layout cleanups when a
 * Suspense fallback hides the canvas, and a renderer that set its keys in
 * `useEffect` would not set them again once the canvas is shown.
 */
export function MenuContextScope({
  setMenuContext,
  children,
}: {
  setMenuContext: (keys: readonly string[]) => void;
  children: ReactNode;
}) {
  useEffect(() => () => setMenuContext([]), [setMenuContext]);
  return <>{children}</>;
}

export interface WidgetMenuProps {
  query?: WidgetQuery;
  /** Extension items, a group per array; see `useExtensionItems`. */
  groups?: ExtensionItem[][];
  /** Runs an extension item's command. */
  onCommand?: (command: string) => void;
  /** Opens the widget's title and format editor; absent outside a draft. */
  onEdit?: () => void;
}

/**
 * A widget's menu: "View query" when the widget has a query, then what
 * extensions registered for its type. Renders into the canvas's chrome node
 * where there is one, so it sits beside the content rather than inside it --
 * out of its scrolling, clipping and stacking -- and in place otherwise.
 */
export function WidgetMenu({
  query,
  groups = [],
  onCommand,
  onEdit,
}: WidgetMenuProps) {
  const theme = useTheme();
  const chrome = useContext(CanvasWidgetChromeContext);
  const [open, setOpen] = useState(false);
  const queryModal = useRef<ModalTriggerRef['current']>(null);

  const items: MenuItem[] = [];
  if (onEdit) {
    items.push({
      key: EDIT_WIDGET,
      label: (
        <span data-test="edit-widget-menu-item">
          {t('Edit title and format')}
        </span>
      ),
    });
  }
  if (query) {
    items.push({
      key: VIEW_QUERY,
      label: (
        <ModalTrigger
          ref={queryModal}
          triggerNode={
            <div data-test="view-query-menu-item">{t('View query')}</div>
          }
          modalTitle={t('View query')}
          modalBody={
            // A semantic view's provider request is shown as sent: ViewQuery
            // reads the id as a dataset's to format the SQL in its dialect.
            query.datasource?.endsWith('__semantic_view') ? (
              <SemanticRequestView requestText={query.query} />
            ) : (
              <ViewQuery
                sql={query.query}
                datasource={query.datasource ?? ''}
                language={
                  LANGUAGES.find(supported => supported === query.language) ??
                  'sql'
                }
              />
            )
          }
          draggable
          resizable
          responsive
        />
      ),
    });
  }
  groups.forEach(group => {
    if (items.length > 0) {
      items.push({ type: 'divider', key: `divider:${group[0].key}` });
    }
    group.forEach(item =>
      items.push({
        key: item.key,
        label: <span data-test="canvas-widget-menu-item">{item.title}</span>,
      }),
    );
  });
  if (items.length === 0) return null;
  const commandOf = new Map(
    groups.flat().map(item => [item.key, item.command] as const),
  );

  // A plain element, so that `popupRender` doesn't define a component during
  // render (react/no-unstable-nested-components).
  const menu = (
    <Menu
      selectable={false}
      items={items}
      onClick={({ key, domEvent }) => {
        if (key === EDIT_WIDGET) onEdit?.();
        if (key === VIEW_QUERY && !queryModal.current?.showModal) {
          queryModal.current?.open(domEvent);
        }
        const command = commandOf.get(String(key));
        if (command) onCommand?.(command);
        setOpen(false);
      }}
    />
  );

  const controls = (
    <NoAnimationDropdown
      popupRender={() => menu}
      trigger={['click']}
      placement="bottomRight"
      open={open}
      onOpenChange={setOpen}
    >
      <Button
        className="canvas-widget-controls"
        buttonStyle="link"
        aria-label={t('More Options')}
        aria-haspopup="true"
        css={css`
          width: ${theme.sizeUnit * 8}px;
          height: ${theme.sizeUnit * 8}px;
          padding: 0;
        `}
      >
        <Icons.EllipsisOutlined
          iconSize="xl"
          css={css`
            transform: rotate(90deg);
          `}
        />
      </Button>
    </NoAnimationDropdown>
  );
  return chrome ? createPortal(controls, chrome) : controls;
}

export interface HostedWidgetMenuProps {
  /** The widget, as its menu's commands receive it. */
  widget: canvasApi.WidgetRef;
  widgetType: string;
  /** Containers get no menu; the widgets in them have their own. */
  container: boolean;
  /** The context keys the widget's renderer set, which items' `when` name. */
  contextKeys?: readonly string[];
  /** Opens the widget's title and format editor; absent outside a draft. */
  onEdit?: () => void;
  children: ReactNode;
}

/**
 * The menu the canvas draws for every widget it places: what the renderer
 * reports through `WidgetQueryContext`, and the extensions' items for the
 * widget's type that apply to it. A command run from it is told which widget,
 * and reads the rest from `canvas.getWidget`.
 */
export function HostedWidgetMenu({
  widget,
  widgetType,
  container,
  contextKeys,
  onEdit,
  children,
}: HostedWidgetMenuProps) {
  const [query, setQuery] = useState<WidgetQuery>();
  const groups = useExtensionItems(
    container ? undefined : widgetType,
    contextKeys,
  );
  const run = (command: string) => {
    commands.executeCommand(command, widget).catch((error: unknown) => {
      logging.error(`Canvas widget menu command "${command}" failed`, error);
    });
  };
  return (
    <WidgetQueryContext.Provider value={setQuery}>
      {children}
      <WidgetMenu
        query={query}
        groups={groups}
        onCommand={run}
        onEdit={onEdit}
      />
    </WidgetQueryContext.Provider>
  );
}

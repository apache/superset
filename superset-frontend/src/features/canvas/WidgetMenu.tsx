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
  useContext,
  useMemo,
  useRef,
  useState,
} from 'react';
import { createPortal } from 'react-dom';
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
import type { WidgetMenuContext } from 'src/core/canvas/types';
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
const GROUPS = ['primary', 'secondary', 'context'] as const;

interface ExtensionItem {
  key: string;
  command: string;
  title: string;
}

/** The items extensions registered for `widgetType`, in menu order. */
export function useExtensionItems(widgetType?: string): ExtensionItem[][] {
  const menu = useMenu(WIDGET_MENU_LOCATION);
  const registered = useCommands();
  return useMemo(
    () =>
      widgetType === undefined
        ? []
        : GROUPS.map(group =>
            (menu?.[group] ?? []).flatMap((item, index) => {
              if (item.view !== widgetType && item.view !== '*') return [];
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
    [menu, registered, widgetType],
  );
}

export interface WidgetMenuProps {
  query?: WidgetQuery;
  /** Extension items, a group per array; see `useExtensionItems`. */
  groups?: ExtensionItem[][];
  /** Runs an extension item's command. */
  onCommand?: (command: string) => void;
}

/**
 * A widget's menu: "View query" when the widget has a query, then what
 * extensions registered for its type. Renders into the canvas's chrome node
 * where there is one, so it sits beside the content rather than inside it --
 * out of its scrolling, clipping and stacking -- and in place otherwise.
 */
export function WidgetMenu({ query, groups = [], onCommand }: WidgetMenuProps) {
  const theme = useTheme();
  const chrome = useContext(CanvasWidgetChromeContext);
  const [open, setOpen] = useState(false);
  const queryModal = useRef<ModalTriggerRef['current']>(null);

  const items: MenuItem[] = [];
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

  const controls = (
    <NoAnimationDropdown
      popupRender={() => (
        <Menu
          selectable={false}
          items={items}
          onClick={({ key, domEvent }) => {
            if (key === VIEW_QUERY && !queryModal.current?.showModal) {
              queryModal.current?.open(domEvent);
            }
            const command = commandOf.get(String(key));
            if (command) onCommand?.(command);
            setOpen(false);
          }}
        />
      )}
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
  /** The widget, without the renderer's value; see `WidgetMenuContext`. */
  widget: Omit<WidgetMenuContext, 'value'>;
  /** Containers get no menu; the widgets in them have their own. */
  container: boolean;
  /** The renderer's latest `setMenuContext` value. */
  getValue: () => unknown;
  children: ReactNode;
}

/**
 * The menu the canvas draws for every widget it places: what the renderer
 * reports through `WidgetQueryContext`, and the extensions' items for the
 * widget's type, whose commands receive the widget.
 */
export function HostedWidgetMenu({
  widget,
  container,
  getValue,
  children,
}: HostedWidgetMenuProps) {
  const [query, setQuery] = useState<WidgetQuery>();
  const groups = useExtensionItems(container ? undefined : widget.widgetType);
  const run = (command: string) => {
    const context: WidgetMenuContext = {
      ...widget,
      value: getValue(),
    };
    commands.executeCommand(command, context).catch((error: unknown) => {
      logging.error(`Canvas widget menu command "${command}" failed`, error);
    });
  };
  return (
    <WidgetQueryContext.Provider value={setQuery}>
      {children}
      <WidgetMenu query={query} groups={groups} onCommand={run} />
    </WidgetQueryContext.Provider>
  );
}

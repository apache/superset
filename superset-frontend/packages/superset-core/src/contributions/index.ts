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
 * @fileoverview Manifest schema for Superset extension contributions.
 *
 * This module defines the aggregate interfaces used by the extension.json
 * manifest and the `superset-extensions` build command. Individual metadata
 * types are defined in their respective namespace modules (commands, views,
 * menus, editors, chat) and re-exported here for the manifest schema.
 */

import { Chat } from '../chat';
import { Command } from '../commands';
import { View } from '../views';
import { Menu } from '../menus';
import { Editor } from '../editors';
import { LeftBarView } from '../sqlLab';

/**
 * Valid locations within SQL Lab.
 */
export type SqlLabLocation =
  | 'leftSidebar'
  | 'rightSidebar'
  | 'panels'
  | 'editor'
  | 'statusBar'
  | 'results'
  | 'queryHistory'
  | 'northPane'
  | 'newTab';

/**
 * Valid locations within a dashboard.
 */
export type DashboardLocation =
  /** Beside the dashboard title, alongside the host's own header actions. */
  | 'header'
  /** Inside the dashboard's own overflow ("...") menu. */
  | 'headerActions'
  /**
   * The row of actions shown in edit mode, after the host's own Discard and
   * Save. Given no props: to commit the author's edits first, read
   * `dashboard.hasUnsavedChanges()` and call `dashboard.save()`.
   */
  | 'editActions'
  /**
   * Between the dashboard header and the chart grid, full width -- the shape
   * a banner wants. A side panel belongs in `sidebar`, where its height does
   * not push the charts down the page.
   */
  | 'panel'
  /**
   * A column down the right-hand side, beside the chart grid. It takes no
   * width when nothing is contributed to it.
   */
  | 'sidebar'
  /** Inside an individual chart's overflow ("...") menu. */
  | 'chartActions'
  /**
   * Beside a chart's name on the dashboard: something belonging to the chart
   * rather than to the actions you can take on it.
   */
  | 'chartNameCell';

/**
 * Valid locations within Explore.
 */
export type ExploreLocation =
  /** Beside the chart title, alongside the host's own header actions. */
  | 'header'
  /** Between the Explore header and the chart itself, full width. */
  | 'panel';

/**
 * Valid locations within a list view (charts, dashboards, datasets,
 * row-level security rules).
 */
export type ListViewLocation =
  /**
   * Beside an item's name. Preferred over a column of its own for anything
   * usually absent, which would cost every row width to show nothing.
   */
  | 'nameCell'
  /**
   * Beside the item's own status, on a list that shows one -- only the
   * dashboard list today. For a contribution that is itself a statement of
   * state; elsewhere `nameCell` is where a tag goes.
   */
  | 'statusCell'
  /** In the row's group of action buttons. */
  | 'actions'
  /**
   * Inside the delete confirmation, under the host's own description of what
   * deleting will do -- for a consequence the host cannot know about, which
   * the reader needs before they confirm rather than after.
   */
  | 'deleteConfirmation';

/**
 * The list views that accept contributions.
 */
export type ListViewScope = 'chart' | 'dashboard' | 'dataset' | 'rls';

/**
 * Valid locations on the row-level security surface outside its list.
 *
 * A rule is created and edited in a modal rather than on a page of its own,
 * so the form is a scope of its own rather than one of the list's cells.
 */
export type RlsLocation =
  /**
   * Above the rule form, inside the add/edit modal.
   *
   * For what the reader needs before they start editing rather than after:
   * that the rule is held for review, or that saving it will hold it. The
   * view is given the rule's `assetId`, which is absent while a rule is
   * being added -- that absence is what tells a view it is looking at a
   * creation.
   */
  'ruleForm';

/**
 * Valid locations within the navigation bar.
 *
 * The right-hand end is the only one: the left-hand side is the navigation
 * itself, which an extension reaches by contributing a page.
 */
export type NavbarLocation =
  /**
   * The right-hand end of the navigation bar, ahead of the host's own
   * controls. Visible on every page, so keep it to one compact control.
   */
  'right';

/**
 * Valid locations on the Home page.
 */
export type HomeLocation =
  /**
   * A full-width collapsible section of the Home page, after the host's own.
   * The view's `name` is the heading; the component renders when opened.
   */
  | 'section'
  /**
   * The same, above the host's own sections. For work waiting on the reader;
   * anything that is merely another way to browse belongs in `section`.
   */
  | 'sectionPrimary';

/**
 * Nested structure for view contributions by scope and location.
 * @example
 * {
 *   sqllab: {
 *     panels: [{ id: "my-ext.panel", name: "My Panel" }],
 *     leftSidebar: [{ id: "my-ext.sidebar", name: "My Sidebar" }]
 *   },
 *   dashboard: {
 *     sidebar: [{ id: "my-ext.review", name: "Review" }]
 *   }
 * }
 */
export interface ViewContributions {
  sqllab?: Partial<Record<SqlLabLocation, View[]>>;
  dashboard?: Partial<Record<DashboardLocation, View[]>>;
  explore?: Partial<Record<ExploreLocation, View[]>>;
  listView?: Partial<
    Record<ListViewScope, Partial<Record<ListViewLocation, View[]>>>
  >;
  rls?: Partial<Record<RlsLocation, View[]>>;
  navbar?: Partial<Record<NavbarLocation, View[]>>;
  home?: Partial<Record<HomeLocation, View[]>>;
}

/**
 * Nested structure for menu contributions by scope and location.
 * @example
 * {
 *   sqllab: {
 *     editor: { primary: [...], secondary: [...] }
 *   }
 * }
 */
export interface MenuContributions {
  sqllab?: Partial<Record<SqlLabLocation, Menu>>;
}

/**
 * Aggregates all contributions (commands, menus, views, editors, and chat)
 * provided by an extension or module.
 */
export interface Contributions {
  /** List of commands. */
  commands: Command[];
  /** Nested mapping of menu contributions by scope and location. */
  menus: MenuContributions;
  /** Nested mapping of view contributions by scope and location. */
  views: ViewContributions;
  /** List of editors. */
  editors?: Editor[];
  /**
   * The chat contributed by the extension — at most one per extension, since
   * the host applies singleton resolution and renders exactly one active
   * chat at a time.
   */
  chat?: Chat;
  /**
   * Views contributed to SQL Lab's left sidebar. Each entry becomes an icon
   * in the sidebar's icon strip; there is no per-extension limit.
   */
  leftBarViews?: LeftBarView[];
}

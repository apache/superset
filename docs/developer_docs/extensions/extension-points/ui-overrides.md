---
title: UI override registry
---

<!--
Licensed to the Apache Software Foundation (ASF) under one
or more contributor license agreements.  See the NOTICE file
distributed with this work for additional information
regarding copyright ownership.  The ASF licenses this file
to you under the Apache License, Version 2.0 (the
"License"); you may not use this file except in compliance
with the License.  You may obtain a copy of the License at

  http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing,
software distributed under the License is distributed on an
"AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
KIND, either express or implied.  See the License for the
specific language governing permissions and limitations
under the License.
-->

# UI Override Registry

The UI override registry lets a deployment that builds its own Superset frontend
add to or replace parts of the UI at fixed points, such as an icon next to a page
title, extra items in a chart's menu, or a replacement for the date range control.
It was introduced by
[SIP-87](https://github.com/apache/superset/issues/20615).

## How it differs from `.supx` extensions

The registry is a build-time mechanism. Overrides are registered in code that is
compiled into the deployment's own frontend bundle, not shipped as a separately
loaded `.supx` extension. The registry lives in `@superset-ui/core`, which is not
shared through module federation, so importing it from a `.supx` extension does not
reach the host's registry. Some keys share a name with a `.supx` contribution
location (for example `navbar.right`); the two are unrelated. For `.supx`
extensions, see [Contribution Types](../contribution-types.md).

## Registering an override

Get the registry with `getExtensionsRegistry()` from `@superset-ui/core` and call
`set` with a key and a value of the type that key expects. The usual place is
`superset-frontend/src/setup/setupCodeOverrides.ts`, which Superset calls once at
startup, before any page renders (with `{ embedded: true }` in embedded
dashboards):

```tsx
// superset-frontend/src/setup/setupCodeOverrides.ts
import { getExtensionsRegistry } from '@superset-ui/core';

export default function setupCodeOverrides(
  options: { embedded?: boolean } = {},
) {
  const registry = getExtensionsRegistry();

  registry.set('dashboard.slice.header.menu', ({ sliceId, sliceName }) => [
    {
      key: 'open-in-catalog',
      label: `Open "${sliceName}" in the data catalog`,
      onClick: () => window.open(`/catalog/charts/${sliceId}`, '_blank'),
    },
  ]);
}
```

Some call sites read the registry once when their module first loads rather than
on every render, so register overrides in `setupCodeOverrides` and not later in the
page's life. Without a registered value, every point keeps Superset's default
behavior. The full type of every key is `Extensions` in
`superset-frontend/packages/superset-ui-core/src/ui-overrides/types.ts`.

## Keys

"Adds" means the value renders next to Superset's own UI; "Replaces" means it
renders instead of Superset's default.

### Navigation and home page

| Key | Value | Where | Behavior |
| --- | ----- | ----- | -------- |
| `navbar.right` | `ComponentType` | Top navigation bar, right-hand menu | Adds the component as the first item. |
| `navbar.right-menu.item.icon` | `ComponentType<{ menuChild }>` | Settings menu in the top navigation bar | Adds the component after each menu entry's label. `menuChild` is the entry (`label`, `name`, `url`, `perm` and so on). |
| `home.submenu` | `ComponentType<SubMenuProps>` | Home page header | Replaces the page's sub-menu. Receives the default menu's props: `name`, `buttons`, `activeChild`. |
| `welcome.message` | `ComponentType` | Home page, top of the content | Adds the component. |
| `welcome.banner` | `ComponentType` | Home page, after `welcome.message` | Adds the component. |
| `welcome.main.replacement` | `ComponentType` | Home page, after `welcome.banner` | Adds the component. When both `welcome.banner` and `welcome.main.replacement` are set, the default Recents, Dashboards, Charts and Saved queries sections are hidden. Setting `welcome.main.replacement` stops those sections from loading their data, so set `welcome.banner` too, or they stay in their loading state. |
| `root.context.provider` | `ComponentType<{ children }>` | Around the whole app, including embedded dashboards | Wraps the app inside Superset's own providers (theme, Redux store, router query params). Must render `children`. |

### Dashboards and charts

| Key | Value | Where | Behavior |
| --- | ----- | ----- | -------- |
| `dashboard.nav.right` | `ComponentType` | Dashboard header, outside edit mode | Adds the component before the header's action buttons. |
| `dashboard.slice.header` | `ComponentType<{ sliceId, dashboardId }>` | Each chart's header on a dashboard, outside edit mode | Adds the component as the first of the header's controls. |
| `dashboard.slice.header.menu` | `(context: { sliceId, sliceName, dashboardId }) => MenuItem[]` | Each chart's more-options (…) menu on a dashboard | Adds the returned items at the top of the menu, followed by a divider. Items need their own `onClick`. An empty array or a non-array return adds nothing; a function that throws is logged and ignored. |
| `explore.chart.header` | `ComponentType<ExploreChartHeaderProps>` | Above the chart in Explore | Replaces the wrapper around the chart's status pills (row count, timer, cached indicator), which are passed as `children`; render them to keep them. `ExploreChartHeaderProps` doesn't declare `children`, so type the component as `ComponentType<PropsWithChildren<ExploreChartHeaderProps>>`. Receives `chartId`, `queriesResponse`, `sliceFormData`, `queryFormData`, `latestQueryFormData`, `lastRendered`, `chartUpdateStartTime`, `chartUpdateEndTime`, `queryController` and `triggerQuery`. |
| `load.drillby.options` | `(datasetId: number, formData) => Promise<JsonResponse>` | Drill by, in a chart's context menu | Replaces the request for the dataset's drill-by columns; the dataset is read from `response.json.result`. Column labels still come from Superset's API when it is reachable. Not used for semantic views. |
| `chart.handlebars.helpers` | `Record<string, HandlebarsHelper>` | Handlebars chart, in its template and its CSS field | Adds the functions as template helpers, by name. A helper named like a built-in one replaces it, and a helper also wins over a column of the same name. Entries that are not functions are ignored. Read at every render. See [Handlebars Chart](/user-docs/using-superset/handlebars-chart#helpers-added-by-your-deployment). |
| `filter.dateFilterControl` | `ComponentType<DateFilterControlProps>` | Time range control in Explore, ad hoc filters, the dashboard's native time range filter and its configuration, the time filter in the alert and report modal, the dataset editor's default time filter, and Canvas time range filters (behind the `CANVAS` feature flag) | Replaces the date range control. Receives `name`, `value`, `onChange(timeRange)` and display props such as `overlayStyle` and `isOverflowingFilterBar`. |
| `versionHistory.panel.footer` | `ComponentType<{ entityType }>` | Bottom of the chart and dashboard version history panel | Adds the component. See [Version history footer](./version-history.md). |

### Embedding

| Key | Value | Where | Behavior |
| --- | ----- | ----- | -------- |
| `embedded.modal` | `ComponentType<{ dashboardId, show, onHide }>` | The dialog opened by **Embed dashboard** in the dashboard's actions menu | Replaces the whole dialog. |
| `embedded.documentation.configuration_details` | `ComponentType<{ embeddedId }>` | Embed dialog, once the dashboard is embedded | Replaces the text that shows the embed ID to pass to the SDK. |
| `embedded.documentation.description` | `() => string \| ReactElement` | Embed dialog | Replaces the text of the documentation link (default "Superset Embedded SDK documentation."). |
| `embedded.documentation.url` | `string` | Embed dialog | Replaces the documentation link's URL (default the `@superset-ui/embedded-sdk` npm page). |

### SQL Lab

| Key | Value | Where | Behavior |
| --- | ----- | ----- | -------- |
| `sqleditor.extension.form` | `ComponentType<SQLFormExtensionProps>` | SQL Lab, below the SQL editor | Adds the component. Receives `queryEditorId`, `setQueryEditorAndSaveSqlWithDebounce(sql)` and `startQuery()`. |
| `sqleditor.extension.resultTable` | `ComponentType<SQLResultTableExtensionProps>` | SQL Lab results and table data preview, and the dataset editor's results | Replaces the results table. Receives `queryId`, `orderedColumnKeys`, `data`, `height`, and optionally `filterText`, `expandedColumns` and `allowHTML`. |
| `sqleditor.extension.tablePreview` | `[title, ComponentType<SQLTablePreviewExtensionProps>][]` | Table preview panel in SQL Lab | Adds one tab per entry, labeled `title`. Each component receives `dbId`, `schema` and `tableName`. |
| `sqleditor.extension.customAutocomplete` | `(args: { queryEditorId, dbId, catalog, schema }) => CustomAutocomplete[] \| undefined` | SQL editor autocompletion | Adds the returned entries to the completion list. It is called while the editor renders, so it may use React hooks. |

### Data sources

| Key | Value | Where | Behavior |
| --- | ----- | ----- | -------- |
| `databaseconnection.extraOption` | `DatabaseConnectionExtension` | Database connection dialog, **Advanced** tab | Adds a collapsible section with `title`, optional `logo`, `description` and `component` (rendered with `db` and `onEdit(state)`). `enabled()` decides whether the section can be expanded. `onSave(state, db)` runs when the connection is saved and must return a Promise that resolves to an object; an `error` on it shows an error toast; `onDelete(db)` runs when the connection is deleted from the database list. |
| `ssh_tunnel.form.switch` | `ComponentType<SwitchProps>` | Database connection dialog | Replaces the SSH tunnel switch. Receives `db`, `changeMethods.onParametersChange` and `clearValidationErrors`. |
| `database.delete.related` | `ComponentType<{ database }>` | Database list, delete confirmation | Adds the component to the dialog, for example to list objects of the deployment's own that depend on the database. |
| `dataset.delete.related` | `ComponentType<{ dataset }>` | Dataset list, delete confirmation | Adds the component to the dialog. |

### Alerts and reports

| Key | Value | Where | Behavior |
| --- | ----- | ----- | -------- |
| `alertsreports.header.icon` | `ComponentType` | Title of the Alerts & reports list page | Adds the component after the title. |
| `report-modal.dropdown.item.icon` | `ComponentType` | **Set up an email report** item in the dashboard and chart report menu | Adds the component after the item's label. |

---
title: Contribution Types
sidebar_position: 5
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

# Contribution Types

To facilitate the development of extensions, we define a set of well-defined contribution types that extensions can implement. These contribution types serve as the building blocks for extensions, allowing them to interact with the host application and provide new functionality.

## Frontend

Frontend contribution types allow extensions to extend Superset's user interface with new views, commands, and menu items. Frontend contributions are registered directly in code from your extension's `index.tsx` entry point.

### Views

Extensions can add new views or panels to the host application, such as custom SQL Lab panels, dashboards, or other UI components. Contribution areas are uniquely identified (e.g., `sqllab.panels` for SQL Lab panels), enabling seamless integration into specific parts of the application.

```typescript
import { views } from '@apache-superset/core';
import MyPanel from './MyPanel';

views.registerView(
  { id: 'my-extension.main', name: 'My Panel Name' },
  'sqllab.panels',
  MyPanel,
);
```

#### Where a view can go

A location is a dotted string naming where the view renders: `sqllab.panels`
is the panel area of SQL Lab, `global.page` a page of its own. It is passed to
`registerView`; nothing about it is declared in `extension.json`, which
carries no contributions at all.

| Location | Where it renders | Props |
| --- | --- | --- |
| `navbar.right` | The right-hand end of the navigation bar, on every page | — |
| `home.sectionPrimary` | A section of the Home page, before Superset's own | — |
| `home.section` | A section of the Home page, after Superset's own | — |
| `dashboard.header` | Beside the dashboard title | — |
| `dashboard.headerActions` | In the dashboard's overflow (`...`) menu | — |
| `dashboard.editActions` | Beside Save, while the dashboard is being edited | — |
| `dashboard.panel` | Between the dashboard header and the chart grid, full width | — |
| `dashboard.sidebar` | A column down the right of the chart grid, at most `min(400px, 33vw)` wide. Wider content is clipped rather than scrolled, so size contributions fluidly and render popups at the page root | — |
| `dashboard.chartActions` | In an individual chart's overflow (`...`) menu | — |
| `dashboard.chartNameCell` | Beside an individual chart's name on a dashboard | `{ assetId }` |
| `explore.header` | Beside the chart title in Explore | — |
| `explore.panel` | Between the Explore header and the chart, the width of the chart column | — |
| `listView.{chart,dashboard,dataset}.nameCell` | Beside an item's name, in that type's list and in the archive | `ListViewItemProps` |
| `listView.{chart,dashboard,dataset}.actions` | In a list row's action buttons | `ListViewItemProps` |
| `listView.{chart,dashboard,dataset}.deleteConfirmation` | In the dialog that asks the reader to confirm deleting an item | `{ assetId }` |
| `listView.dashboard.statusCell` | Beside a dashboard row's published-or-draft status | `ListViewItemProps` |
| `listView.rls.nameCell` | Beside a rule's name, in the Row Level Security list | `{ assetId }` |
| `listView.rls.actions` | In a rule row's action buttons | `{ assetId }` |
| `listView.rls.deleteConfirmation` | In the dialog that asks the reader to confirm deleting a rule | `{ assetId }` |
| `rls.ruleForm` | Above the form in the Add Rule and Edit Rule modal | `{ assetId? }` |
| `sqllab.{leftSidebar,rightSidebar,panels,editor,statusBar,results,queryHistory,northPane,newTab}` | See [SQL Lab](./extension-points/sqllab.md) | — |

A location marked — renders its component with no props. Whatever such a
component needs, it asks for: context comes from the namespace for the surface
it is on, the same way a SQL Lab panel reads `sqlLab.getCurrentTab()`. That
keeps what a location supplies out of the published view contract, so it can
change without breaking an extension.

The locations that do pass props are the ones that render **the same component
once per row or per chart**. There the host has many instances of one
registration on screen at once, so there is no "current" asset for a namespace
to report, and the asset is the one thing the component cannot work out for
itself:

- `{ assetId }` is the primary key of the asset the component is rendered
  beside.
- `views.ListViewItemProps` is `{ assetId, archived? }`, described under
  [List rows](#list-rows).

The two overflow-menu locations are marked — even though one of them sits
beside a single chart. A view contributed there is composed into a menu the
host builds, not rendered through the slot component that forwards props, so
it is handed nothing and reads what it needs the same way any single-instance
surface does.

```tsx
const ReviewTag = ({ assetId }: { assetId: number }) => ...;

views.registerView<{ assetId: number }>(
  { id: 'acme.reviews.chartNameCell', name: 'Review status' },
  'dashboard.chartNameCell',
  ReviewTag,
);
```

An action contributed at `dashboard.editActions` is the single-instance case:
it may need the author's current edits committed before it can act on them,
and it cannot commit them itself, so it reads the dashboard namespace rather
than being handed anything.

```tsx
const SendForReview = () => {
  const [unsaved, setUnsaved] = useState(dashboard.hasUnsavedChanges());
  useEffect(() => {
    const sub = dashboard.onDidChangeUnsavedChanges(setUnsaved);
    return () => sub.dispose();
  }, []);

  return (
    <Button
      disabled={!unsaved}
      onClick={async () => {
        await dashboard.save();
        requestReview();
      }}
    />
  );
};
```

Every location renders nothing at all until an extension contributes to it, so
a Superset with no extensions installed is laid out exactly as before. Several
extensions may contribute to one location; they are rendered in the order they
registered.

#### The navigation bar

`navbar.right` sits at the inner end of the navigation bar's right-hand group,
ahead of Superset's own controls, and is therefore on screen on every page.
That makes it the place for a single compact control — a status indicator, or a
trigger for a panel the extension owns — rather than for anything that needs
room:

```tsx
views.registerView(
  { id: 'acme.reviews.navbar', name: 'Reviews' },
  'navbar.right',
  ReviewsIndicator,
);
```

The left-hand side of the bar is the navigation itself, and there is no view
location for it.

#### The Home page

`home.section` adds a full-width collapsible section to the Home page,
alongside Recents, Dashboards, Charts and Saved queries, and after them: the
page's own content stays where a reader expects to find it.

The section is laid out like one of Superset's own. The view's `name` is the
heading, so write it for someone who has not opened the section yet; the
component is rendered when they open it, which means nothing it fetches is
fetched for readers who never do.

```tsx
views.registerView(
  { id: 'acme.reviews.home', name: 'Pending approvals' },
  'home.section',
  ApprovalsSection,
);
```

#### List rows

The `listView` locations render once per row, and hand the component
`views.ListViewItemProps` so it can tell the rows apart.

```tsx
const RowMarker = ({ assetId, archived }: views.ListViewItemProps) => ...;

views.registerView<views.ListViewItemProps>(
  { id: 'acme.reviews.chartRow', name: 'Review status' },
  'listView.chart.nameCell',
  RowMarker,
);
```

`assetId` is the primary key of the item in that row — the only thing the
component has to go on, since the same component renders in every row.

A location is named for the kind of asset the row holds, not for the page the
row is on, so each is rendered by **both** of the lists that show that kind of
asset: the type's own list view, and the archive (**Settings → Recently
Archived**), which lists archived charts, dashboards and datasets through one
page and renders the location its selected type implies. An extension that
marks up chart rows therefore registers once and gets both.

The two lists differ in what state the asset is in, and that the location
cannot say, so the row says it: `archived` is `true` on a row in the archive
and absent elsewhere. Read it before offering anything that acts on the asset
where it stands — an archived asset cannot be opened until someone recovers
it — or before describing the asset as though it were live.

Prefer `nameCell` over a column of your own for anything that is usually
absent. An always-empty column costs every reader width on every row, whereas
nothing beside a name takes no space at all.

#### Row-level security rules

A rule's row carries the same `views.ListViewItemProps` as any other list row,
with `assetId` the rule's primary key. `archived` is never set: rules are
deleted outright rather than archived, so there is no second list for them.

A rule is created and edited in a modal rather than on a page of its own, so
the form is the surface's own region rather than one of the list's cells, and
`rls.ruleForm` renders above it -- where a reader needs to be told the rule is
held for review before they start editing, rather than after.

It is handed `{ assetId?: number }`, which is deliberately not
`ListViewItemProps`: a rule being added has no primary key yet, and an absent
`assetId` is what tells a view it is looking at a creation rather than an edit.

```tsx
const RuleNotice = ({ assetId }: { assetId?: number }) =>
  assetId === undefined ? <NewRuleNotice /> : <RuleStatus ruleId={assetId} />;

views.registerView(
  { id: 'acme.reviews.ruleForm', name: 'Review status' },
  'rls.ruleForm',
  RuleNotice,
);
```

### Commands

Extensions can define custom commands that can be executed within the host application, such as context-aware actions or menu options. Each command specifies a unique identifier, a title, an optional icon, and a description. Commands can be invoked by users through menus, keyboard shortcuts, or other UI elements.

```typescript
import { commands } from '@apache-superset/core';

commands.registerCommand(
  {
    id: 'my-extension.copy-query',
    title: 'Copy Query',
    icon: 'CopyOutlined',
    description: 'Copy the current query to clipboard',
  },
  () => {
    // Command implementation
  },
);
```

### Menus

Extensions can contribute new menu items or context menus to the host application, providing users with additional actions and options. Each menu item specifies the view and command to execute, the target area, and the location (`primary`, `secondary`, or `context`). Menu contribution areas are uniquely identified (e.g., `sqllab.editor` for the SQL Lab editor). An item's optional `when` names a single context key, and only a location whose menu repeats per target, such as the [canvas widget menu](#canvas-widget-menu), reads it; every other location shows the item regardless.

```typescript
import { menus } from '@apache-superset/core';

menus.registerMenuItem(
  { view: 'sqllab.editor', command: 'my-extension.copy-query' },
  'sqllab.editor',
  'primary',
);

menus.registerMenuItem(
  { view: 'sqllab.editor', command: 'my-extension.prettify' },
  'sqllab.editor',
  'secondary',
);

menus.registerMenuItem(
  { view: 'sqllab.editor', command: 'my-extension.clear' },
  'sqllab.editor',
  'context',
);
```

#### Canvas widget menu

Each widget on a canvas has a menu at its top right (behind the `CANVAS` feature flag). Register an item at `canvas.WIDGET_MENU_LOCATION` whose `view` is the widget type it is for, or `*` for every widget that isn't a container. The item's label is its command's `title`. The menu only appears once it has an item to show, and not while the canvas is being edited.

This menu repeats once per widget, like the per-row locations under [Views](#views), so there is no "current" widget for the `canvas` namespace to report. The command is handed the one thing it cannot work out for itself, a `canvas.WidgetRef` with the canvas and placement ids, and reads the rest from the namespace: `canvas.getWidget(nodeId)` is the widget's type, props, and the filter and cross-filter values that reach it, and `canvas.onDidChangeWidgets` fires as the widgets on the open canvas change.

```typescript
import { canvas, commands, menus } from '@apache-superset/core';

commands.registerCommand(
  { id: 'acme.kpi.copy', title: 'Copy as JSON' },
  ({ nodeId }: canvas.WidgetRef) => {
    const widget = canvas.getWidget(nodeId);
    return navigator.clipboard.writeText(JSON.stringify(widget?.props));
  },
);

menus.registerMenuItem(
  { view: 'extensions.acme.kpi.kpi', command: 'acme.kpi.copy' },
  canvas.WIDGET_MENU_LOCATION,
  'primary',
);
```

An item that applies to only some widgets of its type, such as an action the current user may take on one widget but not another, names a context key in `when`. The widget's renderer sets the keys its widget holds through its `setMenuContext` prop, replacing the ones it set before, and the item shows on the widgets that hold its key. Keys are plain strings; prefix them with your extension's id. They go with the widget when it leaves the canvas.

```typescript
menus.registerMenuItem(
  {
    view: 'extensions.acme.kpi.kpi',
    command: 'acme.kpi.copy',
    when: 'acme.kpi.hasValue',
  },
  canvas.WIDGET_MENU_LOCATION,
  'primary',
);

// In the KPI's renderer, which knows whether it has a value:
function Kpi({ setMenuContext }: canvas.CanvasWidgetProps) {
  const value = useKpiValue();
  useEffect(() => {
    setMenuContext?.(value === undefined ? [] : ['acme.kpi.hasValue']);
  }, [setMenuContext, value]);
  // ...
}
```

### Editors

Extensions can replace Superset's default text editors with custom implementations. This enables enhanced editing experiences using alternative editor frameworks like Monaco, CodeMirror, or custom solutions. When an extension registers an editor for a language, it replaces the default editor in all locations that use that language (SQL Lab, Dashboard Properties, CSS editors, etc.).

```typescript
import { editors } from '@apache-superset/core';
import MonacoSQLEditor from './MonacoSQLEditor';

editors.registerEditor(
  {
    id: 'my-extension.monaco-sql',
    name: 'Monaco SQL Editor',
    languages: ['sql'],
  },
  MonacoSQLEditor,
);
```

See [Editors Extension Point](./extension-points/editors.md) for implementation details.

### Chat

Extensions can add a chat interface to Superset by registering a trigger component and a panel component. The host owns the layout, open/close state, and display mode — the extension only provides the UI. The panel can be displayed as a floating overlay or docked as a resizable sidebar beside the page content, and the user's preference is persisted across reloads.

```tsx
import { chat } from '@apache-superset/core';
import ChatTrigger from './ChatTrigger';
import ChatPanel from './ChatPanel';

chat.registerChat(
  { id: 'my-org.my-chat', name: 'My Chat' },
  ChatTrigger,
  ChatPanel,
);
```

See [Chat](./extension-points/chat.md) for implementation details.

### Charts

Draw a chart from its form data with `charts.AssetChart`. The host runs the
query and draws the result with the plugin the form data names, so what you
see is what that chart would be, and you never touch the Redux store, the
chart-data actions or `SuperChart`:

```tsx
import { useMemo } from 'react';
import { charts } from '@apache-superset/core';

function Preview() {
  const formData = useMemo(
    () => ({ viz_type: 'table', datasource: '12__table', row_limit: 50 }),
    [],
  );
  return <charts.AssetChart formData={formData} height={320} />;
}
```

`formData` is the same object Explore holds for a chart; `viz_type` and
`datasource` (`"<id>__<type>"`) are what it needs. `height` and `width`
default to `"100%"`, which needs a parent with a size of its own. The
component shows its own loading state, the query's own error message when
the query fails, and a plain message when the form data names no `viz_type`;
a plugin that throws while drawing is contained to the chart's area.

Pass a stable `formData`: the component queries again whenever its identity
changes. It queries as an unsaved chart and does not save, cache against a
saved chart, apply any surrounding page's filters, or return the rows.
### Deferred writes

An extension may stand between a save and the asset it would change -- a
four-eyes review, a scheduled publish, an external approval system -- and
answer `202 Accepted` with the write recorded rather than performed. The
`deferredWrites` namespace is how the host says so without knowing which
extension did it, or whether one is installed at all.

Reading one, at a save site:

```ts
import { deferredWrites } from '@apache-superset/core';

// `read` takes the parsed body together with its response. A bare `Response`
// always reads as applied: the marker is in a body that has not been read.
const deferred = deferredWrites.read({ json: await response.json(), response });
if (deferred) {
  // `message` is written by whoever deferred the write, because only they
  // know what happens next. Show it; do not compose your own.
  toast(deferred.message);
  return;
}
```

Announcing one, so other surfaces hear about it:

```ts
deferredWrites.announce(deferred);

const subscription = deferredWrites.onDidDefer(write => {
  // a write was accepted and not applied
});

// and, when you are done listening
subscription.dispose();
```

Registering an oracle returns a `Disposable` too. Only one may be registered
at a time, so an extension that reloads has to withdraw the old one or its
second registration is refused:

```ts
const oracle = deferredWrites.registerOracle({
  wouldDefer: async (assetType, assetIds) =>
    Object.fromEntries(assetIds.map(id => [String(id), false])),
});

// on teardown
oracle.dispose();
```

An extension that holds writes also answers questions about them in advance,
by registering an oracle. `wouldDefer` asks whether a write would be held,
`mayProceed` whether an action may go ahead, and `heldVersion` what to show
instead of the live asset. With nothing registered every answer is the
permissive one, so a deployment without such an extension behaves exactly as
it does today.

**This is a contract, not a feature.** Nothing in core calls these yet: the
host declares them so an extension has something to answer, and the save
sites that would ask come later. An extension can register an oracle today
and nothing will consult it.

A `202` alone does not mean a write was held. Superset already answers `202`
for ordinary asynchronous work — a queued permission sync, global async
chart data, screenshots, thumbnails, async SQL Lab — where the work is
running and its result is coming. A held write says so in its body:

```json
{ "deferred": true, "message": "Held for review." }
```

`id` and `count` are optional alongside those two: `id` identifies whatever is
now holding the write, and is offered to the host as `reference.id` for a
link; `count` says how many writes one response deferred, as a bulk delete
does. Anything else in the body is ignored.

`deferred: true` is what `read` and `isDeferredWrite` look for. Without it
the response is read as a result, which is the right reading for every other
`202` Superset sends.

Deliberately not called "review". Review is one reason a write is held; the
contract is about the outcome, not the motive.

### Pages

Extensions can add a page of their own: a whole screen at its own URL, as
opposed to a view that occupies a slot inside a screen Superset already ships.

A page is a view registered at a reserved location. There is nothing to
declare in `extension.json`: like every other contribution, a page is
registered in code.

```typescript
import { views } from '@apache-superset/core';
import ReviewQueue from './ReviewQueue';

views.registerView(
  { id: 'acme.tools.review-queue', name: 'Review queue' },
  views.PAGE_LOCATION,
  ReviewQueue,
);
```

#### Choosing an id

You name the page; Superset decides where it is served. The host serves it at
`/extensions/pages/<id>` — so `acme.tools.review-queue` above is at
`/extensions/pages/acme.tools.review-queue`. Every page lives under that one
host-owned prefix, so a page id cannot reach an address Superset already
answers.

Prefix the id with your extension's own id, as above. Ids are global across
every installed extension, and a duplicate replaces the earlier registration
with a warning, the same as a duplicate command.

The id becomes a single path segment, so it cannot contain `/`, `?`, `#` or
`%`. Registering one that does throws, because the route would never match it
and the page would never open.

#### Appearing in the navigation

A page has no entry until you register a menu item for it. The item names the
page it opens; its label is that page's `name`.

```typescript
import { menus } from '@apache-superset/core';

menus.registerMenuItem(
  { page: 'acme.tools.review-queue', icon: 'DatabaseOutlined' },
  menus.NAVBAR_LOCATION,
  'primary',
);
```

For an administrative screen, use the Settings dropdown and name the group it
belongs in:

```typescript
menus.registerMenuItem(
  { page: 'acme.tools.review-queue', section: 'Manage' },
  menus.SETTINGS_MENU_LOCATION,
  'primary',
);
```

A group Superset did not render is not invented — the item is simply absent,
the same as one whose page nothing registered. Use `order` to place an item
among its siblings; without it the order is whichever bundle finished loading
first, which is network timing rather than anything you chose.

#### Restricting who may open a page

Name a permission on the registration and the page is left out of the
navigation, and refuses to open, for anyone who does not hold it.

```typescript
views.registerView(
  { id: 'acme.tools.review-queue', name: 'Review queue' },
  views.PAGE_LOCATION,
  ReviewQueue,
  { classPermissionName: 'AcmeReview', methodPermissionName: 'read' },
);
```

The permission must be one that already exists. The usual choice is the one
your own `@api` class defines through `class_permission_name` and
`method_permission_name`, so the page is guarded by the same permission as the
data behind it and the two cannot come apart. A host permission works too, as
`{ classPermissionName: 'Dashboard', methodPermissionName: 'read' }`.

Nothing is created for the page. That has two consequences worth knowing:

- Set `class_permission_name` explicitly on your API class. It defaults to the
  Python class name, so renaming the class would quietly close the page.
- Nothing is granted to other roles at install. A permission your own `@api`
  class defines reaches Admin when the class registers — FAB grants a newly
  created permission to the administrator role — and a host permission is
  already Admin's. Anyone else needs it granted to a role of your own in the
  Roles screen; until then the page refuses them.

This gates reachability and advertisement, not data. The page's own endpoints
are the security boundary and check the same permission server-side; the shell
route is login-gated and serves the shell for every page id.

Omit the permission and the page is open to any signed-in user.

#### Hiding a page behind a feature flag

There is no feature-flag field. A page that should disappear with a flag is
one you do not register:

```typescript
if (isEnabled) {
  views.registerView(/* ... */);
  menus.registerMenuItem(/* ... */);
}
```

With nothing registered there is no navigation entry, and the page's URL shows
"not found" — the same screen a misspelled id gets. Registering late is fine:
the navigation and the page host both subscribe, so an entry appears the
moment it is registered.

#### Owning addresses beneath your own

Everything below a page's address belongs to that page. Read the current
address from the `navigation` namespace and take the part after your own id:

```typescript
import { navigation } from '@apache-superset/core';

const root = '/extensions/pages/acme.tools.review-queue';
const subPath = navigation.getLocation().pathname.slice(root.length);

navigation.navigateTo(`${root}/42`); // a client-side transition
```

`pathname` is relative to the application root, and so is the path you hand
`navigateTo`. On a Superset served under a prefix — `/analytics`, say — that
page still reports `/extensions/pages/acme.tools.review-queue`, not
`/analytics/extensions/...`, so the code above works unchanged wherever the
deployment is mounted. Where you need the prefix, as when calling the API with
`fetch`, ask for it:

```typescript
const root = navigation.getApplicationRoot(); // '/analytics', or '' at the domain root
const response = await fetch(`${root}/extensions/acme/tools/reviews/`);
```

`onDidChangeLocation` reports every move, including between two addresses
inside one page — which `getPage` cannot, since both are `'extension'`. These
are plain functions and an event rather than React hooks, so they work in a
command handler or anywhere else outside a component.

To open a page from elsewhere, run the host's own command:
`commands.executeCommand('core.navigation.openPage', 'acme.tools.review-queue')`.

## Backend

Backend contribution types allow extensions to extend Superset's server-side capabilities. Backend contributions are registered at startup via classes and functions imported from the auto-discovered `entrypoint.py` file.

### REST API Endpoints

Extensions can register custom REST API endpoints under the `/extensions/` namespace. This dedicated namespace prevents conflicts with built-in endpoints and provides a clear separation between core and extension functionality.

```python
from flask import Response
from flask_appbuilder.api import expose, permission_name, protect, safe
from superset_core.rest_api.api import RestApi
from superset_core.rest_api.decorators import api

@api(
    id="my_extension_api",
    name="My Extension API",
    description="Custom API endpoints for my extension",
)
class MyExtensionAPI(RestApi):
    openapi_spec_tag = "My Extension"
    class_permission_name = "my_extension_api"

    @expose("/hello", methods=("GET",))
    @protect()
    @safe
    @permission_name("read")
    def hello(self) -> Response:
        return self.response(200, result={"message": "Hello from extension!"})

# Import the class in entrypoint.py to register it
from .api import MyExtensionAPI
```

**Note**: The [`@api`](https://github.com/apache/superset/blob/master/superset-core/src/superset_core/rest_api/decorators.py) decorator automatically detects context and generates appropriate paths:

- **Extension context**: `/extensions/{publisher}/{name}/` with ID prefixed as `extensions.{publisher}.{name}.{id}`
- **Host context**: `/api/v1/` with original ID

For an extension with publisher `my-org` and name `dataset-tools`, the endpoint above would be accessible at:

```
/extensions/my-org/dataset-tools/hello
```

You can also specify a `resource_name` parameter to add an additional path segment:

```python
@api(
    id="analytics_api",
    name="Analytics API",
    resource_name="analytics",  # Adds /analytics to the path
)
class AnalyticsAPI(RestApi):

    @expose("/insights", methods=("GET",))
    @protect()
    @safe
    @permission_name("read")
    def insights(self) -> Response:
        # This endpoint will be available at:
        # /extensions/my-org/dataset-tools/analytics/insights
        return self.response(200, result={"insights": []})
```

### MCP Tools

Extensions can register Python functions as MCP tools that AI agents can discover and call. Tools provide executable functionality such as data processing, custom analytics, or integration with external services. Each tool specifies a unique name and an optional description that helps AI agents decide when to use it.

```python
from superset_core.mcp.decorators import tool

@tool(
    name="my-extension.get_summary",
    description="Get a summary of recent query activity",
    tags=["analytics", "queries"],
)
def get_summary() -> dict:
    """Returns a summary of recent query activity."""
    return {"status": "success", "result": {"queries_today": 42}}
```

See [MCP Integration](./mcp.md) for implementation details.

### MCP Prompts

Extensions can register MCP prompts that provide interactive guidance and context to AI agents. Prompts help agents understand domain-specific workflows, best practices, or troubleshooting steps for your extension's use cases.

```python
from superset_core.mcp.decorators import prompt
from fastmcp import Context

@prompt(
    "my-extension.analysis_guide",
    title="Analysis Guide",
    description="Step-by-step guidance for data analysis workflows",
)
async def analysis_guide(ctx: Context) -> str:
    """Provides guidance for data analysis workflows."""
    return """
    # Data Analysis Guide

    Follow these steps for effective analysis:

    1. **Explore your data** - Review available datasets and schema
    2. **Build your query** - Use SQL Lab to craft and test queries
    3. **Visualize results** - Choose the right chart type for your data

    What would you like to analyze today?
    """
```

See [MCP Integration](./mcp.md) for implementation details.

### Semantic Layers

Extensions can register custom semantic layer implementations that allow Superset to connect to external data modeling frameworks. Each semantic layer defines how to authenticate, discover semantic views (tables/metrics/dimensions), and execute queries against the external system.

```python
from superset_core.semantic_layers.decorators import semantic_layer
from superset_core.semantic_layers.layer import SemanticLayer

from my_extension.config import MyConfig
from my_extension.view import MySemanticView


@semantic_layer(
    id="my_platform",
    name="My Data Platform",
    description="Connect to My Data Platform's semantic layer",
)
class MySemanticLayer(SemanticLayer[MyConfig, MySemanticView]):
    configuration_class = MyConfig
    ...
```

See [Semantic Layers Extension Point](./extension-points/semantic-layers.md) for implementation details.

### Authentication: second factor

Extensions can add a second sign-in factor, such as an authenticator app (TOTP) or an emailed one-time code. After the user's password, OAuth, LDAP, SAML or REMOTE_USER sign-in succeeds, Superset asks every registered factor what it requires of the user. If one answers `VERIFY`, the user is not signed in yet: the browser goes to `/login/second-factor/`, and the sign-in completes only when the factor accepts a code.

```python
from superset_core.authentication import (
    FactorPrompt,
    FactorRequirement,
    SecondFactor,
)
from superset_core.authentication.decorators import second_factor


@second_factor(id="totp", name="Authenticator app")
class TotpFactor(SecondFactor):
    enroll_page = "/extensions/pages/totp-settings"

    def requirement(self, user_id: int) -> FactorRequirement:
        return FactorRequirement.VERIFY if is_enrolled(user_id) else FactorRequirement.ENROLL

    def prompt(self, user_id: int) -> FactorPrompt:
        return FactorPrompt(label="Enter the 6-digit code from your app")

    def begin(self, user_id: int) -> None:
        pass  # an emailed code would be sent here, with can_resend=True

    def verify(self, user_id: int, code: str) -> bool:
        return check_code(user_id, code)
```

The contract:

- Superset creates one instance per class and calls every method as the pending user (`g.user`), inside the extension's context, so user-scoped storage works. The user is not signed in during these calls.
- `requirement` returns `NONE`, `VERIFY` or `ENROLL` (or their string values). `ENROLL` alone does not hold the sign-in, and any other value refuses it.
- `begin` runs when the sign-in becomes pending, and again on "send a new code" if the prompt sets `can_resend`. Superset allows three resends per pending sign-in, 30 seconds apart, and sends at most ten codes per user in 15 minutes, counting the first code of each sign-in.
- `verify` returns whether the code is valid. Superset allows five attempts per pending sign-in, expires it after five minutes, and voids its unused attempts once a code passes. Ten invalid codes in 15 minutes, across sign-ins, lock the user's sign-in until the current 15-minute window ends, and thirty in a UTC day lock it until that day ends (00:00 UTC); the lock is written to the audit log as `UserSecondFactorLocked`. Replay protection of the code itself is the provider's job; `claim_once`, below, does the atomic part.
- If any method raises, the sign-in is refused.
- `enroll_page` is the path where a signed-in user enrolls. When a member of an enforced role answers `ENROLL`, the refusal message names it.

A code the provider checks outside sign-in, such as before disabling the factor, can count against the same per-user limit and lock:

```python
from superset_core.authentication.limits import check_failure_limit

passed = check_failure_limit(g.user.id, lambda: disable_factor(code))
if passed is None:
    ...  # locked: too many invalid codes
elif not passed:
    ...  # invalid code, counted
```

The failure is counted before the check runs and given back only when the check returns `True`; anything else, or an exception, stays counted and is written to the audit log as `UserSecondFactorFailed`. Treat any result other than `True` as a refusal. Counting commits the current database transaction, so call it before staging other writes; what a failed check staged is rolled back. Import it from `superset_core.authentication.limits`, where Superset installs it at startup.

To accept a code only once, claim it after it checks out:

```python
from superset_core.authentication.limits import claim_once

def verify(self, user_id: int, code: str) -> bool:
    step = matching_time_step(user_id, code)
    return step is not None and claim_once(user_id, f"step:{step}", ttl_seconds=90)
```

The first `claim_once` for a key returns `True`; every later one, from any process, returns `False` until `ttl_seconds` pass, so two requests with the same code cannot both succeed. Use a TTL at least as long as the code stays valid. Keys are scoped to the calling extension, so call it inside the extension's context, as provider methods are. Like `check_failure_limit`, it commits the current database transaction, and it lives in the same module.

Storage: the generic extension storage REST API lets a signed-in user read and change their own user-scoped keys.

Which sign-in paths are covered:

| Path | Second factor |
|---|---|
| Browser sign-in (database, LDAP, OAuth, SAML, REMOTE_USER) | Required |
| JWT `POST /api/v1/security/login` | Required: answered with `401` and `second_factor_required: true`, with no tokens |
| API keys | Not asked: a key is created inside a verified session |
| Guest tokens (embedded dashboards) | Not asked |
| MCP service | Not asked: the identity provider owns MFA |
| Reports, alerts and other machine logins | Not asked |

Operator notes:

- Upgrade every Superset process before installing a factor extension. A process without the second-factor hooks signs users in without asking for the factor.
- If a factor's extension fails to load, its users sign in without it; Superset logs a warning at startup when any extension fails. Listing their roles in `AUTH_SECOND_FACTOR_REQUIRED_ROLES` makes those sign-ins fail instead.
- The factor is asked at sign-in only. Browser sessions and JWT refresh tokens issued before a factor was installed or enrolled stay valid until they expire, and `POST /api/v1/security/refresh` keeps issuing access tokens without the factor. Shorten Flask's `PERMANENT_SESSION_LIFETIME` and Flask-JWT-Extended's `JWT_REFRESH_TOKEN_EXPIRES` if every user has to pass the factor sooner.
- The audit log records a held sign-in as `UserPrimaryAuthSucceeded`, and `UserLoggedIn` once the factor passes. The user's login count and last login time are updated by Flask-AppBuilder at the primary sign-in, before the factor, and are left that way.
- List the roles that must use a second factor in `AUTH_SECOND_FACTOR_REQUIRED_ROLES`. A member of a listed role is refused sign-in when no installed factor can verify them, so a missing or broken extension cannot silently drop the factor. A member who has not enrolled yet is refused too, with a message naming the factor's `enroll_page`: extension pages load only for a signed-in user, so there is no enrollment-only sign-in. List a role once its members have enrolled. For a later member, an administrator has to let them sign in once by taking their role off the list; they then enroll themselves, so verify who they are first.
- Give service accounts API keys, or a role that is not listed.
- Factors that keep secrets in encrypted extension storage rely on the encrypted-field engine. Prefer `SQLALCHEMY_ENCRYPTED_FIELD_ENGINE = "aes-gcm"`, which authenticates the ciphertext.

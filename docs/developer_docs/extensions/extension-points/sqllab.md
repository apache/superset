---
title: SQL Lab
sidebar_position: 1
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

# SQL Lab Extension Points

SQL Lab provides 9 extension points where extensions can contribute custom UI components. Each area serves a specific purpose and supports different types of customizations. These areas will evolve over time as new features are added to SQL Lab.

## Layout Overview

```
┌──────────┬─────────────────────────────────────────┬─────────────┐
│          │                                         │             │
│          │                                         │             │
│          │                Editor                   │             │
│          │                                         │             │
│   Left   │                                         │    Right    │
│  Sidebar ├─────────────────────────────────────────┤   Sidebar   │
│          │                                         │             │
│          │                Panels                   │             │
│          │                                         │             │
│          │                                         │             │
│          │                                         │             │
├──────────┴─────────────────────────────────────────┴─────────────┤
│                           Status Bar                             │
└──────────────────────────────────────────────────────────────────┘
```

| Extension Point   | ID                    | Views | Menus | Description                                    |
| ----------------- | --------------------- | ----- | ----- | ---------------------------------------------- |
| **Left Sidebar**  | `sqllab.leftSidebar`  | ✓\*\* | ✓     | Rail panels via view containers + explorer menu actions |
| **Editor**        | `sqllab.editor`       | ✓\*   | ✓     | Custom editors + toolbar actions               |
| **Right Sidebar** | `sqllab.rightSidebar` | ✓     | —     | Custom panels (AI assistants, query analysis)  |
| **Panels**        | `sqllab.panels`       | ✓     | ✓     | Custom tabs + toolbar actions (data profiling) |
| **North Pane**    | `sqllab.northPane`    | ✓     | —     | Full-pane view that replaces Editor and Panels in a tab opened with it |
| **New Tab**       | `sqllab.newTab`       | —     | ✓     | Tab types offered by the "+" new-tab button   |
| **Status Bar**    | `sqllab.statusBar`    | ✓     | —     | Views in a bar along the bottom of SQL Lab, shown only when an extension contributes one |
| **Results**       | `sqllab.results`      | —     | ✓     | Toolbar actions on the query results, next to the built-in buttons |
| **Query History** | `sqllab.queryHistory` | —     | ✓     | Toolbar actions on the Query History panel     |

\*Editor views are contributed via [Editor Contributions](./editors.md), not standard view contributions.

\*\*Left Sidebar panels are contributed through a view container, not by registering a view at `sqllab.leftSidebar` directly. See [Adding a Left Sidebar Panel](#adding-a-left-sidebar-panel).

**North Pane** and **New Tab** work as a pair. Once any extension contributes a `primary` menu item at `sqllab.newTab`, the "+" button opens a dropdown listing the built-in SQL Editor plus each contributed command, labeled with the command's title and icon. The command's handler calls `sqlLab.createTab({ northPaneViewId })` with the ID of a view registered at `sqllab.northPane`, and that tab renders the view in place of the editor and panels. A tab created without `northPaneViewId` keeps the default layout. See [Adding a Custom Tab Type](#adding-a-custom-tab-type).

## Customization Types

### Views

Extensions can add custom views (React components) to **Right Sidebar**, **Panels**, **North Pane**, and **Status Bar**, and, through a view container, to **Left Sidebar**. Right Sidebar and Panels views appear as new panels or tabs in their areas; a North Pane view only appears in a tab created with its ID.

### Menus

Extensions can add toolbar actions to **Left Sidebar**, **Editor**, **Panels**, **Results**, and **Query History**, and tab types to **New Tab**. Menu contributions support:

```
┌───────────────────────────────────────────────────────────────┐
│  [Button] [Button]   [•••]                                    │
├───────────────────────────────────────────────────────────────┤
│                          Area Content                         │
└───────────────────────────────────────────────────────────────┘
```

| Action Type           | Location         | Use Case                                              |
| --------------------- | ---------------- | ----------------------------------------------------- |
| **Primary Actions**   | Toolbar buttons  | Frequently used actions (e.g., run, refresh, add new) |
| **Secondary Actions** | 3-dot menu (•••) | Less common actions (e.g., export, settings)          |

### Custom Editors

Extensions can replace the default SQL editor with custom implementations (Monaco, CodeMirror, etc.). See [Editor Contributions](./editors.md) for details.

## Examples

### Adding a Panel

This example adds a "Data Profiler" panel to SQL Lab:

```typescript
import React from 'react';
import { views } from '@apache-superset/core';
import DataProfilerPanel from './DataProfilerPanel';

views.registerView(
  { id: 'my-extension.data-profiler', name: 'Data Profiler' },
  'sqllab.panels',
  () => <DataProfilerPanel />,
);
```

### Adding a Left Sidebar Panel

The left sidebar is a rail of icons, one per **view container**, next to the built-in Explorer. A container is the rail slot (icon, name, order). The panel content is a view registered at the container's `id`. Registering a view straight at `sqllab.leftSidebar` is rejected with a warning, the same as any location the host cannot render.

```typescript
import { views } from '@apache-superset/core';
import LineagePanel from './LineagePanel';

const CONTAINER_ID = 'my-extension.lineage';

// The icon is the extension's own component. `@superset-ui/core` is not shared
// with extensions, so importing its icons would bundle a second copy that
// has no theme context.
const LineageIcon = () => <span role="img" aria-label="Lineage">🔗</span>;

views.registerViewContainer('sqllab.leftSidebar', {
  id: CONTAINER_ID,
  name: 'Lineage',
  icon: LineageIcon,
  order: 50,
});

views.registerView(
  { id: CONTAINER_ID, name: 'Lineage' },
  CONTAINER_ID,
  () => <LineagePanel />,
);
```

Register the container before the view. Users can reorder or hide containers from the sidebar's Settings panel.

### Adding Actions to the Editor

This example adds primary, secondary, and context actions to the editor:

```typescript
import { commands, menus, sqlLab } from '@apache-superset/core';

commands.registerCommand(
  {
    id: 'my-extension.format',
    title: 'Format Query',
    icon: 'FormatPainterOutlined',
  },
  async () => {
    const tab = sqlLab.getCurrentTab();
    if (tab) {
      const editor = await tab.getEditor();
      // Format the SQL query
    }
  },
);

commands.registerCommand(
  { id: 'my-extension.explain', title: 'Explain Query' },
  async () => {
    const tab = sqlLab.getCurrentTab();
    if (tab) {
      const editor = await tab.getEditor();
      // Show query explanation
    }
  },
);

commands.registerCommand(
  { id: 'my-extension.copy-as-cte', title: 'Copy as CTE' },
  async () => {
    const tab = sqlLab.getCurrentTab();
    if (tab) {
      const editor = await tab.getEditor();
      // Copy selected text as CTE
    }
  },
);

menus.registerMenuItem(
  { view: 'builtin.editor', command: 'my-extension.format' },
  'sqllab.editor',
  'primary',
);
menus.registerMenuItem(
  { view: 'builtin.editor', command: 'my-extension.explain' },
  'sqllab.editor',
  'secondary',
);
menus.registerMenuItem(
  { view: 'builtin.editor', command: 'my-extension.copy-as-cte' },
  'sqllab.editor',
  'context',
);
```

### Adding a Custom Tab Type

This example adds a "Notebook" entry to the "+" new-tab dropdown. Choosing it opens a tab that shows the extension's view instead of the SQL editor:

```typescript
import React from 'react';
import { commands, menus, sqlLab, views } from '@apache-superset/core';
import NotebookPane from './NotebookPane';

// The view that fills the tab
views.registerView(
  { id: 'my-extension.notebook', name: 'Notebook' },
  'sqllab.northPane',
  () => <NotebookPane />,
);

// The command that opens a tab with that view
commands.registerCommand(
  {
    id: 'my-extension.new-notebook',
    title: 'Notebook',
    icon: 'BookOutlined',
  },
  async () => {
    await sqlLab.createTab({
      title: 'Untitled Notebook',
      northPaneViewId: 'my-extension.notebook',
    });
  },
);

// The dropdown entry that runs the command
menus.registerMenuItem(
  { view: 'builtin.editor', command: 'my-extension.new-notebook' },
  'sqllab.newTab',
  'primary',
);
```

Like other SQL Lab views, the North Pane view renders with no props and reads whatever context it needs from the `sqlLab` namespace. The tab remembers its view across page reloads.

## Next Steps

- **[Contribution Types](../contribution-types.md)** - Learn about other contribution types (commands, menus)
- **[Development](../development.md)** - Set up your development environment
- **[Quick Start](../quick-start.md)** - Build a complete extension

---
title: Development
sidebar_position: 6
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

# Development

This guide covers everything you need to know about developing extensions for Superset, from project structure to development workflow.

## Project Structure

The [apache-superset-extensions-cli](https://github.com/apache/superset/tree/master/superset-extensions-cli) package provides a command-line interface (CLI) that streamlines the extension development workflow. It offers the following commands:

```
superset-extensions init: Generates the initial folder structure and scaffolds a new extension project.

superset-extensions build: Builds extension assets.

superset-extensions bundle: Packages the extension into a .supx file.

superset-extensions dev: Automatically rebuilds the extension as files change.

superset-extensions validate: Validates the extension structure and metadata consistency.

superset-extensions update: Updates derived and generated files in the extension project.
  Use --version [<version>] to update the version (prompts if no value given).
  Use --license [<license>] to update the license (prompts if no value given).
```

When creating a new extension with `superset-extensions init`, the CLI generates a standardized folder structure:

```
dataset-references/
├── extension.json
├── frontend/
│   ├── src/
│   ├── webpack.config.js
│   ├── tsconfig.json
│   └── package.json
├── backend/
│   ├── src/
│   │    └── my_org/
│   │         └── dataset_references/
│   │              ├── api.py
│   │              └── entrypoint.py
│   ├── pyproject.toml
│   └── requirements.txt
├── dist/
│   ├── manifest.json
│   ├── frontend
│   │    └── dist/
│   │         ├── remoteEntry.d7a9225d042e4ccb6354.js
│   │         └── 900.038b20cdff6d49cfa8d9.js
│   └── backend
│        └── my_org/
│             └── dataset_references/
│                  ├── api.py
│                  └── entrypoint.py
├── my-org.dataset-references-1.0.0.supx
└── README.md
```

**Note**: With publisher `my-org` and name `dataset-references`, the technical names are:

- Directory name: `dataset-references` (kebab-case)
- Backend Python namespace: `my_org.dataset_references`
- Backend distribution package: `my_org-dataset_references`
- Frontend package name: `@my-org/dataset-references` (scoped)
- Module Federation name: `myOrg_datasetReferences` (camelCase)

The `extension.json` file serves as the declared metadata for the extension, containing the extension's name, version, author, description, and a list of capabilities. This file is essential for the host application to understand how to load and manage the extension.

The `frontend` directory contains the source code for the frontend components of the extension, including React components, styles, and assets. The `webpack.config.js` file is used to configure Webpack for building the frontend code, while the `tsconfig.json` file defines the TypeScript configuration for the project. The `package.json` file specifies the dependencies and scripts for building and testing the frontend code.

The `backend` directory contains the source code for the backend components of the extension, including Python modules, tests, and configuration files. The `pyproject.toml` file is used to define the Python package and its dependencies, while the `requirements.txt` file lists the required Python packages for the extension. The `src` folder contains the functional backend source files, `tests` directory contains unit tests for the backend code, ensuring that the extension behaves as expected and meets the defined requirements.

The `dist` directory is built when running the `build` or `dev` command, and contains the files that will be included in the bundle. The `manifest.json` file contains critical metadata about the extension, including the majority of the contents of the `extension.json` file, but also other build-time information, like the name of the built Webpack Module Federation remote entry file. The files in the `dist` directory will be zipped into the final `.supx` file. Although this file is technically a zip archive, the `.supx` extension makes it clear that it is a Superset extension package and follows a specific file layout. This packaged file can be distributed and installed in Superset instances.

The `README.md` file provides documentation and instructions for using the extension, including how to install, configure, and use its functionality.

## Extension Metadata

The `extension.json` file contains the metadata necessary for the host application to identify and load the extension. Extensions follow a **convention-over-configuration** approach where entry points and build configuration are determined by standardized file locations rather than explicit declarations.

```json
{
  "publisher": "my-org",
  "name": "dataset-references",
  "displayName": "Dataset References",
  "version": "1.0.0",
  "license": "Apache-2.0",
  "permissions": []
}
```

### Convention-Based Entry Points

Extensions use standardized entry point locations:

- **Backend**: `backend/src/{publisher}/{name}/entrypoint.py`
- **Frontend**: `frontend/src/index.tsx`

### Build Configuration

Backend build configuration is specified in `backend/pyproject.toml`:

```toml
[project]
name = "my_org-dataset_references"
version = "1.0.0"
license = "Apache-2.0"

[tool.apache_superset_extensions.build]
# Files to include in the extension build/bundle
include = [
    "src/my_org/dataset_references/**/*.py",
]
exclude = []
```

The `include` patterns specify which files to bundle, while `exclude` patterns can filter out unwanted files (e.g., test files, cache directories).

## Interacting with the Host

Extensions interact with Superset through well-defined, versioned APIs provided by the `@apache-superset/core` (frontend) and `apache-superset-core` (backend) packages. These APIs are designed to be stable, discoverable, and consistent for both built-in and external extensions.

**Note**: The `superset_core.api` module provides abstract classes that are replaced with concrete implementations via dependency injection when Superset initializes. This allows extensions to use the same interfaces as the host application.

### Frontend APIs

The frontend extension APIs (via `@apache-superset/core`) are organized into logical namespaces such as `authentication`, `commands`, `extensions`, `sqlLab`, and others. Each namespace groups related functionality, making it easy for extension authors to discover and use the APIs relevant to their needs. For example, the `sqlLab` namespace provides events and methods specific to SQL Lab, allowing extensions to react to user actions and interact with the SQL Lab environment:

```typescript
export const getCurrentTab: () => Tab | undefined;

export const getDatabases: () => Database[];

export const getTabs: () => Tab[];

export const onDidChangeActivePanel: Event<Panel>;

export const onDidChangeTabTitle: Event<string>;

export const onDidQueryRun: Event<QueryContext>;

export const onDidQueryStop: Event<QueryContext>;
```

The following code demonstrates more examples of the existing frontend APIs:

```typescript
import React from 'react';
import { views, commands, sqlLab, authentication, theme, Button } from '@apache-superset/core';
import MyPanel from './MyPanel';

// Register a new panel (view) in SQL Lab and use shared UI components in your extension's React code
views.registerView(
  { id: 'my-extension.panel', name: 'My Panel' },
  'sqllab.panels',
  () => <MyPanel><Button /></MyPanel>,
);

// Register a custom command
commands.registerCommand(
  {
    id: 'my-extension.copy-query',
    title: 'Copy Query',
    description: 'Copy the current query to clipboard',
  },
  () => {
    // Command logic here
  },
);

// Listen for query run events in SQL Lab
sqlLab.onDidQueryRun(queryContext => {
  console.log('Query started on database:', queryContext.tab.databaseId);
});

// Access a CSRF token for secure API requests
authentication.getCSRFToken().then(token => {
  // Use token as needed
});

// Read the categorical color schemes registered in Superset
const schemes = theme.getCategoricalSchemes(); // [{ id, label, colors, isDefault, ... }]
const colors = theme.getSchemeColors('supersetColors'); // string[] | null
```

The `theme` namespace gives read-only access to Superset's registered categorical color schemes:

- `getCategoricalSchemeNames()` returns the scheme names, sorted alphabetically.
- `getCategoricalSchemes()` returns each scheme's `id`, `label`, `colors`, `description`, `group` and `isDefault`, where `isDefault` marks the scheme Superset applies when a chart selects none.
- `getSchemeColors(name)` returns the colors of one scheme, or `null` if no scheme has that name.

These calls return copies, so changing the results does not change Superset's palettes. Extensions cannot register their own schemes through this API, and sequential schemes are not exposed yet.

### Backend APIs

Backend APIs (via `apache-superset-core`) follow a similar pattern, providing access to Superset's models, sessions, and query capabilities. Extensions can register REST API endpoints, access the metadata database, and interact with Superset's core functionality.

Extension endpoints are registered under a dedicated `/extensions` namespace to avoid conflicting with built-in endpoints and also because they don't share the same version constraints. By grouping all extension endpoints under `/extensions`, Superset establishes a clear boundary between core and extension functionality, making it easier to manage, document, and secure both types of APIs.

```python
from superset_core.common.models import Database, get_session
from superset_core.common.daos import DatabaseDAO
from superset_core.rest_api.api import RestApi
from superset_core.rest_api.decorators import api
from flask_appbuilder.api import expose, protect


@api(
    id="dataset_references_api",
    name="Dataset References API",
    description="API for managing dataset references",
)
class DatasetReferencesAPI(RestApi):
    @expose("/datasets", methods=("GET",))
    @protect()
    def get_datasets(self) -> Response:
        """Get all accessible datasets."""
        # Fetch Superset entities via the DAO to apply base filters that filter out entities
        # that the user doesn't have access to
        databases = DatabaseDAO.find_all()

        # ..or apply simple filters on top of base filters
        databases = DatabaseDAO.filter_by(uuid=database.uuid)
        if not databases:
            raise Exception("Database not found")

        return self.response(200, result={"databases": databases})

    @expose("/search", methods=("GET",))
    @protect()
    def search_databases(self) -> Response:
        """Search databases with complex queries."""
        # Perform complex queries using SQLAlchemy Query, also filtering out
        # inaccessible entities
        session = get_session()
        databases_query = session.query(Database).filter(
            Database.database_name.ilike("%abc%")
        )
        databases = DatabaseDAO.query(databases_query)

        return self.response(200, result={"databases": databases})
```

#### Python SQL query results

Extensions using `Database.execute_async()` receive SELECT results as pandas
DataFrames from `handle.get_result()`, including empty results with column names.
DML statements have `data=None`. Both `RESULTS_BACKEND_USE_MSGPACK` settings use
Arrow IPC for statement data (Base64-encoded inside the JSON transport), so scalar
columns follow the synchronous Arrow conversion. Nested lists and dictionaries
retain JSON scalar types (including arbitrary-sized integers), `datetime`
(naive or with `datetime.timezone` fixed offsets, including microseconds),
`date`, `time`, `timedelta`, `UUID`, `Decimal`, and `bytes` values in both transports. These values match
synchronous execution rather than Arrow's
string representation. Other nested types (for example, sets or tuples) use the
Arrow string representation for the entire affected column, not Python objects.
This fallback also applies to scalar subclasses (including numpy scalars and `pandas.Timestamp`) and
datetimes/times with other timezone implementations (for example, pytz or
`zoneinfo.ZoneInfo`). A debug log records each column that uses this fallback.
An unreadable sidecar or unknown type tag also falls back to Arrow strings for
that column, without discarding other columns or statements.

For these async results, `SQLLAB_PAYLOAD_MAX_MB` counts the uncompressed payload
with raw Arrow IPC bytes instead of their Base64 representation. Nested-value
sidecars count at their raw size, discounting at most the size of the matching
Arrow column, so each nested column counts once, at the larger of its two
copies. Envelope and sidecar metadata also count. Both copies are retained in
storage so a reader can fall back to Arrow strings for unknown tags, which lets
the uncompressed payload reach about twice the counted size (more in JSON mode,
which Base64-encodes it). MessagePack stores sidecars as raw bytes; JSON uses
Base64. Stored payloads are compressed.

Legacy JSON-record results remain readable, but types
already converted to strings or floats cannot be recovered; rerun those queries
for typed results. Cached SQL results are rebuilt as DataFrames. Legacy entries
without column metadata infer column names from the record keys and preserve
nullable integer values without converting them to floats. An unreadable
cache entry is treated as a cache miss. These
Python result handles are separate from the SQL Lab results API's JSON format.

### Automatic Context Detection

The [`@api`](https://github.com/apache/superset/blob/master/superset-core/src/superset_core/rest_api/decorators.py) decorator automatically detects whether it's being used in host or extension code:

- **Extension APIs**: Registered under `/extensions/{publisher}/{name}/` with IDs prefixed as `extensions.{publisher}.{name}.{id}`
- **Host APIs**: Registered under `/api/v1/` with original IDs

In the future, we plan to expand the backend APIs to support configuring security models, database engines, SQL Alchemy dialects, etc.

## Development Mode

Development mode accelerates extension development by letting developers see changes in Superset quickly, without the need for repeated packaging and uploading. To enable development mode, set the `LOCAL_EXTENSIONS` configuration in your `superset_config.py`:

```python
LOCAL_EXTENSIONS = [
    "/path/to/your/extension1",
    "/path/to/your/extension2",
]
```

This instructs Superset to load and serve extensions directly from disk, so you can iterate quickly. Running `superset-extensions dev` watches for file changes and rebuilds assets automatically, while the Webpack development server (started separately with `npm run start`) serves updated files as soon as they're modified. This enables immediate feedback for React components, styles, and other frontend code. Changes to backend files are also detected automatically and immediately synced, ensuring that both frontend and backend updates are reflected in your development environment.

Example output when running in development mode:

```
superset-extensions dev

⚙️  Building frontend assets…
✅ Frontend rebuilt
✅ Backend files synced
✅ Manifest updated
👀 Watching for changes in: /dataset_references/frontend, /dataset_references/backend
```

## Contributing Extension-Compatible Components

A component is available to extensions when `@apache-superset/core/components` exports it. The [Extension Components](./components/index.mdx) page lists them and describes how to publish one.

### Requirements

1. **Location**: The component must be in `superset-frontend/packages/superset-core/src/components/`
2. **Exported**: The component must be exported by name from `superset-frontend/packages/superset-core/src/components/index.ts`. Everything that file exports is extension API.
3. **Story**: The component must have a Storybook story. A component that moved from `@superset-ui/core` keeps its story there, where Storybook loads stories from; a new one keeps its story beside it, titled under `Extension Components/`.

### Creating a Story for Your Component

Create a story file with an `Interactive` export that defines args and argTypes:

```typescript
// MyComponent.stories.tsx
import { MyComponent } from '.';

export default {
  title: 'Extension Components/MyComponent',
  component: MyComponent,
  parameters: {
    docs: {
      description: {
        component: 'A brief description of what this component does.',
      },
    },
  },
};

// Define an interactive story with args
export const InteractiveMyComponent = (args) => <MyComponent {...args} />;

InteractiveMyComponent.args = {
  variant: 'primary',
  disabled: false,
};

InteractiveMyComponent.argTypes = {
  variant: {
    control: { type: 'select' },
    options: ['primary', 'secondary', 'danger'],
  },
  disabled: {
    control: { type: 'boolean' },
  },
};
```

### How Documentation is Generated

When the docs site is built (`yarn start` or `yarn build` in the `docs/` directory):

1. The `generate-superset-components` script scans the stories in `superset-ui-core` and `superset-core`
2. For each story, it generates an MDX page with:
   - Component description
   - **Live interactive example** with controls extracted from `argTypes`
   - **Editable code playground** for experimentation
   - Props table from story `args`
   - Usage code snippet
   - Links to source files
3. Pages appear under **UI Components**. A component that `@apache-superset/core/components` exports is tagged **Extension Compatible**, and its page shows that import

### Best Practices

- **Use descriptive titles**: The title path determines the component's location in docs (e.g., `Extension Components/Alert`)
- **Define argTypes**: These become interactive controls in the documentation
- **Provide default args**: These populate the initial state of the live example
- **Write clear descriptions**: Help extension developers understand when to use each component

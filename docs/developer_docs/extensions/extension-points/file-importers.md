---
title: File Upload Formats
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

# File Upload Formats

The database upload API exposes a catalog of available formats through
`GET /api/v1/database/upload_formats/`. The endpoint requires `can_upload` on
`Database`, the same permission used for file metadata inspection and uploads.

```json
{
  "result": [
    {"id": "csv", "name": "CSV", "extensions": ["csv", "tsv", "txt"]},
    {"id": "excel", "name": "Excel", "extensions": ["xls", "xlsx"]},
    {"id": "columnar", "name": "Columnar", "extensions": ["parquet", "zip"]}
  ]
}
```

Use `id` as the `type` field in the existing multipart requests to
`POST /api/v1/database/upload_metadata/` and
`POST /api/v1/database/{database_id}/upload/`.
The catalog and both endpoints resolve formats through the same backend registry.
Built-in parsing options and successful upload responses stay the same.

`extensions` contains lowercase suffixes without leading dots, sorted and filtered
by the intersection of the format's configuration (`CSV_EXTENSIONS`,
`EXCEL_EXTENSIONS`, or `COLUMNAR_EXTENSIONS`) and `ALLOWED_EXTENSIONS`.
A format with no allowed suffixes remains in the catalog with `extensions: []`;
clients should not offer it for file selection. Both metadata and upload
requests enforce the same suffix policy. The catalog does not grant access to a destination database or
schema; existing destination upload checks still apply.

## Adding an importer

Decorate an `ExtensionFileImporter` subclass with `@file_importer` and define
or import that class in the extension's backend entrypoint:

```python
from superset_core.file_importers import ExtensionFileImporter
from superset_core.file_importers.decorators import file_importer

@file_importer(id="sqlite", name="SQLite", extensions={"sqlite", "sqlite3"})
class SQLiteImporter(ExtensionFileImporter):
    # Implement list_sources() and read_source().
    ...
```

Enable `ENABLE_EXTENSIONS` and load the bundle using the
[extension deployment configuration](../deployment.md). Restart Superset to
load the importer. Built-in formats are available independently of the feature
flag.

Use a stable importer ID unique within the extension. Superset builds the
catalog ID as `extensions.<publisher>.<extension-name>.<importer-id>`.
Declare suffixes without leading dots.
An operator must add the extension's suffixes to `ALLOWED_EXTENSIONS` while
retaining any built-in suffixes they want to allow.

- `list_sources(file)` returns a list of objects with an `id` and `name`.
  IDs can be strings or integers, and their string forms must be nonempty and
  unique within each file. The API returns IDs as strings, including `"0"` for
  an integer ID of zero. For a single-source format, return one source.
- `read_source(file, source_id)` returns one pandas DataFrame. Superset
  validates the selection, rewinds the stream, and passes the original ID
  with its original type. Both methods borrow the stream and must leave it open. Keep
  request data local to each call because the importer is shared. Raise
  `FileImportError` for unreadable content.

Send the importer’s catalog ID as `type` in the metadata request. Its response
contains `result.sources`, for example
`[{"id": "orders", "name": "Orders"}]`. Send the file again to the upload
endpoint with one of those IDs as `source_id`, along with the destination
`table_name`. Superset writes the DataFrame and registers the dataset using
the shared upload pipeline.

When the format has an allowed suffix and a destination supports uploads,
users with upload permission can choose the format under **+ → Data** or
**Upload file to database** on the Databases page. Select a file, then pick
one **Source** before uploading. The file's source and the destination table
name are separate choices.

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

The database upload API exposes a catalog of built-in formats through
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
Existing parsing options and upload responses are unchanged.

`extensions` contains lowercase suffixes without leading dots, sorted and filtered
by the intersection of the format's configuration (`CSV_EXTENSIONS`,
`EXCEL_EXTENSIONS`, or `COLUMNAR_EXTENSIONS`) and `ALLOWED_EXTENSIONS`.
A format with no allowed suffixes remains in the catalog with `extensions: []`;
clients should not offer it for file selection. Configuration is evaluated for
each request. The catalog does not grant access to a destination database or
schema; existing destination upload checks still apply.

The built-in formats are available independently of `ENABLE_EXTENSIONS`.
This catalog does not introduce a public extension registration API or change
the upload interface's menus. External importer registration is separate work.

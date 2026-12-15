---
title: Window
sidebar_position: 12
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

# Window

Extensions can show messages in Superset's toast area with the `window` API, modelled on VS Code's [`window`](https://code.visualstudio.com/api/references/vscode-api#window) namespace.

```typescript
import { window } from '@apache-superset/core';

window.showSuccessMessage('Exported to Google Sheets', {
  link: { href: 'https://docs.google.com/spreadsheets/d/abc', label: 'Open' },
});
```

Importing `window` shadows the browser's global `window` in that module. Alias it (`import { window as supersetWindow } from '@apache-superset/core'`) if the module also uses the global.

## Functions

| Function | Description |
| --- | --- |
| `showInformationMessage(text, options?)` | Shows an informational message |
| `showSuccessMessage(text, options?)` | Shows a success message |
| `showWarningMessage(text, options?)` | Shows a warning message |
| `showErrorMessage(text, options?)` | Shows an error message |
| `hideMessage(id)` | Closes a message |

Each `show*Message` function returns the ID of the message, which you can pass to `hideMessage`.

## Options

```typescript
interface MessageOptions {
  link?: { href: string; label: string };
  duration?: number;
}
```

- `text` is always rendered as plain text, never as HTML.
- `link` adds a button with the given `label`. Clicking it opens `href` in a new tab with `noopener` and `noreferrer`. The URL goes through Superset's navigation guard: absolute URLs must use `http(s)`, `ftp:`, `mailto:` or `tel:`, other values are treated as paths within Superset, and URLs the guard rejects (for example ones with embedded credentials) are logged instead of opened.
- `duration` is the time in milliseconds before the message closes. The default is 8000. `0` keeps the message until the user closes it.
- A message with a `link` never closes on its own, so that keyboard and assistive-technology users are not raced. `duration` is ignored when `link` is set.

## Example

Show a message while an export runs, then replace it with the result:

```typescript
import { window } from '@apache-superset/core';

const id = window.showInformationMessage('Sending to Google Sheets…', {
  duration: 0,
});
try {
  const url = await sendToSheets();
  window.hideMessage(id);
  window.showSuccessMessage('Sent to Google Sheets', {
    link: { href: url, label: 'Open' },
  });
} catch {
  window.hideMessage(id);
  window.showErrorMessage('Sending to Google Sheets failed');
}
```

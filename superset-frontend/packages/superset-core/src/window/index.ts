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
 * @fileoverview Window API for Superset extensions, modelled on VS Code's `window` namespace.
 *
 * Extensions use these functions to show transient messages in Superset's
 * toast area.
 *
 * @example
 * ```typescript
 * import { window } from '@apache-superset/core';
 *
 * window.showSuccessMessage('Exported to Google Sheets', {
 *   link: { href: 'https://docs.google.com/spreadsheets/d/abc', label: 'Open' },
 * });
 * ```
 */

/**
 * Optional settings for a message.
 */
export interface MessageOptions {
  /** A link shown on the message; it opens in a new tab after Superset's navigation guard; absolute URLs must use `http(s)`, `ftp:`, `mailto:` or `tel:`, and rejected URLs are logged instead of opened. */
  link?: { href: string; label: string };
  /** Time in milliseconds before the message closes; `0` keeps it until closed. Defaults to 8000. Ignored when `link` is set; link messages stay until closed. */
  duration?: number;
}

/**
 * Shows an informational message.
 *
 * @param text The message, rendered as plain text.
 * @param options Optional link and duration.
 * @returns The ID of the message, for use with {@link hideMessage}.
 *
 * @example
 * ```typescript
 * window.showInformationMessage('Export started');
 * ```
 */
export declare function showInformationMessage(
  text: string,
  options?: MessageOptions,
): string;

/**
 * Shows a success message.
 *
 * @param text The message, rendered as plain text.
 * @param options Optional link and duration.
 * @returns The ID of the message, for use with {@link hideMessage}.
 *
 * @example
 * ```typescript
 * window.showSuccessMessage('Export complete');
 * ```
 */
export declare function showSuccessMessage(
  text: string,
  options?: MessageOptions,
): string;

/**
 * Shows a warning message.
 *
 * @param text The message, rendered as plain text.
 * @param options Optional link and duration.
 * @returns The ID of the message, for use with {@link hideMessage}.
 *
 * @example
 * ```typescript
 * window.showWarningMessage('Export truncated to 10,000 rows');
 * ```
 */
export declare function showWarningMessage(
  text: string,
  options?: MessageOptions,
): string;

/**
 * Shows an error message.
 *
 * @param text The message, rendered as plain text.
 * @param options Optional link and duration.
 * @returns The ID of the message, for use with {@link hideMessage}.
 *
 * @example
 * ```typescript
 * window.showErrorMessage('Export failed');
 * ```
 */
export declare function showErrorMessage(
  text: string,
  options?: MessageOptions,
): string;

/**
 * Closes a message.
 *
 * @param id The ID returned when the message was shown.
 *
 * @example
 * ```typescript
 * const id = window.showInformationMessage('Exporting...', { duration: 0 });
 * window.hideMessage(id);
 * ```
 */
export declare function hideMessage(id: string): void;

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
import { t } from '@apache-superset/core/translation';

/** CSS ID and classes an editor gives a chart, tab or filter for use in CSS. */
export interface CssHooks {
  cssId?: string;
  cssClass?: string;
}

const CSS_NAME = /^-?[_a-zA-Z][\w-]*$/;

const splitNames = (value: unknown): string[] =>
  typeof value === 'string' ? value.split(/\s+/).filter(Boolean) : [];

/**
 * DOM attributes for the stored hooks. Malformed names are dropped, because
 * imported dashboards and API writes don't pass through the editor's checks.
 */
export function getCssHookProps(hooks?: {
  cssId?: unknown;
  cssClass?: unknown;
}): { id?: string; className?: string } {
  const [id] = splitNames(hooks?.cssId);
  const className = splitNames(hooks?.cssClass)
    .filter(name => CSS_NAME.test(name))
    .join(' ');
  return {
    ...(id && CSS_NAME.test(id) ? { id } : {}),
    ...(className ? { className } : {}),
  };
}

/** The hooks as they are stored: trimmed, and absent when empty. */
export function normalizeCssHooks({ cssId, cssClass }: CssHooks): CssHooks {
  const id = (cssId ?? '').trim();
  const className = splitNames(cssClass).join(' ');
  return {
    ...(id ? { cssId: id } : {}),
    ...(className ? { cssClass: className } : {}),
  };
}

export function getCssIdError(
  value: string | undefined,
  usedIds: string[],
): string | undefined {
  const id = (value ?? '').trim();
  if (!id) {
    return undefined;
  }
  if (!CSS_NAME.test(id)) {
    return t(
      'Use letters, numbers, hyphens and underscores, not starting with a number.',
    );
  }
  return usedIds.includes(id)
    ? t('This ID is already used on this dashboard.')
    : undefined;
}

export function getCssClassError(
  value: string | undefined,
): string | undefined {
  return splitNames(value).every(name => CSS_NAME.test(name))
    ? undefined
    : t(
        'Separate class names with spaces. Use letters, numbers, hyphens and underscores, not starting with a number.',
      );
}

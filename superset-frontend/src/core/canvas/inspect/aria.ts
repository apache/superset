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
 * @fileoverview Roles, accessible names and states of elements, as assistive
 * technology reads them: a compact take on WAI-ARIA, HTML-AAM and the
 * accessible name computation, following the choices Playwright's aria
 * snapshots make, so an outline taken here reads like Playwright's snapshot
 * of the same element.
 */

const TEXT_INPUT_TYPES = new Set(['email', 'search', 'tel', 'text', 'url', '']);

const INPUT_ROLES: Record<string, string> = {
  button: 'button',
  checkbox: 'checkbox',
  image: 'button',
  number: 'spinbutton',
  radio: 'radio',
  range: 'slider',
  reset: 'button',
  submit: 'button',
};

// Headers and footers are page landmarks only outside these.
const SECTIONING = 'article, aside, main, nav, section';

const hasExplicitName = (element: Element) =>
  element.hasAttribute('aria-label') ||
  element.hasAttribute('aria-labelledby') ||
  element.hasAttribute('title');

function explicitRole(element: Element): string | null {
  const role = element.getAttribute('role')?.trim().toLowerCase();
  return role ? role.split(/\s+/)[0] : null;
}

function isFocusable(element: Element): boolean {
  return (
    element.hasAttribute('tabindex') && (element as HTMLElement).tabIndex >= 0
  );
}

function isPresentational(element: Element): boolean {
  const role = explicitRole(element);
  return (role === 'none' || role === 'presentation') && !isFocusable(element);
}

/** The role a table part has, unless its table is only for layout. */
const tablePart = (element: Element, role: string) => {
  const table = element.closest('table');
  return table && isPresentational(table) ? null : role;
};

const headerCellRole = (element: Element): string | null => {
  const scope = element.getAttribute('scope');
  if (scope === 'col' || scope === 'colgroup') return 'columnheader';
  if (scope === 'row' || scope === 'rowgroup') return 'rowheader';
  if (element.parentElement?.closest('thead')) return 'columnheader';
  const row = element.parentElement;
  const cells = row ? Array.from(row.children) : [];
  return cells.every(cell => cell.localName === 'th')
    ? 'columnheader'
    : 'rowheader';
};

const IMPLICIT_ROLES: Record<string, (element: Element) => string | null> = {
  a: element => (element.hasAttribute('href') ? 'link' : null),
  area: element => (element.hasAttribute('href') ? 'link' : null),
  article: () => 'article',
  aside: () => 'complementary',
  blockquote: () => 'blockquote',
  button: () => 'button',
  caption: () => 'caption',
  code: () => 'code',
  datalist: () => 'listbox',
  dd: () => 'definition',
  del: () => 'deletion',
  details: () => 'group',
  dfn: () => 'term',
  dialog: () => 'dialog',
  dt: () => 'term',
  em: () => 'emphasis',
  fieldset: () => 'group',
  figure: () => 'figure',
  footer: element =>
    element.parentElement?.closest(SECTIONING) ? null : 'contentinfo',
  form: element => (hasExplicitName(element) ? 'form' : null),
  h1: () => 'heading',
  h2: () => 'heading',
  h3: () => 'heading',
  h4: () => 'heading',
  h5: () => 'heading',
  h6: () => 'heading',
  header: element =>
    element.parentElement?.closest(SECTIONING) ? null : 'banner',
  hr: () => 'separator',
  iframe: () => 'iframe',
  img: element =>
    element.getAttribute('alt') === '' && !element.getAttribute('title')
      ? 'presentation'
      : 'img',
  input: element => {
    const input = element as HTMLInputElement;
    const type = input.type.toLowerCase();
    if (type === 'hidden') return null;
    if (type === 'file') return 'button';
    if (TEXT_INPUT_TYPES.has(type)) {
      if (input.list) return 'combobox';
      return type === 'search' ? 'searchbox' : 'textbox';
    }
    return INPUT_ROLES[type] ?? 'textbox';
  },
  ins: () => 'insertion',
  li: element => {
    const list = element.parentElement;
    return list && isPresentational(list) ? null : 'listitem';
  },
  main: () => 'main',
  mark: () => 'mark',
  math: () => 'math',
  menu: () => 'list',
  meter: () => 'meter',
  nav: () => 'navigation',
  ol: () => 'list',
  optgroup: () => 'group',
  option: () => 'option',
  output: () => 'status',
  p: () => 'paragraph',
  progress: () => 'progressbar',
  search: () => 'search',
  section: element => (hasExplicitName(element) ? 'region' : null),
  select: element => {
    const select = element as HTMLSelectElement;
    return select.multiple || select.size > 1 ? 'listbox' : 'combobox';
  },
  strong: () => 'strong',
  sub: () => 'subscript',
  sup: () => 'superscript',
  svg: () => 'img',
  table: () => 'table',
  tbody: element => tablePart(element, 'rowgroup'),
  td: element => {
    const role = element.closest('table')?.getAttribute('role');
    return tablePart(
      element,
      role === 'grid' || role === 'treegrid' ? 'gridcell' : 'cell',
    );
  },
  textarea: () => 'textbox',
  tfoot: element => tablePart(element, 'rowgroup'),
  th: element => tablePart(element, headerCellRole(element) ?? 'cell'),
  thead: element => tablePart(element, 'rowgroup'),
  time: () => 'time',
  tr: element => tablePart(element, 'row'),
  ul: () => 'list',
};

/**
 * The element's role, or null for one assistive technology passes over, such
 * as a plain `div`. `presentation` stands for both `none` and `presentation`.
 */
export function roleOf(element: Element): string | null {
  const explicit = explicitRole(element);
  if (explicit && !isPresentational(element)) {
    return explicit === 'none' ? 'presentation' : explicit;
  }
  if (explicit) return 'presentation';
  return IMPLICIT_ROLES[element.localName]?.(element) ?? null;
}

/** Whether an element sits on its own line, so its text doesn't run on. */
export function isBlock(element: Element): boolean {
  const display = window.getComputedStyle(element).display || 'inline';
  return display !== 'inline' || element.localName === 'br';
}

// Never shown as content; an SVG's `title` and `desc` name and describe it.
const SKIPPED = new Set([
  'desc',
  'head',
  'link',
  'meta',
  'noscript',
  'script',
  'style',
  'template',
  'title',
]);

/** Whether assistive technology skips the element and all it holds. */
export function isHidden(element: Element): boolean {
  if (SKIPPED.has(element.localName)) return true;
  if (element.getAttribute('aria-hidden')?.toLowerCase() === 'true') {
    return true;
  }
  if (
    element.hasAttribute('hidden') &&
    element.getAttribute('hidden') !== 'until-found'
  ) {
    return true;
  }
  const style = window.getComputedStyle(element);
  if (style.display === 'none') return true;
  const inSelect =
    element.localName === 'option' && !!element.closest('select');
  return (
    !inSelect &&
    (style.visibility === 'hidden' || style.visibility === 'collapse')
  );
}

/** Collapses runs of white space, as a screen reader reads text. */
export const normalizeWhiteSpace = (text: string): string =>
  text.replace(/[​­]/g, '').replace(/\s+/g, ' ').trim();

// Roles named after what they hold, such as a button after its label.
const NAMED_FROM_CONTENT = new Set([
  'button',
  'cell',
  'checkbox',
  'columnheader',
  'gridcell',
  'heading',
  'link',
  'menuitem',
  'menuitemcheckbox',
  'menuitemradio',
  'option',
  'radio',
  'row',
  'rowheader',
  'switch',
  'tab',
  'tooltip',
  'treeitem',
]);

const isTextField = (
  element: Element,
): element is HTMLInputElement | HTMLTextAreaElement =>
  element.localName === 'textarea' ||
  (element.localName === 'input' &&
    ![
      'button',
      'checkbox',
      'file',
      'image',
      'radio',
      'reset',
      'submit',
    ].includes((element as HTMLInputElement).type));

/** What an embedded control adds to a name: its value, not its markup. */
function controlText(element: Element): string | undefined {
  if (element.localName === 'select') {
    return Array.from((element as HTMLSelectElement).selectedOptions)
      .map(option => option.label)
      .join(' ');
  }
  if (isTextField(element)) {
    return (element as HTMLInputElement).type === 'password'
      ? ''
      : element.value;
  }
  return undefined;
}

/**
 * The text an element holds, as a name: visible text, the values of the
 * controls in it and the names of its images. `skip` is left out, so a
 * label naming a control doesn't repeat the control's own content.
 */
export function textOf(
  element: Element,
  options: { skip?: Element; includeHidden?: boolean } = {},
): string {
  const parts: string[] = [];
  const visit = (node: Node) => {
    if (node.nodeType === Node.TEXT_NODE) {
      parts.push(node.nodeValue ?? '');
      return;
    }
    if (node.nodeType !== Node.ELEMENT_NODE) return;
    const child = node as Element;
    if (child === options.skip) return;
    if (!options.includeHidden && isHidden(child)) return;
    const value = controlText(child);
    if (value !== undefined) {
      parts.push(` ${value} `);
      return;
    }
    const label = child.getAttribute('aria-label')?.trim();
    if (label) {
      parts.push(` ${label} `);
      return;
    }
    if (child.localName === 'img') {
      parts.push(` ${child.getAttribute('alt') ?? ''} `);
      return;
    }
    const block = isBlock(child) ? ' ' : '';
    parts.push(block);
    child.childNodes.forEach(visit);
    parts.push(block);
  };
  element.childNodes.forEach(visit);
  return normalizeWhiteSpace(parts.join(''));
}

function labelledBy(element: Element): string {
  const ids = element.getAttribute('aria-labelledby')?.split(/\s+/) ?? [];
  return normalizeWhiteSpace(
    ids
      .map(id => (id ? element.ownerDocument.getElementById(id) : null))
      .map(target =>
        target
          ? target.getAttribute('aria-label')?.trim() ||
            textOf(target, { includeHidden: true })
          : '',
      )
      .join(' '),
  );
}

function nativeName(element: Element): string {
  const tag = element.localName;
  if (tag === 'input') {
    const input = element as HTMLInputElement;
    const type = input.type.toLowerCase();
    if (['button', 'reset', 'submit'].includes(type)) {
      if (input.value.trim()) return input.value;
      if (type === 'submit') return 'Submit';
      if (type === 'reset') return 'Reset';
    }
    if (type === 'image') return input.alt || input.title || 'Submit';
  }
  if (tag === 'input' || tag === 'textarea' || tag === 'select') {
    const labels = Array.from((element as HTMLInputElement).labels ?? []).map(
      label => textOf(label, { skip: element }),
    );
    const fromLabels = normalizeWhiteSpace(labels.join(' '));
    if (fromLabels) return fromLabels;
    const title = element.getAttribute('title')?.trim();
    if (title) return title;
    return tag === 'select' ? '' : (element.getAttribute('placeholder') ?? '');
  }
  if (tag === 'img' || tag === 'area') {
    return element.getAttribute('alt')?.trim() || '';
  }
  if (tag === 'svg') {
    const title = Array.from(element.children).find(
      child => child.localName === 'title',
    );
    return title?.textContent?.trim() ?? '';
  }
  const captionTag = {
    fieldset: 'legend',
    figure: 'figcaption',
    table: 'caption',
  }[tag];
  if (captionTag) {
    const caption = Array.from(element.children).find(
      child => child.localName === captionTag,
    );
    return caption ? textOf(caption) : '';
  }
  return '';
}

/** The element's accessible name, as assistive technology announces it. */
export function nameOf(element: Element, role: string | null): string {
  const fromLabelledBy = labelledBy(element);
  if (fromLabelledBy) return fromLabelledBy;
  const label = element.getAttribute('aria-label')?.trim();
  if (label) return normalizeWhiteSpace(label);
  const native = normalizeWhiteSpace(nativeName(element));
  if (native) return native;
  if (role && NAMED_FROM_CONTENT.has(role)) {
    const text = textOf(element);
    if (text) return text;
  }
  return normalizeWhiteSpace(element.getAttribute('title') ?? '');
}

const ariaTristate = (value: string | null): boolean | 'mixed' | undefined => {
  if (value === 'mixed') return 'mixed';
  if (value === 'true') return true;
  return undefined;
};

/** The states an outline shows next to a role, as Playwright names them. */
export interface AriaStates {
  checked?: boolean | 'mixed';
  disabled?: boolean;
  expanded?: boolean;
  invalid?: boolean | 'grammar' | 'spelling';
  level?: number;
  pressed?: boolean | 'mixed';
  selected?: boolean;
}

const CHECKABLE = new Set([
  'checkbox',
  'menuitemcheckbox',
  'menuitemradio',
  'option',
  'radio',
  'switch',
  'treeitem',
]);
const SELECTABLE = new Set([
  'columnheader',
  'gridcell',
  'option',
  'row',
  'rowheader',
  'tab',
  'treeitem',
]);
const LEVELLED = new Set(['heading', 'listitem', 'row', 'treeitem']);

/** Whether the element can't be used: natively disabled or marked so. */
export function isDisabled(element: Element): boolean {
  return (
    element.matches(':disabled') || !!element.closest('[aria-disabled="true"]')
  );
}

export function statesOf(element: Element, role: string): AriaStates {
  const states: AriaStates = {};
  if (CHECKABLE.has(role)) {
    const input = element as HTMLInputElement;
    if (
      element.localName === 'input' &&
      (input.type === 'checkbox' || input.type === 'radio')
    ) {
      if (input.indeterminate) states.checked = 'mixed';
      else if (input.checked) states.checked = true;
    } else {
      states.checked = ariaTristate(element.getAttribute('aria-checked'));
    }
  }
  if (isDisabled(element)) states.disabled = true;
  if (element.getAttribute('aria-expanded') === 'true') states.expanded = true;
  const invalid = element.getAttribute('aria-invalid');
  if (invalid === 'true') states.invalid = true;
  if (invalid === 'grammar' || invalid === 'spelling') states.invalid = invalid;
  if (LEVELLED.has(role)) {
    const level = Number(element.getAttribute('aria-level'));
    const heading = /^h([1-6])$/.exec(element.localName);
    if (level > 0) states.level = level;
    else if (role === 'heading')
      states.level = heading ? Number(heading[1]) : 2;
  }
  if (role === 'button') {
    states.pressed = ariaTristate(element.getAttribute('aria-pressed'));
  }
  if (SELECTABLE.has(role)) {
    if (element.localName === 'option') {
      if ((element as HTMLOptionElement).selected) states.selected = true;
    } else if (element.getAttribute('aria-selected') === 'true') {
      states.selected = true;
    }
  }
  return states;
}

const TAKES_INPUT = new Set([
  'button',
  'checkbox',
  'combobox',
  'link',
  'listbox',
  'menu',
  'menubar',
  'menuitem',
  'menuitemcheckbox',
  'menuitemradio',
  'option',
  'radio',
  'radiogroup',
  'searchbox',
  'slider',
  'spinbutton',
  'switch',
  'tab',
  'tablist',
  'textbox',
  'treeitem',
]);

/** Whether the element is a rich text field: editable content. */
export function isEditable(element: Element): boolean {
  const editable = element.getAttribute('contenteditable');
  return (
    (element as HTMLElement).isContentEditable === true ||
    editable === '' ||
    editable === 'true' ||
    editable === 'plaintext-only'
  );
}

/** Whether a person can act on the element: press, type or pick. */
export function takesInput(element: Element, role: string | null): boolean {
  return (
    (role !== null && TAKES_INPUT.has(role)) ||
    isFocusable(element) ||
    isEditable(element)
  );
}

/** The value a field shows, which an outline gives in place of its children. */
export function fieldValue(element: Element): string | undefined {
  if (!isTextField(element)) return undefined;
  return (element as HTMLInputElement).type === 'password' ? '' : element.value;
}

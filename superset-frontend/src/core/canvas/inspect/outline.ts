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
 * @fileoverview An element's outline: the tree assistive technology reads,
 * written in the YAML shape of Playwright's aria snapshots
 * (`- role "name" [state]: text`). The rules for which elements appear, how
 * text merges and how strings are quoted follow Playwright's, so an outline
 * taken in the page and one taken by a headless browser read alike; this one
 * adds refs for the elements that take input.
 */

import {
  AriaStates,
  fieldValue,
  isBlock,
  isHidden,
  nameOf,
  normalizeWhiteSpace,
  roleOf,
  statesOf,
  takesInput,
} from './aria';

interface OutlineNode extends AriaStates {
  role: string;
  name: string;
  ref?: string;
  url?: string;
  placeholder?: string;
  children: (OutlineNode | string)[];
}

/** Gives a ref to an element that takes input, for `act` to find. */
export type RefGiver = (element: Element) => string;

function toNode(element: Element, giveRef: RefGiver): OutlineNode | undefined {
  const role = roleOf(element);
  if (!role || role === 'presentation') return undefined;
  const name = nameOf(element, role);
  const node: OutlineNode = {
    role,
    name,
    children: [],
    ...statesOf(element, role),
  };
  if (takesInput(element, role)) node.ref = giveRef(element);
  if (role === 'link' && element.hasAttribute('href')) {
    node.url = element.getAttribute('href') ?? '';
  }
  const placeholder = element.getAttribute('placeholder');
  if (role === 'textbox' && placeholder !== null && placeholder !== name) {
    node.placeholder = placeholder;
  }
  const value = fieldValue(element);
  if (value !== undefined) node.children.push(value);
  return node;
}

/** Merges neighbouring text and drops text that only repeats the name. */
function distill(node: OutlineNode): OutlineNode {
  const children: (OutlineNode | string)[] = [];
  let text = '';
  const flush = () => {
    const normalized = normalizeWhiteSpace(text);
    if (normalized) children.push(normalized);
    text = '';
  };
  node.children.forEach(child => {
    if (typeof child === 'string') {
      text += child;
    } else {
      flush();
      children.push(distill(child));
    }
  });
  flush();
  node.children =
    children.length === 1 && children[0] === node.name ? [] : children;
  return node;
}

function tree(root: Element, giveRef: RefGiver): (OutlineNode | string)[] {
  const top: OutlineNode = { role: 'fragment', name: '', children: [] };
  const visited = new Set<Node>();

  const visit = (parent: OutlineNode, node: Node) => {
    if (visited.has(node)) return;
    visited.add(node);
    if (node.nodeType === Node.TEXT_NODE) {
      if (parent.role !== 'textbox' && node.nodeValue) {
        parent.children.push(node.nodeValue);
      }
      return;
    }
    if (node.nodeType !== Node.ELEMENT_NODE) return;
    const element = node as Element;
    if (isHidden(element)) return;
    const own = toNode(element, giveRef);
    if (own) parent.children.push(own);
    const holder = own ?? parent;
    // A field's value stands in for what it holds.
    const holdsValue = fieldValue(element) !== undefined;
    const gap = isBlock(element) ? ' ' : '';
    holder.children.push(gap);
    if (!holdsValue) {
      element.childNodes.forEach(child => visit(holder, child));
      element.shadowRoot?.childNodes.forEach(child => visit(holder, child));
    }
    (element.getAttribute('aria-owns')?.split(/\s+/) ?? [])
      .map(id => (id ? element.ownerDocument.getElementById(id) : null))
      .forEach(owned => owned && visit(holder, owned));
    holder.children.push(gap);
  };

  visit(top, root);
  return distill(top).children;
}

function needsQuotes(text: string): boolean {
  return (
    text.length === 0 ||
    /^\s|\s$/.test(text) ||
    // eslint-disable-next-line no-control-regex
    /[\x00-\x08\x0B\x0C\x0E-\x1F\x7F-\x9F]/.test(text) ||
    text.startsWith('-') ||
    /[\n:](\s|$)/.test(text) ||
    /\s#/.test(text) ||
    /[\n\r]/.test(text) ||
    /^[&*\],?!>|@"'#%]/.test(text) ||
    /[{}`]/.test(text) ||
    text.startsWith('[') ||
    !Number.isNaN(Number(text)) ||
    ['y', 'n', 'yes', 'no', 'true', 'false', 'on', 'off', 'null', '~'].includes(
      text.toLowerCase(),
    ) ||
    /^[-+]?\.(inf|nan)$/i.test(text)
  );
}

const ESCAPES: Record<string, string> = {
  '\\': '\\\\',
  '"': '\\"',
  '\b': '\\b',
  '\f': '\\f',
  '\n': '\\n',
  '\r': '\\r',
  '\t': '\\t',
};

const yamlKey = (text: string) =>
  needsQuotes(text) ? `'${text.replace(/'/g, "''")}'` : text;

const yamlValue = (text: string) =>
  needsQuotes(text)
    ? `"${text.replace(
        // eslint-disable-next-line no-control-regex
        /[\\"\x00-\x1F\x7F-\x9F]/g,
        c =>
          ESCAPES[c] ?? `\\x${c.charCodeAt(0).toString(16).padStart(2, '0')}`,
      )}"`
    : text;

function keyOf(node: OutlineNode): string {
  let key = node.role;
  if (node.name && node.name.length <= 900) {
    key += ` ${JSON.stringify(node.name)}`;
  }
  if (node.checked === 'mixed') key += ' [checked=mixed]';
  if (node.checked === true) key += ' [checked]';
  if (node.disabled) key += ' [disabled]';
  if (node.expanded) key += ' [expanded]';
  if (node.invalid === true) key += ' [invalid]';
  if (typeof node.invalid === 'string') key += ` [invalid=${node.invalid}]`;
  if (node.level) key += ` [level=${node.level}]`;
  if (node.pressed === 'mixed') key += ' [pressed=mixed]';
  if (node.pressed === true) key += ' [pressed]';
  if (node.selected) key += ' [selected]';
  if (node.ref) key += ` [ref=${node.ref}]`;
  return key;
}

function render(nodes: (OutlineNode | string)[]): string {
  const lines: string[] = [];
  const indent = (depth: number) => '  '.repeat(depth);
  const visitText = (text: string, depth: number) => {
    lines.push(`${indent(depth)}- text: ${yamlValue(text)}`);
  };
  const visit = (node: OutlineNode, depth: number) => {
    const head = `${indent(depth)}- ${yamlKey(keyOf(node))}`;
    const props: [string, string][] = [];
    if (node.url !== undefined) props.push(['url', node.url]);
    if (node.placeholder !== undefined) {
      props.push(['placeholder', node.placeholder]);
    }
    const [only] = node.children;
    const text =
      node.children.length === 1 && typeof only === 'string' ? only : undefined;
    if (text === undefined && !props.length && !node.children.length) {
      lines.push(head);
    } else if (text !== undefined && !props.length) {
      lines.push(`${head}: ${yamlValue(text)}`);
    } else {
      lines.push(`${head}:`);
      props.forEach(([name, value]) =>
        lines.push(`${indent(depth + 1)}- /${name}: ${yamlValue(value)}`),
      );
      node.children.forEach(child =>
        typeof child === 'string'
          ? visitText(child, depth + 1)
          : visit(child, depth + 1),
      );
    }
  };
  nodes.forEach(node =>
    typeof node === 'string' ? visitText(node, 0) : visit(node, 0),
  );
  return lines.join('\n');
}

/**
 * The outline of `root`: one line per role, name and state, with text and
 * field values after a colon. Elements without a role, such as a plain
 * `div`, pass their content up to the nearest one that has one.
 */
export function outline(root: Element, giveRef: RefGiver): string {
  return render(tree(root, giveRef));
}

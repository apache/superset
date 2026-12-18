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
 * @fileoverview Problems a widget shows, found from the page's structure and
 * layout rather than from what its text says: nothing on screen, content
 * larger than its box, errors announced as alerts, fields marked invalid,
 * and a widget still loading.
 */

import type { canvas as canvasApi } from '@apache-superset/core';
import { isHidden, nameOf, normalizeWhiteSpace, roleOf, textOf } from './aria';
import { isPainted } from './pixels';
import type { Settled } from './settle';

type WidgetCheck = canvasApi.WidgetCheck;

const MAX_CHECKS = 20;
const MAX_TEXT = 200;
// Layout reports sizes in whole pixels; a pixel of rounding is no overflow.
const TOLERANCE = 1;
const MAX_ELEMENTS = 5000;

const MEDIA = new Set([
  'canvas',
  'embed',
  'iframe',
  'img',
  'input',
  'object',
  'select',
  'svg',
  'textarea',
  'video',
]);

const clip = (text: string) =>
  text.length > MAX_TEXT ? `${text.slice(0, MAX_TEXT - 1)}…` : text;

const hasArea = (element: Element) => {
  const { width, height } = element.getBoundingClientRect();
  return width > 0 && height > 0;
};

/** Every element in `root`, root first, that assistive technology would read. */
function shown(root: Element): Element[] {
  const elements: Element[] = [];
  const walk = (element: Element) => {
    if (elements.length >= MAX_ELEMENTS || isHidden(element)) return;
    elements.push(element);
    Array.from(element.children).forEach(walk);
  };
  walk(root);
  return elements;
}

function hasContent(elements: Element[]): boolean {
  return elements.some(element => {
    if (element.localName === 'canvas') {
      return hasArea(element) && isPainted(element as HTMLCanvasElement);
    }
    if (MEDIA.has(element.localName) || element.localName === 'button') {
      return hasArea(element);
    }
    if (window.getComputedStyle(element).backgroundImage.startsWith('url(')) {
      return hasArea(element);
    }
    return Array.from(element.childNodes).some(
      node =>
        node.nodeType === Node.TEXT_NODE && Boolean(node.nodeValue?.trim()),
    );
  });
}

/**
 * The sizes of drawings with nothing painted: a blank chart beside a title is
 * still a blank chart. Canvases sharing a parent are layers of one drawing,
 * as a chart library stacks them, so a drawing is blank only when all are.
 */
function blankDrawings(
  elements: Element[],
): { width: number; height: number }[] {
  const layers = new Map<Element | null, HTMLCanvasElement[]>();
  elements.forEach(element => {
    if (element.localName !== 'canvas' || !hasArea(element)) return;
    const group = layers.get(element.parentElement) ?? [];
    group.push(element as HTMLCanvasElement);
    layers.set(element.parentElement, group);
  });
  return Array.from(layers.values())
    .filter(group => !group.some(isPainted))
    .map(([canvas]) => {
      const { width, height } = canvas.getBoundingClientRect();
      return { width: Math.round(width), height: Math.round(height) };
    });
}

/** How a check names an element: by role and name, by its text, or neither. */
function label(element: Element, root: Element): string {
  if (element === root) return 'The widget';
  const role = roleOf(element);
  const name = role ? nameOf(element, role) : '';
  if (role && role !== 'presentation') {
    return name ? `The ${role} ${JSON.stringify(clip(name))}` : `A ${role}`;
  }
  const text = textOf(element);
  return text
    ? `The part reading ${JSON.stringify(clip(text))}`
    : 'Part of the widget';
}

/** Whether a box keeps what overflows it inside: by scrolling or cutting. */
const clips = (overflow: string) => overflow !== '' && overflow !== 'visible';

function sizeCheck(
  element: Element,
  root: Element,
  refOf: (element: Element) => string | undefined,
): WidgetCheck | undefined {
  const { clientWidth, clientHeight, scrollWidth, scrollHeight } =
    element as HTMLElement;
  if (!clientWidth && !clientHeight) return undefined;
  const style = window.getComputedStyle(element);
  const wider =
    clips(style.overflowX) && scrollWidth - clientWidth > TOLERANCE
      ? scrollWidth - clientWidth
      : 0;
  const taller =
    clips(style.overflowY) && scrollHeight - clientHeight > TOLERANCE
      ? scrollHeight - clientHeight
      : 0;
  if (!wider && !taller) return undefined;
  const scrolls =
    (wider > 0 && /auto|scroll/.test(style.overflowX)) ||
    (taller > 0 && /auto|scroll/.test(style.overflowY));
  const by = [
    wider ? `${wider}px wider` : '',
    taller ? `${taller}px taller` : '',
  ]
    .filter(Boolean)
    .join(' and ');
  const what = label(element, root);
  return {
    kind: scrolls ? 'overflow' : 'clipped',
    message: scrolls
      ? `${what} scrolls: its content is ${by} than its ${clientWidth}x${clientHeight}px box.`
      : `${what} is cut off: its content is ${by} than its ${clientWidth}x${clientHeight}px box.`,
    ref: refOf(element),
  };
}

function errorCheck(
  element: Element,
  refOf: (element: Element) => string | undefined,
): WidgetCheck | undefined {
  const role = roleOf(element);
  const ref = refOf(element);
  if (role === 'alert' || role === 'alertdialog') {
    const text = textOf(element);
    return {
      kind: 'error',
      message: text
        ? `Shows an alert: ${JSON.stringify(clip(text))}`
        : 'Shows an alert with no text.',
      ref,
    };
  }
  if (element.getAttribute('aria-invalid') === 'true') {
    const name = nameOf(element, role) || role || 'A field';
    const reasons = (element.getAttribute('aria-errormessage') ?? '')
      .split(/\s+/)
      .map(id => (id ? element.ownerDocument.getElementById(id) : null))
      .map(reason => (reason ? textOf(reason) : ''))
      .filter(Boolean);
    const why = normalizeWhiteSpace(reasons.join(' '));
    return {
      kind: 'error',
      message: `${JSON.stringify(clip(name))} is marked invalid${
        why ? `: ${JSON.stringify(clip(why))}` : '.'
      }`,
      ref,
    };
  }
  return undefined;
}

const SETTLE_MESSAGES: Record<Exclude<Settled, 'settled'>, string> = {
  busy: 'Still loading: part of the widget is marked busy. Inspect it again shortly.',
  changing:
    'Still changing when the wait ran out, so what follows may be partway through. Inspect it again, or with a longer timeout.',
};

function omitRef({ kind, message }: WidgetCheck): WidgetCheck {
  return { kind, message };
}

/** The problems `root` shows, most telling first, at most twenty. */
export function findChecks(
  root: Element,
  settled: Settled,
  refOf: (element: Element) => string | undefined,
): WidgetCheck[] {
  const checks: WidgetCheck[] = [];
  if (settled !== 'settled') {
    checks.push({ kind: 'busy', message: SETTLE_MESSAGES[settled] });
  }
  const elements = shown(root);
  if (!elements.length || !hasArea(root)) {
    checks.push({
      kind: 'empty',
      message: 'The widget takes no space on the page: it shows nothing.',
    });
    return checks;
  }
  elements.forEach(element => {
    const error = errorCheck(element, refOf);
    if (error) checks.push(error);
  });
  if (!hasContent(elements) && settled !== 'busy') {
    checks.push({
      kind: 'empty',
      message: 'Nothing shows: no text, no control and no painted pixel.',
    });
  } else if (settled !== 'busy') {
    blankDrawings(elements).forEach(({ width, height }) =>
      checks.push({
        kind: 'empty',
        message: `A drawing is blank: nothing is painted on its ${width}x${height}px canvas.`,
      }),
    );
  }
  elements.forEach(element => {
    const size = sizeCheck(element, root, refOf);
    if (size) checks.push(size);
  });
  return checks
    .slice(0, MAX_CHECKS)
    .map(check => (check.ref === undefined ? omitRef(check) : check));
}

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
 * @fileoverview Acting on an element the way a person would: the same native
 * events their mouse and keyboard fire, so frameworks that listen for them,
 * React included, take the change as the person's own.
 */

import type { canvas as canvasApi } from '@apache-superset/core';
import {
  isDisabled,
  isEditable,
  isHidden,
  nameOf,
  normalizeWhiteSpace,
  roleOf,
  textOf,
} from './aria';

type WidgetAction = canvasApi.WidgetAction;

// Enough to walk the options of any list a person would scroll through.
const MAX_STEPS = 1000;

const KEY_CODES = { ArrowDown: 40, Enter: 13, Escape: 27 } as const;
type Key = keyof typeof KEY_CODES;

// What a composite widget holds that a person picks from.
const CHOICES: Record<string, string[]> = {
  listbox: ['option'],
  menu: ['menuitem', 'menuitemcheckbox', 'menuitemradio'],
  menubar: ['menuitem', 'menuitemcheckbox', 'menuitemradio'],
  radiogroup: ['radio'],
  tablist: ['tab'],
};

/** Lets the page react, as it would between a person's inputs. */
const nextFrame = () =>
  new Promise<void>(resolve => {
    requestAnimationFrame(() => setTimeout(resolve, 0));
  });

function focus(element: Element) {
  const focusable = element.closest<HTMLElement>(
    'a[href], button, input, select, textarea, [tabindex], [contenteditable]',
  );
  focusable?.focus({ preventScroll: true });
}

function pointer(element: Element, type: string, buttons: number): boolean {
  const { left, top, width, height } = element.getBoundingClientRect();
  const init: PointerEventInit = {
    bubbles: true,
    cancelable: true,
    composed: true,
    clientX: left + width / 2,
    clientY: top + height / 2,
    button: 0,
    buttons,
    pointerId: 1,
    pointerType: 'mouse',
    isPrimary: true,
    view: window,
  };
  const event = type.startsWith('pointer')
    ? new (window.PointerEvent ?? MouseEvent)(type, init)
    : new MouseEvent(type, init);
  return element.dispatchEvent(event);
}

function click(element: Element) {
  element.scrollIntoView?.({ block: 'nearest', inline: 'nearest' });
  pointer(element, 'pointerdown', 1);
  // A page that keeps focus elsewhere cancels the press, as a browser lets it.
  if (pointer(element, 'mousedown', 1)) focus(element);
  pointer(element, 'pointerup', 0);
  pointer(element, 'mouseup', 0);
  pointer(element, 'click', 0);
}

function press(element: Element, key: Key) {
  ['keydown', 'keyup'].forEach(type => {
    const keyCode = KEY_CODES[key];
    const event = new KeyboardEvent(type, {
      key,
      code: key,
      keyCode,
      which: keyCode,
      bubbles: true,
      cancelable: true,
      composed: true,
    });
    // React reads the legacy codes, which some engines leave out of `init`.
    if (event.keyCode !== keyCode) {
      Object.defineProperty(event, 'keyCode', { get: () => keyCode });
      Object.defineProperty(event, 'which', { get: () => keyCode });
    }
    element.dispatchEvent(event);
  });
}

/**
 * Sets a field's value through the native setter: React keeps its own copy
 * of what it last rendered on the element, and only an input whose value
 * differs from that copy reaches its `onChange`.
 */
function setValue(
  element: HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement,
  value: string,
) {
  const setter = Object.getOwnPropertyDescriptor(
    Object.getPrototypeOf(element),
    'value',
  )?.set;
  if (setter) setter.call(element, value);
  else element.value = value;
}

function changed(element: Element, text?: string) {
  const input =
    typeof InputEvent === 'function'
      ? new InputEvent('input', {
          bubbles: true,
          composed: true,
          data: text ?? null,
          inputType: 'insertText',
        })
      : new Event('input', { bubbles: true, composed: true });
  element.dispatchEvent(input);
  element.dispatchEvent(new Event('change', { bubbles: true }));
}

const labelOf = (element: Element) => {
  const role = roleOf(element);
  const name = nameOf(element, role);
  return name
    ? `${role ?? 'element'} ${JSON.stringify(name)}`
    : (role ?? 'element');
};

function type(element: Element, text: string) {
  if (
    element instanceof HTMLInputElement ||
    element instanceof HTMLTextAreaElement
  ) {
    if (element.readOnly)
      throw new Error(`The ${labelOf(element)} is read-only.`);
    focus(element);
    setValue(element, text);
    changed(element, text);
    return;
  }
  if (isEditable(element)) {
    focus(element);
    element.textContent = text;
    changed(element, text);
    return;
  }
  throw new Error(`The ${labelOf(element)} isn't a text field.`);
}

/** Whether an option is the one asked for, by its name, text or value. */
function matches(option: Element, wanted: string, loose: boolean): boolean {
  const said = [
    nameOf(option, roleOf(option)),
    textOf(option),
    option.getAttribute('value') ?? '',
  ].map(normalizeWhiteSpace);
  const target = normalizeWhiteSpace(wanted);
  return loose
    ? said.some(text => text.toLowerCase() === target.toLowerCase())
    : said.includes(target);
}

function find(options: Element[], wanted: string): Element | undefined {
  return (
    options.find(option => matches(option, wanted, false)) ??
    options.find(option => matches(option, wanted, true))
  );
}

const offered = (options: Element[]) =>
  options
    .slice(0, 20)
    .map(option =>
      JSON.stringify(nameOf(option, roleOf(option)) || textOf(option)),
    )
    .join(', ');

function selectNative(select: HTMLSelectElement, values: string[]) {
  const options = Array.from(select.options);
  const picked = values.map(value => {
    const option = find(options, value);
    if (!option) {
      throw new Error(
        `The ${labelOf(select)} has no option ${JSON.stringify(value)}; it offers ${offered(options)}.`,
      );
    }
    return option as HTMLOptionElement;
  });
  focus(select);
  if (select.multiple) {
    picked.forEach(option => {
      option.selected = true;
    });
  } else {
    setValue(select, picked[picked.length - 1].value);
  }
  changed(select);
}

/** The option a combobox points at, as it tells assistive technology. */
function activeOption(box: Element): Element | undefined {
  const id = box.getAttribute('aria-activedescendant');
  if (id) return box.ownerDocument.getElementById(id) ?? undefined;
  const focused = box.ownerDocument.activeElement;
  return focused && roleOf(focused) === 'option' ? focused : undefined;
}

const expanded = (box: Element) => box.getAttribute('aria-expanded') === 'true';

const isSelected = (option: Element) =>
  option.getAttribute('aria-selected') === 'true';

/**
 * Presses Enter on the combobox's active option, leaving it picked. Enter
 * toggles an option of a multiple select: a list that says it takes several
 * is left alone when the option is already picked, and an option that Enter
 * took out of a list that didn't say so is put back.
 */
async function pickActive(box: Element, option: Element, value: string) {
  const wasSelected = isSelected(option);
  const multiple =
    option.closest('[role="listbox"]')?.getAttribute('aria-multiselectable') ===
    'true';
  if (multiple && wasSelected) return;
  press(box, 'Enter');
  await nextFrame();
  const after = activeOption(box);
  if (
    wasSelected &&
    after?.isConnected &&
    (matches(after, value, false) || matches(after, value, true)) &&
    !isSelected(after)
  ) {
    press(box, 'Enter');
    await nextFrame();
  }
}

/**
 * Picks options in a combobox by keyboard, as the ARIA combobox pattern has a
 * person do it: open the list, step through it, press Enter on the option.
 * Works whether the list is in the page or in a popup elsewhere, and whether
 * it shows every option or only the ones in view.
 */
async function selectInCombobox(box: Element, values: string[]) {
  focus(box);
  for (const value of values) {
    if (!expanded(box)) {
      press(box, 'ArrowDown');
      await nextFrame();
      if (!expanded(box)) {
        click(box);
        await nextFrame();
      }
    }
    const seen = new Set<string>();
    let found = false;
    for (let step = 0; step < MAX_STEPS && !found; step += 1) {
      const option = activeOption(box);
      const key = option
        ? option.id || normalizeWhiteSpace(textOf(option))
        : '';
      if (
        option &&
        (matches(option, value, false) || matches(option, value, true))
      ) {
        await pickActive(box, option, value);
        found = true;
      } else if (key && seen.has(key)) {
        break;
      } else {
        if (key) seen.add(key);
        press(box, 'ArrowDown');
        await nextFrame();
      }
    }
    if (!found) {
      press(box, 'Escape');
      throw new Error(
        `The ${labelOf(box)} has no option ${JSON.stringify(value)}.`,
      );
    }
  }
  if (expanded(box)) {
    press(box, 'Escape');
    await nextFrame();
  }
}

/** The choices a composite widget holds, including the ones it owns elsewhere. */
function choicesIn(container: Element, roles: string[]): Element[] {
  const owned = (container.getAttribute('aria-owns') ?? '')
    .split(/\s+/)
    .map(id => (id ? container.ownerDocument.getElementById(id) : null))
    .filter((element): element is HTMLElement => element !== null);
  return [container, ...owned]
    .flatMap(scope => Array.from(scope.querySelectorAll('*')))
    .filter(element => !isHidden(element))
    .filter(element => roles.includes(roleOf(element) ?? ''));
}

async function selectChoices(
  container: Element,
  roles: string[],
  values: string[],
) {
  const choices = choicesIn(container, roles);
  for (const value of values) {
    const choice = find(choices, value);
    if (!choice) {
      throw new Error(
        `The ${labelOf(container)} has no choice ${JSON.stringify(value)}; it offers ${offered(choices)}.`,
      );
    }
    const already =
      choice.getAttribute('aria-selected') === 'true' ||
      choice.getAttribute('aria-checked') === 'true' ||
      (choice as HTMLInputElement).checked === true;
    if (!already) {
      click(choice);
      await nextFrame();
    }
  }
}

async function select(element: Element, values: string[]): Promise<void> {
  if (element instanceof HTMLSelectElement) {
    selectNative(element, values);
    return;
  }
  const role = roleOf(element) ?? '';
  if (role === 'combobox') {
    await selectInCombobox(element, values);
    return;
  }
  if (CHOICES[role]) {
    await selectChoices(element, CHOICES[role], values);
    return;
  }
  const inner = element.querySelector('select, [role="combobox"]');
  if (inner) {
    await select(inner, values);
    return;
  }
  throw new Error(
    `The ${labelOf(element)} isn't a select, combobox, listbox, radio group, tab list or menu.`,
  );
}

/** Performs `action` on `element`; rejects when the element can't take it. */
export async function perform(
  element: Element,
  action: WidgetAction,
): Promise<void> {
  if (isDisabled(element)) {
    throw new Error(`The ${labelOf(element)} is disabled.`);
  }
  if (action.type === 'click') {
    click(element);
  } else if (action.type === 'type') {
    type(element, action.text);
  } else if (action.type === 'select') {
    await select(element, action.values);
  } else {
    throw new Error(
      `Unknown action ${JSON.stringify((action as { type?: unknown }).type)}.`,
    );
  }
  await nextFrame();
}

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
import { logging } from '@apache-superset/core/utils';
import {
  canvas,
  getWidgetRenderer,
  setActiveCanvas,
  setWidgets,
} from 'src/core';

const Kpi = () => null;

afterEach(() => {
  setActiveCanvas(undefined);
  setWidgets([]);
});

test('widget renderers register and unregister by type', () => {
  const registration = canvas.registerWidgetRenderer('test.kpi', Kpi);

  expect(getWidgetRenderer('test.kpi')).toBe(Kpi);

  registration.dispose();

  expect(getWidgetRenderer('test.kpi')).toBeUndefined();
});

test('replacing a registered renderer warns', () => {
  const warn = jest.spyOn(logging, 'warn').mockImplementation(() => {});
  const first = canvas.registerWidgetRenderer('test.kpi', Kpi);
  const second = canvas.registerWidgetRenderer('test.kpi', () => null);

  expect(warn).toHaveBeenCalledWith(
    expect.stringContaining('"test.kpi" is already registered'),
  );
  second.dispose();
  first.dispose();
  warn.mockRestore();
});

test('disposing a replaced renderer keeps the newer one', () => {
  const Other = () => null;
  const first = canvas.registerWidgetRenderer('test.kpi', Kpi);
  const second = canvas.registerWidgetRenderer('test.kpi', Other);

  first.dispose();

  expect(getWidgetRenderer('test.kpi')).toBe(Other);
  second.dispose();
});

test('active canvas changes fire only when something changed', () => {
  const listener = jest.fn();
  const subscription = canvas.onDidChangeActiveCanvas(listener);
  const open = { id: 1, title: 'Exec overview', revision: 2 };

  setActiveCanvas(open);
  setActiveCanvas({ ...open });
  setActiveCanvas({ ...open, revision: 3 });
  setActiveCanvas(undefined);

  expect(listener.mock.calls).toEqual([
    [open],
    [{ ...open, revision: 3 }],
    [undefined],
  ]);
  expect(canvas.getActiveCanvas()).toBeUndefined();
  subscription.dispose();
});

test('active canvas changes fire on the open draft and a version preview', () => {
  const listener = jest.fn();
  const subscription = canvas.onDidChangeActiveCanvas(listener);
  const published = { id: 1, title: 'Exec overview', revision: 2 };
  const settled = (token: string, revision: number) => ({
    ...published,
    draft: { token, pending: false as const, revision },
  });
  const pending = (token: string) => ({
    ...published,
    draft: { token, pending: true as const },
  });
  const previewing = (uuid: string, number: number) => ({
    ...published,
    previewedVersion: { uuid, number },
  });

  setActiveCanvas(undefined);
  setActiveCanvas(published);
  setActiveCanvas(settled('tok-1', 0));
  // A fresh object with the same values, draft included, is no change.
  setActiveCanvas({ ...published, draft: { ...settled('tok-1', 0).draft } });
  setActiveCanvas(pending('tok-1'));
  setActiveCanvas(pending('tok-1'));
  setActiveCanvas(settled('tok-1', 1));
  setActiveCanvas(settled('tok-2', 1));
  setActiveCanvas(pending('tok-2'));
  setActiveCanvas(published);
  setActiveCanvas(previewing('v-1', 1));
  setActiveCanvas({ ...previewing('v-1', 1) });
  setActiveCanvas(previewing('v-2', 2));
  // Either part of the version changing is a change.
  setActiveCanvas(previewing('v-2', 3));
  setActiveCanvas(previewing('v-3', 3));
  setActiveCanvas(published);

  expect(listener.mock.calls).toEqual([
    [published],
    [settled('tok-1', 0)],
    [pending('tok-1')],
    [settled('tok-1', 1)],
    [settled('tok-2', 1)],
    [pending('tok-2')],
    [published],
    [previewing('v-1', 1)],
    [previewing('v-2', 2)],
    [previewing('v-2', 3)],
    [previewing('v-3', 3)],
    [published],
  ]);
  subscription.dispose();
});

test('the widgets on the open canvas are read by id and reported as they change', () => {
  const listener = jest.fn();
  const subscription = canvas.onDidChangeWidgets(listener);
  const kpi = {
    canvasId: 1,
    nodeId: 'kpi',
    widgetType: 'extensions.acme.kpi.kpi',
    props: { metric: 'count' },
    filters: [{ filterNodeId: 'country', value: ['FR'] }],
    crossFilters: [],
  };

  expect(canvas.getWidgets()).toEqual([]);
  setWidgets([kpi]);

  expect(canvas.getWidget('kpi')).toEqual(kpi);
  expect(canvas.getWidget('other')).toBeUndefined();
  expect(Object.isFrozen(canvas.getWidget('kpi'))).toBe(true);
  expect(Object.isFrozen(canvas.getWidgets())).toBe(true);

  setWidgets([]);

  expect(canvas.getWidgets()).toEqual([]);
  expect(listener.mock.calls).toEqual([[[kpi]], [[]]]);
  subscription.dispose();
});

test('an extension changing a widget it read leaves the grid’s widget alone', () => {
  const props = { metric: 'count' };
  const value = ['FR'];
  setWidgets([
    {
      canvasId: 1,
      nodeId: 'kpi',
      widgetType: 'extensions.acme.kpi.kpi',
      props,
      filters: [{ filterNodeId: 'country', value }],
      crossFilters: [],
    },
  ]);
  const widget = canvas.getWidget('kpi');

  expect(() => Object.assign(widget!.props!, { metric: 'sum' })).toThrow();
  expect(() => (widget!.filters[0].value as string[]).push('DE')).toThrow();
  expect(props).toEqual({ metric: 'count' });
  expect(value).toEqual(['FR']);
  // Only the copy is frozen; the grid's own objects stay as they were.
  expect(Object.isFrozen(props)).toBe(false);
  setWidgets([]);
});

test('widgets rebuilt with the same content are not reported again', () => {
  const listener = jest.fn();
  const subscription = canvas.onDidChangeWidgets(listener);
  const kpi = () => ({
    canvasId: 1,
    nodeId: 'kpi',
    widgetType: 'extensions.acme.kpi.kpi',
    props: { metric: 'count' },
    filters: [{ filterNodeId: 'country', value: ['FR'] }],
    crossFilters: [],
  });

  setWidgets([kpi()]);
  setWidgets([kpi()]);
  setWidgets([{ ...kpi(), props: { metric: 'sum' } }]);

  expect(listener).toHaveBeenCalledTimes(2);
  subscription.dispose();
});

test('a widget carrying a typed-array value is copied and reported', () => {
  const range = new Float64Array([1, 2]);
  setWidgets([
    {
      canvasId: 1,
      nodeId: 'kpi',
      widgetType: 'extensions.acme.kpi.kpi',
      filters: [{ filterNodeId: 'range', value: range }],
      crossFilters: [],
    },
  ]);

  const { filters } = canvas.getWidget('kpi')!;
  expect(filters[0].value).toEqual(range);
  expect(filters[0].value).not.toBe(range);
  expect(Object.isFrozen(filters[0])).toBe(true);
  setWidgets([]);
});

test('a widget carrying a self-referencing value is copied, frozen and reported once', () => {
  const listener = jest.fn();
  const subscription = canvas.onDidChangeWidgets(listener);
  const kpi = () => {
    const selection: Record<string, unknown> = { label: 'FR' };
    selection.self = selection;
    return {
      canvasId: 1,
      nodeId: 'kpi',
      widgetType: 'extensions.acme.kpi.kpi',
      filters: [],
      crossFilters: [{ filterNodeId: 'map', value: selection }],
    };
  };
  const shown = kpi();

  setWidgets([shown]);
  setWidgets([kpi()]);

  const copied = canvas.getWidget('kpi')!.crossFilters[0].value as Record<
    string,
    unknown
  >;
  expect(listener).toHaveBeenCalledTimes(1);
  expect(copied.self).toBe(copied);
  expect(Object.isFrozen(copied)).toBe(true);
  // The grid's own value is left as it was.
  expect(Object.isFrozen(shown.crossFilters[0].value)).toBe(false);
  setWidgets([]);
  subscription.dispose();
});

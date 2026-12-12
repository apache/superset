/*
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

/* eslint no-console: 0 */
import { Registry, OverwritePolicy } from '@superset-ui/core';

const loader = () => 'testValue';

const consoleWarnSpy = jest.spyOn(console, 'warn');
const consoleErrorSpy = jest.spyOn(console, 'error');

beforeEach(() => {
  consoleErrorSpy.mockClear();
  consoleWarnSpy.mockClear();
});

test('Registry exists', () => {
  expect(Registry !== undefined).toBe(true);
});

test('Registry new Registry(config) can create a new registry when config.name is not given', () => {
  const registry = new Registry();
  expect(registry).toBeInstanceOf(Registry);
});
test('Registry new Registry(config) can create a new registry when config.name is given', () => {
  const registry = new Registry({ name: 'abc' });
  expect(registry).toBeInstanceOf(Registry);
  expect(registry.name).toBe('abc');
});

test('Registry .clear() clears all registered items', () => {
  const registry = new Registry();
  registry.registerValue('a', 'testValue');
  registry.clear();
  expect(Object.keys(registry.items)).toHaveLength(0);
  expect(Object.keys(registry.promises)).toHaveLength(0);
});
test('Registry .clear() returns the registry itself', () => {
  const registry = new Registry();
  expect(registry.clear()).toBe(registry);
});

test('Registry .has(key) returns true if an item with the given key exists', () => {
  const registry = new Registry();
  registry.registerValue('a', 'testValue');
  expect(registry.has('a')).toBe(true);
  registry.registerLoader('b', () => 'testValue2');
  expect(registry.has('b')).toBe(true);
});
test('Registry .has(key) returns false if an item with the given key does not exist', () => {
  const registry = new Registry();
  expect(registry.has('a')).toBe(false);
});

test('Registry .registerValue(key, value) registers the given value with the given key', () => {
  const registry = new Registry();
  registry.registerValue('a', 'testValue');
  expect(registry.has('a')).toBe(true);
  expect(registry.get('a')).toBe('testValue');
});
test('Registry .registerValue(key, value) does not overwrite if value is exactly the same', () => {
  const registry = new Registry();
  const value = { a: 1 };
  registry.registerValue('a', value);
  const promise1 = registry.getAsPromise('a');
  registry.registerValue('a', value);
  const promise2 = registry.getAsPromise('a');
  expect(promise1).toBe(promise2);
  registry.registerValue('a', { a: 1 });
  const promise3 = registry.getAsPromise('a');
  expect(promise1).not.toBe(promise3);
});
test('Registry .registerValue(key, value) overwrites item with loader', () => {
  const registry = new Registry();
  registry.registerLoader('a', () => 'ironman');
  expect(registry.get('a')).toBe('ironman');
  registry.registerValue('a', 'hulk');
  expect(registry.get('a')).toBe('hulk');
});
test('Registry .registerValue(key, value) returns the registry itself', () => {
  const registry = new Registry();
  expect(registry.registerValue('a', 'testValue')).toBe(registry);
});

test('Registry .registerLoader(key, loader) registers the given loader with the given key', () => {
  const registry = new Registry();
  registry.registerLoader('a', () => 'testValue');
  expect(registry.has('a')).toBe(true);
  expect(registry.get('a')).toBe('testValue');
});
test('Registry .registerLoader(key, loader) does not overwrite if loader is exactly the same', () => {
  const registry = new Registry();
  registry.registerLoader('a', loader);
  const promise1 = registry.getAsPromise('a');
  registry.registerLoader('a', loader);
  const promise2 = registry.getAsPromise('a');
  expect(promise1).toBe(promise2);
  registry.registerLoader('a', () => 'testValue');
  const promise3 = registry.getAsPromise('a');
  expect(promise1).not.toBe(promise3);
});
test('Registry .registerLoader(key, loader) overwrites item with value', () => {
  const registry = new Registry();
  registry.registerValue('a', 'hulk');
  expect(registry.get('a')).toBe('hulk');
  registry.registerLoader('a', () => 'ironman');
  expect(registry.get('a')).toBe('ironman');
});
test('Registry .registerLoader(key, loader) returns the registry itself', () => {
  const registry = new Registry();
  expect(registry.registerLoader('a', () => 'testValue')).toBe(registry);
});

test('Registry .get(key) given the key, returns the value if the item is a value', () => {
  const registry = new Registry();
  registry.registerValue('a', 'testValue');
  expect(registry.get('a')).toBe('testValue');
});
test('Registry .get(key) given the key, returns the result of the loader function if the item is a loader', () => {
  const registry = new Registry();
  registry.registerLoader('b', () => 'testValue2');
  expect(registry.get('b')).toBe('testValue2');
});
test('Registry .get(key) returns undefined if the item with specified key does not exist', () => {
  const registry = new Registry();
  expect(registry.get('a')).toBeUndefined();
});
test('Registry .get(key) If the key was registered multiple times, returns the most recent item.', () => {
  const registry = new Registry();
  registry.registerValue('a', 'testValue');
  expect(registry.get('a')).toBe('testValue');
  registry.registerLoader('a', () => 'newValue');
  expect(registry.get('a')).toBe('newValue');
});

test('Registry .getAsPromise(key) given the key, returns a promise of item value if the item is a value', () => {
  const registry = new Registry();
  registry.registerValue('a', 'testValue');

  return registry
    .getAsPromise('a')
    .then(value => expect(value).toBe('testValue'));
});
test('Registry .getAsPromise(key) given the key, returns a promise of result of the loader function if the item is a loader', () => {
  const registry = new Registry();
  registry.registerLoader('a', () => 'testValue');

  return registry
    .getAsPromise('a')
    .then(value => expect(value).toBe('testValue'));
});
test('Registry .getAsPromise(key) returns same promise object for the same key unless user re-registers new value with the key.', () => {
  const registry = new Registry();
  registry.registerLoader('a', () => 'testValue');
  const promise1 = registry.getAsPromise('a');
  const promise2 = registry.getAsPromise('a');
  expect(promise1).toBe(promise2);
});
test('Registry .getAsPromise(key) returns a rejected promise if the item with specified key does not exist', () => {
  const registry = new Registry();

  return registry.getAsPromise('a').then(null, (err: Error) => {
    expect(err.toString()).toEqual(
      'Error: Item with key "a" is not registered.',
    );
  });
});
test('Registry .getAsPromise(key) If the key was registered multiple times, returns a promise of the most recent item.', async () => {
  const registry = new Registry();
  registry.registerValue('a', 'testValue');
  expect(await registry.getAsPromise('a')).toBe('testValue');
  registry.registerLoader('a', () => 'newValue');
  expect(await registry.getAsPromise('a')).toBe('newValue');
});

test('Registry .getMap() returns key-value map as plain object', () => {
  const registry = new Registry();
  registry.registerValue('a', 'cat');
  registry.registerLoader('b', () => 'dog');
  expect(registry.getMap()).toEqual({
    a: 'cat',
    b: 'dog',
  });
});

test('Registry .getMapAsPromise() returns a promise of key-value map', () => {
  const registry = new Registry();
  registry.registerValue('a', 'test1');
  registry.registerLoader('b', () => 'test2');
  registry.registerLoader('c', () => Promise.resolve('test3'));

  return registry.getMapAsPromise().then(map =>
    expect(map).toEqual({
      a: 'test1',
      b: 'test2',
      c: 'test3',
    }),
  );
});

test('Registry .keys() returns an array of keys', () => {
  const registry = new Registry();
  registry.registerValue('a', 'testValue');
  registry.registerLoader('b', () => 'test2');
  expect(registry.keys()).toEqual(['a', 'b']);
});

test('Registry .values() returns an array of values', () => {
  const registry = new Registry();
  registry.registerValue('a', 'test1');
  registry.registerLoader('b', () => 'test2');
  expect(registry.values()).toEqual(['test1', 'test2']);
});

test('Registry .valuesAsPromise() returns a Promise of an array { key, value }', () => {
  const registry = new Registry();
  registry.registerValue('a', 'test1');
  registry.registerLoader('b', () => 'test2');
  registry.registerLoader('c', () => Promise.resolve('test3'));

  return registry
    .valuesAsPromise()
    .then(entries => expect(entries).toEqual(['test1', 'test2', 'test3']));
});

test('Registry .entries() returns an array of { key, value }', () => {
  const registry = new Registry();
  registry.registerValue('a', 'test1');
  registry.registerLoader('b', () => 'test2');
  expect(registry.entries()).toEqual([
    { key: 'a', value: 'test1' },
    { key: 'b', value: 'test2' },
  ]);
});

test('Registry .entriesAsPromise() returns a Promise of an array { key, value }', () => {
  const registry = new Registry();
  registry.registerValue('a', 'test1');
  registry.registerLoader('b', () => 'test2');
  registry.registerLoader('c', () => Promise.resolve('test3'));

  return registry.entriesAsPromise().then(entries =>
    expect(entries).toEqual([
      { key: 'a', value: 'test1' },
      { key: 'b', value: 'test2' },
      { key: 'c', value: 'test3' },
    ]),
  );
});

test('Registry .remove(key) removes the item with given key', () => {
  const registry = new Registry();
  registry.registerValue('a', 'testValue');
  registry.remove('a');
  expect(registry.get('a')).toBeUndefined();
});
test('Registry .remove(key) does not throw error if the key does not exist', () => {
  const registry = new Registry();
  expect(() => registry.remove('a')).not.toThrow();
});
test('Registry .remove(key) returns itself', () => {
  const registry = new Registry();
  registry.registerValue('a', 'testValue');
  expect(registry.remove('a')).toBe(registry);
});

test('Registry config.overwritePolicy =ALLOW .registerValue(key, value) registers normally', () => {
  const registry = new Registry();
  registry.registerValue('a', 'testValue');
  expect(() => registry.registerValue('a', 'testValue2')).not.toThrow();
  expect(registry.get('a')).toEqual('testValue2');
  expect(console.warn).not.toHaveBeenCalled();
});

test('Registry config.overwritePolicy =ALLOW .registerLoader(key, loader) registers normally', () => {
  const registry = new Registry();
  registry.registerLoader('a', () => 'testValue');
  expect(() => registry.registerLoader('a', () => 'testValue2')).not.toThrow();
  expect(registry.get('a')).toEqual('testValue2');
  expect(console.warn).not.toHaveBeenCalled();
});

test('Registry config.overwritePolicy =WARN .registerValue(key, value) warns when overwrite', () => {
  const registry = new Registry({
    overwritePolicy: OverwritePolicy.Warn,
  });
  registry.registerValue('a', 'testValue');
  expect(() => registry.registerValue('a', 'testValue2')).not.toThrow();
  expect(registry.get('a')).toEqual('testValue2');
  expect(console.warn).toHaveBeenCalled();
});

test('Registry config.overwritePolicy =WARN .registerLoader(key, loader) warns when overwrite', () => {
  const registry = new Registry({
    overwritePolicy: OverwritePolicy.Warn,
  });
  registry.registerLoader('a', () => 'testValue');
  expect(() => registry.registerLoader('a', () => 'testValue2')).not.toThrow();
  expect(registry.get('a')).toEqual('testValue2');
  expect(console.warn).toHaveBeenCalled();
});

test('Registry config.overwritePolicy =PROHIBIT .registerValue(key, value) throws error when overwrite', () => {
  const registry = new Registry({
    overwritePolicy: OverwritePolicy.Prohibit,
  });
  registry.registerValue('a', 'testValue');
  expect(() => registry.registerValue('a', 'testValue2')).toThrow();
});

test('Registry config.overwritePolicy =PROHIBIT .registerLoader(key, loader) warns when overwrite', () => {
  const registry = new Registry({
    overwritePolicy: OverwritePolicy.Prohibit,
  });
  registry.registerLoader('a', () => 'testValue');
  expect(() => registry.registerLoader('a', () => 'testValue2')).toThrow();
});

let listenedRegistry = new Registry();
let listener = jest.fn();
const setupListener = () => {
  listenedRegistry = new Registry();
  listener = jest.fn();
  listenedRegistry.addListener(listener);
};

test('Registry listeners calls the listener when a value is registered', () => {
  setupListener();
  listenedRegistry.registerValue('foo', 'bar');
  expect(listener).toHaveBeenCalledWith(['foo']);
});

test('Registry listeners calls the listener when a loader is registered', () => {
  setupListener();
  listenedRegistry.registerLoader('foo', () => 'bar');
  expect(listener).toHaveBeenCalledWith(['foo']);
});

test('Registry listeners calls the listener when a value is overridden', () => {
  setupListener();
  listenedRegistry.registerValue('foo', 'bar');
  listener.mockClear();
  listenedRegistry.registerValue('foo', 'baz');
  expect(listener).toHaveBeenCalledWith(['foo']);
});

test('Registry listeners calls the listener when a value is removed', () => {
  setupListener();
  listenedRegistry.registerValue('foo', 'bar');
  listener.mockClear();
  listenedRegistry.remove('foo');
  expect(listener).toHaveBeenCalledWith(['foo']);
});

test('Registry listeners does not call the listener when a value is not actually removed', () => {
  setupListener();
  listenedRegistry.remove('foo');
  expect(listener).not.toHaveBeenCalled();
});

test('Registry listeners calls the listener when registry is cleared', () => {
  setupListener();
  listenedRegistry.registerValue('foo', 'bar');
  listenedRegistry.registerLoader('fluz', () => 'baz');
  listener.mockClear();
  listenedRegistry.clear();
  expect(listener).toHaveBeenCalledWith(['foo', 'fluz']);
});

test('Registry listeners removes listeners correctly', () => {
  setupListener();
  listenedRegistry.removeListener(listener);
  listenedRegistry.registerValue('foo', 'bar');
  expect(listener).not.toHaveBeenCalled();
});

test('Registry listeners with a broken listener keeps working', () => {
  setupListener();
  const errorListener = jest.fn().mockImplementation(() => {
    throw new Error('test error');
  });
  const lastListener = jest.fn();

  listenedRegistry.addListener(errorListener);
  listenedRegistry.addListener(lastListener);
  listenedRegistry.registerValue('foo', 'bar');

  expect(listener).toHaveBeenCalledWith(['foo']);
  expect(errorListener).toHaveBeenCalledWith(['foo']);
  expect(lastListener).toHaveBeenCalledWith(['foo']);
  expect(console.error).toHaveBeenCalled();
});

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

import { Registry, RegistryWithDefaultKey } from '@superset-ui/core';

let registry: RegistryWithDefaultKey<number>;

beforeEach(() => {
  registry = new RegistryWithDefaultKey();
});

test('RegistryWithDefaultKey exists', () => {
  expect(RegistryWithDefaultKey).toBeDefined();
});

test('RegistryWithDefaultKey new RegistryWithDefaultKey(config) returns a class that extends from Registry', () => {
  expect(registry).toBeInstanceOf(Registry);
});

test('RegistryWithDefaultKey .clear() also resets default key', () => {
  registry.setDefaultKey('abc');
  registry.clear();
  expect(registry.getDefaultKey()).toBeUndefined();
});
test('RegistryWithDefaultKey .clear() returns itself', () => {
  expect(registry.clear()).toBe(registry);
});

const registerDefaultValues = () => {
  registry
    .registerValue('abc', 100)
    .registerValue('def', 200)
    .setDefaultKey('abc');
};
test('RegistryWithDefaultKey .get() .get() returns value from default key', () => {
  registerDefaultValues();
  expect(registry.get()).toEqual(100);
});
test('RegistryWithDefaultKey .get() .get(key) returns value from specified key', () => {
  registerDefaultValues();
  expect(registry.get('def')).toEqual(200);
});
test('RegistryWithDefaultKey .get() returns undefined if no key was given and there is no default key', () => {
  registerDefaultValues();
  registry.clearDefaultKey();
  expect(registry.get()).toBeUndefined();
});

test('RegistryWithDefaultKey .getDefaultKey() returns defaultKey', () => {
  registry.setDefaultKey('abc');
  expect(registry.getDefaultKey()).toEqual('abc');
});

test('RegistryWithDefaultKey .setDefaultKey(key) set the default key', () => {
  registry.setDefaultKey('abc');
  expect(registry.defaultKey).toEqual('abc');
});
test('RegistryWithDefaultKey .setDefaultKey(key) returns itself', () => {
  expect(registry.setDefaultKey('ghi')).toBe(registry);
});

test('RegistryWithDefaultKey .clearDefaultKey() set the default key to undefined', () => {
  registry.clearDefaultKey();
  expect(registry.defaultKey).toBeUndefined();
});
test('RegistryWithDefaultKey .clearDefaultKey() returns itself', () => {
  expect(registry.clearDefaultKey()).toBe(registry);
});

test('RegistryWithDefaultKey config.defaultKey when not set After creation, default key is undefined', () => {
  expect(registry.defaultKey).toBeUndefined();
});
test('RegistryWithDefaultKey config.defaultKey when not set .clear() reset defaultKey to undefined', () => {
  registry.setDefaultKey('abc');
  registry.clear();
  expect(registry.getDefaultKey()).toBeUndefined();
});

const initialDefaultKeyRegistry = new RegistryWithDefaultKey({
  initialDefaultKey: 'def',
});
test('RegistryWithDefaultKey config.defaultKey when config.initialDefaultKey is set After creation, default key is undefined', () => {
  expect(initialDefaultKeyRegistry.defaultKey).toEqual('def');
});
test('RegistryWithDefaultKey config.defaultKey when config.initialDefaultKey is set .clear() reset defaultKey to this config.defaultKey', () => {
  initialDefaultKeyRegistry.setDefaultKey('abc');
  initialDefaultKeyRegistry.clear();
  expect(initialDefaultKeyRegistry.getDefaultKey()).toEqual('def');
});

const firstItemDefaultRegistry = new RegistryWithDefaultKey({
  setFirstItemAsDefault: true,
});
const clearFirstItemDefaultRegistry = () => {
  firstItemDefaultRegistry.clear();
};

test('RegistryWithDefaultKey config.setFirstItemAsDefault when true .registerValue(key, value) sets the default key to this key if default key is not set', () => {
  clearFirstItemDefaultRegistry();
  firstItemDefaultRegistry.registerValue('abc', 100);
  expect(firstItemDefaultRegistry.getDefaultKey()).toEqual('abc');
});
test('RegistryWithDefaultKey config.setFirstItemAsDefault when true .registerValue(key, value) does not modify the default key if already set', () => {
  clearFirstItemDefaultRegistry();
  firstItemDefaultRegistry.setDefaultKey('def').registerValue('abc', 100);
  expect(firstItemDefaultRegistry.getDefaultKey()).toEqual('def');
});
test('RegistryWithDefaultKey config.setFirstItemAsDefault when true .registerValue(key, value) returns itself', () => {
  clearFirstItemDefaultRegistry();
  expect(firstItemDefaultRegistry.registerValue('ghi', 300)).toBe(
    firstItemDefaultRegistry,
  );
});

test('RegistryWithDefaultKey config.setFirstItemAsDefault when true .registerLoader(key, loader) sets the default key to this key if default key is not set', () => {
  clearFirstItemDefaultRegistry();
  firstItemDefaultRegistry.registerLoader('abc', () => 100);
  expect(firstItemDefaultRegistry.getDefaultKey()).toEqual('abc');
});
test('RegistryWithDefaultKey config.setFirstItemAsDefault when true .registerLoader(key, loader) does not modify the default key if already set', () => {
  clearFirstItemDefaultRegistry();
  firstItemDefaultRegistry
    .setDefaultKey('def')
    .registerLoader('abc', () => 100);
  expect(firstItemDefaultRegistry.getDefaultKey()).toEqual('def');
});
test('RegistryWithDefaultKey config.setFirstItemAsDefault when true .registerLoader(key, loader) returns itself', () => {
  clearFirstItemDefaultRegistry();
  expect(firstItemDefaultRegistry.registerLoader('ghi', () => 300)).toBe(
    firstItemDefaultRegistry,
  );
});

const noFirstItemDefaultRegistry = new RegistryWithDefaultKey({
  setFirstItemAsDefault: false,
});
const clearNoFirstItemDefaultRegistry = () => {
  noFirstItemDefaultRegistry.clear();
};

test('RegistryWithDefaultKey config.setFirstItemAsDefault when false .registerValue(key, value) does not modify default key', () => {
  clearNoFirstItemDefaultRegistry();
  noFirstItemDefaultRegistry.registerValue('abc', 100);
  expect(noFirstItemDefaultRegistry.defaultKey).toBeUndefined();
  noFirstItemDefaultRegistry.setDefaultKey('def');
  noFirstItemDefaultRegistry.registerValue('ghi', 300);
  expect(noFirstItemDefaultRegistry.defaultKey).toEqual('def');
});
test('RegistryWithDefaultKey config.setFirstItemAsDefault when false .registerValue(key, value) returns itself', () => {
  clearNoFirstItemDefaultRegistry();
  expect(noFirstItemDefaultRegistry.registerValue('ghi', 300)).toBe(
    noFirstItemDefaultRegistry,
  );
});

test('RegistryWithDefaultKey config.setFirstItemAsDefault when false .registerLoader(key, loader) does not modify default key', () => {
  clearNoFirstItemDefaultRegistry();
  noFirstItemDefaultRegistry.registerValue('abc', () => 100);
  expect(noFirstItemDefaultRegistry.defaultKey).toBeUndefined();
  noFirstItemDefaultRegistry.setDefaultKey('def');
  noFirstItemDefaultRegistry.registerValue('ghi', () => 300);
  expect(noFirstItemDefaultRegistry.defaultKey).toEqual('def');
});
test('RegistryWithDefaultKey config.setFirstItemAsDefault when false .registerLoader(key, loader) returns itself', () => {
  clearNoFirstItemDefaultRegistry();
  expect(noFirstItemDefaultRegistry.registerLoader('ghi', () => 300)).toBe(
    noFirstItemDefaultRegistry,
  );
});

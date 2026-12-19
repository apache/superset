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
import {
  clearNativeFilterLoadError,
  getNativeFilterLoadErrors,
  markNativeFilterLoadError,
  subscribeNativeFilterLoadErrors,
} from './nativeFilterLoadErrors';

afterEach(() => {
  clearNativeFilterLoadError('NATIVE_FILTER-1');
  clearNativeFilterLoadError('NATIVE_FILTER-2');
});

test('records and clears a failed filter, with a new set on each change', () => {
  const before = getNativeFilterLoadErrors();
  markNativeFilterLoadError('NATIVE_FILTER-1');
  const marked = getNativeFilterLoadErrors();
  expect(marked).not.toBe(before);
  expect(marked.has('NATIVE_FILTER-1')).toBe(true);

  clearNativeFilterLoadError('NATIVE_FILTER-1');
  expect(getNativeFilterLoadErrors()).not.toBe(marked);
  expect(getNativeFilterLoadErrors().has('NATIVE_FILTER-1')).toBe(false);
});

test('notifies listeners only when the set changes', () => {
  const listener = jest.fn();
  const unsubscribe = subscribeNativeFilterLoadErrors(listener);

  markNativeFilterLoadError('NATIVE_FILTER-1');
  markNativeFilterLoadError('NATIVE_FILTER-1');
  clearNativeFilterLoadError('NATIVE_FILTER-2');
  expect(listener).toHaveBeenCalledTimes(1);

  unsubscribe();
  markNativeFilterLoadError('NATIVE_FILTER-2');
  expect(listener).toHaveBeenCalledTimes(1);
});

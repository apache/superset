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
import { renderHook } from '@testing-library/react';
import useEventCallback from './useEventCallback';

const renderSuffixer = () =>
  renderHook(
    ({ suffix }) => useEventCallback((value: string) => `${value}${suffix}`),
    { initialProps: { suffix: 'a' } },
  );

test('returns the same function on every render', () => {
  const { result, rerender } = renderSuffixer();
  const first = result.current;

  rerender({ suffix: 'b' });

  expect(result.current).toBe(first);
});

test('calls the latest callback with its arguments and returns its result', () => {
  const { result, rerender } = renderSuffixer();
  const first = result.current;
  expect(first('x')).toBe('xa');

  rerender({ suffix: 'b' });

  expect(first('x')).toBe('xb');
});

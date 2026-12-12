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
import { fireEvent, renderHook } from '@testing-library/react';
import { useEscapeToClose } from './useEscapeToClose';

const pressEscape = () => fireEvent.keyDown(document, { key: 'Escape' });

test('calls onClose when Escape is pressed while open', () => {
  const onClose = jest.fn();
  renderHook(() => useEscapeToClose(true, onClose));
  pressEscape();
  expect(onClose).toHaveBeenCalledTimes(1);
});

test('ignores Escape while closed and other keys while open', () => {
  const onClose = jest.fn();
  const { rerender } = renderHook(
    ({ open }) => useEscapeToClose(open, onClose),
    {
      initialProps: { open: false },
    },
  );
  pressEscape();
  rerender({ open: true });
  fireEvent.keyDown(document, { key: 'Enter' });
  expect(onClose).not.toHaveBeenCalled();
});

test('stops listening after unmount', () => {
  const onClose = jest.fn();
  const { unmount } = renderHook(() => useEscapeToClose(true, onClose));
  unmount();
  pressEscape();
  expect(onClose).not.toHaveBeenCalled();
});

test('closes only the most recently opened surface per Escape', () => {
  const outer = jest.fn();
  const inner = jest.fn();
  renderHook(() => useEscapeToClose(true, outer));
  const innerHook = renderHook(() => useEscapeToClose(true, inner));

  pressEscape();
  expect(inner).toHaveBeenCalledTimes(1);
  expect(outer).not.toHaveBeenCalled();

  innerHook.unmount();
  pressEscape();
  expect(outer).toHaveBeenCalledTimes(1);
});

test('keeps Escape from reaching window-level listeners such as antd modals', () => {
  const windowListener = jest.fn();
  window.addEventListener('keydown', windowListener);
  renderHook(() => useEscapeToClose(true, jest.fn()));
  pressEscape();
  expect(windowListener).not.toHaveBeenCalled();
  window.removeEventListener('keydown', windowListener);
});

test('leaves an Escape that an inner element already handled alone', () => {
  const onClose = jest.fn();
  renderHook(() => useEscapeToClose(true, onClose));
  const input = document.createElement('input');
  input.addEventListener('keydown', event => event.preventDefault());
  document.body.appendChild(input);
  fireEvent.keyDown(input, { key: 'Escape' });
  expect(onClose).not.toHaveBeenCalled();
  input.remove();
});

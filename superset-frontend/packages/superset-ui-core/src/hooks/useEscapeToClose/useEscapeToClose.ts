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
import { useEffect, useRef } from 'react';

type EscapeHandler = { current: (event: KeyboardEvent) => void };

// Handlers of every open surface, innermost (most recently opened) last.
const stack: EscapeHandler[] = [];

function onDocumentKeyDown(event: KeyboardEvent) {
  if (
    event.key !== 'Escape' ||
    event.defaultPrevented ||
    event.isComposing ||
    stack.length === 0
  ) {
    return;
  }
  // Only the innermost surface closes. Stopping propagation here keeps the
  // event from reaching window-level listeners, which is where antd Modal /
  // Drawer listen for Escape, so a popover inside a modal closes on its own.
  event.stopPropagation();
  stack[stack.length - 1].current(event);
}

/**
 * Calls `onClose` when Escape is pressed while `open` is true, so hover or
 * click-triggered content can be dismissed from the keyboard (WCAG 1.4.13).
 *
 * When several surfaces using this hook are open at once, one Escape closes
 * only the most recently opened one, and surrounding antd modals stay open.
 */
export function useEscapeToClose(
  open: boolean,
  onClose: (event: KeyboardEvent) => void,
): void {
  const handlerRef = useRef(onClose);
  handlerRef.current = onClose;

  useEffect(() => {
    if (!open) return undefined;
    const handler: EscapeHandler = handlerRef;
    if (stack.length === 0) {
      document.addEventListener('keydown', onDocumentKeyDown);
    }
    stack.push(handler);
    return () => {
      const index = stack.indexOf(handler);
      if (index !== -1) stack.splice(index, 1);
      if (stack.length === 0) {
        document.removeEventListener('keydown', onDocumentKeyDown);
      }
    };
  }, [open]);
}

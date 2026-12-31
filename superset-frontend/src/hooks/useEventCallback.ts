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
import { useRef, useCallback, useLayoutEffect } from 'react';

type Fn<ARGS extends any[], R> = (...args: ARGS) => R;

/**
 * Returns a function that never changes and always calls the latest `fn`.
 * Use it for a handler that is passed to a child or kept in a memoized value,
 * when a new function would redo expensive work there.
 *
 * This is not an Effect Event. A function from `useEffectEvent` may only be
 * called from Effects, and React's own `useEffectEvent` returns a new function
 * on every render.
 * @example
 * const handleChange = useEventCallback((value: string) => onChange(id, value));
 *
 * const columns = useMemo(() => buildColumns(handleChange), [handleChange]);
 * // ^ handleChange never changes, so a new id or onChange doesn't rebuild columns
 */
// inlined from use-event-callback
export default function useEventCallback<A extends any[], R>(
  fn: Fn<A, R>,
): Fn<A, R> {
  const ref = useRef(fn);
  useLayoutEffect(() => {
    ref.current = fn;
  });
  return useCallback((...args: A) => ref.current(...args), []) as Fn<A, R>;
}

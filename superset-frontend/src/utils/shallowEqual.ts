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
import { shallowEqual as reduxShallowEqual } from 'react-redux';

/**
 * Generic wrapper around react-redux's `shallowEqual` for use as a
 * `useSelector` equality function.
 *
 * react-redux 8 types `shallowEqual` as `(objA: any, objB: any) => boolean`,
 * and its plain `useSelector` hook infers the selected type from both the
 * selector and the equality function. The `any` parameters win that
 * inference, so `useSelector(selector, shallowEqual)` silently returns `any`.
 * A generic signature contributes no inference candidate, which keeps the
 * selected type inferred from the selector.
 */
export const shallowEqual = <T>(a: T, b: T): boolean => reduxShallowEqual(a, b);

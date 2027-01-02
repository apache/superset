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

/**
 * Automatic JSX runtime for the `css` prop, built on the host's emotion
 * (`theme.jsx`, emotion's classic `jsx`) so styles go through the host's
 * cache rather than a second, unthemed copy bundled into the extension.
 */
import { Fragment, type ElementType } from 'react';
import { theme } from '@apache-superset/core';

export { Fragment };

export function jsx(
  type: ElementType,
  props: Record<string, unknown>,
  key?: string | number,
) {
  // With no extra arguments, createElement keeps `props.children` as is.
  return theme.jsx(type, key === undefined ? props : { ...props, key });
}

export const jsxs = jsx;

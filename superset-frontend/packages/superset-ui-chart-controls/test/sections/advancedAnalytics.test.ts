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
import { ControlPanelState, sections } from '../../src';

const disabledWith = (
  controls: Record<string, unknown>,
  ...args: string[]
): boolean =>
  sections.getLinearTrendProps(
    {
      controls: Object.fromEntries(
        Object.entries(controls).map(([name, value]) => [name, { value }]),
      ),
    } as unknown as ControlPanelState,
    ...args,
  ).disabled;

test('the trend line is available unless values are stacked or rebased', () => {
  expect(disabledWith({})).toBe(false);
  expect(disabledWith({ stack: null, rebase_percent_change: false })).toBe(
    false,
  );
  expect(disabledWith({ stack: 'Stack' })).toBe(true);
  expect(disabledWith({ rebase_percent_change: true })).toBe(true);
});

test('the trend line follows the stack control it is given', () => {
  expect(disabledWith({ stack: true, stackB: false }, 'stackB')).toBe(false);
  expect(disabledWith({ stack: false, stackB: true }, 'stackB')).toBe(true);
});

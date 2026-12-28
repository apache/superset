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
import { render, userEvent, screen, waitFor } from '@superset-ui/core/spec';
import { AsyncSelect, Select } from '.';
import * as utils from './utils';

const { countPopupRows, getPopupPlacement } = utils;

const ARIA_LABEL = 'Test';
const options = [
  { label: 'One', value: 1 },
  { label: 'Two', value: 2 },
  { label: 'Three', value: 3 },
];
const loadOptions = async () => ({
  data: options,
  totalCount: options.length,
});

test.each([
  [
    'Select',
    () => <Select ariaLabel={ARIA_LABEL} options={options} mode="multiple" />,
  ],
  [
    'AsyncSelect',
    () => (
      <AsyncSelect
        ariaLabel={ARIA_LABEL}
        options={loadOptions}
        mode="multiple"
      />
    ),
  ],
] as const)(
  '%s computes the popup placement when it opens',
  async (_name, renderSelect) => {
    // Guards the call site only. jsdom cannot assert the final popup class,
    // because antd re-aligns the popup against a zero layout.
    const spy = jest.spyOn(utils, 'getPopupPlacement');
    render(renderSelect());
    await userEvent.click(screen.getByRole('combobox', { name: ARIA_LABEL }));
    await waitFor(() => expect(spy).toHaveBeenCalled());
    spy.mockRestore();
  },
);

const rect = (top: number, bottom: number) => ({ top, bottom }) as DOMRect;

// jsdom has no layout, and antd re-aligns the popup against the (zero-size)
// viewport, so placement is covered at the helper level below and was
// checked in a real browser.
const buildModal = (
  modalTop: number,
  triggerTop: number,
  footerTop: number,
) => {
  const modal = document.createElement('div');
  modal.className = 'ant-modal-container';
  modal.innerHTML =
    '<div class="wrap"><div class="ant-select"></div></div><div class="ant-modal-footer"></div>';
  const container = modal.querySelector('.wrap') as HTMLElement;
  const trigger = modal.querySelector('.ant-select') as HTMLElement;
  const footer = modal.querySelector('.ant-modal-footer') as HTMLElement;
  modal.getBoundingClientRect = () => rect(modalTop, footerTop + 60);
  trigger.getBoundingClientRect = () => rect(triggerTop, triggerTop + 32);
  footer.getBoundingClientRect = () => rect(footerTop, footerTop + 60);
  return container;
};

test('getPopupPlacement opens upward when the popup would cover the modal footer', () => {
  expect(getPopupPlacement(buildModal(0, 400, 480), 3)).toBe('topLeft');
});

test('getPopupPlacement mirrors the upward placement for RTL', () => {
  expect(getPopupPlacement(buildModal(0, 400, 480), 3, 'rtl')).toBe('topRight');
});

test('getPopupPlacement keeps the default when the popup fits above the footer', () => {
  // 3 options need ~144px; 400px of room below the trigger.
  expect(getPopupPlacement(buildModal(0, 48, 480), 3)).toBeUndefined();
});

test('getPopupPlacement keeps the default when the modal has less room above', () => {
  // Plenty of viewport above, but the trigger sits near the modal's top.
  expect(getPopupPlacement(buildModal(380, 400, 480), 3)).toBeUndefined();
});

test('getPopupPlacement keeps the default outside a modal', () => {
  const container = document.createElement('div');
  container.innerHTML = '<div class="ant-select"></div>';
  expect(getPopupPlacement(container, 3)).toBeUndefined();
});

test('countPopupRows counts group headers, nested options and helper text', () => {
  const grouped = [
    {
      label: 'Group A',
      options: [
        { label: 'a1', value: 'a1' },
        { label: 'a2', value: 'a2' },
      ],
    },
    { label: 'Solo', value: 'solo' },
  ];
  expect(countPopupRows(grouped)).toBe(4);
  expect(countPopupRows(grouped, 'Pick some')).toBe(5);
  expect(countPopupRows([])).toBe(0);
});

test('getPopupPlacement flips for a grouped list that would cover the footer', () => {
  // Two groups of five need ~12 rows; only 200px between trigger and footer.
  const groups = ['A', 'B'].map(g => ({
    label: g,
    options: [1, 2, 3, 4, 5].map(i => ({
      label: `${g}${i}`,
      value: `${g}${i}`,
    })),
  }));
  expect(
    getPopupPlacement(buildModal(0, 248, 480), groups.length),
  ).toBeUndefined();
  expect(
    getPopupPlacement(buildModal(0, 248, 480), countPopupRows(groups)),
  ).toBe('topLeft');
});

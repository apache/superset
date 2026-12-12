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
import { ReactElement } from 'react';
import { ConfigProvider, Modal } from 'antd';
import {
  fireEvent,
  render,
  userEvent,
  screen,
  waitFor,
} from '@superset-ui/core/spec';
import { AsyncSelect, Select } from '.';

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

const inModal = (select: ReactElement, onCancel?: () => void) => (
  <Modal
    open
    title="Modal"
    transitionName=""
    maskTransitionName=""
    onCancel={onCancel}
  >
    {select}
  </Modal>
);

const openPopup = async () => {
  await userEvent.click(screen.getByRole('combobox', { name: ARIA_LABEL }));
  await waitFor(() =>
    expect(document.querySelector('.ant-select-dropdown')).toBeInTheDocument(),
  );
};

const isPopupOpen = () =>
  Boolean(
    document.querySelector(
      '.ant-select-dropdown:not(.ant-select-dropdown-hidden)',
    ),
  );

const multiSelects = [
  [
    'Select',
    (extra: Record<string, unknown> = {}) => (
      <Select
        ariaLabel={ARIA_LABEL}
        options={options}
        mode="multiple"
        {...extra}
      />
    ),
  ],
  [
    'AsyncSelect',
    (extra: Record<string, unknown> = {}) => (
      <AsyncSelect
        ariaLabel={ARIA_LABEL}
        options={loadOptions}
        mode="multiple"
        {...extra}
      />
    ),
  ],
] as const;

test.each(multiSelects)(
  '%s multi-select in a modal: "Done" closes the popup and keeps the selection',
  async (_name, renderSelect) => {
    const onCancel = jest.fn();
    render(inModal(renderSelect(), onCancel));
    await openPopup();
    await userEvent.click(await screen.findByText('One'));
    await waitFor(() => expect(isPopupOpen()).toBe(true));

    await userEvent.click(screen.getByRole('button', { name: 'Done' }));

    await waitFor(() => expect(isPopupOpen()).toBe(false));
    expect(
      document.querySelector('.ant-select-selection-item'),
    ).toHaveTextContent('One');
    expect(onCancel).not.toHaveBeenCalled();
  },
);

test.each(multiSelects)(
  '%s multi-select outside a modal has no "Done" action',
  async (_name, renderSelect) => {
    render(renderSelect());
    await openPopup();
    await screen.findByText('One');
    expect(
      screen.queryByRole('button', { name: 'Done' }),
    ).not.toBeInTheDocument();
  },
);

test.each([
  ['Select', () => <Select ariaLabel={ARIA_LABEL} options={options} />],
  [
    'AsyncSelect',
    () => <AsyncSelect ariaLabel={ARIA_LABEL} options={loadOptions} />,
  ],
] as const)(
  '%s single-select in a modal has no "Done" action',
  async (_name, renderSelect) => {
    render(inModal(renderSelect()));
    await openPopup();
    await screen.findByText('One');
    expect(
      screen.queryByRole('button', { name: 'Done' }),
    ).not.toBeInTheDocument();
  },
);

const clickDone = async () => {
  await userEvent.click(await screen.findByRole('button', { name: 'Done' }));
  await waitFor(() => expect(isPopupOpen()).toBe(false));
};

test.each(multiSelects)(
  '%s "Done" reports the close through onOpenChange',
  async (_name, renderSelect) => {
    const onOpenChange = jest.fn();
    render(inModal(renderSelect({ onOpenChange })));
    await openPopup();
    await clickDone();
    expect(onOpenChange).toHaveBeenLastCalledWith(false);
  },
);

test.each(multiSelects)(
  '%s in a modal still closes on Esc without closing the modal',
  async (_name, renderSelect) => {
    const onCancel = jest.fn();
    render(inModal(renderSelect(), onCancel));
    await openPopup();
    // As in Select.test.tsx, userEvent's {Escape} isn't picked up by rc-select
    // under jsdom, so dispatch the key event directly.
    fireEvent.keyDown(screen.getByRole('combobox', { name: ARIA_LABEL }), {
      key: 'Escape',
      code: 'Escape',
      keyCode: 27,
    });
    await waitFor(() => expect(isPopupOpen()).toBe(false));
    expect(onCancel).not.toHaveBeenCalled();
  },
);

test.each(multiSelects)(
  '%s in a modal still closes on a click elsewhere in the modal',
  async (_name, renderSelect) => {
    const onCancel = jest.fn();
    render(inModal(renderSelect(), onCancel));
    await openPopup();
    await userEvent.click(screen.getByText('Modal'));
    await waitFor(() => expect(isPopupOpen()).toBe(false));
    expect(onCancel).not.toHaveBeenCalled();
  },
);

test.each(multiSelects)(
  '%s reopens on click after "Done"',
  async (_name, renderSelect) => {
    render(inModal(renderSelect()));
    await openPopup();
    await clickDone();
    await userEvent.click(screen.getByRole('combobox', { name: ARIA_LABEL }));
    await waitFor(() => expect(isPopupOpen()).toBe(true));
  },
);

test.each(multiSelects)(
  '%s reopens on typing after "Done"',
  async (_name, renderSelect) => {
    render(inModal(renderSelect()));
    await openPopup();
    await clickDone();
    await userEvent.type(
      screen.getByRole('combobox', { name: ARIA_LABEL }),
      'T',
    );
    await waitFor(() => expect(isPopupOpen()).toBe(true));
  },
);

test.each(multiSelects)(
  '%s in a modal closes when disabled while open and stays closed when re-enabled',
  async (_name, renderSelect) => {
    const onOpenChange = jest.fn();
    const { rerender } = render(inModal(renderSelect({ onOpenChange })));
    await openPopup();
    rerender(inModal(renderSelect({ onOpenChange, disabled: true })));
    await waitFor(() => expect(onOpenChange).toHaveBeenLastCalledWith(false));
    rerender(inModal(renderSelect({ onOpenChange })));
    await waitFor(() => expect(isPopupOpen()).toBe(false));
  },
);

test.each(multiSelects)(
  '%s in a modal closes when antd context disables it and stays closed when re-enabled',
  async (_name, renderSelect) => {
    const onOpenChange = jest.fn();
    const tree = (componentDisabled: boolean) => (
      <ConfigProvider componentDisabled={componentDisabled}>
        {inModal(renderSelect({ onOpenChange }))}
      </ConfigProvider>
    );
    const { rerender } = render(tree(false));
    await openPopup();
    rerender(tree(true));
    await waitFor(() => expect(onOpenChange).toHaveBeenLastCalledWith(false));
    rerender(tree(false));
    await waitFor(() => expect(isPopupOpen()).toBe(false));
  },
);

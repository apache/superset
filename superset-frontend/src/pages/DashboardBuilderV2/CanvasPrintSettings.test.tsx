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

import userEvent from '@testing-library/user-event';
import { render, screen } from 'spec/helpers/testing-library';
import CanvasPrintSettings from './CanvasPrintSettings';
import { defaultPrintSettings } from './useCanvasPrintPreview';

/** Exercise individual millimetre fields from the linked inches defaults. */
async function separateMarginsInMillimetres() {
  for (const checkbox of screen.getAllByRole('checkbox')) {
    if ((checkbox as HTMLInputElement).checked) await userEvent.click(checkbox);
  }
  await userEvent.click(screen.getByRole('combobox', { name: 'Margin units' }));
  await userEvent.click(await screen.findByText('Millimetres (mm)'));
}

test('defaults to one inch on all sides with both checkboxes checked', () => {
  const settings = defaultPrintSettings(32);
  expect(settings.marginsMm).toEqual({
    top: 25.4,
    bottom: 25.4,
    left: 25.4,
    right: 25.4,
  });
  render(
    <CanvasPrintSettings
      initialSettings={settings}
      disabled={false}
      onChange={jest.fn()}
    />,
  );
  screen
    .getAllByRole('checkbox')
    .forEach(checkbox => expect(checkbox).toBeChecked());
  expect(screen.getAllByRole('spinbutton')).toHaveLength(1);
  expect(
    screen.getByRole('spinbutton', { name: 'All margins (in)' }),
  ).toHaveValue('1.00');
});

test('blank margins invalidate settings instead of becoming zero', async () => {
  const onChange = jest.fn();
  render(
    <CanvasPrintSettings
      initialSettings={defaultPrintSettings(32)}
      disabled={false}
      onChange={onChange}
    />,
  );
  await separateMarginsInMillimetres();
  const field = screen.getByRole('spinbutton', { name: 'Left margin (mm)' });
  await userEvent.clear(field);
  expect(onChange).toHaveBeenLastCalledWith(undefined);
  await userEvent.type(field, '0');
  expect(onChange).toHaveBeenLastCalledWith(
    expect.objectContaining({
      marginsMm: { top: 25.4, right: 25.4, bottom: 25.4, left: 0 },
    }),
  );
});

test('margins that consume the page invalidate settings', async () => {
  const onChange = jest.fn();
  render(
    <CanvasPrintSettings
      initialSettings={defaultPrintSettings(32)}
      disabled={false}
      onChange={onChange}
    />,
  );
  await separateMarginsInMillimetres();
  const field = screen.getByRole('spinbutton', { name: 'Left margin (mm)' });
  await userEvent.clear(field);
  await userEvent.type(field, '210');
  expect(onChange).toHaveBeenLastCalledWith(undefined);
});

test('settings controls are disabled while generating', () => {
  render(
    <CanvasPrintSettings
      initialSettings={defaultPrintSettings(32)}
      disabled
      onChange={jest.fn()}
    />,
  );
  screen
    .getAllByRole('spinbutton')
    .forEach(field => expect(field).toBeDisabled());
  screen.getAllByRole('checkbox', { name: /^Link / }).forEach(button => {
    expect(button).toBeDisabled();
  });
});

test('inches are converted to millimetres without changing the request contract', async () => {
  const onChange = jest.fn();
  render(
    <CanvasPrintSettings
      initialSettings={defaultPrintSettings(32)}
      disabled={false}
      onChange={onChange}
    />,
  );
  await separateMarginsInMillimetres();
  await userEvent.click(screen.getByRole('combobox', { name: 'Margin units' }));
  await userEvent.click(await screen.findByText('Inches (in)'));
  // Changing display units alone must not invalidate the existing PDF.
  expect(onChange).not.toHaveBeenCalled();
  const field = screen.getByRole('spinbutton', { name: 'Left margin (in)' });
  await userEvent.clear(field);
  await userEvent.type(field, '1');
  expect(onChange).toHaveBeenLastCalledWith(
    expect.objectContaining({
      marginsMm: { top: 25.4, right: 25.4, bottom: 25.4, left: 25.4 },
    }),
  );
});

test.each([
  [
    'top and bottom',
    'Top and bottom margins (mm)',
    'Top margin (mm)',
    'Bottom margin (mm)',
    { top: 20, bottom: 20, left: 25.4, right: 25.4 },
  ],
  [
    'left and right',
    'Left and right margins (mm)',
    'Left margin (mm)',
    'Right margin (mm)',
    { top: 25.4, bottom: 25.4, left: 20, right: 20 },
  ],
])(
  'links %s into one editable field and can separate them',
  async (pair, combinedLabel, firstLabel, secondLabel, expected) => {
    const onChange = jest.fn();
    render(
      <CanvasPrintSettings
        initialSettings={defaultPrintSettings(32)}
        disabled={false}
        onChange={onChange}
      />,
    );
    await separateMarginsInMillimetres();
    await userEvent.click(
      screen.getByRole('checkbox', { name: `Link ${pair}` }),
    );
    expect(
      screen.queryByRole('spinbutton', { name: secondLabel as string }),
    ).not.toBeInTheDocument();
    const combined = screen.getByRole('spinbutton', {
      name: combinedLabel as string,
    });
    await userEvent.clear(combined);
    expect(onChange).toHaveBeenLastCalledWith(undefined);
    await userEvent.type(combined, '20');
    expect(onChange).toHaveBeenLastCalledWith(
      expect.objectContaining({ marginsMm: expected }),
    );
    await userEvent.click(
      screen.getByRole('checkbox', { name: `Link ${pair}` }),
    );
    expect(
      screen.getByRole('spinbutton', { name: firstLabel as string }),
    ).toHaveValue('20');
    expect(
      screen.getByRole('spinbutton', { name: secondLabel as string }),
    ).toHaveValue('20');
  },
);

test('linking unequal margins uses top and left as the shared values', async () => {
  const onChange = jest.fn();
  render(
    <CanvasPrintSettings
      initialSettings={{
        ...defaultPrintSettings(32),
        marginsMm: { top: 12, bottom: 22, left: 15, right: 25 },
      }}
      disabled={false}
      onChange={onChange}
    />,
  );
  await userEvent.click(
    screen.getByRole('checkbox', { name: 'Link top and bottom' }),
  );
  await userEvent.click(
    screen.getByRole('checkbox', { name: 'Link left and right' }),
  );
  expect(onChange).toHaveBeenLastCalledWith(
    expect.objectContaining({
      marginsMm: { top: 12, bottom: 12, left: 12, right: 12 },
    }),
  );
});

test.each([
  ['Link top and bottom', 'Link left and right'],
  ['Link left and right', 'Link top and bottom'],
])(
  'both checkboxes collapse to one all-margins input (%s first)',
  async (first, second) => {
    const onChange = jest.fn();
    render(
      <CanvasPrintSettings
        initialSettings={defaultPrintSettings(32)}
        disabled={false}
        onChange={onChange}
      />,
    );
    await separateMarginsInMillimetres();
    await userEvent.click(screen.getByRole('checkbox', { name: first }));
    await userEvent.click(screen.getByRole('checkbox', { name: second }));
    expect(screen.getAllByRole('spinbutton')).toHaveLength(1);
    const input = screen.getByRole('spinbutton', { name: 'All margins (mm)' });
    await userEvent.clear(input);
    expect(onChange).toHaveBeenLastCalledWith(undefined);
    await userEvent.type(input, '18');
    expect(onChange).toHaveBeenLastCalledWith(
      expect.objectContaining({
        marginsMm: { top: 18, bottom: 18, left: 18, right: 18 },
      }),
    );
    await userEvent.click(screen.getByRole('checkbox', { name: second }));
    expect(screen.getAllByRole('spinbutton')).toHaveLength(3);
    screen
      .getAllByRole('spinbutton')
      .forEach(field => expect(field).toHaveValue('18'));
  },
);

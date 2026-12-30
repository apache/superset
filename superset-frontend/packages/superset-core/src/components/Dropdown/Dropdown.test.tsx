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

import { createRef } from 'react';
import { fireEvent, render, screen } from '../../testing';
import { supersetTheme } from '../../theme';
import { IconOrientation, MenuDotsDropdown } from '.';

const props = {
  overlay: <div>Test Overlay</div>,
};

test('MenuDotsDropdown renders a focusable, labeled button trigger', () => {
  render(<MenuDotsDropdown {...props} />);
  expect(screen.getByTestId('dropdown-trigger')).toEqual(
    screen.getByRole('button', { name: 'Actions' }),
  );
});

test('MenuDotsDropdown forwards a ref to the trigger so callers can focus it programmatically', () => {
  const ref = createRef<HTMLButtonElement>();
  render(<MenuDotsDropdown {...props} ref={ref} />);
  ref.current?.focus();
  expect(screen.getByTestId('dropdown-trigger')).toHaveFocus();
});

test('MenuDotsDropdown opens the menu when activated with the keyboard', async () => {
  // Callers (e.g. the SQL Lab tab menu) open the dropdown on click, since
  // antd's default trigger is hover, which keyboard activation can't
  // reach.
  render(<MenuDotsDropdown {...props} trigger={['click']} />);
  const trigger = screen.getByTestId('dropdown-trigger');
  trigger.focus();
  // A native <button> converts an Enter keypress into a click once
  // activated, so we simulate that browser behavior directly since
  // jsdom does not implement it for us.
  fireEvent.keyDown(trigger, { key: 'Enter', code: 'Enter' });
  fireEvent.click(trigger);
  expect(await screen.findByText('Test Overlay')).toBeInTheDocument();
});

test('MenuDotsDropdown shows the items of a menu given without an overlay', async () => {
  render(
    <MenuDotsDropdown
      menu={{ items: [{ key: 'details', label: 'View details' }] }}
      trigger={['click']}
    />,
  );
  fireEvent.click(screen.getByTestId('dropdown-trigger'));
  expect(await screen.findByText('View details')).toBeInTheDocument();
});

test('MenuDotsDropdown shows a horizontal ellipsis when asked', () => {
  render(
    <MenuDotsDropdown
      {...props}
      iconOrientation={IconOrientation.Horizontal}
    />,
  );
  const icon = screen.getByTestId('ellipsis');
  expect(icon).toHaveAttribute('aria-label', 'ellipsis');
  expect(icon).toHaveStyle({ fontSize: `${supersetTheme.fontSizeXL}px` });
});

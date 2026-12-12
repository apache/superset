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
import { useState } from 'react';
import '@testing-library/jest-dom';
import { fireEvent, render, screen } from '@superset-ui/core/spec';
import { Modal } from '@superset-ui/core/components';
import CustomPopover from '../src/AgGridTable/components/CustomPopover';

const PopoverHarness = ({ initiallyOpen = false }) => {
  const [isOpen, setIsOpen] = useState(initiallyOpen);
  return (
    <CustomPopover
      content={<div>Popover content</div>}
      isOpen={isOpen}
      onClose={() => setIsOpen(false)}
    >
      <button type="button" onClick={() => setIsOpen(true)}>
        Column menu
      </button>
    </CustomPopover>
  );
};

test('Escape closes the popover and returns focus to its trigger', () => {
  render(<PopoverHarness />);
  const trigger = screen.getByRole('button', { name: 'Column menu' });

  fireEvent.click(trigger);
  expect(screen.getByText('Popover content')).toBeInTheDocument();
  trigger.blur();

  fireEvent.keyDown(document.body, { key: 'Escape' });
  expect(screen.queryByText('Popover content')).not.toBeInTheDocument();
  expect(trigger).toHaveFocus();
});

test('Escape inside a modal closes the popover but not the modal', () => {
  const onHide = jest.fn();
  render(
    <Modal show onHide={onHide} title="Chart">
      <PopoverHarness initiallyOpen />
    </Modal>,
  );
  expect(screen.getByText('Popover content')).toBeInTheDocument();

  fireEvent.keyDown(screen.getByText('Popover content'), { key: 'Escape' });
  expect(screen.queryByText('Popover content')).not.toBeInTheDocument();
  expect(onHide).not.toHaveBeenCalled();

  // With the popover gone, the next Escape belongs to the modal again.
  fireEvent.keyDown(document.body, { key: 'Escape' });
  expect(onHide).toHaveBeenCalledTimes(1);
});

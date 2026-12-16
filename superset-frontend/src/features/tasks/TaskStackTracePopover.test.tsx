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
import {
  render,
  screen,
  fireEvent,
  waitFor,
} from 'spec/helpers/testing-library';
import TaskStackTracePopover from './TaskStackTracePopover';

test('Escape hides the stack trace popover while the pointer stays on the icon', async () => {
  render(<TaskStackTracePopover stackTrace="Traceback: boom" />, {
    useRedux: true,
  });

  fireEvent.mouseEnter(screen.getByRole('img', { name: 'bug' }));
  const popover = (await screen.findByText('Traceback: boom')).closest(
    '.ant-popover',
  );
  expect(popover).not.toHaveClass('ant-popover-hidden');

  // No mouseLeave: the pointer is still over the trigger.
  fireEvent.keyDown(document.body, { key: 'Escape' });

  await waitFor(() => expect(popover).toHaveClass('ant-popover-hidden'));
});

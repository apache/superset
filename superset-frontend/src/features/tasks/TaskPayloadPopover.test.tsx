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
import TaskPayloadPopover from './TaskPayloadPopover';

test('shows results plus a separate internal section when private is present', async () => {
  render(
    <TaskPayloadPopover
      payload={{ cache_key: 'abc' }}
      taskPrivate={{
        framework: { celery_task_id: 'c1' },
        task: { cancel_query_id: '42' },
      }}
    />,
  );

  fireEvent.mouseEnter(screen.getByRole('img'));

  // Both sections are labelled and distinct when both are present.
  expect(await screen.findByText('Results')).toBeInTheDocument();
  expect(await screen.findByText('Internal')).toBeInTheDocument();
  expect(screen.getByText(/cache_key/)).toBeInTheDocument();
  expect(screen.getByText(/celery_task_id/)).toBeInTheDocument();
});

test('shows the internal section for subscription-policy bookkeeping alone', async () => {
  render(
    <TaskPayloadPopover
      payload={{}}
      taskPrivate={{
        framework: {},
        task: {},
        subscription: { consumers: ['user:1:tabA'] },
      }}
    />,
  );

  fireEvent.mouseEnter(screen.getByRole('img'));

  expect(await screen.findByText('Internal')).toBeInTheDocument();
  expect(screen.getByText(/consumers/)).toBeInTheDocument();
});

test('shows only the results payload when private is empty', async () => {
  render(
    <TaskPayloadPopover
      payload={{ cache_key: 'abc' }}
      taskPrivate={{ framework: {}, task: {} }}
    />,
  );

  fireEvent.mouseEnter(screen.getByRole('img'));

  expect(await screen.findByText(/cache_key/)).toBeInTheDocument();
  // No section labels and no internal dump when there's nothing internal to show.
  expect(screen.queryByText('Internal')).not.toBeInTheDocument();
  expect(screen.queryByText('Results')).not.toBeInTheDocument();
});

test('Escape hides the popover while the pointer stays on the icon', async () => {
  render(<TaskPayloadPopover payload={{ cache_key: 'abc' }} />);

  fireEvent.mouseEnter(screen.getByRole('img'));
  const popover = (await screen.findByText(/cache_key/)).closest(
    '.ant-popover',
  );
  expect(popover).not.toHaveClass('ant-popover-hidden');

  // No mouseLeave: the pointer is still over the trigger.
  fireEvent.keyDown(document.body, { key: 'Escape' });

  await waitFor(() => expect(popover).toHaveClass('ant-popover-hidden'));
});

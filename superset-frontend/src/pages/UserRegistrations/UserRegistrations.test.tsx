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

import fetchMock from 'fetch-mock';
import rison from 'rison';
import userEvent from '@testing-library/user-event';
import { render, screen, waitFor } from 'spec/helpers/testing-library';
import UserRegistrations from '.';

const userRegistrationsEndpoint = 'glob:*/security/user_registrations/?*';

const mockUserRegistrations = Array.from({ length: 5 }, (_, i) => ({
  id: i,
  username: `user${i}`,
  first_name: `User${i}`,
  last_name: `Test${i}`,
  email: `user${i}@test.com`,
  registration_date: new Date(2025, 2, 25, 11, 4, 32 + i).toISOString(),
}));

fetchMock.get(userRegistrationsEndpoint, {
  ids: [0, 1, 2, 3, 4],
  count: 5,
  result: mockUserRegistrations,
});

beforeEach(() => {
  render(<UserRegistrations />, {
    useRedux: true,
    useRouter: true,
    useQueryParams: true,
  });
});
test('fetches and renders user registrations', async () => {
  expect(await screen.findByText('User registrations')).toBeVisible();
  const calls = fetchMock.callHistory.calls(userRegistrationsEndpoint);
  expect(calls.length).toBeGreaterThan(0);
});

test('does not expose the registration hash', async () => {
  expect(await screen.findByText('User registrations')).toBeVisible();
  // The activation hash is a bearer token and must not be shown in the UI.
  expect(screen.queryByText('Registration hash')).not.toBeInTheDocument();
});

test('one global search covers username, name and email', async () => {
  const search = await screen.findByRole('textbox', { name: 'Search' });
  expect(search).toHaveAttribute('placeholder', 'Search');
  expect(screen.getAllByTestId('filters-search')).toHaveLength(1);

  await userEvent.type(search, 'doe{Enter}');

  await waitFor(() => {
    const calls = fetchMock.callHistory.calls(userRegistrationsEndpoint);
    const { url } = calls[calls.length - 1];
    expect(rison.decode(new URL(url).searchParams.get('q')!)).toMatchObject({
      filters: [
        { col: 'username', opr: 'user_registration_all_text', value: 'doe' },
      ],
    });
  });
});

test('actions cell opens the delete confirmation and stays mounted', async () => {
  expect(await screen.findByText('User registrations')).toBeVisible();
  await screen.findByText('user0');

  const deleteButtons = screen.getAllByRole('button', {
    name: 'Delete user registration',
  });
  expect(deleteButtons).toHaveLength(5);
  const firstDeleteButton = deleteButtons[0];

  await userEvent.click(firstDeleteButton);
  expect(
    await screen.findByText('Delete user registration?'),
  ).toBeInTheDocument();
  expect(
    screen.getAllByRole('button', { name: 'Delete user registration' })[0],
  ).toBe(firstDeleteButton);
});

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
import {
  render,
  screen,
  userEvent,
  waitFor,
} from 'spec/helpers/testing-library';
import { TotpSection } from './TotpSection';

const STATUS = 'glob:*/api/v1/security/totp/status';
const START = 'glob:*/api/v1/security/totp/start';
const CONFIRM = 'glob:*/api/v1/security/totp/confirm';
const DISABLE = 'glob:*/api/v1/security/totp/disable';

afterEach(() => {
  fetchMock.removeRoutes();
  fetchMock.clearHistory();
});

test('enrolls with the QR code and shows the recovery codes once', async () => {
  let enrolled = false;
  fetchMock.get(STATUS, () => ({
    result: enrolled
      ? { enrolled: true, recovery_codes_left: 10 }
      : { enrolled: false },
  }));
  fetchMock.post(START, {
    result: {
      secret: 'JBSWY3DPEHPK3PXP',
      otpauth_uri: 'otpauth://totp/Superset:admin?secret=JBSWY3DPEHPK3PXP',
    },
  });
  fetchMock.post(CONFIRM, () => {
    enrolled = true;
    return { result: { recovery_codes: ['1234-5678-9012', '2345-6789-0123'] } };
  });

  render(<TotpSection />, { useRedux: true });

  await userEvent.click(await screen.findByRole('button', { name: 'Set up' }));
  expect(await screen.findByText('JBSWY3DPEHPK3PXP')).toBeInTheDocument();

  await userEvent.type(screen.getByLabelText('Code'), '123456');
  await userEvent.click(screen.getByRole('button', { name: 'Confirm' }));

  expect(await screen.findByText(/1234-5678-9012/)).toBeInTheDocument();
  expect(
    await screen.findByText('Enabled. 10 recovery codes left.'),
  ).toBeInTheDocument();
  expect(fetchMock.callHistory.lastCall(CONFIRM)?.options.body).toBe(
    JSON.stringify({ code: '123456' }),
  );
});

test('shows the server message when disabling fails', async () => {
  fetchMock.get(STATUS, {
    result: { enrolled: true, recovery_codes_left: 9 },
  });
  fetchMock.post(DISABLE, {
    status: 400,
    body: { message: 'The code is not valid.' },
  });

  render(<TotpSection />, { useRedux: true });

  await userEvent.type(await screen.findByLabelText('Code'), '000000');
  await userEvent.click(screen.getByRole('button', { name: 'Disable' }));

  await waitFor(() =>
    expect(screen.getByText('The code is not valid.')).toBeInTheDocument(),
  );
  expect(
    screen.getByText('Enabled. 9 recovery codes left.'),
  ).toBeInTheDocument();
});

test('cancels a pending setup', async () => {
  fetchMock.get(STATUS, { result: { enrolled: false } });
  fetchMock.post(START, {
    result: { secret: 'JBSWY3DPEHPK3PXP', otpauth_uri: 'otpauth://totp/x' },
  });

  render(<TotpSection />, { useRedux: true });

  await userEvent.click(await screen.findByRole('button', { name: 'Set up' }));
  await userEvent.click(await screen.findByRole('button', { name: 'Cancel' }));
  expect(screen.queryByText('JBSWY3DPEHPK3PXP')).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Set up' })).toBeInTheDocument();
});

test('counts one recovery code in the singular', async () => {
  fetchMock.get(STATUS, { result: { enrolled: true, recovery_codes_left: 1 } });

  render(<TotpSection />, { useRedux: true });

  expect(
    await screen.findByText('Enabled. 1 recovery code left.'),
  ).toBeInTheDocument();
});

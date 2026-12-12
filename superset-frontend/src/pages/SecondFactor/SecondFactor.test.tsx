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
import { render, screen, userEvent } from 'spec/helpers/testing-library';
import SecondFactor, { SECOND_FACTOR_ENDPOINT } from './index';

const promptEndpoint = `glob:*${SECOND_FACTOR_ENDPOINT}prompt`;
const verifyEndpoint = `glob:*${SECOND_FACTOR_ENDPOINT}verify`;
const resendEndpoint = `glob:*${SECOND_FACTOR_ENDPOINT}resend`;

const prompt = {
  factor: 'extensions.acme.totp.totp',
  label: 'Enter the code from your app',
  input: 'code',
  code_length: 6,
  can_resend: false,
};

const mockRedirect = jest.fn();
jest.mock('src/utils/navigationUtils', () => ({
  ...jest.requireActual('src/utils/navigationUtils'),
  redirect: (path: string) => mockRedirect(path),
}));

afterEach(() => {
  fetchMock.clearHistory().removeRoutes();
  mockRedirect.mockReset();
});

const enterCode = async (code: string) => {
  await userEvent.type(await screen.findByTestId('code-input'), code);
  await userEvent.click(screen.getByTestId('verify-button'));
};

test('shows the prompt and signs in with the right code', async () => {
  fetchMock.get(promptEndpoint, { result: prompt });
  fetchMock.post(verifyEndpoint, { redirect: '/dashboard/list/' });
  render(<SecondFactor />);

  expect(
    await screen.findByText('Enter the code from your app'),
  ).toBeInTheDocument();
  expect(screen.queryByTestId('resend-button')).not.toBeInTheDocument();
  await enterCode('123456');

  await screen.findByTestId('verify-button');
  const [call] = fetchMock.callHistory.calls(verifyEndpoint);
  expect(JSON.parse(call.options?.body as string)).toEqual({
    factor: prompt.factor,
    code: '123456',
  });
  expect(mockRedirect).toHaveBeenCalledWith('/dashboard/list/');
});

test('keeps the path, query and hash of a same-site absolute redirect', async () => {
  fetchMock.get(promptEndpoint, { result: prompt });
  fetchMock.post(verifyEndpoint, {
    redirect: `${window.location.origin}/superset/dashboard/1/?a=1#b`,
  });
  render(<SecondFactor />);

  await enterCode('123456');

  await screen.findByTestId('verify-button');
  expect(mockRedirect).toHaveBeenCalledWith('/superset/dashboard/1/?a=1#b');
});

test.each([
  '/\\evil.example',
  '\\\\evil.example',
  '//evil.example',
  '/\t/evil.example',
  'https://evil.example/',
  // oxlint-disable-next-line no-script-url -- testing that dangerous schemes are blocked
  'javascript:alert(1)',
])('never leaves the site for the redirect %p', async redirect => {
  fetchMock.get(promptEndpoint, { result: prompt });
  fetchMock.post(verifyEndpoint, { redirect });
  render(<SecondFactor />);

  await enterCode('123456');

  await screen.findByTestId('verify-button');
  expect(mockRedirect).toHaveBeenCalledWith('/');
});

test('keeps the form and shows the error after a wrong code', async () => {
  fetchMock.get(promptEndpoint, { result: prompt });
  fetchMock.post(verifyEndpoint, {
    status: 401,
    body: { message: 'The code is not valid.' },
  });
  render(<SecondFactor />);

  await enterCode('000000');

  expect(await screen.findByText('The code is not valid.')).toBeInTheDocument();
  expect(screen.getByTestId('code-input')).toHaveValue('');
  expect(mockRedirect).not.toHaveBeenCalled();
});

test('asks to sign in again once attempts run out', async () => {
  fetchMock.get(promptEndpoint, { result: prompt });
  fetchMock.post(verifyEndpoint, {
    status: 401,
    body: { message: 'Too many attempts. Sign in again.', start_over: true },
  });
  render(<SecondFactor />);

  await enterCode('000000');

  expect(
    await screen.findByTestId('second-factor-start-over'),
  ).toBeInTheDocument();
  expect(
    screen.getByText('Too many attempts. Sign in again.'),
  ).toBeInTheDocument();
  expect(screen.getByTestId('back-to-login-link')).toHaveAttribute(
    'href',
    '/login/',
  );
});

test('asks to sign in again when nothing is pending', async () => {
  fetchMock.get(promptEndpoint, {
    status: 401,
    body: {
      message: 'Your sign-in has expired. Sign in again.',
      start_over: true,
    },
  });
  render(<SecondFactor />);

  expect(
    await screen.findByText('Your sign-in has expired. Sign in again.'),
  ).toBeInTheDocument();
  expect(screen.queryByTestId('code-input')).not.toBeInTheDocument();
});

test('sends a new code when the factor allows it', async () => {
  fetchMock.get(promptEndpoint, { result: { ...prompt, can_resend: true } });
  fetchMock.post(resendEndpoint, { message: 'sent' });
  render(<SecondFactor />);

  await userEvent.click(await screen.findByTestId('resend-button'));

  expect(
    await screen.findByText('A new code has been sent.'),
  ).toBeInTheDocument();
  expect(fetchMock.callHistory.calls(resendEndpoint)).toHaveLength(1);
});

test('asks to wait when rate limited', async () => {
  fetchMock.get(promptEndpoint, { result: prompt });
  fetchMock.post(verifyEndpoint, { status: 429, body: {} });
  render(<SecondFactor />);

  await enterCode('000000');

  expect(
    await screen.findByText('Too many requests. Please wait and try again.'),
  ).toBeInTheDocument();
});

test('shows the error and a way back when the prompt fails to load', async () => {
  fetchMock.get(promptEndpoint, { status: 500, body: {} });
  render(<SecondFactor />);

  expect(
    await screen.findByText('Something went wrong. Please try again later.'),
  ).toBeInTheDocument();
  expect(screen.getByTestId('back-to-login-link')).toBeInTheDocument();
  expect(screen.queryByTestId('code-input')).not.toBeInTheDocument();
});

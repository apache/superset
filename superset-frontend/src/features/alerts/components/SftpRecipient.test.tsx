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
import SftpRecipient from './SftpRecipient';

const endpoint = 'glob:*/api/v1/report/sftp_servers/';
const servers = [
  { key: 'finance', label: 'Finance drop' },
  { key: 'ops', label: 'Operations' },
];

const setup = (props = {}) => {
  const onChange = jest.fn();
  render(
    <SftpRecipient
      server=""
      folder=""
      supported
      available
      onChange={onChange}
      {...props}
    />,
  );
  return onChange;
};

afterEach(() => fetchMock.clearHistory().removeRoutes());

test('selects a server by label and returns its key', async () => {
  fetchMock.get(endpoint, { result: servers });
  const onChange = setup();
  await userEvent.click(screen.getByRole('combobox', { name: /SFTP server/ }));
  await userEvent.click(await screen.findByText('Operations'));
  expect(onChange).toHaveBeenCalledWith({ recipients: 'ops' });
});

test('shows the saved server and folder', async () => {
  fetchMock.get(endpoint, { result: servers });
  const onChange = setup({ server: 'finance', folder: 'daily' });
  expect(await screen.findByText('Finance drop')).toBeInTheDocument();
  const folder = screen.getByRole('textbox', { name: 'Folder' });
  expect(folder).toHaveValue('daily');
  await userEvent.type(folder, '/');
  expect(onChange).toHaveBeenCalledWith({ path: 'daily/' });
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
});

test('keeps a removed server visible and asks for another one', async () => {
  fetchMock.get(endpoint, { result: servers });
  const onChange = setup({ server: 'old' });
  expect(await screen.findByText('old (Unavailable)')).toBeInTheDocument();
  expect(screen.getByRole('alert')).toHaveTextContent(
    /This SFTP server is no longer configured/,
  );
  expect(onChange).not.toHaveBeenCalled();
});

test('explains that no server is configured', async () => {
  fetchMock.get(endpoint, { result: [] });
  setup({ server: 'old', available: false });
  expect(await screen.findByText('old (Unavailable)')).toBeInTheDocument();
  expect(screen.getByRole('alert')).toHaveTextContent(
    /SFTP delivery is not configured/,
  );
});

test('explains which formats can be delivered', () => {
  fetchMock.get(endpoint, { result: servers });
  setup({ supported: false });
  expect(screen.getByRole('alert')).toHaveTextContent(
    /SFTP delivery requires a report in PNG, PDF, CSV or Excel format/,
  );
});

test('keeps the saved key when the servers fail to load', async () => {
  fetchMock.get(endpoint, 500);
  setup({ server: 'finance' });
  expect(
    await screen.findByText(/Unable to load SFTP servers/),
  ).toBeInTheDocument();
  expect(screen.getByText('finance')).toBeInTheDocument();
  expect(screen.getByRole('combobox', { name: /SFTP server/ })).toBeDisabled();
});

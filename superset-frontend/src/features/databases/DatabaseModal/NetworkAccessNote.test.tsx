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
import { render, screen, userEvent } from 'spec/helpers/testing-library';
import NetworkAccessNote, { regionalIpAddresses } from './NetworkAccessNote';

const mockAlert = jest.fn();
jest.mock('src/views/CRUD/hooks', () => ({
  ...jest.requireActual('src/views/CRUD/hooks'),
  getConnectionAlert: () => mockAlert(),
}));

const alerts = {
  DEFAULT: {
    lead: 'Using a firewall?',
    link: 'Show the addresses to allow',
  },
  REGIONAL_IPS: {
    default: '192.0.2.10 / 192.0.2.11',
    'eu-west': '198.51.100.20 / 198.51.100.21',
  },
};

beforeEach(() => mockAlert.mockReturnValue(alerts));

test('picks the IP addresses for the region in the hostname', () => {
  expect(regionalIpAddresses('analytics.eu-west.example.com')).toEqual([
    '198.51.100.20',
    '198.51.100.21',
  ]);
  expect(regionalIpAddresses('localhost')).toEqual([
    '192.0.2.10',
    '192.0.2.11',
  ]);
});

test('shows one quiet line whose link opens the IP list with a copy button', async () => {
  render(<NetworkAccessNote />, { useRedux: true });
  expect(screen.getByText('Using a firewall?')).toBeInTheDocument();
  expect(screen.queryByText('192.0.2.10')).not.toBeInTheDocument();
  await userEvent.click(
    screen.getByRole('button', { name: 'Show the addresses to allow' }),
  );
  expect(await screen.findByText('192.0.2.10')).toBeInTheDocument();
  expect(screen.getByText('192.0.2.11')).toBeInTheDocument();
  expect(
    screen.getByRole('button', { name: 'Copy IP addresses' }),
  ).toBeInTheDocument();
});

test('uses the older message and description keys in the popover', async () => {
  mockAlert.mockReturnValue({
    DEFAULT: { message: 'Network access', description: 'Allow these.' },
    REGIONAL_IPS: alerts.REGIONAL_IPS,
  });
  render(<NetworkAccessNote />, { useRedux: true });
  await userEvent.click(
    screen.getByRole('button', { name: 'Show the IP addresses to allow' }),
  );
  expect(await screen.findByText('Network access')).toBeInTheDocument();
  expect(screen.getByText('Allow these.')).toBeInTheDocument();
});

test('keeps CIDR ranges whole and accepts commas and new lines', () => {
  mockAlert.mockReturnValue({
    DEFAULT: {},
    REGIONAL_IPS: { default: '203.0.113.0/24, 192.0.2.10\n198.51.100.7' },
  });
  expect(regionalIpAddresses('localhost')).toEqual([
    '203.0.113.0/24',
    '192.0.2.10',
    '198.51.100.7',
  ]);
});

test('shows a configured notice as text when no addresses are set', () => {
  mockAlert.mockReturnValue({
    DEFAULT: { message: 'Network access', description: 'Ask your admin.' },
  });
  render(<NetworkAccessNote />, { useRedux: true });
  expect(screen.getByText('Ask your admin.')).toBeInTheDocument();
  expect(screen.queryByRole('button')).not.toBeInTheDocument();
});

test('renders nothing without a DEFAULT notice', () => {
  mockAlert.mockReturnValue({ REGIONAL_IPS: alerts.REGIONAL_IPS });
  const { container } = render(<NetworkAccessNote />, { useRedux: true });
  expect(container).toBeEmptyDOMElement();
});

test('renders nothing without configured IP addresses', () => {
  mockAlert.mockReturnValue(undefined);
  const { container } = render(<NetworkAccessNote />, { useRedux: true });
  expect(container).toBeEmptyDOMElement();
});

test('accepts YAML lists for default and matching regional addresses', () => {
  mockAlert.mockReturnValue({
    DEFAULT: {},
    REGIONAL_IPS: {
      default: ['192.0.2.10', '203.0.113.0/24'],
      'eu-west': ['198.51.100.20, 198.51.100.21', ' 198.51.100.22 '],
    },
  });
  expect(regionalIpAddresses('localhost')).toEqual([
    '192.0.2.10',
    '203.0.113.0/24',
  ]);
  expect(regionalIpAddresses('analytics.eu-west.example.com')).toEqual([
    '198.51.100.20',
    '198.51.100.21',
    '198.51.100.22',
  ]);
});

test('keeps the last matching pattern, as earlier releases did', () => {
  mockAlert.mockReturnValue({
    DEFAULT: {},
    REGIONAL_IPS: {
      default: '192.0.2.10',
      local: '10.0.0.0/8',
      localhost: '127.0.0.1',
    },
  });
  // ``local`` and ``localhost`` both match; the later entry wins.
  expect(regionalIpAddresses('localhost')).toEqual(['127.0.0.1']);
  expect(regionalIpAddresses('local.example.com')).toEqual(['10.0.0.0/8']);
  expect(regionalIpAddresses('analytics.example.com')).toEqual(['192.0.2.10']);
});

test('treats default as a pattern too, as earlier releases did', () => {
  mockAlert.mockReturnValue({
    DEFAULT: {},
    REGIONAL_IPS: {
      'example.com': '203.0.113.30',
      default: '192.0.2.10',
    },
  });
  expect(regionalIpAddresses('analytics.example.com')).toEqual([
    '203.0.113.30',
  ]);
  expect(regionalIpAddresses('default.example.com')).toEqual(['192.0.2.10']);
});

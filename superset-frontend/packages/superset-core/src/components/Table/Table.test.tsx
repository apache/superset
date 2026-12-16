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
import { render, screen } from '../../testing';
import { Table, TableSize } from './index';

const columns = [
  { title: 'Name', dataIndex: 'name', key: 'name' },
  { title: 'Version', dataIndex: 'version', key: 'version' },
];
const data = [
  { key: 'echarts', name: 'echarts', version: '6.1.0' },
  { key: 'd3', name: 'd3', version: '7.9.0' },
];

test('renders its rows under its columns', () => {
  render(<Table data={data} columns={columns} size={TableSize.Small} />);

  expect(screen.getByRole('columnheader', { name: 'Name' })).toBeVisible();
  expect(screen.getByRole('cell', { name: 'echarts' })).toBeVisible();
  expect(screen.getByRole('cell', { name: '7.9.0' })).toBeVisible();
});

test('shows the spinner its host lends while loading', () => {
  render(
    <Table
      data={data}
      columns={columns}
      loading
      loadingIndicator={<span data-test="host-spinner" />}
    />,
  );

  expect(document.querySelector('[data-test="host-spinner"]')).not.toBeNull();
});

test('renders every row when asked to virtualize with no body to do it', () => {
  render(<Table data={data} columns={columns} virtualize />);

  expect(screen.getByRole('cell', { name: 'echarts' })).toBeVisible();
  expect(screen.getByRole('cell', { name: 'd3' })).toBeVisible();
});

test('virtualizes through the body its host lends', () => {
  const Body = ({ dataSource }: { dataSource?: { name: string }[] }) => (
    <div data-test="virtual-body">{dataSource?.length} rows</div>
  );
  render(
    <Table data={data} columns={columns} virtualize virtualTable={Body} />,
  );

  expect(screen.getByText('2 rows')).toBeVisible();
  expect(screen.queryByRole('table')).toBeNull();
});

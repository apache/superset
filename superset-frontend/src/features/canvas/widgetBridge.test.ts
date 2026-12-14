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
import { serveBridge } from './widgetBridge';

const endpoint = 'glob:*/api/v1/canvas/7/placement/chart/data';
const filter = { datasetId: 13, column: 'country', values: ['FR'] };

function bridge(emitsFilter = false) {
  const port = { postMessage: jest.fn() } as unknown as MessagePort;
  const publish = jest.fn();
  const filters = [filter];
  serveBridge(port, {
    canvasId: 7,
    placementId: 'chart',
    widgetId: 'sales-widget',
    bindings: { sales: { datasetId: 13, metrics: ['count'] } },
    emitsFilter,
    log: jest.fn(),
    resize: jest.fn(),
    offerLink: jest.fn(),
    filters: () => filters,
    publish,
  });
  return {
    publish,
    reply: port.postMessage,
    send: (method: string, value: unknown) =>
      port.onmessage?.(
        new MessageEvent('message', { data: { id: 1, method, value } }),
      ),
  };
}

afterEach(() => {
  fetchMock.removeRoutes();
  fetchMock.clearHistory();
});

test.each(['unknown', 'constructor', '__proto__'])(
  'refuses an undeclared binding %s without making a request',
  async name => {
    const { send, reply } = bridge();
    await send('data', name);
    expect(reply).toHaveBeenCalledWith({
      id: 1,
      type: 'result',
      error: { code: 'unknown_binding' },
    });
    expect(fetchMock.callHistory.called(endpoint)).toBe(false);
  },
);

test('requests the stored binding and returns rows without the query', async () => {
  fetchMock.post(endpoint, {
    result: {
      datasets: [
        {
          inline_data: [{ count: 4 }],
          query: 'SELECT count(*)',
        },
      ],
    },
  });
  const { send, reply } = bridge();
  await send('data', 'sales');
  const body = fetchMock.callHistory.lastCall(endpoint)?.options.body;
  expect(JSON.parse(body as string)).toEqual({
    binding: 'sales',
    widget_id: 'sales-widget',
    runtime_filters: [filter],
  });
  expect(reply).toHaveBeenCalledWith({
    id: 1,
    type: 'result',
    value: {
      columns: [{ name: 'count', type: 'Unknown' }],
      rowCount: 1,
      rows: [[4]],
    },
  });
});

test('requires a declared filter capability even to clear a filter', async () => {
  const { send, publish, reply } = bridge();
  await send('filter', filter);
  await send('filter', null);
  expect(publish).not.toHaveBeenCalled();
  expect(reply).toHaveBeenCalledTimes(2);
  expect(reply).toHaveBeenCalledWith({
    id: 1,
    type: 'result',
    error: { code: 'invalid_filter' },
  });
});

test('validates published filters and accepts an explicit clear', async () => {
  const { send, publish } = bridge(true);
  await send('filter', { ...filter, sql: 'untrusted' });
  expect(publish).not.toHaveBeenCalled();
  await send('filter', filter);
  expect(publish).toHaveBeenCalledWith(filter);
  await send('filter', null);
  expect(publish).toHaveBeenLastCalledWith(undefined);
});

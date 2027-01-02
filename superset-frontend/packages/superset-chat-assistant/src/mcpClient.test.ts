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
import { McpClient, parseRpcBody, toCallResult } from './mcpClient';

type Call = { url: string; headers: Record<string, string>; body: any };

function fakeServer(
  handler: (
    body: any,
    headers: Record<string, string>,
  ) => {
    status?: number;
    body?: any;
    sse?: boolean;
    session?: string;
  },
) {
  const calls: Call[] = [];
  const fetchImpl = jest.fn(async (url: string, init: any) => {
    const body = init.body ? JSON.parse(init.body) : undefined;
    calls.push({ url, headers: init.headers, body });
    const res = handler(body, init.headers);
    const text =
      res.body === undefined
        ? ''
        : res.sse
          ? `event: message\ndata: ${JSON.stringify(res.body)}\n\n`
          : JSON.stringify(res.body);
    const headers: Record<string, string> = {
      'content-type': res.sse ? 'text/event-stream' : 'application/json',
      ...(res.session ? { 'mcp-session-id': res.session } : {}),
    };
    return {
      ok: (res.status ?? 200) < 400,
      status: res.status ?? 200,
      headers: { get: (name: string) => headers[name.toLowerCase()] ?? null },
      text: async () => text,
    };
  });
  return { calls, fetchImpl };
}

const rpcResult = (body: any, result: any) => ({
  body: { jsonrpc: '2.0', id: body.id, result },
});

test('parseRpcBody reads plain JSON and SSE bodies', () => {
  expect(
    parseRpcBody(
      '{"jsonrpc":"2.0","id":3,"result":{"a":1}}',
      'application/json',
      3,
    ),
  ).toEqual({ a: 1 });
  const sse =
    ': ping\n\nevent: message\ndata: {"jsonrpc":"2.0","id":4,"result":{"b":2}}\n\n';
  expect(parseRpcBody(sse, 'text/event-stream', 4)).toEqual({ b: 2 });
  expect(() =>
    parseRpcBody(
      '{"jsonrpc":"2.0","id":5,"error":{"message":"nope"}}',
      'application/json',
      5,
    ),
  ).toThrow('nope');
});

test('toCallResult prefers structured content and unwraps {result}', () => {
  expect(
    toCallResult({ content: [], structuredContent: { result: [1, 2] } }).data,
  ).toEqual([1, 2]);
  expect(
    toCallResult({ content: [{ type: 'text', text: '{"x":1}' }] }).data,
  ).toEqual({ x: 1 });
  expect(
    toCallResult({ isError: true, content: [{ type: 'text', text: 'boom' }] }),
  ).toEqual({ isError: true, data: 'boom', text: 'boom' });
});

test('initializes once, keeps the session id and sends the bearer token', async () => {
  const { calls, fetchImpl } = fakeServer(body => {
    if (body.method === 'initialize') {
      return { ...rpcResult(body, { protocolVersion: 'x' }), session: 'S1' };
    }
    if (body.method === 'notifications/initialized') return { status: 202 };
    if (body.method === 'tools/list') {
      return rpcResult(body, { tools: [{ name: 'list_datasets' }] });
    }
    return rpcResult(body, {
      content: [{ type: 'text', text: '{"datasets":[]}' }],
    });
  });
  const getToken = jest.fn(async () => 'tok');
  const client = new McpClient({ url: '/mcp', getToken, fetchImpl });
  await client.callTool('list_datasets', { request: {} });
  await client.callTool('list_datasets', { request: {} });
  expect(calls.map(c => c.body.method)).toEqual([
    'initialize',
    'notifications/initialized',
    'tools/list',
    'tools/call',
    'tools/call',
  ]);
  expect(calls[0].headers.Authorization).toBe('Bearer tok');
  expect(calls[0].headers['Mcp-Session-Id']).toBeUndefined();
  expect(calls[3].headers['Mcp-Session-Id']).toBe('S1');
  expect(getToken).toHaveBeenCalledTimes(1);
});

test('re-mints the token once on 401', async () => {
  let first = true;
  const { calls, fetchImpl } = fakeServer((body, headers) => {
    if (first) {
      first = false;
      return { status: 401 };
    }
    expect(headers.Authorization).toBe('Bearer fresh');
    if (body.method === 'notifications/initialized') return { status: 202 };
    return rpcResult(body, { tools: [] });
  });
  const getToken = jest
    .fn()
    .mockResolvedValueOnce('stale')
    .mockResolvedValueOnce('fresh');
  const client = new McpClient({ url: '/mcp', getToken, fetchImpl });
  await client.listTools();
  expect(getToken).toHaveBeenNthCalledWith(2, { refresh: true });
  expect(calls[0].headers.Authorization).toBe('Bearer stale');
});

test('routes unlisted tools through the call_tool proxy', async () => {
  const { calls, fetchImpl } = fakeServer(body => {
    if (body.method === 'notifications/initialized') return { status: 202 };
    if (body.method === 'tools/list') {
      return rpcResult(body, {
        tools: [{ name: 'search_tools' }, { name: 'call_tool' }],
      });
    }
    return rpcResult(body, { content: [], structuredContent: { ok: true } });
  });
  const client = new McpClient({
    url: '/mcp',
    getToken: async () => 't',
    fetchImpl,
  });
  const result = await client.callTool('create_canvas', { title: 'A' });
  expect(result.data).toEqual({ ok: true });
  expect(calls[calls.length - 1].body.params).toEqual({
    name: 'call_tool',
    arguments: { name: 'create_canvas', arguments: { title: 'A' } },
  });
});

test('throws on a non-auth HTTP failure', async () => {
  const { fetchImpl } = fakeServer(() => ({ status: 500 }));
  const client = new McpClient({
    url: '/mcp',
    getToken: async () => 't',
    fetchImpl,
  });
  await expect(client.listTools()).rejects.toThrow('MCP request failed (500)');
});

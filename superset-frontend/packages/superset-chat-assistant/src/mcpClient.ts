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

/**
 * A minimal MCP client over streamable HTTP, enough for a chat: initialize,
 * tools/list and tools/call. It deliberately avoids the full MCP SDK so the
 * chat assistant adds no schema-validation dependency to the bundle.
 *
 * Auth is a Bearer token from `getToken` (see `POST /api/v1/chat_assistant/mcp_token/`):
 * the MCP service never reads the Superset session cookie. On a 401 the
 * client asks for a fresh token once and retries.
 */

export interface McpTool {
  name: string;
  description?: string;
  inputSchema?: Record<string, unknown>;
  annotations?: { readOnlyHint?: boolean; destructiveHint?: boolean };
}

export interface McpCallResult {
  isError: boolean;
  /** The parsed structured content, or the first text block parsed as JSON. */
  data: unknown;
  /** The concatenated text content. */
  text: string;
}

export type FetchLike = (
  input: string,
  init: { method: string; headers: Record<string, string>; body?: string },
) => Promise<{
  ok: boolean;
  status: number;
  headers: { get(name: string): string | null };
  text(): Promise<string>;
}>;

export type TokenProvider = (opts: { refresh: boolean }) => Promise<string>;

export class McpHttpError extends Error {
  status: number;

  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

const PROTOCOL_VERSION = '2025-06-18';

/**
 * Pulls the JSON-RPC response with `id` out of a response body, which is
 * either plain JSON or a server-sent event stream (`data: {...}` lines).
 */
export function parseRpcBody(
  body: string,
  contentType: string | null,
  id: number,
): any {
  const candidates: any[] = [];
  if (contentType?.includes('text/event-stream')) {
    body.split(/\r?\n\r?\n/).forEach(event => {
      const data = event
        .split(/\r?\n/)
        .filter(line => line.startsWith('data:'))
        .map(line => line.slice(5).trimStart())
        .join('\n');
      if (data) {
        try {
          candidates.push(JSON.parse(data));
        } catch {
          // ignore keep-alives and partial events
        }
      }
    });
  } else if (body.trim()) {
    const parsed = JSON.parse(body);
    candidates.push(...(Array.isArray(parsed) ? parsed : [parsed]));
  }
  const match = candidates.find(c => c && c.id === id);
  if (!match) {
    throw new Error(`No JSON-RPC response for request ${id}`);
  }
  if (match.error) {
    throw new Error(match.error.message || 'MCP error');
  }
  return match.result;
}

export function toCallResult(result: any): McpCallResult {
  const blocks: any[] = Array.isArray(result?.content) ? result.content : [];
  const text = blocks
    .filter(b => b?.type === 'text' && typeof b.text === 'string')
    .map(b => b.text)
    .join('\n');
  let data: unknown = result?.structuredContent;
  if (data === undefined && text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = text;
    }
  }
  // FastMCP wraps non-object returns as {"result": ...}.
  if (
    data &&
    typeof data === 'object' &&
    !Array.isArray(data) &&
    Object.keys(data as object).length === 1 &&
    'result' in (data as object)
  ) {
    data = (data as { result: unknown }).result;
  }
  return { isError: !!result?.isError, data, text };
}

export class McpClient {
  private url: string;

  private fetchImpl: FetchLike;

  private getToken: TokenProvider;

  private token: string | undefined;

  private sessionId: string | undefined;

  private nextId = 1;

  private initialized: Promise<void> | undefined;

  private toolNames: Set<string> | undefined;

  private callProxy: string | undefined;

  constructor(opts: {
    url: string;
    getToken: TokenProvider;
    fetchImpl?: FetchLike;
  }) {
    this.url = opts.url;
    this.getToken = opts.getToken;
    this.fetchImpl =
      opts.fetchImpl ?? ((input, init) => fetch(input, init) as any);
  }

  private async post(
    payload: Record<string, unknown>,
    retried = false,
  ): Promise<{ body: string; contentType: string | null }> {
    if (!this.token) {
      this.token = await this.getToken({ refresh: false });
    }
    const headers: Record<string, string> = {
      'Content-Type': 'application/json',
      Accept: 'application/json, text/event-stream',
      Authorization: `Bearer ${this.token}`,
      'MCP-Protocol-Version': PROTOCOL_VERSION,
    };
    if (this.sessionId) {
      headers['Mcp-Session-Id'] = this.sessionId;
    }
    const response = await this.fetchImpl(this.url, {
      method: 'POST',
      headers,
      body: JSON.stringify(payload),
    });
    if (response.status === 401 && !retried) {
      this.token = await this.getToken({ refresh: true });
      return this.post(payload, true);
    }
    if (response.status === 404 && this.sessionId && !retried) {
      // The session expired server-side: start a new one.
      this.sessionId = undefined;
      this.initialized = undefined;
      if (payload.method !== 'initialize') {
        await this.ensureInitialized();
      }
      return this.post(payload, true);
    }
    if (!response.ok && response.status !== 202) {
      throw new McpHttpError(
        response.status,
        `MCP request failed (${response.status})`,
      );
    }
    const session = response.headers.get('mcp-session-id');
    if (session) {
      this.sessionId = session;
    }
    return {
      body: await response.text(),
      contentType: response.headers.get('content-type'),
    };
  }

  private async rpc(method: string, params?: Record<string, unknown>) {
    const id = this.nextId;
    this.nextId += 1;
    const { body, contentType } = await this.post({
      jsonrpc: '2.0',
      id,
      method,
      ...(params ? { params } : {}),
    });
    return parseRpcBody(body, contentType, id);
  }

  ensureInitialized(): Promise<void> {
    if (!this.initialized) {
      this.initialized = (async () => {
        await this.rpc('initialize', {
          protocolVersion: PROTOCOL_VERSION,
          capabilities: {},
          clientInfo: { name: 'superset-chat-assistant', version: '0.1.0' },
        });
        await this.post({
          jsonrpc: '2.0',
          method: 'notifications/initialized',
        });
      })().catch(error => {
        this.initialized = undefined;
        throw error;
      });
    }
    return this.initialized;
  }

  async listTools(): Promise<McpTool[]> {
    await this.ensureInitialized();
    const tools: McpTool[] = [];
    let cursor: string | undefined;
    do {
      // eslint-disable-next-line no-await-in-loop
      const result = await this.rpc(
        'tools/list',
        cursor ? { cursor } : undefined,
      );
      tools.push(...(result?.tools ?? []));
      cursor = result?.nextCursor;
    } while (cursor);
    this.toolNames = new Set(tools.map(tool => tool.name));
    // With tool search on, the server lists only a few pinned tools plus a
    // `call_tool` proxy that reaches the rest.
    this.callProxy = this.toolNames.has('call_tool') ? 'call_tool' : undefined;
    return tools;
  }

  async callTool(
    name: string,
    args: Record<string, unknown>,
  ): Promise<McpCallResult> {
    if (!this.toolNames) {
      await this.listTools();
    }
    const direct = this.toolNames!.has(name) || !this.callProxy;
    const result = await this.rpc(
      'tools/call',
      direct
        ? { name, arguments: args }
        : { name: this.callProxy!, arguments: { name, arguments: args } },
    );
    return toCallResult(result);
  }
}

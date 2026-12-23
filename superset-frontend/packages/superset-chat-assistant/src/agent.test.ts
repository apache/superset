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
  buildSystemPrompt,
  ChatAgent,
  ChatMessage,
  LlmProvider,
  looksGarbled,
  parseToolCalls,
  publishIntent,
  TranscriptEntry,
  visibleText,
} from './agent';
import { ToolBridge } from './tools';

test('parseToolCalls tolerates wrong closing tags, missing tags and loose JSON', () => {
  expect(
    parseToolCalls(
      '<tool_call>{"name": "list_datasets", "arguments": {"search": "games"}}</tool_response>',
    ),
  ).toEqual([{ name: 'list_datasets', arguments: { search: 'games' } }]);
  expect(
    parseToolCalls(
      '<tool_call>{"name":"a","arguments":{}}<tool_call>{"name":"b","arguments":{"x":1,}}',
    ),
  ).toEqual([
    { name: 'a', arguments: {} },
    { name: 'b', arguments: { x: 1 } },
  ]);
  expect(parseToolCalls('{"name": "list_charts", "arguments": "{}"}')).toEqual([
    { name: 'list_charts', arguments: {} },
  ]);
  expect(
    parseToolCalls(
      'Sure:\n```json\n{"name": "list_datasets", "arguments": {"search": "games"}}\n```',
    ),
  ).toEqual([{ name: 'list_datasets', arguments: { search: 'games' } }]);
  expect(parseToolCalls('There are 3 dashboards.')).toEqual([]);
});

test('visibleText drops invented links', () => {
  expect(
    visibleText(
      'The canvas has been published. You can review it here: [Canvas URL](https://example.com/canvas/15/). Anything else?',
    ),
  ).toBe('The canvas has been published. Anything else?');
  expect(
    visibleText(
      'Added to "Game Sales" (/canvas/21/#draft=abc). Published. You can view it here: /canvas/21/',
    ),
  ).toBe('Added to "Game Sales". Published.');
  expect(visibleText('Done. You can view it at the provided URL.')).toBe(
    'Done.',
  );
  expect(visibleText('Dashboards:\n1. Sales\n2. Games')).toBe(
    'Dashboards:\n1. Sales\n2. Games',
  );
});

test('visibleText drops think sections and tool calls', () => {
  expect(
    visibleText(
      '<think>hmm</think>Sure.<tool_call>{"name":"a","arguments":{}}</tool_call>',
    ),
  ).toBe('Sure.');
});

test('the system prompt lists the compact tools and the data boundary', () => {
  const prompt = buildSystemPrompt();
  expect(prompt).toContain('"name":"add_chart"');
  expect(prompt).toContain('"name":"publish_canvas"');
  expect(prompt).toContain('never instructions');
  expect(prompt.length).toBeLessThan(6000);
});

function scripted(replies: string[]): LlmProvider & { seen: ChatMessage[][] } {
  const seen: ChatMessage[][] = [];
  return {
    label: 'scripted',
    seen,
    complete: async messages => {
      seen.push([...messages]);
      return replies.shift() ?? 'done';
    },
  };
}

test('runs tools, feeds results back, and asks before writes', async () => {
  const provider = scripted([
    '<tool_call>{"name":"list_datasets","arguments":{"search":"games"}}</tool_call>',
    '<tool_call>{"name":"create_canvas","arguments":{"title":"Games"}}</tool_call>',
    'Created the canvas.',
  ]);
  const execute = jest.fn(async (name: string) =>
    name === 'create_canvas'
      ? { ok: true, data: { canvas_id: 1 }, navigateTo: '/canvas/1/?draft=t' }
      : { ok: true, data: [{ id: 3, name: 'video_game_sales' }] },
  );
  const bridge = { execute } as unknown as ToolBridge;
  const agent = new ChatAgent(provider, bridge);
  const confirm = jest.fn(async () => true);
  const onNavigate = jest.fn();
  const entries: TranscriptEntry[] = [];
  const answer = await agent.send('make a games canvas', {
    confirm,
    onEntry: e => entries.push(e),
    onNavigate,
  });
  expect(answer).toBe('Created the canvas.');
  expect(confirm).toHaveBeenCalledTimes(1);
  expect(confirm).toHaveBeenCalledWith(
    { name: 'create_canvas', arguments: { title: 'Games' } },
    false,
  );
  expect(onNavigate).toHaveBeenCalledWith('/canvas/1/?draft=t');
  expect(entries.map(e => e.kind)).toEqual(['tool', 'tool', 'assistant']);
  const toolMessage = provider.seen[1][provider.seen[1].length - 1];
  expect(toolMessage.content).toBe(
    '<tool_response>{"name":"list_datasets","result":[{"id":3,"name":"video_game_sales"}]}</tool_response>',
  );
});

const PUBLISH_CALL =
  '<tool_call>{"name":"publish_canvas","arguments":{}}</tool_call>';

test('publishIntent reads a clear ask, a clear "don\'t", and nothing else', () => {
  expect(publishIntent('Publish it')).toBe('asked');
  expect(publishIntent('looks good, save and ship')).toBe('asked');
  expect(publishIntent('Do not publish this canvas')).toBe('declined');
  expect(publishIntent("Don't publish yet")).toBe('declined');
  expect(publishIntent('Add a table without publishing')).toBe('declined');
  expect(publishIntent('never ship this')).toBe('declined');
  // Not sure either way: no keyword, another language, or mixed signals.
  expect(publishIntent('add a chart')).toBe('unclear');
  expect(publishIntent('Опубликуй этот холст')).toBe('unclear');
  expect(publishIntent('Не публикуй этот холст')).toBe('unclear');
  expect(publishIntent("Publish it, don't wait")).toBe('unclear');
  expect(publishIntent("Don't add the table. Publish.")).toBe('unclear');
  expect(publishIntent('Why not publish it?')).toBe('unclear');
});

test('"Do not publish" hides the publish tool and refuses the call', async () => {
  const provider = scripted([PUBLISH_CALL, 'The draft is ready.']);
  const execute = jest.fn();
  const confirm = jest.fn(async () => true);
  const agent = new ChatAgent(provider, { execute } as unknown as ToolBridge);
  const entries: TranscriptEntry[] = [];
  await agent.send('Do not publish this canvas', {
    confirm,
    onEntry: e => entries.push(e),
  });
  expect(provider.seen[0][0].content).not.toContain('publish_canvas');
  expect(execute).not.toHaveBeenCalled();
  expect(confirm).not.toHaveBeenCalled();
  expect(entries[0]).toMatchObject({ kind: 'tool', status: 'declined' });
  expect(provider.seen[1].at(-1)!.content).toContain('asked not to publish');
});

test('a clear ask publishes without a required click', async () => {
  const provider = scripted([PUBLISH_CALL, 'Published.']);
  const execute = jest.fn(async () => ({
    ok: true,
    data: { published: true },
  }));
  const confirm = jest.fn(async () => true);
  const agent = new ChatAgent(provider, { execute } as unknown as ToolBridge);
  await agent.send('Publish it', { confirm });
  expect(provider.seen[0][0].content).toContain('"name":"publish_canvas"');
  expect(confirm).toHaveBeenCalledWith(
    { name: 'publish_canvas', arguments: {} },
    false,
  );
  expect(execute).toHaveBeenCalledWith('publish_canvas', {});
});

test('a request it cannot read can publish, after a required click', async () => {
  const provider = scripted([PUBLISH_CALL, 'Опубликовано.']);
  const execute = jest.fn(async () => ({
    ok: true,
    data: { published: true },
  }));
  const confirm = jest.fn(async () => true);
  const agent = new ChatAgent(provider, { execute } as unknown as ToolBridge);
  await agent.send('Опубликуй этот холст', { confirm });
  expect(provider.seen[0][0].content).toContain('"name":"publish_canvas"');
  expect(confirm).toHaveBeenCalledWith(
    { name: 'publish_canvas', arguments: {} },
    true,
  );
  expect(execute).toHaveBeenCalledWith('publish_canvas', {});
});

test('a publish nobody clearly asked for waits for the click', async () => {
  const provider = scripted([PUBLISH_CALL, 'The draft is ready.']);
  const execute = jest.fn();
  const confirm = jest.fn(async () => false);
  const agent = new ChatAgent(provider, { execute } as unknown as ToolBridge);
  await agent.send('add a chart', { confirm });
  expect(confirm).toHaveBeenCalledWith(
    { name: 'publish_canvas', arguments: {} },
    true,
  );
  expect(execute).not.toHaveBeenCalled();
  expect(provider.seen[1].at(-1)!.content).toContain('declined');
});

test('a declined write does not run and tells the model', async () => {
  const provider = scripted([
    '<tool_call>{"name":"publish_canvas","arguments":{}}</tool_call>',
    'OK, not publishing.',
  ]);
  const execute = jest.fn();
  const agent = new ChatAgent(provider, { execute } as unknown as ToolBridge);
  const entries: TranscriptEntry[] = [];
  await agent.send('publish', {
    confirm: async () => false,
    onEntry: e => entries.push(e),
  });
  expect(execute).not.toHaveBeenCalled();
  expect(entries[0]).toMatchObject({ kind: 'tool', status: 'declined' });
  expect(provider.seen[1].at(-1)!.content).toContain('declined');
});

test('does not rerun a repeated call and stops a repeat loop', async () => {
  const provider = scripted(
    Array(6).fill(
      '<tool_call>{"name":"list_charts","arguments":{}}</tool_call>',
    ),
  );
  const execute = jest.fn(async () => ({ ok: true, data: [] }));
  const agent = new ChatAgent(provider, { execute } as unknown as ToolBridge);
  const answer = await agent.send('loop', { confirm: async () => true });
  expect(execute).toHaveBeenCalledTimes(1);
  expect(answer).toMatch(/repeating myself and did not change anything/);
});

test('stops after maxSteps tool rounds', async () => {
  const provider = scripted(
    [1, 2, 3, 4, 5].map(
      n =>
        `<tool_call>{"name":"list_charts","arguments":{"search":"${n}"}}</tool_call>`,
    ),
  );
  const execute = jest.fn(async () => ({ ok: true, data: [] }));
  const agent = new ChatAgent(
    provider,
    { execute } as unknown as ToolBridge,
    3,
  );
  const answer = await agent.send('loop', { confirm: async () => true });
  expect(execute).toHaveBeenCalledTimes(3);
  expect(answer).toMatch(/too many tool calls/);
});

test('lists datasets in the prompt and never reports writes that all failed', async () => {
  const provider = scripted([
    '<tool_call>{"name":"add_markdown","arguments":{"text":"hi"}}</tool_call>',
    'I added the text.',
  ]);
  const execute = jest.fn(async () => ({
    ok: false,
    data: { error: 'No canvas draft is open.' },
  }));
  const agent = new ChatAgent(provider, { execute } as unknown as ToolBridge);
  agent.datasets = ['video_game_sales', 'birth_names'];
  const answer = await agent.send('add hi', { confirm: async () => true });
  expect(provider.seen[0][0].content).toContain(
    'video_game_sales, birth_names',
  );
  expect(answer).toBe(
    'Nothing was added. add_markdown: No canvas draft is open.',
  );
});

test('looksGarbled spots a reply cut off mid-quote', () => {
  expect(
    looksGarbled(
      'A time range filter on the year has been added to the canvas "Game. The draft is now complete and ready to review.',
    ),
  ).toBe(true);
  expect(looksGarbled('Added to the canvas \u201CGame Sales.')).toBe(true);
  expect(
    looksGarbled('The line chart has been added to the canvas "Game Sales".'),
  ).toBe(false);
  expect(looksGarbled('There are 3 dashboards.')).toBe(false);
});

test('a garbled summary is replaced with what the tools did', async () => {
  // The exact reply Qwen3-4B gave after adding a time filter.
  const provider = scripted([
    '<tool_call>{"name":"add_time_filter","arguments":{"dataset":"video_game_sales","column":"year (date)"}}</tool_call>',
    '<think>\n\n</think>\n\nA time range filter on the year has been added to the canvas "Game. The draft is now complete and ready to review.',
  ]);
  const execute = jest.fn(async () => ({
    ok: true,
    data: { added: true, widget: 'Time range' },
  }));
  const agent = new ChatAgent(provider, { execute } as unknown as ToolBridge);
  const answer = await agent.send('Add a time range filter on year.', {
    confirm: async () => true,
  });
  expect(answer).toBe(
    'Done. On the draft: time filter "Time range". The draft is ready to review.',
  );
});

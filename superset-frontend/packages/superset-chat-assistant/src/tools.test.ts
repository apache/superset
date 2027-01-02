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
import type { McpCallResult } from './mcpClient';
import {
  affixes,
  checkMetric,
  matchColumn,
  appPath,
  fallbackTerm,
  normalizeArgs,
  plainTitle,
  getToolSpec,
  toMetric,
  ToolBridge,
} from './tools';

const ok = (data: unknown): McpCallResult => ({
  isError: false,
  data,
  text: '',
});

function fakeMcp(responses: Record<string, (args: any) => McpCallResult>) {
  const calls: { name: string; args: any }[] = [];
  return {
    calls,
    callTool: jest.fn(async (name: string, args: any) => {
      calls.push({ name, args });
      const handler = responses[name];
      if (!handler) throw new Error(`unexpected ${name}`);
      return handler(args);
    }),
  };
}

test('normalizeArgs coerces integers, checks enums and required params', () => {
  const spec = getToolSpec('add_chart')!;
  expect(
    normalizeArgs(spec, {
      title: 'T',
      dataset: 7,
      chart_type: 'bar',
      metric: 'count',
      group_by: 'genre',
      extra: 'ignored',
    }),
  ).toEqual({
    title: 'T',
    dataset: '7',
    chart_type: 'bar',
    metric: 'count',
    group_by: 'genre',
  });
  expect(() =>
    normalizeArgs(spec, {
      title: 'T',
      dataset: 'x',
      chart_type: 'pie',
      metric: 'count',
      group_by: 'g',
    }),
  ).toThrow('chart_type must be one of bar, line');
  expect(() => normalizeArgs(spec, { title: 'T' })).toThrow(
    'dataset is required',
  );
});

test('toMetric keeps saved metrics and wraps aggregates', () => {
  expect(toMetric('count')).toBe('count');
  expect(toMetric('sum(global_sales)')).toEqual({
    expressionType: 'SQL',
    sqlExpression: 'SUM(global_sales)',
    label: 'SUM(global_sales)',
  });
});

test('read tools wrap the MCP request shape and shrink the result', async () => {
  const mcp = fakeMcp({
    list_datasets: () =>
      ok({
        datasets: [{ id: 3, table_name: 'video_game_sales', extra: 'x' }],
      }),
    get_dataset_info: () =>
      ok({
        id: 3,
        table_name: 'video_game_sales',
        columns: [
          { column_name: 'genre', is_dttm: false },
          { column_name: 'year', is_dttm: true },
        ],
        metrics: [{ metric_name: 'count' }],
      }),
  });
  const bridge = new ToolBridge(mcp);
  expect(await bridge.execute('list_datasets', { search: 'video' })).toEqual({
    ok: true,
    data: [{ id: 3, name: 'video_game_sales' }],
  });
  expect(mcp.calls[0]).toEqual({
    name: 'list_datasets',
    args: {
      request: {
        search: 'video',
        page_size: 10,
        select_columns: ['id', 'table_name'],
      },
    },
  });
  expect((await bridge.execute('get_dataset', { dataset: 3 })).data).toEqual({
    id: 3,
    name: 'video_game_sales',
    columns: ['genre', 'year (date)'],
    metrics: ['count'],
  });
});

test('canvas tools keep the draft token and revision in the bridge', async () => {
  let revision = 1;
  const mcp = fakeMcp({
    create_canvas: () => ok({ id: 9, url: 'http://h/canvas/9/', revision: 1 }),
    list_datasets: () =>
      ok({ datasets: [{ id: 3, table_name: 'video_game_sales' }] }),
    get_dataset_info: () =>
      ok({
        id: 3,
        table_name: 'video_game_sales',
        columns: [{ column_name: 'Genre' }, { column_name: 'global_sales' }],
        metrics: [{ metric_name: 'count' }],
      }),
    create_canvas_draft: () =>
      ok({
        token: 'tk',
        canvas_id: 9,
        draft_revision: 1,
        url: 'http://h/canvas/9/?draft=tk',
      }),
    apply_canvas_draft_ops: args => {
      expect(args.revision).toBe(revision);
      revision += 1;
      return ok({ token: 'tk', draft_revision: revision });
    },
    commit_canvas_draft: () => ok({ url: 'http://h/canvas/9/' }),
  });
  const bridge = new ToolBridge(mcp);

  const created = await bridge.execute('create_canvas', { title: 'Games' });
  expect(created.navigateTo).toBe('/canvas/9/?draft=tk');
  expect(bridge.draft).toEqual({
    canvasId: 9,
    token: 'tk',
    revision: 1,
    url: '/canvas/9/?draft=tk',
  });

  await bridge.execute('add_markdown', { text: '# Hello' });
  const rejected = await bridge.execute('add_chart', {
    title: 'Sales by year',
    dataset: 'video game sales',
    chart_type: 'line',
    metric: 'SUM(global_sales)',
    group_by: 'year',
  });
  expect(rejected).toEqual({
    ok: false,
    data: {
      error:
        'video_game_sales has no column "year". Columns: Genre, global_sales',
    },
  });
  await bridge.execute('add_chart', {
    title: 'Sales by genre',
    dataset: 'video game sales',
    chart_type: 'bar',
    metric: 'sum(global_sales)',
    group_by: 'genre',
  });
  const writes = mcp.calls.filter(c =>
    ['apply_canvas_draft_ops', 'commit_canvas_draft'].includes(c.name),
  );
  const [markdownCall, chartCall] = writes;
  expect(markdownCall.args).toEqual({
    token: 'tk',
    revision: 1,
    ops: [{ op: 'add', widgetType: 'markdown', props: { content: '# Hello' } }],
  });
  expect(chartCall.args.revision).toBe(2);
  expect(chartCall.args.ops[0]).toEqual({
    op: 'add',
    widgetType: 'echarts',
    name: 'Sales by genre',
    props: {
      chartType: 'bar',
      dataBinding: {
        datasetId: 3,
        metrics: [
          {
            expressionType: 'SQL',
            sqlExpression: 'SUM(global_sales)',
            label: 'SUM(global_sales)',
          },
        ],
        dimensions: ['Genre'],
        rowLimit: 100,
      },
    },
  });

  const published = await bridge.execute('publish_canvas', {});
  expect(mcp.calls.filter(c => c.name === 'get_dataset_info')).toHaveLength(1);
  expect(mcp.calls[mcp.calls.length - 1]).toEqual({
    name: 'commit_canvas_draft',
    args: { token: 'tk', revision: 3 },
  });
  expect(published).toEqual({
    ok: true,
    data: { published: true, url: '/canvas/9/' },
    navigateTo: '/canvas/9/',
  });
  expect(bridge.draft).toEqual({});
});

test('draft tools without a draft, unknown tools and MCP errors fail softly', async () => {
  const mcp = fakeMcp({
    list_charts: () => ({ isError: true, data: 'denied', text: 'denied' }),
    create_canvas: () =>
      ok({ error: 'Invalid canvas', errors: { title: ['missing'] } }),
  });
  const bridge = new ToolBridge(mcp);
  expect(await bridge.execute('add_markdown', { text: 'x' })).toEqual({
    ok: false,
    data: { error: 'No canvas draft is open. Call create_canvas first.' },
  });
  expect((await bridge.execute('drop_tables', {})).ok).toBe(false);
  expect(await bridge.execute('list_charts', {})).toEqual({
    ok: false,
    data: { error: 'denied' },
  });
  expect(await bridge.execute('create_canvas', { title: 'x' })).toEqual({
    ok: false,
    data: { error: 'Invalid canvas {"title":["missing"]}' },
  });
  expect(mcp.calls.map(c => c.name)).toEqual(['list_charts', 'create_canvas']);
});

test('list_datasets retries a multi-word search with its first word', async () => {
  const mcp = fakeMcp({
    list_datasets: args =>
      ok({
        datasets:
          args.request.search === 'video'
            ? [{ id: 3, table_name: 'video_game_sales' }]
            : [],
      }),
  });
  const bridge = new ToolBridge(mcp);
  expect(
    (await bridge.execute('list_datasets', { search: 'video games' })).data,
  ).toEqual([{ id: 3, name: 'video_game_sales' }]);
  expect(fallbackTerm('births')).toBe('birth');
  expect(fallbackTerm('ab')).toBeUndefined();
});

test('appPath keeps only the path of absolute URLs', () => {
  expect(appPath('http://0.0.0.0:8080/canvas/2/#draft=x')).toBe(
    '/canvas/2/#draft=x',
  );
  expect(appPath('https://h.example')).toBe('/');
  expect(appPath('/canvas/2/')).toBe('/canvas/2/');
  expect(appPath(undefined)).toBeUndefined();
});

test('KPI, table and time filter tools build the widget ops', async () => {
  const applied: any[] = [];
  const mcp = fakeMcp({
    create_canvas: () => ok({ id: 1 }),
    create_canvas_draft: () => ok({ token: 't', draft_revision: 1 }),
    get_dataset_info: () =>
      ok({
        id: 3,
        table_name: 'video_game_sales',
        columns: [
          { column_name: 'year', is_dttm: true },
          { column_name: 'publisher' },
          { column_name: 'global_sales' },
        ],
        metrics: [{ metric_name: 'count' }],
      }),
    apply_canvas_draft_ops: args => {
      applied.push(args.ops[0]);
      return ok({ draft_revision: args.revision + 1 });
    },
  });
  const bridge = new ToolBridge(mcp);
  await bridge.execute('create_canvas', { title: 'x' });
  await bridge.execute('add_kpi', {
    title: 'Sales',
    dataset: 3,
    metric: 'SUM(global_sales)',
    suffix: 'M',
  });
  await bridge.execute('add_table', {
    title: 'Top publishers',
    dataset: 3,
    group_by: 'Publisher',
    metric: 'count',
    limit: 5,
  });
  const notDate = await bridge.execute('add_time_filter', {
    dataset: 3,
    column: 'publisher',
  });
  expect(notDate).toEqual({
    ok: false,
    data: { error: 'publisher is not a date column. Date columns: year' },
  });
  await bridge.execute('add_time_filter', { dataset: 3, column: 'year' });
  expect(
    (
      await bridge.execute('add_kpi', {
        title: 'Again',
        dataset: 3,
        metric: 'SUM(global_sales)',
        suffix: 'M',
      })
    ).data,
  ).toEqual({
    already_on_canvas: true,
    canvas_has: [
      'metric-tile: Sales',
      'ag-grid-table: Top publishers',
      'filter.time_range: Time range',
    ],
  });
  expect(applied.map(op => op.widgetType)).toEqual([
    'metric-tile',
    'ag-grid-table',
    'filter.time_range',
  ]);
  expect(applied[0].props).toMatchObject({
    dataBinding: { datasetId: 3, rowLimit: 1 },
    suffix: 'M',
  });
  expect(applied[1].props.dataBinding).toEqual({
    datasetId: 3,
    metrics: ['count'],
    dimensions: ['publisher'],
    orderBy: [{ field: 'count', descending: true }],
    rowLimit: 5,
  });
  expect(applied[2].props).toEqual({
    datasetId: 3,
    column: 'year',
    defaultTimeRange: '',
  });
  expect(affixes('M')).toEqual({ prefix: '', suffix: 'M' });
  expect(affixes(undefined, '$')).toEqual({ prefix: '$', suffix: '' });
  expect(affixes('$', 'M')).toEqual({ prefix: '$', suffix: 'M' });
});

test('matchColumn accepts one unambiguous near match', () => {
  const info = {
    id: 1,
    name: 'video_game_sales',
    columns: ['platform', 'publisher', 'year', 'global_sales', 'na_sales'].map(
      name => ({ name, temporal: name === 'year' }),
    ),
    metrics: [],
  };
  expect(matchColumn(info, 'Platforms')).toBe('platform');
  expect(matchColumn(info, 'publisher_name')).toBe('publisher');
  expect(matchColumn(info, 'Global Sales')).toBe('global_sales');
  expect(() => matchColumn(info, 'sales')).toThrow('has no column "sales"');
});

test('matchColumn tells non-Latin column names apart', () => {
  const info = {
    id: 1,
    name: 'sales_kz',
    columns: ['Қала', 'Выручка_₸', 'Расход', 'Скидка', '売上', '₸', '%'].map(
      name => ({ name, temporal: false }),
    ),
    metrics: [],
  };
  expect(matchColumn(info, 'Расход')).toBe('Расход');
  expect(matchColumn(info, 'Скидка')).toBe('Скидка');
  expect(matchColumn(info, 'Выручка_₸')).toBe('Выручка_₸');
  // Case and punctuation still don't matter, in any script.
  expect(matchColumn(info, 'выручка')).toBe('Выручка_₸');
  expect(matchColumn(info, 'қала')).toBe('Қала');
  expect(matchColumn(info, '売上')).toBe('売上');
  // A name with no letters or digits only matches itself.
  expect(matchColumn(info, '%')).toBe('%');
  expect(() => matchColumn(info, '€')).toThrow('has no column "€"');
  expect(() => matchColumn(info, 'Прибыль')).toThrow('has no column "Прибыль"');
  expect(checkMetric(info, 'SUM(Расход)')).toMatchObject({
    sqlExpression: 'SUM(Расход)',
  });
});

test('matchColumn does not treat a symbol-only column as a near match', () => {
  const info = {
    id: 1,
    name: 'orders',
    columns: ['%', 'region'].map(name => ({ name, temporal: false })),
    metrics: [],
  };
  expect(() => matchColumn(info, 'discount')).toThrow(
    'has no column "discount"',
  );
});

test('update_chart finds a widget by a non-Latin title', async () => {
  const mcp = fakeMcp({
    create_canvas: () => ok({ id: 9 }),
    create_canvas_draft: () => ok({ token: 't', draft_revision: 1 }),
    list_datasets: () => ok({ datasets: [{ id: 3, table_name: 'sales_kz' }] }),
    get_dataset_info: () =>
      ok({
        id: 3,
        table_name: 'sales_kz',
        columns: [{ column_name: 'Қала' }, { column_name: 'Расход' }],
        metrics: [{ metric_name: 'count' }],
      }),
    apply_canvas_draft_ops: args =>
      ok({
        draft_revision: args.revision + 1,
        ops: args.ops.map((op: any) => ({
          op: op.op,
          id: op.id ?? `n${args.revision}`,
        })),
      }),
  });
  const bridge = new ToolBridge(mcp);
  await bridge.execute('create_canvas', { title: 'Продажи' });
  await bridge.execute('add_chart', {
    title: 'Продажи',
    dataset: 'sales_kz',
    chart_type: 'bar',
    metric: 'count',
    group_by: 'Қала',
  });
  await bridge.execute('add_chart', {
    title: 'Счёт по Қала',
    dataset: 'sales_kz',
    chart_type: 'line',
    metric: 'count',
    group_by: 'Қала',
  });
  const result = await bridge.execute('update_chart', {
    chart: 'счёт по қала',
    group_by: 'Расход',
  });
  // The title follows the regrouping in any script, too.
  expect(result).toEqual({ ok: true, data: { changed: 'Счёт по Расход' } });
  const last = mcp.calls
    .filter(c => c.name === 'apply_canvas_draft_ops')
    .pop()!;
  expect(last.args.ops[0]).toMatchObject({
    op: 'set_props',
    id: 'n2',
    props: { dataBinding: { dimensions: ['Расход'] } },
  });
});

test('a bare column metric means its SUM; unknown datasets list the real ones', async () => {
  const info = {
    id: 1,
    name: 'video_game_sales',
    columns: [{ name: 'global_sales', temporal: false }],
    metrics: ['count'],
  };
  expect(checkMetric(info, 'global_sales')).toEqual({
    expressionType: 'SQL',
    sqlExpression: 'SUM(global_sales)',
    label: 'SUM(global_sales)',
  });
  expect(() => checkMetric(info, 'revenue')).toThrow('no saved metric');
  const mcp = fakeMcp({
    list_datasets: args =>
      ok({
        datasets: args.request.search
          ? []
          : [
              { id: 1, table_name: 'video_game_sales' },
              { id: 2, table_name: 'birth_names' },
            ],
      }),
  });
  const bridge = new ToolBridge(mcp);
  expect(
    (await bridge.execute('get_dataset', { dataset: 'global sales' })).data,
  ).toEqual({
    error:
      'No dataset matches "global sales". Datasets: video_game_sales, birth_names. Pass one of these names.',
  });
});

test('update_chart changes a chart it added, catching up after hand edits', async () => {
  let revision = 1;
  const mcp = fakeMcp({
    create_canvas: () => ok({ id: 9 }),
    create_canvas_draft: () => ok({ token: 't', draft_revision: 1 }),
    list_datasets: () =>
      ok({ datasets: [{ id: 3, table_name: 'video_game_sales' }] }),
    get_dataset_info: () =>
      ok({
        id: 3,
        table_name: 'video_game_sales',
        columns: [{ column_name: 'genre' }, { column_name: 'platform' }],
        metrics: [{ metric_name: 'count' }],
      }),
    // A drag on the canvas moved the draft to revision 5 meanwhile.
    get_canvas_draft: () => ok({ token: 't', draft_revision: 5 }),
    apply_canvas_draft_ops: args => {
      if (args.revision < revision) {
        return ok({ error: 'Draft revision conflict' });
      }
      revision = args.revision + 1;
      return ok({
        draft_revision: revision,
        ops: args.ops.map((op: any) => ({ op: op.op, id: op.id ?? 'n1' })),
      });
    },
  });
  const bridge = new ToolBridge(mcp);
  await bridge.execute('create_canvas', { title: 'Games' });
  await bridge.execute('add_chart', {
    title: 'Sales by genre',
    dataset: 'video_game_sales',
    chart_type: 'bar',
    metric: 'count',
    group_by: 'genre',
  });
  revision = 5;
  const result = await bridge.execute('update_chart', {
    chart: 'the bar chart',
    group_by: 'platforms',
    new_title: 'Sales by platform',
  });
  expect(result).toEqual({ ok: true, data: { changed: 'Sales by platform' } });
  const last = mcp.calls
    .filter(c => c.name === 'apply_canvas_draft_ops')
    .pop()!;
  expect(last.args.revision).toBe(5);
  expect(last.args.ops[0]).toMatchObject({
    op: 'set_props',
    id: 'n1',
    props: { chartType: 'bar', dataBinding: { dimensions: ['platform'] } },
  });
  expect(last.args.ops[1]).toEqual({
    op: 'rename',
    id: 'n1',
    name: 'Sales by platform',
  });
  expect(
    (await bridge.execute('update_chart', { chart: 'pie of nothing' })).data,
  ).toEqual({
    error:
      'No single widget matches "pie of nothing". On this canvas: Sales by platform.',
  });
});

test('plainTitle replaces formula titles', () => {
  expect(plainTitle('SUM(global_sales)', 'SUM(global_sales)', 'genre')).toEqual(
    {
      name: 'Global sales by genre',
      auto: true,
    },
  );
  expect(plainTitle('', 'COUNT(*)')).toEqual({ name: 'Count', auto: true });
  expect(plainTitle('Sales by genre', 'x', 'genre')).toEqual({
    name: 'Sales by genre',
    auto: false,
  });
});

test('update_chart retitles a regrouped chart', async () => {
  const mcp = fakeMcp({
    create_canvas: () => ok({ id: 9 }),
    create_canvas_draft: () => ok({ token: 't', draft_revision: 1 }),
    list_datasets: () =>
      ok({ datasets: [{ id: 3, table_name: 'video_game_sales' }] }),
    get_dataset_info: () =>
      ok({
        id: 3,
        table_name: 'video_game_sales',
        columns: [
          { column_name: 'genre' },
          { column_name: 'platform' },
          { column_name: 'global_sales' },
        ],
        metrics: [],
      }),
    apply_canvas_draft_ops: args =>
      ok({ draft_revision: 2, ops: args.ops.map(() => ({ id: 'n1' })) }),
  });
  const bridge = new ToolBridge(mcp);
  await bridge.execute('create_canvas', { title: 'Games' });
  await bridge.execute('add_chart', {
    title: 'Global Sales by Genre',
    dataset: 'video_game_sales',
    chart_type: 'bar',
    metric: 'SUM(global_sales)',
    group_by: 'genre',
  });
  expect(
    await bridge.execute('update_chart', {
      chart: 'echarts: Global Sales by Genre',
      group_by: 'platform',
    }),
  ).toEqual({ ok: true, data: { changed: 'Global Sales by Platform' } });
});

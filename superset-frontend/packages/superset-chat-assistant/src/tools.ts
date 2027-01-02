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
 * The compact tool profile: a few flat, short tools a small model can call
 * reliably, each mapped onto the full MCP tools. The prototype spike showed
 * small models fail on the raw MCP schemas (nested `request` wrappers, long
 * descriptions) but do well on flat `{search}` / `{dataset_id}` arguments.
 *
 * The bridge also keeps the canvas draft's token and revision itself, so the
 * model never has to copy them between calls.
 */
import type { McpCallResult } from './mcpClient';

export type ParamType = 'string' | 'integer' | 'enum';

export interface ToolParam {
  name: string;
  type: ParamType;
  description: string;
  required?: boolean;
  values?: string[];
}

export interface ToolSpec {
  name: string;
  description: string;
  params: ToolParam[];
  /** Write tools need an explicit confirm click before they run. */
  write: boolean;
}

export interface McpCaller {
  callTool(name: string, args: Record<string, unknown>): Promise<McpCallResult>;
}

export interface DraftState {
  canvasId?: number;
  token?: string;
  revision?: number;
  url?: string;
}

export interface ToolResult {
  ok: boolean;
  /** What goes back to the model: small, flat JSON. */
  data: unknown;
  /** Set when the canvas draft URL changed, so the UI can follow it. */
  navigateTo?: string;
}

export class ToolArgumentError extends Error {}

const AGGREGATE =
  /^\s*(SUM|AVG|MIN|MAX|COUNT|COUNT_DISTINCT)\s*\(\s*(.+?)\s*\)\s*$/i;

/** A saved metric name stays a string; an aggregate becomes an ad-hoc metric. */
export function toMetric(metric: string): unknown {
  const match = AGGREGATE.exec(metric);
  if (!match) {
    return metric;
  }
  const [, fn, column] = match;
  return {
    expressionType: 'SQL',
    sqlExpression: `${fn.toUpperCase()}(${column})`,
    label: `${fn.toUpperCase()}(${column})`,
  };
}

export interface DatasetInfo {
  id: number;
  name: string;
  columns: { name: string; temporal: boolean }[];
  metrics: string[];
}

/**
 * Small models mix up prefix and suffix ("M" as a prefix). Currency symbols
 * go before the number; letters and "%" go after it.
 */
export function affixes(
  prefix?: string,
  suffix?: string,
): { prefix: string; suffix: string } {
  const before = (prefix ?? '').trim();
  const after = (suffix ?? '').trim();
  if (before && !after && /^[A-Za-z%]+$/.test(before)) {
    return { prefix: '', suffix: before };
  }
  if (after && !before && /^[$€£¥]$/.test(after)) {
    return { prefix: after, suffix: '' };
  }
  return { prefix: before, suffix: after };
}

/** The label a query result column gets for a metric binding. */
export function metricLabel(metric: unknown): string {
  if (typeof metric === 'string') return metric;
  return String((metric as { label?: string })?.label ?? '');
}

function words(name: string): string {
  const text = name.replace(/_/g, ' ').trim();
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/**
 * Small models title widgets with the formula ("SUM(global_sales)"). Swap
 * such titles (or a missing one) for a plain one: "Global sales by genre".
 */
export function plainTitle(
  title: unknown,
  metric: unknown,
  groupBy?: string,
): { name: string; auto: boolean } {
  const given = typeof title === 'string' ? title.trim() : '';
  if (given && !/[()]/.test(given)) return { name: given, auto: false };
  const label = metricLabel(metric);
  const inner = AGGREGATE.exec(label)?.[2] ?? label;
  const base = words(inner === '*' ? 'count' : inner);
  return {
    name: groupBy ? `${base} by ${groupBy.replace(/_/g, ' ')}` : base,
    auto: true,
  };
}

/**
 * A name reduced to what matching compares: its letters, marks and digits,
 * in any script, lower-cased, with `separator` in place of everything else.
 * (Keeping only `[a-z0-9]` turned every non-Latin name into "", so they all
 * "matched" the first one.)
 */
export function comparable(value: string, separator = ''): string {
  return value
    .normalize('NFKC')
    .toLowerCase()
    .replace(/[^\p{L}\p{M}\p{N}]+/gu, separator)
    .trim();
}

/** The dataset's own spelling of `column`, or an error listing the columns. */
export function matchColumn(info: DatasetInfo, column: string): string {
  const singular = (value: string) => value.replace(/(es|s)$/, '');
  const verbatim = info.columns.find(c => c.name === column);
  if (verbatim) return verbatim.name;
  const wanted = comparable(column);
  // A name with no letters or digits ("%", "₸") has nothing to compare on:
  // it only ever matches verbatim, above.
  const named = wanted
    ? info.columns
        .map(c => ({ name: c.name, key: comparable(c.name) }))
        .filter(c => c.key)
    : [];
  const exact = named.find(c => c.key === wanted);
  if (exact) return exact.name;
  // Small models write "platforms", "Release Year" or "publisher_name":
  // accept one unambiguous near match.
  const near = named.filter(
    c =>
      singular(c.key) === singular(wanted) ||
      (wanted.length >= 4 &&
        (c.key.includes(wanted) || wanted.includes(c.key))),
  );
  if (near.length === 1) return near[0].name;
  throw new ToolArgumentError(
    `${info.name} has no column "${column}". Columns: ${info.columns.map(c => c.name).join(', ')}`,
  );
}

/** Checks a metric against the dataset and returns the binding form. */
export function checkMetric(info: DatasetInfo, metric: string): unknown {
  const match = AGGREGATE.exec(metric);
  if (match) {
    const [, fn, column] = match;
    if (column !== '*') {
      const name = matchColumn(info, column);
      return toMetric(`${fn}(${name})`);
    }
    return toMetric(metric);
  }
  const saved = info.metrics.find(
    m => m.toLowerCase() === metric.trim().toLowerCase(),
  );
  if (saved) return saved;
  // A bare column name ("global_sales") almost always means its total.
  try {
    return toMetric(`SUM(${matchColumn(info, metric)})`);
  } catch {
    throw new ToolArgumentError(
      `${info.name} has no saved metric "${metric}". Saved metrics: ${info.metrics.join(', ')}; or use SUM(column).`,
    );
  }
}

export const TOOL_SPECS: ToolSpec[] = [
  {
    name: 'list_datasets',
    description: 'Find datasets by name. Returns id and name.',
    params: [
      { name: 'search', type: 'string', description: 'Words in the name' },
    ],
    write: false,
  },
  {
    name: 'get_dataset',
    description:
      'Columns and saved metrics of one dataset. Call before add_chart.',
    params: [
      {
        name: 'dataset',
        type: 'string',
        description: 'Dataset name or id',
        required: true,
      },
    ],
    write: false,
  },
  {
    name: 'list_charts',
    description: 'Find saved charts by name. Returns id, name, type.',
    params: [
      { name: 'search', type: 'string', description: 'Words in the name' },
    ],
    write: false,
  },
  {
    name: 'list_dashboards',
    description: 'Find dashboards by title. Returns id and title.',
    params: [
      { name: 'search', type: 'string', description: 'Words in the title' },
    ],
    write: false,
  },
  {
    name: 'create_canvas',
    description:
      'Create a new canvas and open a draft of it. Later add_* calls go to this draft.',
    params: [
      {
        name: 'title',
        type: 'string',
        description: 'Canvas title',
        required: true,
      },
    ],
    write: true,
  },
  {
    name: 'add_markdown',
    description: 'Add a text block (Markdown) to the current canvas draft.',
    params: [
      {
        name: 'text',
        type: 'string',
        description: 'Markdown text',
        required: true,
      },
    ],
    write: true,
  },
  {
    name: 'add_chart',
    description:
      'Add a bar or line chart of one metric by one column to the current canvas draft.',
    params: [
      {
        name: 'title',
        type: 'string',
        description: 'Chart title',
        required: true,
      },
      {
        name: 'dataset',
        type: 'string',
        description: 'Dataset name or id',
        required: true,
      },
      {
        name: 'chart_type',
        type: 'enum',
        values: ['bar', 'line'],
        description: 'bar or line',
        required: true,
      },
      {
        name: 'metric',
        type: 'string',
        description: 'A saved metric name, or SUM(col) / AVG(col) / COUNT(*)',
        required: true,
      },
      {
        name: 'group_by',
        type: 'string',
        description: 'Column for the x axis',
        required: true,
      },
      {
        name: 'time_grain',
        type: 'enum',
        values: ['P1D', 'P1W', 'P1M', 'P3M', 'P1Y'],
        description: 'Only when group_by is a date column',
      },
    ],
    write: true,
  },
  {
    name: 'add_kpi',
    description:
      'Add a big-number tile showing one metric to the current canvas draft.',
    params: [
      {
        name: 'title',
        type: 'string',
        description: 'Tile title',
        required: true,
      },
      {
        name: 'dataset',
        type: 'string',
        description: 'Dataset name or id',
        required: true,
      },
      {
        name: 'metric',
        type: 'string',
        description: 'A saved metric name, or SUM(col) / AVG(col) / COUNT(*)',
        required: true,
      },
      {
        name: 'suffix',
        type: 'string',
        description: 'Text after the number, e.g. M',
      },
    ],
    write: true,
  },
  {
    name: 'update_chart',
    description:
      'Change a chart, KPI or table already on this canvas: its type, metric, grouping or title. Give only what changes.',
    write: true,
    params: [
      {
        name: 'chart',
        type: 'string',
        description: 'Title of the widget to change, as on the canvas',
        required: true,
      },
      {
        name: 'chart_type',
        type: 'enum',
        values: ['bar', 'line'],
        description: 'New chart type: bar or line',
      },
      {
        name: 'metric',
        type: 'string',
        description:
          'New metric: a saved metric name, or SUM(col) / AVG(col) / COUNT(*)',
      },
      {
        name: 'group_by',
        type: 'string',
        description: 'New column to group by',
      },
      { name: 'new_title', type: 'string', description: 'New title' },
    ],
  },
  {
    name: 'add_table',
    description:
      'Add a table of the top rows: a metric per value of one column, largest first.',
    params: [
      {
        name: 'title',
        type: 'string',
        description: 'Table title',
        required: true,
      },
      {
        name: 'dataset',
        type: 'string',
        description: 'Dataset name or id',
        required: true,
      },
      {
        name: 'group_by',
        type: 'string',
        description: 'Column for the rows',
        required: true,
      },
      {
        name: 'metric',
        type: 'string',
        description: 'A saved metric name, or SUM(col) / AVG(col) / COUNT(*)',
        required: true,
      },
      {
        name: 'limit',
        type: 'integer',
        description: 'How many rows (default 10)',
      },
    ],
    write: true,
  },
  {
    name: 'add_time_filter',
    description:
      'Add a time range filter on a date column; it filters the charts on the canvas.',
    params: [
      {
        name: 'dataset',
        type: 'string',
        description: 'Dataset name or id',
        required: true,
      },
      {
        name: 'column',
        type: 'string',
        description: 'A date column',
        required: true,
      },
    ],
    write: true,
  },
  {
    name: 'publish_canvas',
    description:
      'Publish the current canvas draft. Only when the user asks to publish.',
    params: [],
    write: true,
  },
];

const SPEC_BY_NAME = new Map(TOOL_SPECS.map(spec => [spec.name, spec]));

export function getToolSpec(name: string): ToolSpec | undefined {
  return SPEC_BY_NAME.get(name);
}

/** Validates and coerces the model's arguments against a tool's params. */
export function normalizeArgs(
  spec: ToolSpec,
  raw: Record<string, unknown> | undefined,
): Record<string, unknown> {
  const args: Record<string, unknown> = {};
  const input = raw ?? {};
  spec.params.forEach(param => {
    let value = input[param.name];
    if (value === undefined || value === null || value === '') {
      if (param.required) {
        throw new ToolArgumentError(`${param.name} is required`);
      }
      return;
    }
    if (param.type === 'integer') {
      const num = typeof value === 'number' ? value : Number(value);
      if (!Number.isInteger(num)) {
        throw new ToolArgumentError(`${param.name} must be an integer`);
      }
      value = num;
    } else {
      value = String(value);
      if (param.type === 'enum' && !param.values!.includes(value as string)) {
        throw new ToolArgumentError(
          `${param.name} must be one of ${param.values!.join(', ')}`,
        );
      }
    }
    args[param.name] = value;
  });
  return args;
}

/** "video games" -> "video": a looser retry term, or undefined. */
export function fallbackTerm(search: unknown): string | undefined {
  if (typeof search !== 'string') return undefined;
  const first = search
    .trim()
    .split(/[\s_-]+/)[0]
    ?.replace(/s$/i, '');
  return first && first.length >= 3 && first !== search.trim()
    ? first
    : undefined;
}

/**
 * MCP returns absolute URLs built from the server's configured base URL,
 * which may not be the address the browser uses; keep only the app path.
 */
export function appPath(url: unknown): string | undefined {
  if (typeof url !== 'string' || !url) return undefined;
  const match = /^[a-z][a-z0-9+.-]*:\/\/[^/]+(\/.*)?$/i.exec(url);
  return match ? match[1] || '/' : url;
}

function asList(data: unknown, key: string): any[] {
  if (Array.isArray(data)) return data;
  const value = (data as Record<string, unknown> | undefined)?.[key];
  return Array.isArray(value) ? value : [];
}

function errorOf(result: McpCallResult): string | undefined {
  if (result.isError) {
    return result.text || 'Tool failed';
  }
  const data = result.data as Record<string, unknown> | undefined;
  if (data && typeof data === 'object' && typeof data.error === 'string') {
    const details = data.errors ? ` ${JSON.stringify(data.errors)}` : '';
    return `${data.error}${details}`;
  }
  return undefined;
}

/**
 * Executes compact tools against the MCP service, as the logged-in user.
 */
export class ToolBridge {
  private mcp: McpCaller;

  draft: DraftState = {};

  constructor(mcp: McpCaller) {
    this.mcp = mcp;
  }

  private async call(
    name: string,
    args: Record<string, unknown>,
  ): Promise<{ data: any; error?: string }> {
    const result = await this.mcp.callTool(name, args);
    return { data: result.data, error: errorOf(result) };
  }

  private requireDraft(): Required<Pick<DraftState, 'token' | 'revision'>> {
    if (!this.draft.token || this.draft.revision === undefined) {
      throw new ToolArgumentError(
        'No canvas draft is open. Call create_canvas first.',
      );
    }
    return { token: this.draft.token, revision: this.draft.revision };
  }

  private datasets = new Map<number, DatasetInfo>();

  /** Every dataset name the user can see (first 50). */
  async listDatasetNames(): Promise<string[]> {
    const { data } = await this.call('list_datasets', {
      request: { page_size: 50, select_columns: ['id', 'table_name'] },
    });
    return asList(data, 'datasets').map(d => String(d.table_name));
  }

  private async datasetNames(): Promise<string> {
    return (await this.listDatasetNames()).join(', ');
  }

  /**
   * Resolves a dataset by id or by name, so the model doesn't have to chain
   * list_datasets -> id -> get_dataset (the step small models get wrong).
   */
  async resolveDataset(ref: unknown): Promise<DatasetInfo> {
    let id = Number(ref);
    if (!Number.isInteger(id)) {
      const name = String(ref ?? '').trim();
      const found = await this.execute('list_datasets', { search: name });
      const candidates = (found.ok ? found.data : []) as {
        id: number;
        name: string;
      }[];
      const wanted = name.toLowerCase().replace(/[\s-]+/g, '_');
      const exact = candidates.find(c => c.name?.toLowerCase() === wanted);
      const pick =
        exact ?? (candidates.length === 1 ? candidates[0] : undefined);
      if (!pick) {
        throw new ToolArgumentError(
          candidates.length
            ? `Several datasets match "${name}": ${candidates.map(c => c.name).join(', ')}`
            : `No dataset matches "${name}". Datasets: ${await this.datasetNames()}. Pass one of these names.`,
        );
      }
      ({ id } = pick);
    }
    const cached = this.datasets.get(id);
    if (cached) {
      this.lastDataset = cached.name;
      return cached;
    }
    const { data, error } = await this.call('get_dataset_info', {
      request: { identifier: id },
    });
    if (error) throw new ToolArgumentError(error);
    const info: DatasetInfo = {
      id: data?.id ?? id,
      name: data?.table_name,
      columns: asList(data, 'columns')
        .slice(0, 60)
        .map(c => ({ name: c.column_name, temporal: !!c.is_dttm })),
      metrics: asList(data, 'metrics')
        .slice(0, 30)
        .map(m => m.metric_name),
    };
    this.datasets.set(info.id, info);
    this.lastDataset = info.name;
    return info;
  }

  /** Widgets added to the current draft, to catch repeated calls. */
  private added = new Set<string>();

  /** Widgets this chat added, by node id, so it can change them later. */
  private widgets = new Map<
    string,
    { name: string; widgetType: string; props: Record<string, any> }
  >();

  /** What the draft holds so far, echoed back so the model keeps its place. */
  private onCanvas: string[] = [];

  private lastDataset?: string;

  /** One line for the system prompt about the open draft, if any. */
  describeCanvas(): string | undefined {
    if (!this.draft.token) return undefined;
    const names = [...this.widgets.values()].map(
      w => `${w.name} (${w.props?.chartType ?? w.widgetType})`,
    );
    return `A canvas draft is open; add to it unless the user asks for a new canvas. On it: ${names.join(', ') || 'nothing yet'}.${
      this.lastDataset
        ? ` Unless the user names another dataset, use ${this.lastDataset}.`
        : ''
    }`;
  }

  /** Finds a widget this chat added by its title, leniently. */
  private findWidget(
    title: string,
  ): [
    string,
    { name: string; widgetType: string; props: Record<string, any> },
  ] {
    const entries = [...this.widgets.entries()].filter(
      ([, w]) => w.widgetType !== 'markdown',
    );
    const norm = (text: string) => comparable(text, ' ');
    // Models copy the "echarts: Name" form from canvas_has.
    const wanted = norm(title.replace(/^[\w.-]+:\s*/, ''));
    const exact =
      entries.find(([, w]) => w.name === title) ??
      (wanted ? entries.find(([, w]) => norm(w.name) === wanted) : undefined);
    if (exact) return exact;
    // Empty on either side (a title of symbols only) is not a partial match.
    const partial = entries.filter(([, w]) => {
      const name = norm(w.name);
      return (
        !!wanted && !!name && (name.includes(wanted) || wanted.includes(name))
      );
    });
    if (partial.length === 1) return partial[0];
    // "the bar chart": match on the chart type.
    const byType = entries.filter(([, w]) =>
      wanted.split(' ').includes(String(w.props?.chartType)),
    );
    if (byType.length === 1) return byType[0];
    throw new ToolArgumentError(
      `No single widget matches "${title}". On this canvas: ${
        entries.map(([, w]) => w.name).join(', ') || 'nothing yet'
      }.`,
    );
  }

  private async applyOps(ops: Record<string, unknown>[]): Promise<ToolResult> {
    const { token, revision } = this.requireDraft();
    const key = JSON.stringify(
      ops.map(({ widgetType, props }) => [widgetType, props]),
    );
    if (this.added.has(key)) {
      // Not an error: small models retry errors in a loop. Say it's done.
      return {
        ok: true,
        data: { already_on_canvas: true, canvas_has: this.onCanvas },
      };
    }
    let { data, error } = await this.call('apply_canvas_draft_ops', {
      token,
      revision,
      ops,
    });
    if (error) {
      // The person may have dragged or resized widgets since our last write,
      // which moves the draft revision on. Catch up once and retry.
      const latest = await this.call('get_canvas_draft', { token });
      const next = latest.data?.draft_revision ?? latest.data?.revision;
      if (typeof next === 'number' && next !== revision) {
        this.draft.revision = next;
        ({ data, error } = await this.call('apply_canvas_draft_ops', {
          token,
          revision: next,
          ops,
        }));
      }
    }
    if (error) {
      return { ok: false, data: { error } };
    }
    const applied = Array.isArray(data?.ops) ? data.ops : [];
    ops.forEach((op, index) => {
      const id = applied[index]?.id;
      if (op.op === 'add' && typeof id === 'string') {
        this.widgets.set(id, {
          name: String(op.name ?? op.widgetType),
          widgetType: String(op.widgetType),
          props: op.props as Record<string, any>,
        });
      }
    });
    if (typeof data?.draft_revision === 'number') {
      this.draft.revision = data.draft_revision;
    }
    this.added.add(key);
    ops
      .filter(op => op.op === 'add')
      .forEach(op => {
        this.onCanvas.push(`${op.widgetType}${op.name ? `: ${op.name}` : ''}`);
      });
    const named = ops.filter(op => op.op === 'add' && op.name).pop();
    return {
      ok: true,
      data: {
        added: true,
        ...(named ? { widget: String(named.name) } : {}),
        canvas_has: this.onCanvas,
      },
    };
  }

  async execute(
    name: string,
    rawArgs: Record<string, unknown> | undefined,
  ): Promise<ToolResult> {
    const spec = getToolSpec(name);
    if (!spec) {
      return {
        ok: false,
        data: {
          error: `Unknown tool ${name}. Tools: ${TOOL_SPECS.map(s => s.name).join(', ')}`,
        },
      };
    }
    let args: Record<string, unknown>;
    try {
      args = normalizeArgs(spec, rawArgs);
    } catch (error) {
      return { ok: false, data: { error: (error as Error).message } };
    }
    try {
      return await this.run(name, args);
    } catch (error) {
      return { ok: false, data: { error: (error as Error).message } };
    }
  }

  private async run(
    name: string,
    args: Record<string, any>,
  ): Promise<ToolResult> {
    switch (name) {
      case 'list_datasets': {
        const search = (term?: string) =>
          this.call('list_datasets', {
            request: {
              ...(term ? { search: term } : {}),
              page_size: 10,
              select_columns: ['id', 'table_name'],
            },
          });
        let { data, error } = await search(args.search);
        // Small models search in plain words ("video games") for names like
        // video_game_sales; retry with the first word's stem.
        const stem = fallbackTerm(args.search);
        if (!error && !asList(data, 'datasets').length && stem) {
          ({ data, error } = await search(stem));
        }
        if (error) return { ok: false, data: { error } };
        return {
          ok: true,
          data: asList(data, 'datasets').map(d => ({
            id: d.id,
            name: d.table_name,
          })),
        };
      }
      case 'get_dataset': {
        const info = await this.resolveDataset(args.dataset);
        return {
          ok: true,
          data: {
            id: info.id,
            name: info.name,
            columns: info.columns.map(c =>
              c.temporal ? `${c.name} (date)` : c.name,
            ),
            metrics: info.metrics,
          },
        };
      }
      case 'list_charts': {
        const { data, error } = await this.call('list_charts', {
          request: {
            ...(args.search ? { search: args.search } : {}),
            page_size: 10,
            select_columns: ['id', 'slice_name', 'viz_type'],
          },
        });
        if (error) return { ok: false, data: { error } };
        return {
          ok: true,
          data: asList(data, 'charts').map(c => ({
            id: c.id,
            name: c.slice_name,
            type: c.viz_type,
          })),
        };
      }
      case 'list_dashboards': {
        const { data, error } = await this.call('list_dashboards', {
          request: {
            ...(args.search ? { search: args.search } : {}),
            page_size: 10,
            select_columns: ['id', 'dashboard_title'],
          },
        });
        if (error) return { ok: false, data: { error } };
        return {
          ok: true,
          data: asList(data, 'dashboards').map(d => ({
            id: d.id,
            title: d.dashboard_title,
          })),
        };
      }
      case 'create_canvas': {
        const created = await this.call('create_canvas', { title: args.title });
        if (created.error) return { ok: false, data: { error: created.error } };
        const canvasId = created.data?.id;
        const draft = await this.call('create_canvas_draft', {
          canvas_id: canvasId,
        });
        if (draft.error) return { ok: false, data: { error: draft.error } };
        this.added.clear();
        this.widgets.clear();
        this.onCanvas = [];
        this.draft = {
          canvasId,
          token: draft.data?.token,
          revision: draft.data?.draft_revision ?? draft.data?.revision,
          url: appPath(draft.data?.url),
        };
        return {
          ok: true,
          data: { canvas_id: canvasId, draft_url: this.draft.url },
          navigateTo: this.draft.url,
        };
      }
      case 'add_markdown':
        return this.applyOps([
          {
            op: 'add',
            widgetType: 'markdown',
            props: { content: args.text },
          },
        ]);
      case 'add_chart': {
        const info = await this.resolveDataset(args.dataset);
        const groupBy = matchColumn(info, args.group_by);
        const metric = checkMetric(info, args.metric);
        return this.applyOps([
          {
            op: 'add',
            widgetType: 'echarts',
            name: plainTitle(args.title, metric, groupBy).name,
            props: {
              chartType: args.chart_type,
              dataBinding: {
                datasetId: info.id,
                metrics: [metric],
                dimensions: [groupBy],
                ...(args.time_grain ? { timeGrain: args.time_grain } : {}),
                rowLimit: 100,
              },
            },
          },
        ]);
      }
      case 'add_kpi': {
        const info = await this.resolveDataset(args.dataset);
        const metric = checkMetric(info, args.metric);
        return this.applyOps([
          {
            op: 'add',
            widgetType: 'metric-tile',
            name: plainTitle(args.title, metric).name,
            props: {
              dataBinding: {
                datasetId: info.id,
                metrics: [metric],
                rowLimit: 1,
              },
              decimals: 0,
              ...affixes(args.prefix, args.suffix),
              label: '',
            },
          },
        ]);
      }
      case 'add_table': {
        const info = await this.resolveDataset(args.dataset);
        const groupBy = matchColumn(info, args.group_by);
        const metric = checkMetric(info, args.metric);
        return this.applyOps([
          {
            op: 'add',
            widgetType: 'ag-grid-table',
            name: plainTitle(args.title, metric, groupBy).name,
            props: {
              dataBinding: {
                datasetId: info.id,
                metrics: [metric],
                dimensions: [groupBy],
                orderBy: [{ field: metricLabel(metric), descending: true }],
                rowLimit: Math.min(Math.max(args.limit ?? 10, 1), 100),
              },
            },
          },
        ]);
      }
      case 'add_time_filter': {
        const info = await this.resolveDataset(args.dataset);
        const column = matchColumn(info, args.column);
        if (!info.columns.find(c => c.name === column)?.temporal) {
          throw new ToolArgumentError(
            `${column} is not a date column. Date columns: ${info.columns
              .filter(c => c.temporal)
              .map(c => c.name)
              .join(', ')}`,
          );
        }
        return this.applyOps([
          {
            op: 'add',
            widgetType: 'filter.time_range',
            name: 'Time range',
            props: {
              datasetId: info.id,
              column,
              // No default range: small models invent one ("Last year")
              // that empties every chart. The person picks it on the canvas.
              defaultTimeRange: '',
            },
          },
        ]);
      }
      case 'update_chart': {
        const [id, widget] = this.findWidget(String(args.chart));
        const props = structuredClone(widget.props);
        const binding = props.dataBinding;
        if (args.chart_type) {
          if (widget.widgetType !== 'echarts') {
            throw new ToolArgumentError(
              `"${widget.name}" is not a chart; only charts have a chart_type.`,
            );
          }
          props.chartType = args.chart_type;
        }
        if ((args.metric || args.group_by) && binding) {
          const info = await this.resolveDataset(binding.datasetId);
          if (args.metric) {
            binding.metrics = [checkMetric(info, args.metric)];
            if (binding.orderBy) {
              binding.orderBy = [
                { field: metricLabel(binding.metrics[0]), descending: true },
              ];
            }
          }
          if (args.group_by) {
            binding.dimensions = [matchColumn(info, args.group_by)];
          }
        }
        const ops: Record<string, unknown>[] = [{ op: 'set_props', id, props }];
        // Keep a generated title in step with what the chart now shows.
        const before = plainTitle(
          undefined,
          widget.props.dataBinding?.metrics?.[0],
          widget.props.dataBinding?.dimensions?.[0],
        ).name;
        const after = plainTitle(
          undefined,
          binding?.metrics?.[0],
          binding?.dimensions?.[0],
        ).name;
        // "Sales by Genre" regrouped by platform reads "Sales by Platform".
        const oldDim = String(widget.props.dataBinding?.dimensions?.[0] ?? '');
        const newDim = String(binding?.dimensions?.[0] ?? '');
        const swapped =
          oldDim && newDim && oldDim !== newDim
            ? widget.name.replace(
                // Whole-word in any script (`\\b` only knows ASCII), with the
                // column name taken literally.
                new RegExp(
                  `(?<![\\p{L}\\p{N}_])${oldDim
                    .replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
                    .replace(/_/g, '[ _]')}(?![\\p{L}\\p{N}_])`,
                  'iu',
                ),
                match =>
                  match[0] === match[0].toUpperCase()
                    ? words(newDim)
                    : newDim.replace(/_/g, ' '),
              )
            : widget.name;
        const newTitle =
          args.new_title ??
          (widget.name === before && after !== before
            ? after
            : swapped !== widget.name
              ? swapped
              : undefined);
        if (newTitle) {
          ops.push({ op: 'rename', id, name: newTitle });
        }
        const result = await this.applyOps(ops);
        if (!result.ok) return result;
        this.widgets.set(id, {
          ...widget,
          props,
          name: newTitle ?? widget.name,
        });
        return { ok: true, data: { changed: newTitle ?? widget.name } };
      }
      case 'publish_canvas': {
        const { token, revision } = this.requireDraft();
        const { data, error } = await this.call('commit_canvas_draft', {
          token,
          revision,
        });
        if (error) return { ok: false, data: { error } };
        this.draft = {};
        return {
          ok: true,
          data: { published: true, url: appPath(data?.url) },
          navigateTo: appPath(data?.url),
        };
      }
      default:
        return { ok: false, data: { error: `Unknown tool ${name}` } };
    }
  }
}

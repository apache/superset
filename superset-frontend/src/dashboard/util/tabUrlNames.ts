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
 * Readable tab names for the `active_tabs` URL param.
 *
 * Every tab has a URL name, stored in `meta.urlName` or derived from its
 * title. A URL name is unique among the tabs that share the same enclosing
 * tab, so a nested tab is addressed by the path of URL names from the
 * outermost tab, e.g. `regions/emea`. Several paths are joined with commas.
 * Tab IDs are accepted as well, so links made before URL names keep working.
 *
 * The same rules are implemented in `superset/dashboards/tab_url_names.py`.
 * Both test suites run the shared cases in `tabUrlNamesCases.json`, so a rule
 * changed on one side only fails the other side's tests.
 */
import { DASHBOARD_ROOT_ID } from './constants';
import { TAB_TYPE } from './componentTypes';

export const TAB_URL_NAME_MAX_LENGTH = 64;
export const TAB_PATH_SEPARATOR = '/';
export const TAB_ENTRY_SEPARATOR = ',';
const DEFAULT_TAB_URL_NAME = 'tab';
const URL_NAME_PATTERN = /^[a-z0-9]+(?:-[a-z0-9]+)*$/;

interface TabLayoutNode {
  type?: string;
  children?: string[];
  meta?: {
    text?: unknown;
    urlName?: unknown;
    previousUrlNames?: unknown;
    [key: string]: unknown;
  };
}

export type TabLayout = Record<string, TabLayoutNode | undefined>;

interface TabTree {
  /** Tab IDs in layout (depth-first) order */
  order: string[];
  /** ID of the nearest enclosing tab, or null for outermost tabs */
  scopeOf: Record<string, string | null>;
}

const treeCache = new WeakMap<TabLayout, TabTree>();
const namesCache = new WeakMap<TabLayout, Record<string, string>>();

function getTabTree(layout: TabLayout): TabTree {
  const cached = treeCache.get(layout);
  if (cached) {
    return cached;
  }
  const order: string[] = [];
  const scopeOf: Record<string, string | null> = {};
  const visited = new Set<string>();
  const stack: [string, string | null][] = [[DASHBOARD_ROOT_ID, null]];
  while (stack.length) {
    const [id, scope] = stack.pop()!;
    const node = layout[id];
    if (!visited.has(id) && node) {
      visited.add(id);
      let childScope = scope;
      if (node.type === TAB_TYPE) {
        order.push(id);
        scopeOf[id] = scope;
        childScope = id;
      }
      const children = Array.isArray(node.children) ? node.children : [];
      for (let i = children.length - 1; i >= 0; i -= 1) {
        if (typeof children[i] === 'string') {
          stack.push([children[i], childScope]);
        }
      }
    }
  }
  const tree = { order, scopeOf };
  treeCache.set(layout, tree);
  return tree;
}

/**
 * Turns a title into lowercase ASCII letters and digits separated by single
 * hyphens. Returns an empty string when nothing is left.
 */
export function slugifyTitle(title?: unknown): string {
  return (
    (typeof title === 'string' ? title : '')
      .normalize('NFKD')
      // eslint-disable-next-line no-control-regex
      .replace(/[^\x00-\x7F]/g, '')
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, '-')
      .replace(/^-+|-+$/g, '')
      .slice(0, TAB_URL_NAME_MAX_LENGTH)
      .replace(/-+$/, '')
  );
}

/**
 * Turns a tab title into a URL name.
 */
export function slugifyTabTitle(title?: unknown): string {
  return slugifyTitle(title) || DEFAULT_TAB_URL_NAME;
}

export function isValidTabUrlName(name: unknown): name is string {
  return (
    typeof name === 'string' &&
    name.length <= TAB_URL_NAME_MAX_LENGTH &&
    URL_NAME_PATTERN.test(name)
  );
}

function getStoredUrlName(node?: TabLayoutNode): string | undefined {
  const urlName = node?.meta?.urlName;
  return isValidTabUrlName(urlName) ? urlName : undefined;
}

function getPreviousUrlNames(node?: TabLayoutNode): string[] {
  const names = node?.meta?.previousUrlNames;
  return Array.isArray(names) ? names.filter(isValidTabUrlName) : [];
}

function withSuffix(base: string, suffix: number): string {
  const ending = `-${suffix}`;
  return `${base.slice(0, TAB_URL_NAME_MAX_LENGTH - ending.length).replace(/-+$/, '')}${ending}`;
}

function claimName(base: string, taken: Set<string>): string {
  let name = base;
  for (let suffix = 2; taken.has(name); suffix += 1) {
    name = withSuffix(base, suffix);
  }
  taken.add(name);
  return name;
}

/**
 * Names the tabs as getTabUrlNames does, leaving out the `excluded` tabs (but
 * not the tabs inside them).
 */
function computeTabUrlNames(
  layout: TabLayout,
  excluded: ReadonlySet<string> = new Set(),
): Record<string, string> {
  const tree = getTabTree(layout);
  const { scopeOf } = tree;
  const order = tree.order.filter(id => !excluded.has(id));
  const takenByScope = new Map<string | null, Set<string>>();
  const taken = (scope: string | null) => {
    if (!takenByScope.has(scope)) {
      takenByScope.set(scope, new Set());
    }
    return takenByScope.get(scope)!;
  };
  const names: Record<string, string> = {};
  order.forEach(id => {
    const stored = getStoredUrlName(layout[id]);
    if (stored) {
      names[id] = claimName(stored, taken(scopeOf[id]));
    }
  });
  // Historical names must not be reused by a new tab.
  order.forEach(id => {
    getPreviousUrlNames(layout[id]).forEach(name =>
      taken(scopeOf[id]).add(name),
    );
  });
  order.forEach(id => {
    if (!names[id]) {
      names[id] = claimName(
        slugifyTabTitle(layout[id]?.meta?.text),
        taken(scopeOf[id]),
      );
    }
  });
  return names;
}

/**
 * Returns the URL name of every tab reachable from the root. Stored names are
 * claimed first, in layout order; tabs without one get a name derived from
 * their title. Clashes within the same enclosing tab get a numeric suffix.
 */
export function getTabUrlNames(layout: TabLayout): Record<string, string> {
  const cached = namesCache.get(layout);
  if (cached) {
    return cached;
  }
  const names = computeTabUrlNames(layout);
  namesCache.set(layout, names);
  return names;
}

/**
 * Returns the IDs of the tab and of every tab enclosing it, outermost first.
 */
export function getTabPathIds(layout: TabLayout, tabId: string): string[] {
  const { scopeOf } = getTabTree(layout);
  if (!(tabId in scopeOf)) {
    return [];
  }
  const path: string[] = [];
  let current: string | null = tabId;
  while (current && !path.includes(current)) {
    path.unshift(current);
    current = scopeOf[current];
  }
  return path;
}

/**
 * Returns the URL path of a tab, e.g. `regions/emea`.
 */
export function getTabUrlPath(layout: TabLayout, tabId: string): string {
  const names = getTabUrlNames(layout);
  return getTabPathIds(layout, tabId)
    .map(id => names[id])
    .join(TAB_PATH_SEPARATOR);
}

/**
 * Returns the active tabs that are on screen and enclose no other active tab
 * on screen, in layout order. A tab is on screen when every tab enclosing it
 * is active.
 */
export function getActiveLeafTabs(
  layout: TabLayout,
  activeTabs?: string[] | null,
): string[] {
  const active = new Set(activeTabs ?? []);
  const { order, scopeOf } = getTabTree(layout);
  const visible = order.filter(id =>
    getTabPathIds(layout, id).every(pathId => active.has(pathId)),
  );
  const enclosing = new Set(
    visible.map(id => scopeOf[id]).filter((id): id is string => !!id),
  );
  return visible.filter(id => !enclosing.has(id));
}

/**
 * Builds the readable `active_tabs` value for the given active tabs, or null
 * when no tab is on screen.
 */
export function buildActiveTabsParam(
  layout: TabLayout,
  activeTabs?: string[] | null,
): string | null {
  const paths = getActiveLeafTabs(layout, activeTabs).map(id =>
    getTabUrlPath(layout, id),
  );
  return paths.length ? paths.join(TAB_ENTRY_SEPARATOR) : null;
}

function findInScope(
  layout: TabLayout,
  scope: string | null,
  segment: string,
): string | undefined {
  const { order, scopeOf } = getTabTree(layout);
  const names = getTabUrlNames(layout);
  const candidates = order.filter(id => scopeOf[id] === scope);
  const lower = segment.toLowerCase();
  return (
    candidates.find(id => id === segment) ??
    candidates.find(id => names[id] === lower) ??
    candidates.find(id => getPreviousUrlNames(layout[id]).includes(lower))
  );
}

export interface ResolvedActiveTabs {
  /** IDs of the tabs to activate */
  tabIds: string[];
  /** Entries naming a tab that does not exist */
  unresolved: string[];
}

/**
 * Resolves `active_tabs` entries, each a tab ID or a path of tab URL names
 * (current or previous), to tab IDs. A path whose tail no longer exists still
 * activates the tabs it could resolve.
 */
export function resolveActiveTabs(
  layout: TabLayout,
  entries: readonly unknown[],
): ResolvedActiveTabs {
  const tabIds: string[] = [];
  const unresolved: string[] = [];
  const directIds = new Set<string>();
  const add = (id: string) => {
    if (!tabIds.includes(id)) {
      tabIds.push(id);
    }
  };
  entries.forEach(entry => {
    if (typeof entry !== 'string' || !entry.trim()) {
      return;
    }
    if (layout[entry]?.type === TAB_TYPE) {
      directIds.add(entry);
      add(entry);
      return;
    }
    let scope: string | null = null;
    const segments = entry.split(TAB_PATH_SEPARATOR);
    for (let i = 0; i < segments.length; i += 1) {
      const match = findInScope(layout, scope, segments[i].trim());
      if (!match) {
        unresolved.push(entry);
        return;
      }
      add(match);
      scope = match;
    }
  });
  // Old permalinks can retain IDs of off-screen nested tabs. Expand a lone
  // nested ID, but never let an inferred ancestor displace an explicit
  // selection in the same Tabs component, regardless of entry order.
  const explicitIds = new Set(tabIds);
  const blockedAncestors = new Set<string>();
  Object.values(layout).forEach(node => {
    const children = Array.isArray(node?.children) ? node.children : [];
    if (children.some(id => explicitIds.has(id))) {
      children.forEach(id => {
        if (!explicitIds.has(id)) {
          blockedAncestors.add(id);
        }
      });
    }
  });
  const expanded = new Set<string>();
  tabIds.forEach(id => {
    const path = directIds.has(id) ? getTabPathIds(layout, id) : [];
    (path.length ? path : [id]).forEach(pathId => {
      if (pathId === id || !blockedAncestors.has(pathId)) {
        expanded.add(pathId);
      }
    });
  });
  return { tabIds: [...expanded], unresolved };
}

/**
 * Checks a URL name an editor typed for a tab. Returns an error message key
 * or null when the name can be used.
 */
export function getTabUrlNameError(
  layout: TabLayout,
  tabId: string,
  name: string,
): 'format' | 'taken' | null {
  if (!isValidTabUrlName(name)) {
    return 'format';
  }
  const { order, scopeOf } = getTabTree(layout);
  const names = getTabUrlNames(layout);
  const scope = scopeOf[tabId] ?? null;
  const taken = order.some(
    id =>
      id !== tabId &&
      scopeOf[id] === scope &&
      (names[id] === name || getPreviousUrlNames(layout[id]).includes(name)),
  );
  return taken ? 'taken' : null;
}

/**
 * Returns the meta of a tab after an editor changed its URL name. The
 * replaced name is kept so links that use it keep working.
 */
export function withTabUrlName<T extends TabLayoutNode['meta']>(
  meta: T,
  currentName: string,
  nextName: string,
): T {
  const stored: unknown[] = Array.isArray(meta?.previousUrlNames)
    ? meta.previousUrlNames
    : [];
  const previous = stored.filter(
    (name): name is string => isValidTabUrlName(name) && name !== nextName,
  );
  if (currentName !== nextName && !previous.includes(currentName)) {
    previous.unshift(currentName);
  }
  return {
    ...meta,
    urlName: nextName,
    previousUrlNames: previous,
  } as T;
}

/**
 * Stores the URL name of every tab that has none, so the name stays the same
 * when the tab is renamed. Mutates the layout.
 */
export function fillTabUrlNames(layout: TabLayout): void {
  const names = getTabUrlNames(layout);
  Object.entries(names).forEach(([id, name]) => {
    const node = layout[id];
    if (node && node.meta?.urlName !== name) {
      layout[id] = {
        ...node,
        // A displaced stored name belongs to another tab in this scope;
        // recording it as an alias would steal that tab's historical link.
        meta: { ...node.meta, urlName: name },
      };
    }
  });
  namesCache.delete(layout);
}

/**
 * Reconciles stored names after a scope change. Tabs already in a scope keep
 * their current and historical names before incoming tabs claim names. An
 * incoming tab without a stored name remains title-derived until save, unless
 * deriving it would take the name of a resident whose name is derived too.
 * Mutates the layout.
 */
export function preserveTabUrlNamesOnMove(
  layout: TabLayout,
  previousLayout: TabLayout,
): void {
  const { order, scopeOf } = getTabTree(layout);
  const previousTree = getTabTree(previousLayout);
  const moved = order.filter(
    id =>
      id in previousTree.scopeOf && scopeOf[id] !== previousTree.scopeOf[id],
  );
  if (!moved.length) {
    return;
  }
  // The names residents resolve to in their scopes without the incoming tabs.
  const residentNames = computeTabUrlNames(layout, new Set(moved));
  const takenByScope = new Map<string | null, Set<string>>();
  const taken = (scope: string | null) => {
    if (!takenByScope.has(scope)) {
      takenByScope.set(scope, new Set());
    }
    return takenByScope.get(scope)!;
  };
  // Stored names and aliases are claimed before any derived name, so only a
  // resident with a derived name can lose it to an incoming tab before it.
  const position = new Map(order.map((id, index) => [id, index]));
  const derivedResidents = new Map<string, string>();
  Object.keys(residentNames).forEach(id => {
    const scopeTaken = taken(scopeOf[id]);
    scopeTaken.add(residentNames[id]);
    getPreviousUrlNames(layout[id]).forEach(alias => scopeTaken.add(alias));
    if (!getStoredUrlName(layout[id])) {
      derivedResidents.set(`${scopeOf[id]}/${residentNames[id]}`, id);
    }
  });
  const displacesResident = (id: string, name: string) => {
    const resident = derivedResidents.get(`${scopeOf[id]}/${name}`);
    return (
      resident !== undefined && position.get(resident)! > position.get(id)!
    );
  };
  // Incoming tabs claim in the same order as getTabUrlNames: stored names,
  // then aliases, then names derived from titles.
  const incoming = moved
    .map(id => ({
      id,
      node: layout[id],
      scopeTaken: taken(scopeOf[id]),
    }))
    .filter((entry): entry is typeof entry & { node: TabLayoutNode } =>
      Boolean(entry.node),
    );
  const nextNames = new Map<string, string | undefined>();
  incoming.forEach(({ id, node, scopeTaken }) => {
    const stored = getStoredUrlName(node);
    if (stored) {
      nextNames.set(id, claimName(stored, scopeTaken));
    }
  });
  const nextAliases = new Map<string, string[]>();
  incoming.forEach(({ id, node, scopeTaken }) => {
    // Incoming aliases cannot take over links owned by the destination.
    const aliases = getPreviousUrlNames(node).filter(
      alias => !scopeTaken.has(alias),
    );
    aliases.forEach(alias => scopeTaken.add(alias));
    nextAliases.set(id, aliases);
  });
  incoming.forEach(({ id, node, scopeTaken }) => {
    if (getStoredUrlName(node)) {
      return;
    }
    // An unsaved tab keeps following its title unless deriving its name
    // would pass over the name of a derived-name resident after it; then it
    // stores the name it gets now, so it cannot push that resident off the
    // name its links use.
    const derived = slugifyTabTitle(node.meta?.text);
    let name = derived;
    let displaces = false;
    for (let suffix = 2; scopeTaken.has(name); suffix += 1) {
      displaces = displaces || displacesResident(id, name);
      name = withSuffix(derived, suffix);
    }
    scopeTaken.add(name);
    nextNames.set(id, displaces ? name : undefined);
  });
  incoming.forEach(({ id, node }) => {
    const stored = getStoredUrlName(node);
    const name = nextNames.get(id);
    const aliases = nextAliases.get(id) ?? [];
    if (
      name !== stored ||
      aliases.length !== getPreviousUrlNames(node).length
    ) {
      layout[id] = {
        ...node,
        meta: {
          ...node.meta,
          ...(name && { urlName: name }),
          previousUrlNames: aliases,
        },
      };
    }
  });
  namesCache.delete(layout);
}

/**
 * Encodes an `active_tabs` value for a query string, keeping the path and
 * entry separators readable.
 */
export function encodeActiveTabsValue(value: string): string {
  return encodeURIComponent(value).replace(/%2F/gi, '/').replace(/%2C/gi, ',');
}

/**
 * Returns `search` (without the leading `?`) with `name` set to `value`, or
 * removed when `value` is null. The value keeps readable separators.
 */
export function setReadableSearchParam(
  search: string,
  name: string,
  value: string | null,
): string {
  const params = new URLSearchParams(search);
  params.delete(name);
  const rest = params.toString();
  if (!value) {
    return rest;
  }
  return `${rest}${rest ? '&' : ''}${name}=${encodeActiveTabsValue(value)}`;
}

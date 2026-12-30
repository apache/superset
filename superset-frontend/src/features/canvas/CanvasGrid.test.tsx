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
  ComponentType,
  lazy,
  Suspense,
  useEffect,
  useLayoutEffect,
  useState,
} from 'react';
import type { CanvasRendererProps } from 'src/core/canvas/types';
import {
  act,
  fireEvent,
  render as baseRender,
  screen,
  waitFor,
  within,
} from 'spec/helpers/testing-library';
import {
  canvas,
  commands,
  menus,
  registerWidgetRenderer,
  WIDGET_MENU_LOCATION,
} from 'src/core';
import ExtensionsLoader from 'src/extensions/ExtensionsLoader';
import { BUILTIN_RENDERERS } from './builtinRenderers';
import CanvasGrid, {
  emptyScopeValues,
  EventValues,
  ScopeValues,
} from './CanvasGrid';
import { CanvasDefinitionResult, CanvasSettings, DraftChange } from './types';
import type { CanvasLayout } from './useCanvasLayout';
import { supersetTheme } from '@apache-superset/core/theme';

// The layout hook reports gestures through redux.
const render: typeof baseRender = (ui, options) =>
  baseRender(ui, { useRedux: true, ...options });

const settings: CanvasSettings = {
  refresh: { interval: 0, stagger: 0, exempt: [] },
  colors: { scheme: 'supersetColors', labelColors: { EMEA: '#123456' } },
  display: { showTimestamps: true },
  crossFilters: { enabled: true },
};

const result: CanvasDefinitionResult = {
  version: 1,
  revision: 3,
  definition: {
    version: 1,
    root: {
      layout: { columns: 24, gap: 16, rowUnit: 40 },
      children: ['f', 'g', 'lost', 'odd', 'unknown'],
    },
    nodes: {
      f: { widgetId: 'w-filter', layout: {} },
      g: { widgetId: 'w-group', layout: {}, children: ['c1'] },
      c1: {
        widgetType: 'test.chart',
        schemaVersion: 1,
        props: { title: 'Revenue' },
        layout: { colSpan: 6 },
      },
      lost: { widgetId: 'w-gone', layout: {} },
      odd: { widgetId: 'w-odd', layout: {} },
      unknown: { widgetId: 'w-unknown', layout: {} },
    },
    interactions: { filters: {}, crossFilters: {}, customizations: {} },
    settings,
  },
  filterScopes: { f: ['c1'] },
  crossFilterScopes: { odd: ['c1'] },
  customizationScopes: {},
  eventScopes: { odd: ['c1'] },
  placements: {
    f: { col: 1, row: 1, colSpan: 24, rowSpan: 1 },
    g: { col: 1, row: 2, colSpan: 24, rowSpan: 4 },
    lost: { col: 1, row: 6, colSpan: 12, rowSpan: 1 },
    odd: { col: 13, row: 6, colSpan: 12, rowSpan: 1 },
    unknown: { col: 1, row: 7, colSpan: 24, rowSpan: 1 },
    c1: { col: 1, row: 1, colSpan: 6, rowSpan: 1 },
  },
  // Every node auto-placed, as the stored layouts above are.
  layouts: {
    f: {},
    g: {},
    lost: {},
    odd: { colSpan: 12 },
    unknown: {},
    c1: { colSpan: 6 },
  },
  childOrder: {
    root: ['f', 'g', 'lost', 'odd', 'unknown'],
    g: ['c1'],
  },
  widgetTypes: {
    f: 'test.filter',
    g: 'test.group',
    c1: 'test.chart',
    odd: 'test.odd',
    unknown: 'test.unknown',
  },
  gridColumns: { g: 12 },
  layoutConstraints: { c1: { minColSpan: 2 } },
  canEdit: false,
};

const Chart = ({
  props,
  filters,
  crossFilters,
  events,
  colors,
  showTimestamp,
  refreshKey,
}: CanvasRendererProps) => (
  <div>
    <span>{`chart ${props?.title} filters=${JSON.stringify(filters)}`}</span>
    <span>{`cross=${JSON.stringify(crossFilters)}`}</span>
    <span>{`events=${JSON.stringify(events)}`}</span>
    <span>{`colors=${colors.scheme} timestamp=${showTimestamp} refresh=${refreshKey}`}</span>
  </div>
);
const CrossSource = ({ setCrossFilter, publish }: CanvasRendererProps) => (
  <>
    <button type="button" onClick={() => setCrossFilter('France')}>
      cross filter
    </button>
    <button type="button" onClick={() => publish('acme.highlight', 'France')}>
      highlight
    </button>
    <button type="button" onClick={() => publish('filter', 'France')}>
      publish filter
    </button>
  </>
);
const Filter = ({ setFilterValue }: CanvasRendererProps) => (
  <button type="button" onClick={() => setFilterValue('EMEA')}>
    set filter
  </button>
);
const Group = ({ renderGrid }: CanvasRendererProps) => (
  <section aria-label="group">{renderGrid()}</section>
);

const registrations = [
  registerWidgetRenderer('test.chart', Chart),
  registerWidgetRenderer('test.filter', Filter),
  registerWidgetRenderer('test.group', Group),
  registerWidgetRenderer('test.odd', CrossSource),
  // The real containers, for the marks that sit in their own chrome.
  ...['group', 'tabs', 'tab', 'filter.select'].map(widgetType =>
    registerWidgetRenderer(widgetType, BUILTIN_RENDERERS[widgetType]),
  ),
];

const layoutOf = (
  gridResult: CanvasDefinitionResult,
  place = jest.fn(),
): CanvasLayout => ({
  placements: gridResult.placements,
  layouts: gridResult.layouts,
  childOrder: gridResult.childOrder,
  layoutConstraints: gridResult.layoutConstraints,
  revision: gridResult.revision,
  saving: false,
  place,
  move: jest.fn(),
  swap: jest.fn(),
  // From the same definition: the hook keeps these in step with the writes,
  // and the grid reads them from it rather than from the fetched result.
  filterScopes: gridResult.filterScopes,
  crossFilterScopes: gridResult.crossFilterScopes,
  customizationScopes: gridResult.customizationScopes,
  eventScopes: gridResult.eventScopes,
  // The marks read this from the layout, not from the fetched definition: a
  // write updates the layout at once, while the definition waits for a poll.
  changes: gridResult.changes,
  remove: jest.fn(),
  tidy: jest.fn(),
  removed: new Set<string>(),
  dismissError: jest.fn(),
  adopt: jest.fn(),
});

/** A layout with fields overridden, for the acknowledged-state reads. */
const layoutWith = (
  gridResult: CanvasDefinitionResult,
  overrides: Partial<CanvasLayout>,
): CanvasLayout => ({ ...layoutOf(gridResult), ...overrides });

const renderGrid = (
  values: ScopeValues = emptyScopeValues(),
  onValueChange = jest.fn(),
  gridResult: CanvasDefinitionResult = result,
  place = jest.fn(),
  editable = false,
  events: EventValues = {},
  onPublish = jest.fn(),
) =>
  render(
    <CanvasGrid
      canvasId={7}
      result={gridResult}
      values={values}
      onValueChange={onValueChange}
      events={events}
      onPublish={onPublish}
      refreshKeys={{ c1: 2 }}
      layout={layoutOf(gridResult, place)}
      editable={editable}
    />,
  );
afterAll(() => registrations.forEach(registration => registration.dispose()));

test('renders widgets through their renderers, nested in grid containers', () => {
  renderGrid();

  expect(screen.getByRole('region', { name: 'group' })).toHaveTextContent(
    'chart Revenue filters=[]',
  );
  expect(
    screen.getByText('colors=supersetColors timestamp=true refresh=2'),
  ).toBeInTheDocument();
});

test('shows placeholders for unavailable widgets and unregistered types', () => {
  renderGrid();

  // One for the missing widget, one for the type with no renderer.
  expect(screen.getAllByText('This widget is unavailable')).toHaveLength(2);
});

test('a type with no renderer shows loading while extensions load, and unavailable once they have', () => {
  const loader = ExtensionsLoader.getInstance();
  const loading = jest.spyOn(loader, 'isLoading').mockReturnValue(true);
  let settle = () => {};
  const onReady = jest.spyOn(loader, 'onReady').mockImplementation(listener => {
    settle = listener;
    return () => {};
  });
  try {
    renderGrid();

    // The missing widget says so at once; the type may be an extension's on
    // its way.
    expect(screen.getAllByText('This widget is unavailable')).toHaveLength(1);
    expect(screen.getByTestId('loading-indicator')).toBeInTheDocument();

    loading.mockReturnValue(false);
    act(() => settle());

    expect(screen.getAllByText('This widget is unavailable')).toHaveLength(2);
    expect(screen.queryByTestId('loading-indicator')).not.toBeInTheDocument();
  } finally {
    loading.mockRestore();
    onReady.mockRestore();
  }
});

test('a placement whose widget is gone never holds up the canvas, while extensions load or once they have', () => {
  // A canvas whose one placement lost its widget, as when its saved widget is
  // deleted: no type, and no extension that could bring one.
  const gone: CanvasDefinitionResult = {
    ...result,
    definition: {
      ...result.definition,
      root: { ...result.definition.root, children: ['lost'] },
    },
    childOrder: { root: ['lost'] },
  };
  const loader = ExtensionsLoader.getInstance();
  const loading = jest.spyOn(loader, 'isLoading').mockReturnValue(true);
  let settle = () => {};
  const onReady = jest.spyOn(loader, 'onReady').mockImplementation(listener => {
    settle = listener;
    return () => {};
  });
  try {
    renderGrid(emptyScopeValues(), jest.fn(), gone);

    // It says so at once, never loading for the extensions.
    expect(screen.getByText('This widget is unavailable')).toBeInTheDocument();
    expect(screen.queryByTestId('loading-indicator')).not.toBeInTheDocument();

    loading.mockReturnValue(false);
    act(() => settle());

    expect(screen.getByText('This widget is unavailable')).toBeInTheDocument();
    expect(screen.queryByTestId('loading-indicator')).not.toBeInTheDocument();
  } finally {
    loading.mockRestore();
    onReady.mockRestore();
  }
});

test('filter values reach the nodes in the filter scope', () => {
  const onValueChange = jest.fn();
  renderGrid({ ...emptyScopeValues(), filter: { f: 'EMEA' } }, onValueChange);

  expect(
    screen.getByText(
      'chart Revenue filters=[{"filterNodeId":"f","value":"EMEA"}]',
    ),
  ).toBeInTheDocument();

  screen.getByRole('button', { name: 'set filter' }).click();

  expect(onValueChange).toHaveBeenCalledWith('filter', 'f', 'EMEA');
});

test('the placed widgets are lent to the canvas namespace', () => {
  renderGrid({
    ...emptyScopeValues(),
    filter: { f: 'EMEA' },
  });

  // Containers are left out, and so is a widget with no type.
  expect(canvas.getWidgets().map(({ nodeId }) => nodeId)).toEqual([
    'f',
    'c1',
    'odd',
    'unknown',
  ]);
  expect(canvas.getWidget('c1')).toEqual({
    canvasId: 7,
    nodeId: 'c1',
    widgetId: undefined,
    widgetType: 'test.chart',
    props: { title: 'Revenue' },
    filters: [{ filterNodeId: 'f', value: 'EMEA' }],
    crossFilters: [],
  });
});

test('an item with a context key shows on the widgets whose renderer set it, and on no other', () => {
  // Two placements of one extension type; only the first has a value to copy.
  const Keyed = ({ props, setMenuContext }: CanvasRendererProps) => {
    useEffect(() => {
      setMenuContext?.(props?.copyable ? ['acme.kpi.hasValue'] : []);
    }, [props?.copyable, setMenuContext]);
    return <span>{`kpi ${props?.label}`}</span>;
  };
  const keyed: CanvasDefinitionResult = {
    ...result,
    definition: {
      ...result.definition,
      root: { ...result.definition.root, children: ['k1', 'k2'] },
      nodes: {
        k1: {
          widgetType: 'test.kpi',
          schemaVersion: 1,
          props: { label: 'one', copyable: true },
          layout: { colSpan: 12 },
        },
        k2: {
          widgetType: 'test.kpi',
          schemaVersion: 1,
          props: { label: 'two' },
          layout: { colSpan: 12 },
        },
      },
    },
    filterScopes: {},
    crossFilterScopes: {},
    eventScopes: {},
    placements: {
      k1: { col: 1, row: 1, colSpan: 12, rowSpan: 1 },
      k2: { col: 13, row: 1, colSpan: 12, rowSpan: 1 },
    },
    layouts: { k1: { colSpan: 12 }, k2: { colSpan: 12 } },
    childOrder: { root: ['k1', 'k2'] },
    widgetTypes: { k1: 'test.kpi', k2: 'test.kpi' },
    gridColumns: {},
    layoutConstraints: {},
  };
  const disposables = [
    registerWidgetRenderer('test.kpi', Keyed),
    commands.registerCommand(
      { id: 'acme.kpi.copy', title: 'Copy value' },
      jest.fn(),
    ),
    menus.registerMenuItem(
      { view: 'test.kpi', command: 'acme.kpi.copy', when: 'acme.kpi.hasValue' },
      WIDGET_MENU_LOCATION,
      'primary',
    ),
  ];
  try {
    renderGrid(emptyScopeValues(), jest.fn(), keyed);

    const menuOf = (label: string) =>
      within(
        screen.getByText(`kpi ${label}`).closest('[data-test="canvas-node"]')!,
      ).queryByRole('button', { name: 'More Options' });
    expect(menuOf('one')).toBeInTheDocument();
    expect(menuOf('two')).toBeNull();
  } finally {
    disposables.forEach(disposable => disposable.dispose());
  }
});

test('a widget inside a container that is not a grid is lent to the namespace too', () => {
  // `g` lays its child out itself, so the server places only `g`.
  renderGrid(emptyScopeValues(), jest.fn(), {
    ...result,
    placements: Object.fromEntries(
      Object.entries(result.placements).filter(([id]) => id !== 'c1'),
    ),
    gridColumns: {},
  });

  expect(screen.getByRole('region', { name: 'group' })).toHaveTextContent(
    'chart Revenue',
  );
  expect(canvas.getWidget('c1')?.props).toEqual({ title: 'Revenue' });
});

/** A canvas of one `test.kpi` widget, a type no other test renders. */
const kpiCanvas: CanvasDefinitionResult = {
  ...result,
  definition: {
    ...result.definition,
    root: { ...result.definition.root, children: ['k1'] },
    nodes: {
      k1: {
        widgetType: 'test.kpi',
        schemaVersion: 1,
        props: {},
        layout: { colSpan: 12 },
      },
    },
  },
  filterScopes: {},
  crossFilterScopes: {},
  eventScopes: {},
  placements: { k1: { col: 1, row: 1, colSpan: 12, rowSpan: 1 } },
  layouts: { k1: { colSpan: 12 } },
  childOrder: { root: ['k1'] },
  widgetTypes: { k1: 'test.kpi' },
  gridColumns: {},
  layoutConstraints: {},
};

test("a renderer replaced by another of the same type takes the old one's context keys with it", async () => {
  const Keyed = ({ setMenuContext }: CanvasRendererProps) => {
    useEffect(() => setMenuContext?.(['acme.kpi.hasValue']), [setMenuContext]);
    return <span>kpi keyed</span>;
  };
  const Plain = () => <span>kpi plain</span>;
  const disposables = [
    registerWidgetRenderer('test.kpi', Keyed),
    commands.registerCommand(
      { id: 'acme.kpi.copy', title: 'Copy value' },
      jest.fn(),
    ),
    menus.registerMenuItem(
      { view: 'test.kpi', command: 'acme.kpi.copy', when: 'acme.kpi.hasValue' },
      WIDGET_MENU_LOCATION,
      'primary',
    ),
  ];
  try {
    renderGrid(emptyScopeValues(), jest.fn(), kpiCanvas);
    expect(
      screen.getByRole('button', { name: 'More Options' }),
    ).toBeInTheDocument();

    act(() => {
      disposables.push(registerWidgetRenderer('test.kpi', Plain));
    });

    expect(await screen.findByText('kpi plain')).toBeInTheDocument();
    await waitFor(() =>
      expect(screen.queryByRole('button', { name: 'More Options' })).toBeNull(),
    );
  } finally {
    disposables.forEach(disposable => disposable.dispose());
  }
});

test('a renderer that takes over keeps the context keys it sets in a layout effect', async () => {
  const Plain = () => <span>kpi plain</span>;
  const Keyed = ({ setMenuContext }: CanvasRendererProps) => {
    useLayoutEffect(
      () => setMenuContext?.(['acme.kpi.hasValue']),
      [setMenuContext],
    );
    return <span>kpi keyed</span>;
  };
  const disposables = [
    registerWidgetRenderer('test.kpi', Plain),
    commands.registerCommand(
      { id: 'acme.kpi.copy', title: 'Copy value' },
      jest.fn(),
    ),
    menus.registerMenuItem(
      { view: 'test.kpi', command: 'acme.kpi.copy', when: 'acme.kpi.hasValue' },
      WIDGET_MENU_LOCATION,
      'primary',
    ),
  ];
  try {
    renderGrid(emptyScopeValues(), jest.fn(), kpiCanvas);
    expect(screen.queryByRole('button', { name: 'More Options' })).toBeNull();

    act(() => {
      disposables.push(registerWidgetRenderer('test.kpi', Keyed));
    });

    expect(await screen.findByText('kpi keyed')).toBeInTheDocument();
    expect(
      await screen.findByRole('button', { name: 'More Options' }),
    ).toBeInTheDocument();
  } finally {
    disposables.forEach(disposable => disposable.dispose());
  }
});

test('context keys set in an effect survive the canvas suspending', async () => {
  let resolveLazy: (module: { default: ComponentType }) => void = () => {};
  const Lazy = lazy(
    () =>
      new Promise<{ default: ComponentType }>(resolve => {
        resolveLazy = resolve;
      }),
  );
  let showLazy: (show: boolean) => void = () => {};
  // Loads something lazily with no Suspense of its own, so the nearest one
  // above the canvas hides the whole grid while it loads.
  const Keyed = ({ setMenuContext }: CanvasRendererProps) => {
    const [lazyShown, setLazyShown] = useState(false);
    showLazy = setLazyShown;
    useEffect(() => setMenuContext?.(['acme.kpi.hasValue']), [setMenuContext]);
    return <span>kpi keyed{lazyShown && <Lazy />}</span>;
  };
  const disposables = [
    registerWidgetRenderer('test.kpi', Keyed),
    commands.registerCommand(
      { id: 'acme.kpi.copy', title: 'Copy value' },
      jest.fn(),
    ),
    menus.registerMenuItem(
      { view: 'test.kpi', command: 'acme.kpi.copy', when: 'acme.kpi.hasValue' },
      WIDGET_MENU_LOCATION,
      'primary',
    ),
  ];
  try {
    render(
      <Suspense fallback={<span>loading</span>}>
        <CanvasGrid
          canvasId={7}
          result={kpiCanvas}
          values={emptyScopeValues()}
          onValueChange={jest.fn()}
          events={{}}
          onPublish={jest.fn()}
          refreshKeys={{}}
          layout={layoutOf(kpiCanvas)}
          editable={false}
        />
      </Suspense>,
    );
    expect(
      await screen.findByRole('button', { name: 'More Options' }),
    ).toBeInTheDocument();

    await act(async () => showLazy(true));
    expect(screen.getByText('loading')).toBeInTheDocument();
    await act(async () => resolveLazy({ default: () => <i>lazy done</i> }));

    expect(await screen.findByText('lazy done')).toBeInTheDocument();
    expect(
      await screen.findByRole('button', { name: 'More Options' }),
    ).toBeInTheDocument();
  } finally {
    disposables.forEach(disposable => disposable.dispose());
  }
});

test('cross-filter values reach the nodes in the source scope', () => {
  const onValueChange = jest.fn();
  renderGrid(
    { ...emptyScopeValues(), crossFilter: { odd: 'France' } },
    onValueChange,
  );

  expect(
    screen.getByText('cross=[{"filterNodeId":"odd","value":"France"}]'),
  ).toBeInTheDocument();
  screen.getByRole('button', { name: 'cross filter' }).click();
  expect(onValueChange).toHaveBeenCalledWith('crossFilter', 'odd', 'France');
});

test('setting a cross-filter does nothing while cross-filters are off', () => {
  const onValueChange = jest.fn();
  const off: CanvasDefinitionResult = {
    ...result,
    definition: {
      ...result.definition,
      settings: { ...settings, crossFilters: { enabled: false } },
    },
  };
  renderGrid(emptyScopeValues(), onValueChange, off);

  screen.getByRole('button', { name: 'cross filter' }).click();

  expect(onValueChange).not.toHaveBeenCalled();
});

test('a canvas that is not editable gets no drag or resize handles', () => {
  renderGrid();

  expect(
    screen.queryByRole('button', { name: 'Move widget' }),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole('button', { name: /^Resize widget from/ }),
  ).not.toBeInTheDocument();
});

test('an editable canvas gets a handle per placed widget', () => {
  renderGrid(emptyScopeValues(), jest.fn(), result, jest.fn(), true);

  // Every node with a resolved placement, on the root grid and inside the
  // nested group, is draggable and resizable.
  expect(screen.getAllByRole('button', { name: 'Move widget' })).toHaveLength(
    Object.keys(result.placements).length,
  );
  // Four corners each.
  expect(
    screen.getAllByRole('button', { name: /^Resize widget from/ }),
  ).toHaveLength(Object.keys(result.placements).length * 4);
});

/**
 * jsdom carries none of the properties a gesture needs on its own
 * `PointerEvent`, so these are built on `MouseEvent` with the pointer id added
 * -- the same shape `CanvasGridSurface.test.tsx` uses.
 */
class TestPointerEvent extends MouseEvent {
  pointerId: number;

  constructor(type: string, init: MouseEventInit = {}) {
    super(type, { bubbles: true, cancelable: true, ...init });
    this.pointerId = 1;
  }
}

const dragRight = (handle: HTMLElement, dx: number) =>
  [
    new TestPointerEvent('pointerdown', { button: 0, clientX: 0, clientY: 0 }),
    new TestPointerEvent('pointermove', { clientX: dx, clientY: 0 }),
    new TestPointerEvent('pointerup', { clientX: dx, clientY: 0 }),
  ].forEach(event => fireEvent(handle, event));

beforeAll(() => {
  // jsdom lays nothing out, so every grid is told it is 1000px wide.
  Object.defineProperty(HTMLElement.prototype, 'clientWidth', {
    configurable: true,
    get: () => 1000,
  });
  // jsdom has no pointer capture; the gesture only needs it not to throw.
  HTMLElement.prototype.setPointerCapture = jest.fn();
  HTMLElement.prototype.releasePointerCapture = jest.fn();
});

test('a nested grid resizes against its own column count, not the root', () => {
  // 'c1' sits in group 'g', which declares 12 columns against the root's 24.
  // Handing the root count to the nested surface would let 'c1' grow to 24,
  // and would halve the column pitch so the same drag reported twice the
  // movement.
  const place = jest.fn();
  renderGrid(emptyScopeValues(), jest.fn(), result, place, true);

  const group = screen.getByRole('region', { name: 'group' });
  dragRight(group.querySelector('[data-corner="se"]') as HTMLElement, 2000);

  expect(place).toHaveBeenCalledWith(
    'c1',
    {
      col: 1,
      row: 1,
      colSpan: 12,
      rowSpan: 1,
    },
    'resize',
  );
});

test("a nested resize honours the widget's declared minimum span", () => {
  // 'c1' declares minColSpan 2 and starts at 6 of the group's 12 columns.
  // Dragging its corner well past the left edge must stop at 2, not 1: this
  // is what fails if `layoutConstraints` never reaches the nested surface.
  const place = jest.fn();
  renderGrid(emptyScopeValues(), jest.fn(), result, place, true);

  const group = screen.getByRole('region', { name: 'group' });
  // The bottom-right corner, dragged left: the span shrinks while the origin
  // stays put, so it is the minimum that stops it.
  dragRight(group.querySelector('[data-corner="se"]') as HTMLElement, -2000);

  expect(place).toHaveBeenCalledWith(
    'c1',
    {
      col: 1,
      row: 1,
      colSpan: 2,
      rowSpan: 1,
    },
    'resize',
  );
});

test('a press inside a group drags the widget, not the group', () => {
  // A deferred body press does not stop propagation -- a click has to reach
  // the widget -- so it bubbles to the nested grid and to the root one. Both
  // would start a gesture, the outer one would win the pointer, and the
  // group would move instead of the chart.
  const place = jest.fn();
  const { container } = renderGrid(
    emptyScopeValues(),
    jest.fn(),
    result,
    place,
    true,
  );

  const group = screen.getByRole('region', { name: 'group' });
  const inner = group.querySelector('.canvas-interactive') as HTMLElement;

  // jsdom lays nothing out, so say where the grids are. The drag stays inside
  // the group's band, and a box of no height is a band the pointer is never
  // in -- the drop would read as leaving the group for the canvas below it.
  const box = (el: HTMLElement, bottom: number) =>
    Object.defineProperty(el, 'getBoundingClientRect', {
      configurable: true,
      value: () => ({
        left: 0,
        top: 0,
        right: 1000,
        bottom,
        width: 1000,
        height: bottom,
        x: 0,
        y: 0,
        toJSON: () => ({}),
      }),
    });
  const [root, nested] = Array.from(
    container.querySelectorAll('[data-test="canvas-grid-surface"]'),
  ) as HTMLElement[];
  box(root, 800);
  box(nested, 400);
  box(container.querySelector('[data-node-id="g"]') as HTMLElement, 400);

  // Downwards: the group is full width, so a sideways drag cannot move it and
  // would never commit, hiding the very thing this guards.
  [
    new TestPointerEvent('pointerdown', { button: 0, clientX: 0, clientY: 0 }),
    new TestPointerEvent('pointermove', { clientX: 0, clientY: 112 }),
    new TestPointerEvent('pointerup', { clientX: 0, clientY: 112 }),
  ].forEach(event => fireEvent(inner, event));

  expect(place).toHaveBeenCalledTimes(1);
  expect(place.mock.calls[0][0]).toBe('c1');
});

test("the acknowledged reading order wins over the definition's", () => {
  // A `place` reorders the parent's children server-side, and the fetched
  // definition keeps the old order until the next poll. Reading it from the
  // definition would restore the stale order right after a drop.
  render(
    <CanvasGrid
      canvasId={7}
      result={result}
      values={emptyScopeValues()}
      onValueChange={jest.fn()}
      layout={layoutWith(result, {
        // The definition's root order starts 'f', 'g'; this swaps them.
        childOrder: { ...result.childOrder, root: ['g', 'f', 'lost'] },
      })}
      editable={false}
    />,
  );

  // Direct children of the root grid only: a nested grid's own children sit
  // inside their container and would interleave with them.
  const rendered = Array.from(
    document.querySelectorAll(
      '[data-test="canvas-grid"] > [data-test="canvas-grid-surface"] > [data-node-id]',
    ),
  ).map(node => node.getAttribute('data-node-id'));

  expect(rendered).toEqual(['g', 'f', 'lost']);
});

test('an ordered id the definition does not know yet is skipped, not thrown on', () => {
  render(
    <CanvasGrid
      canvasId={7}
      result={result}
      values={emptyScopeValues()}
      onValueChange={jest.fn()}
      layout={layoutWith(result, {
        childOrder: {
          root: ['f', 'g', 'fresh', 'lost', 'odd', 'unknown'],
          g: ['c1', 'fresh-child'],
        },
      })}
      editable={false}
    />,
  );

  expect(screen.getByRole('region', { name: 'group' })).toHaveTextContent(
    'chart Revenue filters=[]',
  );
  expect(document.querySelector('[data-node-id="fresh"]')).toBeNull();
  expect(document.querySelector('[data-node-id="fresh-child"]')).toBeNull();
});

test('the acknowledged span limits are what a resize clamps to', () => {
  // A container's row minimum follows the rows its children occupy, so a
  // write moves it. Clamping to the definition's limits would let the user
  // shrink a container past a minimum the server has already raised.
  const place = jest.fn();
  render(
    <CanvasGrid
      canvasId={7}
      result={result}
      values={emptyScopeValues()}
      onValueChange={jest.fn()}
      layout={layoutWith(result, {
        place,
        // 'c1' spans 6 of the group's 12 columns; this forbids going below 5.
        layoutConstraints: { c1: { minColSpan: 5 } },
      })}
      editable
    />,
  );

  const group = screen.getByRole('region', { name: 'group' });
  dragRight(group.querySelector('[data-corner="se"]') as HTMLElement, -2000);

  expect(place).toHaveBeenCalledWith(
    'c1',
    {
      col: 1,
      row: 1,
      colSpan: 5,
      rowSpan: 1,
    },
    'resize',
  );
});

test('a widget dragged out of a group moves into the grid it was dropped on', () => {
  // A drag only ever sent `place`, which changes a widget's layout inside the
  // container it already lives in -- so dropping a widget below its group
  // just grew the group. The drop now resolves which grid is under the
  // pointer and, when that is a different one, reparents the widget instead.
  const place = jest.fn();
  const move = jest.fn();
  const { container } = render(
    <CanvasGrid
      canvasId={7}
      result={result}
      values={emptyScopeValues()}
      onValueChange={jest.fn()}
      layout={layoutWith(result, { place, move })}
      editable
    />,
  );

  // Two grids: the root, and the one inside the group.
  const grids = container.querySelectorAll('[data-test="canvas-grid-surface"]');
  expect(grids).toHaveLength(2);
  const [root, inner] = Array.from(grids) as HTMLElement[];

  // jsdom lays nothing out, so say where each grid is. The root fills the
  // page; the group's grid is the band across its middle.
  const box = (el: HTMLElement, top: number, bottom: number) =>
    Object.defineProperty(el, 'getBoundingClientRect', {
      configurable: true,
      value: () => ({
        left: 0,
        top,
        right: 1000,
        bottom,
        width: 1000,
        height: bottom - top,
        x: 0,
        y: top,
        toJSON: () => ({}),
      }),
    });
  box(root, 0, 800);
  box(inner, 200, 400);
  // The group's box, which is what "inside the group" means: its grid is
  // only as tall as the rows its children fill.
  box(container.querySelector('[data-node-id="g"]') as HTMLElement, 200, 400);

  // 'c1' lives in the group. Drag it out, down into the root grid.
  const group = screen.getByRole('region', { name: 'group' });
  const handle = group.querySelector(
    '[data-test="canvas-drag-handle"]',
  ) as HTMLElement;

  fireEvent(
    handle,
    new TestPointerEvent('pointerdown', {
      button: 0,
      clientX: 100,
      clientY: 300,
    }),
  );
  // Well below the group's band, so the root grid is under the pointer.
  fireEvent(
    handle,
    new TestPointerEvent('pointermove', { clientX: 100, clientY: 700 }),
  );
  fireEvent(
    handle,
    new TestPointerEvent('pointerup', { clientX: 100, clientY: 700 }),
  );

  // Reparented, not merely re-laid-out.
  expect(place).not.toHaveBeenCalled();
  expect(move).toHaveBeenCalledTimes(1);
  expect(move).toHaveBeenCalledWith(
    'c1',
    'root',
    // Last in the root's reading order: it was dropped below everything
    // there. An insert at 0 would put it ahead of widgets it landed under.
    5,
    // Twelve columns, not six: half of the group's twelve carried across as
    // half of the root's twenty-four. Keeping the number would halve it on
    // screen; keeping the proportion is what the drop promised.
    { col: 1, row: 12, colSpan: 12, rowSpan: 1 },
    'drag',
  );
});

test('a widget dropped below the last row lands on the canvas, not in its group', () => {
  // The canvas is only as tall as the rows its widgets fill, so the page
  // below its last row sat outside every grid's box -- and a widget let go
  // there was found to be over no grid at all. The drag then went on reading
  // the gesture as a move inside the group the widget came from, so it stayed
  // in the group and the group stretched down to hold it, instead of the
  // widget becoming the canvas's new last row.
  const place = jest.fn();
  const move = jest.fn();
  const { container } = render(
    <CanvasGrid
      canvasId={7}
      result={result}
      values={emptyScopeValues()}
      onValueChange={jest.fn()}
      layout={layoutWith(result, { place, move })}
      editable
    />,
  );

  const [root, inner] = Array.from(
    container.querySelectorAll('[data-test="canvas-grid-surface"]'),
  ) as HTMLElement[];
  const box = (el: HTMLElement, top: number, bottom: number) =>
    Object.defineProperty(el, 'getBoundingClientRect', {
      configurable: true,
      value: () => ({
        left: 0,
        top,
        right: 1000,
        bottom,
        width: 1000,
        height: bottom - top,
        x: 0,
        y: top,
        toJSON: () => ({}),
      }),
    });
  // The group is the canvas's last row, so the two end at the same edge and
  // there is nothing at all below them.
  box(root, 0, 400);
  box(inner, 200, 400);
  box(container.querySelector('[data-node-id="g"]') as HTMLElement, 200, 400);

  const group = screen.getByRole('region', { name: 'group' });
  const handle = group.querySelector(
    '[data-test="canvas-drag-handle"]',
  ) as HTMLElement;
  fireEvent(
    handle,
    new TestPointerEvent('pointerdown', {
      button: 0,
      clientX: 100,
      clientY: 300,
    }),
  );
  // Past the bottom of the canvas itself.
  fireEvent(
    handle,
    new TestPointerEvent('pointermove', { clientX: 100, clientY: 700 }),
  );
  fireEvent(
    handle,
    new TestPointerEvent('pointerup', { clientX: 100, clientY: 700 }),
  );

  expect(place).not.toHaveBeenCalled();
  expect(move).toHaveBeenCalledTimes(1);
  expect(move).toHaveBeenCalledWith(
    'c1',
    'root',
    // Last in the root's reading order: it was let go below everything.
    5,
    // Below the last row the canvas had, which is what makes it the new one.
    { col: 1, row: 12, colSpan: 12, rowSpan: 1 },
    'drag',
  );
});

test('the container a drag would land in says so, and only it', () => {
  // Every widget shows its edges while a drag runs, which answers "where
  // could this go". The one the widget is actually going to has to answer a
  // different question, and only one widget can answer it.
  const { container } = render(
    <CanvasGrid
      canvasId={7}
      result={result}
      values={emptyScopeValues()}
      onValueChange={jest.fn()}
      layout={layoutWith(result, { place: jest.fn(), move: jest.fn() })}
      editable
    />,
  );

  const rect = (top: number, bottom: number) => ({
    configurable: true,
    value: () => ({
      left: 0,
      top,
      right: 1000,
      bottom,
      width: 1000,
      height: bottom - top,
      x: 0,
      y: top,
      toJSON: () => ({}),
    }),
  });
  const grids = container.querySelectorAll('[data-test="canvas-grid-surface"]');
  const [root, inner] = Array.from(grids) as HTMLElement[];
  Object.defineProperty(root, 'getBoundingClientRect', rect(0, 800));
  Object.defineProperty(inner, 'getBoundingClientRect', rect(200, 400));
  Object.defineProperty(
    container.querySelector('[data-node-id="g"]') as HTMLElement,
    'getBoundingClientRect',
    rect(200, 400),
  );

  const handle = container.querySelector(
    '[data-node-id="lost"] [data-test="canvas-drag-handle"]',
  ) as HTMLElement;
  const marked = () =>
    Array.from(container.querySelectorAll('[data-destination="true"]')).map(
      node => node.closest('[data-node-id]')?.getAttribute('data-node-id'),
    );

  fireEvent(
    handle,
    new TestPointerEvent('pointerdown', {
      button: 0,
      clientX: 100,
      clientY: 700,
    }),
  );
  expect(marked()).toEqual([]);

  // Up into the group's band.
  fireEvent(
    handle,
    new TestPointerEvent('pointermove', { clientX: 100, clientY: 300 }),
  );

  expect(marked()).toEqual(['g']);
  // And one drop preview, in the destination, not one per grid.
  expect(
    container.querySelectorAll('[data-test="canvas-drop-preview"]'),
  ).toHaveLength(1);

  fireEvent(
    handle,
    new TestPointerEvent('pointerup', { clientX: 100, clientY: 300 }),
  );

  expect(marked()).toEqual([]);
});

test('a group dragged across its own footprint is not moved into itself', () => {
  // The grid under the pointer is the innermost one, and while a container is
  // still over the place it started, that is its own. Asking the server to
  // make it its own child is refused, and the whole reposition is lost with
  // the refusal.
  const place = jest.fn();
  const move = jest.fn();
  const { container } = render(
    <CanvasGrid
      canvasId={7}
      result={result}
      values={emptyScopeValues()}
      onValueChange={jest.fn()}
      layout={layoutWith(result, { place, move })}
      editable
    />,
  );

  const rect = (top: number, bottom: number) => ({
    configurable: true,
    value: () => ({
      left: 0,
      top,
      right: 1000,
      bottom,
      width: 1000,
      height: bottom - top,
      x: 0,
      y: top,
      toJSON: () => ({}),
    }),
  });
  const grids = container.querySelectorAll('[data-test="canvas-grid-surface"]');
  const [root, inner] = Array.from(grids) as HTMLElement[];
  Object.defineProperty(root, 'getBoundingClientRect', rect(0, 800));
  Object.defineProperty(inner, 'getBoundingClientRect', rect(200, 400));
  Object.defineProperty(
    container.querySelector('[data-node-id="g"]') as HTMLElement,
    'getBoundingClientRect',
    rect(200, 400),
  );

  // The group's *own* handle: the one whose nearest node is the group, not
  // the handle of the child inside it.
  const handle = Array.from(
    container.querySelectorAll('[data-test="canvas-drag-handle"]'),
  ).find(
    node =>
      node.closest('[data-node-id]')?.getAttribute('data-node-id') === 'g',
  ) as HTMLElement;
  expect(handle).toBeDefined();
  [
    new TestPointerEvent('pointerdown', {
      button: 0,
      clientX: 100,
      clientY: 220,
    }),
    new TestPointerEvent('pointermove', { clientX: 100, clientY: 320 }),
    new TestPointerEvent('pointerup', { clientX: 100, clientY: 320 }),
  ].forEach(event => fireEvent(handle, event));

  // Repositioned where it already lives, not reparented.
  expect(move).not.toHaveBeenCalled();
  expect(place).toHaveBeenCalled();
});

test('a widget dragged into a group moves into it', () => {
  // The other direction: a widget that lives on the root grid, dropped over
  // a container's grid, belongs to that container afterwards.
  const place = jest.fn();
  const move = jest.fn();
  const { container } = render(
    <CanvasGrid
      canvasId={7}
      result={result}
      values={emptyScopeValues()}
      onValueChange={jest.fn()}
      layout={layoutWith(result, { place, move })}
      editable
    />,
  );

  const grids = container.querySelectorAll('[data-test="canvas-grid-surface"]');
  const [root, inner] = Array.from(grids) as HTMLElement[];
  const box = (el: HTMLElement, top: number, bottom: number) =>
    Object.defineProperty(el, 'getBoundingClientRect', {
      configurable: true,
      value: () => ({
        left: 0,
        top,
        right: 1000,
        bottom,
        width: 1000,
        height: bottom - top,
        x: 0,
        y: top,
        toJSON: () => ({}),
      }),
    });
  box(root, 0, 800);
  box(inner, 200, 400);
  // The group's box, which is what "inside the group" means: its grid is
  // only as tall as the rows its children fill.
  box(container.querySelector('[data-node-id="g"]') as HTMLElement, 200, 400);

  // 'lost' sits on the root grid. Drag it up into the group's band.
  const node = container.querySelector(
    '[data-node-id="lost"] [data-test="canvas-drag-handle"]',
  ) as HTMLElement;

  fireEvent(
    node,
    new TestPointerEvent('pointerdown', {
      button: 0,
      clientX: 100,
      clientY: 700,
    }),
  );
  fireEvent(
    node,
    new TestPointerEvent('pointermove', { clientX: 100, clientY: 300 }),
  );
  fireEvent(
    node,
    new TestPointerEvent('pointerup', { clientX: 100, clientY: 300 }),
  );

  expect(place).not.toHaveBeenCalled();
  expect(move).toHaveBeenCalledTimes(1);
  expect(move.mock.calls[0][1]).toBe('g');
});

test('a group does not scroll; a chart still does', () => {
  // What a group holds is placed in its own grid, bounded by the group's
  // rows, so there is nothing below to scroll to -- and a scrollbar inside a
  // group reads as a widget with more in it, which is never true. A chart or
  // a table renders at its natural height and still needs one.
  const { container } = render(
    <CanvasGrid
      canvasId={7}
      result={result}
      values={emptyScopeValues()}
      onValueChange={jest.fn()}
      layout={layoutOf(result)}
      editable
    />,
  );
  const group = container.querySelector(
    '[data-node-id="g"] > div > div',
  ) as HTMLElement;
  const chart = container.querySelector(
    '[data-node-id="lost"] > div > div',
  ) as HTMLElement;

  expect(getComputedStyle(group).overflow).toBe('clip');
  expect(getComputedStyle(chart).overflow).toBe('auto');
});

test('a widget dragged down through a tall group stays in it', () => {
  // A group is as tall as it was placed; its grid is only as tall as the rows
  // its children fill. Dragging a child down through the empty space below
  // them is still dragging it around inside the group -- testing the pointer
  // against the grid instead threw the widget out to the root the moment it
  // passed the last row, and shoved the group down to make room for it.
  const place = jest.fn();
  const move = jest.fn();
  const { container } = render(
    <CanvasGrid
      canvasId={7}
      result={result}
      values={emptyScopeValues()}
      onValueChange={jest.fn()}
      layout={layoutWith(result, { place, move })}
      editable
    />,
  );

  const rect = (top: number, bottom: number) => ({
    configurable: true,
    value: () => ({
      left: 0,
      top,
      right: 1000,
      bottom,
      width: 1000,
      height: bottom - top,
      x: 0,
      y: top,
      toJSON: () => ({}),
    }),
  });
  const grids = container.querySelectorAll('[data-test="canvas-grid-surface"]');
  const [root, inner] = Array.from(grids) as HTMLElement[];
  Object.defineProperty(root, 'getBoundingClientRect', rect(0, 800));
  // Four rows of group holding one row of child.
  Object.defineProperty(inner, 'getBoundingClientRect', rect(200, 250));
  Object.defineProperty(
    container.querySelector('[data-node-id="g"]') as HTMLElement,
    'getBoundingClientRect',
    rect(200, 400),
  );

  const handle = container.querySelector(
    '[data-node-id="c1"] [data-test="canvas-drag-handle"]',
  ) as HTMLElement;
  [
    new TestPointerEvent('pointerdown', {
      button: 0,
      clientX: 100,
      clientY: 220,
    }),
    new TestPointerEvent('pointermove', { clientX: 100, clientY: 380 }),
    new TestPointerEvent('pointerup', { clientX: 100, clientY: 380 }),
  ].forEach(event => fireEvent(handle, event));

  // Still the group's child: a move would have handed it to another parent.
  expect(move).not.toHaveBeenCalled();
  expect(place).toHaveBeenCalled();
  expect(place.mock.calls[0][0]).toBe('c1');
});

test('a container stays aimable while the grid around it reflows', () => {
  // The grid a widget starts in reflows as the drag previews it, pushing a
  // container along with everything else -- out from under the pointer,
  // before the pointer can be found to be over it. The drag then never
  // notices the container, keeps previewing the widget beside it, and the
  // container stays out of reach: dropping onto a group only ever shoved the
  // whole group down. Pinned at the positions they held when the drag began,
  // the targets stay where the user aimed.
  const move = jest.fn();
  const { container } = render(
    <CanvasGrid
      canvasId={7}
      result={result}
      values={emptyScopeValues()}
      onValueChange={jest.fn()}
      layout={layoutWith(result, { move })}
      editable
    />,
  );

  const grids = container.querySelectorAll('[data-test="canvas-grid-surface"]');
  const [root, inner] = Array.from(grids) as HTMLElement[];
  let innerTop = 200;
  const rect = (left: number, top: number, right: number, bottom: number) => ({
    left,
    top,
    right,
    bottom,
    width: right - left,
    height: bottom - top,
    x: left,
    y: top,
    toJSON: () => ({}),
  });
  Object.defineProperty(root, 'getBoundingClientRect', {
    configurable: true,
    value: () => rect(0, 0, 1000, 800),
  });
  // The group runs away as soon as the drag starts, as a live reflow does.
  // Its box and its grid move together, since one is inside the other.
  Object.defineProperty(inner, 'getBoundingClientRect', {
    configurable: true,
    value: () => rect(0, innerTop, 1000, innerTop + 200),
  });
  Object.defineProperty(
    container.querySelector('[data-node-id="g"]') as HTMLElement,
    'getBoundingClientRect',
    {
      configurable: true,
      value: () => rect(0, innerTop, 1000, innerTop + 200),
    },
  );

  const node = container.querySelector(
    '[data-node-id="lost"] [data-test="canvas-drag-handle"]',
  ) as HTMLElement;

  fireEvent(
    node,
    new TestPointerEvent('pointerdown', {
      button: 0,
      clientX: 100,
      clientY: 700,
    }),
  );
  // Arming pins the geometry; the group then moves far out of the way.
  fireEvent(
    node,
    new TestPointerEvent('pointermove', { clientX: 100, clientY: 650 }),
  );
  innerTop = 5000;
  fireEvent(
    node,
    new TestPointerEvent('pointermove', { clientX: 100, clientY: 300 }),
  );
  fireEvent(
    node,
    new TestPointerEvent('pointerup', { clientX: 100, clientY: 300 }),
  );

  // Aimed at where the group was, so that is where it lands.
  expect(move).toHaveBeenCalledTimes(1);
  expect(move.mock.calls[0][1]).toBe('g');
});

test('events of any kind reach the nodes in the publisher auto scope', () => {
  const onValueChange = jest.fn();
  const onPublish = jest.fn();
  renderGrid(
    emptyScopeValues(),
    onValueChange,
    result,
    jest.fn(),
    false,
    { 'acme.highlight': { odd: 'France' } },
    onPublish,
  );

  expect(
    screen.getByText(
      'events=[{"kind":"acme.highlight","sourceNodeId":"odd","value":"France"}]',
    ),
  ).toBeInTheDocument();
  screen.getByRole('button', { name: 'highlight' }).click();
  expect(onPublish).toHaveBeenCalledWith('acme.highlight', 'odd', 'France');
});

test('publishing a scope kind on the generic bus does nothing', () => {
  const onValueChange = jest.fn();
  const onPublish = jest.fn();
  renderGrid(
    emptyScopeValues(),
    onValueChange,
    result,
    jest.fn(),
    false,
    {},
    onPublish,
  );

  screen.getByRole('button', { name: 'publish filter' }).click();

  expect(onPublish).not.toHaveBeenCalled();
  expect(onValueChange).not.toHaveBeenCalled();
});

const marked = (...changes: DraftChange[]) => ({ ...result, changes });

/** The box a node's content renders in. */
const contentOf = (container: HTMLElement, nodeId: string) =>
  container.querySelector(
    `[data-node-id="${nodeId}"] > .canvas-interactive > .canvas-content`,
  ) as HTMLElement;

/** A node's own change mark, drawn by the surface over its box. */
const markOf = (container: HTMLElement, nodeId: string) =>
  Array.from(
    container.querySelectorAll<HTMLElement>('[data-test="canvas-widget-mark"]'),
  ).find(
    mark =>
      mark.closest('[data-node-id]')?.getAttribute('data-node-id') === nodeId,
  );

test('a widget carries the mark of what just happened to it', () => {
  const { container } = renderGrid(emptyScopeValues(), jest.fn(), {
    ...marked({ kind: 'moved', nodeId: 'c1', by: 'user' }),
    titles: { c1: 'Revenue' },
  });

  const mark = markOf(container, 'c1') as HTMLElement;
  expect(mark).toHaveTextContent('Moved');
  // In the title row, after the name, so a long name is cut before the tag.
  const title = screen.getByTestId('canvas-widget-title');
  expect(title.parentElement).toContainElement(mark);
  expect(
    title.compareDocumentPosition(mark) & Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
});

test('a long title is cut short with the whole of it in a tooltip', async () => {
  renderGrid(emptyScopeValues(), jest.fn(), {
    ...result,
    titles: { c1: 'A title far too long for the card it sits on' },
  });
  const title = screen.getByTestId('canvas-widget-title');
  Object.defineProperty(title, 'scrollWidth', { value: 400 });
  Object.defineProperty(title, 'clientWidth', { value: 100 });

  fireEvent.mouseEnter(title);

  expect(await screen.findByRole('tooltip')).toHaveTextContent(
    'A title far too long for the card it sits on',
  );
});

test('a changed widget with no name still says what happened', () => {
  // The mark is the news; a widget nobody named has it just the same, and no
  // title row appears to hold it.
  const { container } = renderGrid(
    emptyScopeValues(),
    jest.fn(),
    marked({ kind: 'new', nodeId: 'c1', by: 'ai' }),
  );

  expect(markOf(container, 'c1')).toHaveTextContent('New');
  expect(screen.queryByTestId('canvas-widget-title')).not.toBeInTheDocument();
});

test('a widget that was both edited and moved says it was edited', () => {
  // "The numbers changed" and "it only moved" are different news, and the
  // second must not hide the first -- which is what showing the most recent
  // change alone would do. The list arrives newest first.
  renderGrid(
    emptyScopeValues(),
    jest.fn(),
    marked(
      { kind: 'moved', nodeId: 'c1', by: 'user' },
      { kind: 'edited', nodeId: 'c1', by: 'ai' },
    ),
  );

  expect(screen.getByTestId('canvas-widget-mark')).toHaveTextContent('Edited');
});

const cardOf = (container: HTMLElement, nodeId: string) =>
  contentOf(container, nodeId).querySelector(
    '[data-test="canvas-widget-card"]',
  ) as HTMLElement;

test.each([
  ['new', supersetTheme.colorSuccess],
  ['edited', supersetTheme.colorInfo],
] as const)('a %s widget is outlined on its card', (kind, colour) => {
  const { container } = renderGrid(
    emptyScopeValues(),
    jest.fn(),
    marked({ kind, nodeId: 'c1', by: 'ai' }),
  );

  expect(cardOf(container, 'c1')).toHaveStyle({ borderColor: colour });
});

test.each(['moved', 'resized'] as const)(
  'a %s widget is tagged but keeps its plain border',
  kind => {
    const { container } = renderGrid(
      emptyScopeValues(),
      jest.fn(),
      marked({ kind, nodeId: 'c1', by: 'user' }),
    );

    expect(markOf(container, 'c1')).toBeInTheDocument();
    expect(cardOf(container, 'c1')).toHaveStyle({
      borderColor: supersetTheme.colorBorder,
    });
  },
);

test('a canvas whose every widget is new marks none of them', () => {
  // Never saved: everything on it is new, so marking it says nothing.
  const { container } = renderGrid(
    emptyScopeValues(),
    jest.fn(),
    marked(
      ...result.definition.root.children.map(
        nodeId => ({ kind: 'new', nodeId, by: 'ai' }) as DraftChange,
      ),
    ),
  );

  expect(screen.queryByTestId('canvas-widget-mark')).not.toBeInTheDocument();
  expect(container.querySelector('[data-change]')).toBeNull();
});

test('a saved canvas whose widgets were all replaced marks the new ones', () => {
  renderGrid(
    emptyScopeValues(),
    jest.fn(),
    marked(
      ...result.definition.root.children.map(
        nodeId => ({ kind: 'new', nodeId, by: 'ai' }) as DraftChange,
      ),
      { kind: 'removed', nodeId: 'old', by: 'ai' },
    ),
  );

  expect(screen.getAllByTestId('canvas-widget-mark').length).toBeGreaterThan(0);
});

test('leaf widgets sit on a card, containers do not', () => {
  const { container } = renderGrid();

  expect(cardOf(container, 'c1')).toBeInTheDocument();
  expect(cardOf(container, 'f')).toBeInTheDocument();
  expect(
    container.querySelector(
      '[data-node-id="g"] > .canvas-interactive > .canvas-content > [data-test="canvas-widget-card"]',
    ),
  ).toBeNull();
});

test('a card fills its cell and scrolls its own body', () => {
  const { container } = renderGrid(emptyScopeValues(), jest.fn(), {
    ...result,
    titles: { c1: 'Revenue' },
  });

  const card = cardOf(container, 'c1');
  expect(card).toHaveStyle({ height: '100%', display: 'flex' });
  const body = card.lastElementChild as HTMLElement;
  expect(body).toHaveStyle({ overflow: 'auto', minHeight: '0' });
});

test('a filter labels itself rather than taking a title row', () => {
  renderGrid(emptyScopeValues(), jest.fn(), {
    ...result,
    widgetTypes: { ...result.widgetTypes, f: 'filter.select' },
    titles: { f: 'Region' },
  });

  expect(screen.queryByTestId('canvas-widget-title')).not.toBeInTheDocument();
  expect(screen.getByTestId('canvas-filter-label')).toHaveTextContent('Region');
});

test('a filter carries its change tag beside its label', () => {
  renderGrid(emptyScopeValues(), jest.fn(), {
    ...marked({ kind: 'resized', nodeId: 'f', by: 'user' }),
    widgetTypes: { ...result.widgetTypes, f: 'filter.select' },
    titles: { f: 'Region' },
  });

  const mark = screen.getByTestId('canvas-widget-mark');
  expect(mark).toHaveTextContent('Resized');
  // In the label's row, not floating over the control.
  expect(mark.parentElement).toContainElement(
    screen.getByTestId('canvas-filter-label'),
  );
});

test('a mark is shown on a canvas at rest and takes no presses', () => {
  const { container } = renderGrid(
    emptyScopeValues(),
    jest.fn(),
    marked({ kind: 'moved', nodeId: 'c1', by: 'user' }),
    jest.fn(),
    false,
  );

  const mark = markOf(container, 'c1') as HTMLElement;
  expect(mark).toBeVisible();
  const slot = getComputedStyle(mark.parentElement as HTMLElement);
  expect(slot.pointerEvents).toBe('none');
  // Left of the remove button and the grip: 6 units each, a unit apart, 4 in
  // from the right edge, plus a gap.
  expect(slot.right).toBe('76px');
});

test('a title reserves no room for the handles while editing', () => {
  // Titles used to shift right on entering a plan to clear the grip; the
  // handles sit on their own backdrop over the row instead.
  renderGrid(
    emptyScopeValues(),
    jest.fn(),
    { ...result, titles: { c1: 'Revenue' } },
    jest.fn(),
    true,
  );

  const row = screen.getByTestId('canvas-widget-title')
    .parentElement as HTMLElement;
  expect(['', '0px']).toContain(getComputedStyle(row).paddingLeft);
});

test('an unchanged canvas marks nothing', () => {
  renderGrid();

  expect(screen.queryByTestId('canvas-widget-mark')).not.toBeInTheDocument();
});

test('a removed widget is left to the banner, not marked on the canvas', () => {
  // It is gone from the grid; there is nothing left to put a tag on.
  renderGrid(
    emptyScopeValues(),
    jest.fn(),
    marked({ kind: 'removed', nodeId: 'c1', by: 'user' }),
  );

  expect(screen.queryByTestId('canvas-widget-mark')).not.toBeInTheDocument();
});

test('the tag on a widget carries the same colour as the list', () => {
  // One map feeds both, so a change cannot be described one way on the canvas
  // and another in the banner.
  const { container } = renderGrid(
    emptyScopeValues(),
    jest.fn(),
    marked({ kind: 'edited', nodeId: 'c1', by: 'user' }),
  );

  expect(container.querySelector('.ant-tag-processing')).not.toBeNull();
});

test('a group grows to hold a widget dropped past its last row', () => {
  // The server does this on the write, but the write lands optimistically and
  // a container clips what does not fit -- so without growing it here the
  // widget is drawn cut in half at the group's edge for a whole round trip.
  const overflowing: CanvasDefinitionResult = {
    ...result,
    chromeRows: { g: 1 },
    layouts: {
      ...result.layouts,
      g: { col: 1, row: 2, colSpan: 24, rowSpan: 4 },
      // Four rows into a group that has room for three under its title.
      c1: { col: 1, row: 4, colSpan: 6, rowSpan: 2 },
    },
  };
  const { container } = renderGrid(emptyScopeValues(), jest.fn(), overflowing);
  const rowOf = (nodeId: string) =>
    getComputedStyle(
      container.querySelector(`[data-node-id="${nodeId}"]`) as HTMLElement,
    ).gridRow;

  // Five rows of content plus the group's own title row.
  expect(rowOf('g')).toBe('2/span 6');
  // And the widget below it is pushed clear rather than overlapped.
  expect(rowOf('lost')).toBe('8/span 1');
});

test('a group that already holds what is in it keeps the height it was sent', () => {
  // The placements the server resolved, untouched: re-deriving an answer that
  // is already right only gives the two somewhere to disagree.
  const { container } = renderGrid();

  expect(
    getComputedStyle(
      container.querySelector('[data-node-id="g"]') as HTMLElement,
    ).gridRow,
  ).toBe('2/span 4');
});

test('a group is held open while a widget inside it is resized', () => {
  // The container grows to fit on the write, and the client mirrors that from
  // the stored layouts -- neither of which a live gesture has reached. So
  // dragging a widget taller than its group pushed its siblings past the
  // group's bottom edge, and a container does not clip mid-gesture, so they
  // were drawn over whatever came after it until the drop put it right.
  // Its own fixture: the shared one is written with every layout auto-placed
  // while its placements are explicit, and growing a container re-resolves
  // the grid from the layouts -- which there would answer differently. The
  // two agree on a real canvas, since the placements are what resolving the
  // layouts produced.
  const placed: CanvasDefinitionResult = {
    ...result,
    chromeRows: { g: 1 },
    layouts: {
      ...result.layouts,
      f: { col: 1, row: 1, colSpan: 24, rowSpan: 1 },
      g: { col: 1, row: 2, colSpan: 24, rowSpan: 4 },
      lost: { col: 1, row: 6, colSpan: 12, rowSpan: 1 },
      odd: { col: 13, row: 6, colSpan: 12, rowSpan: 1 },
      unknown: { col: 1, row: 7, colSpan: 24, rowSpan: 1 },
      c1: { col: 1, row: 1, colSpan: 6, rowSpan: 1 },
    },
  };
  const { container } = renderGrid(
    emptyScopeValues(),
    jest.fn(),
    placed,
    jest.fn(),
    true,
  );
  const rowOf = (nodeId: string) =>
    getComputedStyle(
      container.querySelector(`[data-node-id="${nodeId}"]`) as HTMLElement,
    ).gridRow;
  const grid = container.querySelectorAll(
    '[data-test="canvas-grid-surface"]',
  )[1] as HTMLElement;
  Object.defineProperty(grid, 'getBoundingClientRect', {
    value: () => ({
      left: 0,
      top: 0,
      width: 1000,
      height: 400,
      right: 1000,
      bottom: 400,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    }),
  });

  // The group is stored as four rows tall and holds one widget of one row.
  expect(rowOf('g')).toBe('2/span 4');

  const corner = container.querySelector(
    '[data-node-id="c1"] [data-corner="se"]',
  ) as HTMLElement;
  fireEvent(
    corner,
    new TestPointerEvent('pointerdown', { button: 0, clientX: 0, clientY: 0 }),
  );
  // Six rows taller than it was: a row is 40px with a 16px gap.
  fireEvent(
    corner,
    new TestPointerEvent('pointermove', { clientX: 0, clientY: 56 * 6 }),
  );

  // Seven rows of content plus the row the group keeps for its own title: it
  // has made room rather than letting the widget out of its box.
  expect(rowOf('g')).toBe('2/span 8');
  // And what sits below the group is pushed clear of it.
  expect(rowOf('lost')).toBe('10/span 1');
});

/**
 * Real containers, each carrying chrome of its own: a titled group holding a
 * titled group, an untitled group, and tabs. Placed explicitly, with layouts
 * that match, so fitting them changes nothing.
 */
const containers = (
  changes: DraftChange[],
  { rowUnit = 40, gap = 16 }: { rowUnit?: number; gap?: number } = {},
): CanvasDefinitionResult => {
  const inline = (
    widgetType: string,
    props: Record<string, unknown>,
    children?: string[],
  ) => ({ widgetType, schemaVersion: 1, props, layout: {}, children });
  const placements = {
    titled: { col: 1, row: 1, colSpan: 24, rowSpan: 5 },
    inner: { col: 1, row: 1, colSpan: 12, rowSpan: 3 },
    leaf: { col: 1, row: 1, colSpan: 6, rowSpan: 1 },
    bare: { col: 1, row: 6, colSpan: 24, rowSpan: 3 },
    loose: { col: 1, row: 1, colSpan: 6, rowSpan: 1 },
    tabbed: { col: 1, row: 9, colSpan: 24, rowSpan: 4 },
  };
  return {
    version: 1,
    revision: 1,
    definition: {
      version: 1,
      root: {
        layout: { columns: 24, gap, rowUnit },
        children: ['titled', 'bare', 'tabbed'],
      },
      nodes: {
        titled: inline('group', { title: 'Key numbers' }, ['inner']),
        inner: inline('group', { title: 'Inner' }, ['leaf']),
        leaf: inline('test.chart', { title: 'Leaf' }),
        bare: inline('group', {}, ['loose']),
        loose: inline('test.chart', { title: 'Loose' }),
        tabbed: inline('tabs', {}, ['first']),
        first: inline('tab', { title: 'First' }, []),
      },
      interactions: { filters: {}, crossFilters: {}, customizations: {} },
      settings,
    },
    filterScopes: {},
    crossFilterScopes: {},
    customizationScopes: {},
    eventScopes: {},
    placements,
    layouts: placements,
    childOrder: {
      root: ['titled', 'bare', 'tabbed'],
      titled: ['inner'],
      inner: ['leaf'],
      bare: ['loose'],
      first: [],
    },
    widgetTypes: {
      titled: 'group',
      inner: 'group',
      leaf: 'test.chart',
      bare: 'group',
      loose: 'test.chart',
      tabbed: 'tabs',
      first: 'tab',
    },
    gridColumns: { titled: 24, inner: 12, bare: 24, first: 24 },
    chromeRows: { titled: 1, inner: 1, bare: 1, tabbed: 1 },
    layoutConstraints: {},
    canEdit: true,
    changes,
  };
};

const renderContainers = (...args: Parameters<typeof containers>) =>
  renderGrid(
    emptyScopeValues(),
    jest.fn(),
    containers(...args),
    jest.fn(),
    true,
  );

test('a titled group wears its mark over its box, not in its title strip', () => {
  // The mark is the surface's: the group's own chrome knows nothing of it,
  // and no row is added above the group for it either.
  const { container } = renderContainers([
    { kind: 'edited', nodeId: 'titled', by: 'ai' },
  ]);
  const content = contentOf(container, 'titled');
  const mark = markOf(container, 'titled') as HTMLElement;

  expect(mark).toHaveTextContent('Edited');
  expect(mark).toBeVisible();
  expect(content).not.toContainElement(mark);
  expect(content.children).toHaveLength(1);
  expect(content.firstElementChild?.tagName).toBe('SECTION');
  const [strip] = within(content).getAllByRole('heading');
  expect(strip).toHaveTextContent('Key numbers');
  expect(strip).not.toContainElement(mark);
});

test('tabs wear their mark over their box, not in the tab bar', () => {
  const { container } = renderContainers([
    { kind: 'new', nodeId: 'tabbed', by: 'ai' },
  ]);
  const content = contentOf(container, 'tabbed');
  const mark = markOf(container, 'tabbed') as HTMLElement;

  expect(mark).toHaveTextContent('New');
  expect(content.children).toHaveLength(1);
  expect(content.firstElementChild).toHaveClass('ant-tabs');
  expect(content).not.toContainElement(mark);
  expect(content.querySelector('.ant-tabs-extra-content')).toBeNull();
});

test('an untitled group takes no row for its mark', () => {
  const { container } = renderContainers([
    { kind: 'new', nodeId: 'bare', by: 'ai' },
  ]);
  const content = contentOf(container, 'bare');

  expect(markOf(container, 'bare')).toHaveTextContent('New');
  expect(content.children).toHaveLength(1);
  expect(content.firstElementChild?.tagName).toBe('SECTION');
});

test("a group's mark stays with that group, not the groups inside it", () => {
  const outer = renderContainers([
    { kind: 'edited', nodeId: 'titled', by: 'ai' },
  ]);

  expect(screen.getAllByTestId('canvas-widget-mark')).toHaveLength(1);
  expect(markOf(outer.container, 'titled')).toBeDefined();
  expect(markOf(outer.container, 'inner')).toBeUndefined();
  outer.unmount();

  const inner = renderContainers([{ kind: 'new', nodeId: 'inner', by: 'ai' }]);

  expect(screen.getAllByTestId('canvas-widget-mark')).toHaveLength(1);
  expect(markOf(inner.container, 'inner')).toHaveTextContent('New');
  expect(markOf(inner.container, 'titled')).toBeUndefined();
});

test('a canvas at rest shows the marks of its containers too', () => {
  const { container } = renderGrid(
    emptyScopeValues(),
    jest.fn(),
    containers([{ kind: 'edited', nodeId: 'titled', by: 'ai' }]),
    jest.fn(),
    false,
  );

  expect(markOf(container, 'titled')).toBeVisible();
  expect(
    container.querySelector('[data-test="canvas-remove-handle"]'),
  ).toBeNull();
});

test("an extension's own group is marked like the built-in one", () => {
  // It replaces the built-in renderer and knows nothing of the mark, which
  // is why the mark is never handed to a renderer to draw.
  const override = registerWidgetRenderer('group', ({ renderGrid }) => (
    <section aria-label="custom group">{renderGrid()}</section>
  ));
  try {
    const { container } = renderContainers([
      { kind: 'moved', nodeId: 'titled', by: 'user' },
    ]);

    expect(markOf(container, 'titled')).toHaveTextContent('Moved');
    expect(contentOf(container, 'titled').children).toHaveLength(1);
  } finally {
    // Disposing removes the type outright rather than restoring the built-in,
    // so put it back for anything that runs after this.
    override.dispose();
    registerWidgetRenderer('group', BUILTIN_RENDERERS.group);
  }
});

test('a titled group at other metrics keeps its title in the row the server keeps', () => {
  // The strip is one row of the grid, gap included -- here 24 + 8.
  const { container } = renderContainers(
    [{ kind: 'edited', nodeId: 'titled', by: 'ai' }],
    { rowUnit: 24, gap: 8 },
  );
  const [strip] = within(contentOf(container, 'titled')).getAllByRole(
    'heading',
  );

  expect(getComputedStyle(strip).height).toContain('var(--canvas-chrome-rows');
  expect(
    getComputedStyle(
      container.querySelector(
        '[data-test="canvas-grid-surface"]',
      ) as HTMLElement,
    ).getPropertyValue('--canvas-chrome-rows'),
  ).toBe('32px');
});

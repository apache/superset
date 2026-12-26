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
import React from 'react';
import {
  act,
  fireEvent,
  render,
  RenderResult,
  screen,
} from 'spec/helpers/testing-library';

import { DASHBOARD_GRID_ID } from 'src/dashboard/util/constants';
import {
  FORCE_IN_VIEW_EVENT,
  RESTORE_VIRTUALIZATION_EVENT,
} from 'src/dashboard/constants';
import { getMockStore } from 'spec/fixtures/mockStore';
import { dashboardLayout as mockLayout } from 'spec/fixtures/mockDashboardLayout';
import { initialState } from 'src/SqlLab/fixtures';
import Row from './Row';

interface MockIntersectionObserverEntry {
  isIntersecting: boolean;
}

jest.mock('@superset-ui/core', () => ({
  ...jest.requireActual('@superset-ui/core'),
  isFeatureEnabled: jest.fn(() => true),
  FeatureFlag: {
    DashboardVirtualization: 'DASHBOARD_VIRTUALIZATION',
  },
}));

jest.mock('src/utils/isBot', () => ({
  isCurrentUserBot: jest.fn(() => false),
}));

jest.mock('src/dashboard/util/isEmbedded', () => ({
  isEmbedded: jest.fn(() => false),
}));

jest.mock('src/dashboard/components/dnd/DragDroppable', () => ({
  Draggable: ({
    children,
    className,
  }: {
    children: (args: object) => React.ReactNode;
    className?: string;
  }) => (
    <div data-test="mock-draggable" className={className}>
      {children({})}
    </div>
  ),

  Droppable: ({
    children,
    depth,
    style,
    className,
  }: {
    children: (args: object) => React.ReactNode;
    depth: number;
    style?: React.CSSProperties;
    className?: string;
  }) => (
    <div
      data-test="mock-droppable"
      data-depth={depth}
      className={className}
      style={style}
    >
      {children({})}
    </div>
  ),
}));

jest.mock(
  'src/dashboard/containers/DashboardComponent',
  () =>
    ({
      availableColumnCount,
      depth,
    }: {
      availableColumnCount: number;
      depth: number;
    }) => (
      <div data-test="mock-dashboard-component" data-depth={depth}>
        {availableColumnCount}
      </div>
    ),
);

jest.mock(
  'src/dashboard/components/menu/WithPopoverMenu',
  () =>
    ({ children }: { children: React.ReactNode }) => (
      <div data-test="mock-with-popover-menu">{children}</div>
    ),
);

jest.mock(
  'src/dashboard/components/DeleteComponentButton',
  () =>
    ({ onDelete }: { onDelete: () => void }) => (
      <button
        type="button"
        data-test="mock-delete-component-button"
        onClick={onDelete}
      >
        Delete
      </button>
    ),
);

const rowWithoutChildren = {
  ...mockLayout.present.ROW_ID,
  children: [],
};
interface RowTestProps {
  id: string;
  parentId: string;
  component: typeof mockLayout.present.ROW_ID;
  parentComponent: (typeof mockLayout.present)[typeof DASHBOARD_GRID_ID];
  index: number;
  depth: number;
  editMode: boolean;
  availableColumnCount: number;
  columnWidth: number;
  occupiedColumnCount: number;
  onResizeStart: () => void;
  onResize: () => void;
  onResizeStop: () => void;
  handleComponentDrop: () => void;
  deleteComponent: () => void;
  updateComponents: () => void;
  isComponentVisible: boolean;
  maxChildrenHeight: number;
  onChangeTab: () => void;
}

const props: RowTestProps = {
  id: 'ROW_ID',
  parentId: DASHBOARD_GRID_ID,
  component: mockLayout.present.ROW_ID,
  parentComponent: mockLayout.present[DASHBOARD_GRID_ID],
  index: 0,
  depth: 2,
  editMode: false,
  availableColumnCount: 12,
  columnWidth: 50,
  occupiedColumnCount: 6,
  onResizeStart: () => {},
  onResize: () => {},
  onResizeStop: () => {},
  handleComponentDrop: () => {},
  deleteComponent: () => {},
  updateComponents: () => {},
  isComponentVisible: true,
  maxChildrenHeight: 0,
  onChangeTab: () => {},
};

function setup(overrideProps: Partial<RowTestProps> = {}): RenderResult {
  // We have to wrap provide DragDropContext for the underlying DragDroppable
  // otherwise we cannot assert on DragDroppable children
  const mockStore = getMockStore({
    ...initialState,
  });

  return render(<Row {...props} {...overrideProps} />, {
    store: mockStore,
    useDnd: true,
    useRouter: true,
  });
}

test('should render a Draggable', () => {
  // don't count child DragDroppables
  const { getByTestId, queryByTestId } = setup({
    component: rowWithoutChildren,
  });

  expect(getByTestId('mock-draggable')).toBeInTheDocument();
  expect(queryByTestId('mock-droppable')).not.toBeInTheDocument();
});

test('should bound the row drag preview only during the drag gesture', () => {
  const editing = setup({
    component: rowWithoutChildren,
    editMode: true,
  });
  const draggable = () => editing.getByTestId('mock-draggable');
  expect(draggable()).not.toHaveClass('dragdroppable--contain-preview');

  const menu = editing.getByTestId('hover-menu');
  fireEvent.mouseDown(menu, { button: 2 });
  expect(draggable()).not.toHaveClass('dragdroppable--contain-preview');

  fireEvent.mouseDown(menu);
  expect(draggable()).toHaveClass('dragdroppable--contain-preview');

  fireEvent.mouseUp(menu);
  expect(draggable()).not.toHaveClass('dragdroppable--contain-preview');

  fireEvent.mouseDown(menu);
  fireEvent.dragEnd(menu);
  expect(draggable()).not.toHaveClass('dragdroppable--contain-preview');

  fireEvent.mouseDown(menu);
  editing.rerender(
    <Row {...props} component={rowWithoutChildren} editMode={false} />,
  );
  expect(draggable()).not.toHaveClass('dragdroppable--contain-preview');
});

test('should skip rendering HoverMenu and DeleteComponentButton when not in editMode', () => {
  const { container, queryByTestId } = setup({
    component: rowWithoutChildren,
  });
  expect(container.querySelector('.hover-menu')).not.toBeInTheDocument();
  expect(queryByTestId('mock-delete-component-button')).not.toBeInTheDocument();
});

test('should render a WithPopoverMenu', () => {
  // don't count child DragDroppables
  const { getByTestId } = setup({ component: rowWithoutChildren });
  expect(getByTestId('mock-with-popover-menu')).toBeInTheDocument();
});

test('should render a HoverMenu in editMode', () => {
  const { container, getAllByTestId, getByTestId } = setup({
    component: rowWithoutChildren,
    editMode: true,
  });
  expect(container.querySelector('.hover-menu')).toBeInTheDocument();

  // Droppable area enabled in editMode
  expect(getAllByTestId('mock-droppable').length).toBe(1);

  // pass the same depth of its droppable area
  expect(getByTestId('mock-droppable')).toHaveAttribute(
    'data-depth',
    `${props.depth}`,
  );
});

test('should render a DeleteComponentButton in editMode', () => {
  const { getByTestId } = setup({
    component: rowWithoutChildren,
    editMode: true,
  });
  expect(getByTestId('mock-delete-component-button')).toBeInTheDocument();
});

/* oxlint-disable-next-line jest/no-disabled-tests */
test.skip('should render a BackgroundStyleDropdown when focused', () => {
  const { rerender } = setup({ component: rowWithoutChildren });
  expect(screen.queryByTestId('background-style-dropdown')).toBeFalsy();

  // we cannot set props on the Row because of the WithDragDropContext wrapper
  rerender(<Row {...props} component={rowWithoutChildren} editMode />);
  const buttons = screen.getAllByRole('button');
  const [, settingsButton] = buttons;
  fireEvent.click(settingsButton);

  expect(screen.queryByTestId('background-style-dropdown')).toBeTruthy();
});

test('should call deleteComponent when deleted', () => {
  const deleteComponent = jest.fn();
  const { getByTestId } = setup({ editMode: true, deleteComponent });
  fireEvent.click(getByTestId('mock-delete-component-button'));
  expect(deleteComponent).toHaveBeenCalledTimes(1);
});

test('settings IconButton exposes an accessible name without visible label text', () => {
  setup({ component: rowWithoutChildren, editMode: true });

  expect(
    screen.getByRole('button', { name: 'Row settings' }),
  ).toBeInTheDocument();
  expect(screen.queryByText('Row settings')).not.toBeInTheDocument();
});

test('should pass appropriate availableColumnCount to children', () => {
  const { getByTestId } = setup();
  expect(getByTestId('mock-dashboard-component')).toHaveTextContent(
    `${props.availableColumnCount - props.occupiedColumnCount}`,
  );
});

test('should increment the depth of its children', () => {
  const { getByTestId } = setup();
  expect(getByTestId('mock-dashboard-component')).toHaveAttribute(
    'data-depth',
    `${props.depth + 1}`,
  );
});

test('row droptargets size via CSS instead of a measured pixel height that can only grow (regression for #37644)', () => {
  const { container } = setup({ editMode: true });
  const getDroptargetHeights = () =>
    Array.from(
      container.querySelectorAll<HTMLElement>('.empty-droptarget--vertical'),
    ).map(el => el.style.height);

  // The leading droptarget (index 0) is absolutely positioned, so a
  // percentage height resolves fine and stretches it to the row via CSS
  // rather than a pixel value measured from the row's tallest chart -- it
  // can never be left pinned to a chart's prior (larger) height after a
  // resize. The droptarget after the chart is an in-flow flex item under
  // GridRow's indefinite `height: fit-content`, where a percentage height
  // resolves to `auto`/is ignored per the flexbox spec (defeating the
  // `align-self: stretch` CSS already declares for it) -- it gets an
  // explicit `auto` instead, letting that stretch actually apply.
  expect(getDroptargetHeights()).toEqual(['100%', 'auto']);
});

test('trailing droptarget also gets a CSS-driven height when the row is full (regression for #37644)', () => {
  const { container } = setup({ editMode: true, occupiedColumnCount: 12 });
  const getDroptargetHeights = () =>
    Array.from(
      container.querySelectorAll<HTMLElement>('.empty-droptarget--vertical'),
    ).map(el => el.style.height);

  // With no remaining columns, the droptarget after the last chart is
  // treated as a side target too (isTrailingSideTarget), so it takes the
  // same '100%' CSS height as the leading one instead of 'auto'.
  expect(getDroptargetHeights()).toEqual(['100%', '100%']);
});

const mockIntersectionObserver = jest.fn();
const mockObserve = jest.fn();
const mockDisconnect = jest.fn();

function setupVisibilityObservers() {
  mockIntersectionObserver.mockReturnValue({
    observe: mockObserve,
    unobserve: jest.fn(),
    disconnect: mockDisconnect,
  });
  window.IntersectionObserver = mockIntersectionObserver;
  jest.clearAllMocks();
  return () => {
    delete (window as { IntersectionObserver?: unknown }).IntersectionObserver;
  };
}

test('should handle visibility prop changes without crashing', () => {
  const restoreVisibilityObservers = setupVisibilityObservers();
  try {
    const { rerender } = setup({ isComponentVisible: true });

    expect(setup).not.toThrow();

    expect(() => {
      rerender(<Row {...props} isComponentVisible={false} />);
    }).not.toThrow();

    expect(() => {
      rerender(<Row {...props} isComponentVisible />);
    }).not.toThrow();
  } finally {
    restoreVisibilityObservers();
  }
});

test('should create intersection observers when feature is enabled', () => {
  const restoreVisibilityObservers = setupVisibilityObservers();
  try {
    setup({ isComponentVisible: true });

    expect(mockIntersectionObserver).toHaveBeenCalledWith(
      expect.any(Function),
      expect.objectContaining({ rootMargin: expect.any(String) }),
    );
  } finally {
    restoreVisibilityObservers();
  }
});

test('should not create intersection observers when feature is disabled', () => {
  const restoreVisibilityObservers = setupVisibilityObservers();
  try {
    const coreMock = jest.requireMock('@superset-ui/core');
    coreMock.isFeatureEnabled.mockReturnValue(false);

    jest.clearAllMocks();
    setup({ isComponentVisible: true });

    expect(mockIntersectionObserver).not.toHaveBeenCalled();

    coreMock.isFeatureEnabled.mockReturnValue(true);
  } finally {
    restoreVisibilityObservers();
  }
});

test('intersection observer callbacks handle entries without errors', () => {
  const restoreVisibilityObservers = setupVisibilityObservers();
  try {
    const callback = ([entry]: [MockIntersectionObserverEntry]) => {
      if (entry.isIntersecting) return true;

      return false;
    };

    const intersectingEntry = { isIntersecting: true };
    expect(() => callback([intersectingEntry])).not.toThrow();
    expect(callback([intersectingEntry])).toBe(true);

    const nonIntersectingEntry = { isIntersecting: false };
    expect(() => callback([nonIntersectingEntry])).not.toThrow();
    expect(callback([nonIntersectingEntry])).toBe(false);
  } finally {
    restoreVisibilityObservers();
  }
});

test('force-in-view event with no detail disconnects the observers for every row', () => {
  const restoreVisibilityObservers = setupVisibilityObservers();
  try {
    setup({ isComponentVisible: true });

    act(() => {
      window.dispatchEvent(new Event(FORCE_IN_VIEW_EVENT));
    });

    expect(mockDisconnect).toHaveBeenCalled();
  } finally {
    restoreVisibilityObservers();
  }
});

test('force-in-view event scoped to other rowIds does not disconnect this row', () => {
  const restoreVisibilityObservers = setupVisibilityObservers();
  try {
    setup({ isComponentVisible: true });

    act(() => {
      window.dispatchEvent(
        new CustomEvent(FORCE_IN_VIEW_EVENT, {
          detail: { rowIds: ['SOME_OTHER_ROW_ID'] },
        }),
      );
    });

    expect(mockDisconnect).not.toHaveBeenCalled();
  } finally {
    restoreVisibilityObservers();
  }
});

test('force-in-view event scoped to this rowId disconnects the observers', () => {
  const restoreVisibilityObservers = setupVisibilityObservers();
  try {
    setup({ isComponentVisible: true });

    act(() => {
      window.dispatchEvent(
        new CustomEvent(FORCE_IN_VIEW_EVENT, {
          detail: { rowIds: [props.id] },
        }),
      );
    });

    expect(mockDisconnect).toHaveBeenCalled();
  } finally {
    restoreVisibilityObservers();
  }
});

test('restore-virtualization event re-observes after a force-in-view', () => {
  const restoreVisibilityObservers = setupVisibilityObservers();
  try {
    setup({ isComponentVisible: true });
    expect(mockObserve).toHaveBeenCalledTimes(2);

    act(() => {
      window.dispatchEvent(new Event(FORCE_IN_VIEW_EVENT));
    });
    act(() => {
      window.dispatchEvent(new Event(RESTORE_VIRTUALIZATION_EVENT));
    });

    // The initial mount observes twice (enabler + disabler); restoring
    // after a force-in-view re-observes both again.
    expect(mockObserve).toHaveBeenCalledTimes(4);
  } finally {
    restoreVisibilityObservers();
  }
});

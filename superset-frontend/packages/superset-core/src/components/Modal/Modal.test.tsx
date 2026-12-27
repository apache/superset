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

import { useState } from 'react';
import { fireEvent, render, screen } from '../../testing';
import { Input } from 'antd';
import { supersetTheme } from '../../theme';
import { mergeResizableConfig, Modal } from './Modal';

const drag = (
  target: Element,
  from: [number, number],
  to: [number, number],
) => {
  fireEvent.mouseDown(target, { clientX: from[0], clientY: from[1] });
  fireEvent.mouseMove(document, { clientX: to[0], clientY: to[1] });
  fireEvent.mouseUp(document);
};

const isDragged = () => !!document.querySelector('.react-draggable-dragged');

test('mergeResizableConfig keeps default resize handles when callers pass only min/defaultSize', () => {
  const config = mergeResizableConfig(false, {
    minHeight: 512,
    minWidth: 512,
    defaultSize: { width: 'auto', height: '75vh' },
  });

  expect(config.minHeight).toBe(512);
  expect(config.defaultSize).toEqual({ width: 'auto', height: '75vh' });
  expect(config.enable).toEqual({
    bottom: true,
    bottomLeft: false,
    bottomRight: true,
    left: false,
    top: false,
    topLeft: false,
    topRight: false,
    right: true,
  });
});

test('mergeResizableConfig allows explicit enable overrides', () => {
  const config = mergeResizableConfig(undefined, {
    enable: { top: true },
  });

  expect(config.enable).toEqual({
    bottom: true,
    bottomLeft: false,
    bottomRight: true,
    left: false,
    top: true,
    topLeft: false,
    topRight: false,
    right: true,
  });
});

test('mergeResizableConfig preserves explicit enable: false opt-out', () => {
  const config = mergeResizableConfig(false, { enable: false });

  expect(config.enable).toBe(false);
});

test('Modal resizable renders only the default handles when caller config is partial', () => {
  const handleComponent = {
    top: <span data-test="resize-handle-top" />,
    right: <span data-test="resize-handle-right" />,
    bottom: <span data-test="resize-handle-bottom" />,
    left: <span data-test="resize-handle-left" />,
    topRight: <span data-test="resize-handle-top-right" />,
    bottomRight: <span data-test="resize-handle-bottom-right" />,
    bottomLeft: <span data-test="resize-handle-bottom-left" />,
    topLeft: <span data-test="resize-handle-top-left" />,
  };

  render(
    <Modal
      show
      onHide={() => {}}
      title="Edit Dataset"
      name="test"
      resizable
      resizableConfig={{ minWidth: 512, handleComponent }}
    >
      content
    </Modal>,
  );

  expect(screen.getByTestId('resize-handle-right')).toBeInTheDocument();
  expect(screen.getByTestId('resize-handle-bottom')).toBeInTheDocument();
  expect(screen.getByTestId('resize-handle-bottom-right')).toBeInTheDocument();
  expect(screen.queryByTestId('resize-handle-top')).not.toBeInTheDocument();
  expect(screen.queryByTestId('resize-handle-left')).not.toBeInTheDocument();
  expect(
    screen.queryByTestId('resize-handle-top-right'),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByTestId('resize-handle-bottom-left'),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByTestId('resize-handle-top-left'),
  ).not.toBeInTheDocument();
});

test('Modal draggable dragging from the title bar moves the modal', () => {
  render(
    <Modal show onHide={() => {}} title="Edit Dataset" draggable name="test">
      <Input data-test="field" defaultValue="value" />
    </Modal>,
  );

  const trigger = document.querySelector('.draggable-trigger') as HTMLElement;
  drag(trigger, [100, 50], [150, 90]);

  expect(isDragged()).toBe(true);
});

test('Modal draggable dragging inside modal content does not move the modal', () => {
  render(
    <Modal show onHide={() => {}} title="Edit Dataset" draggable name="test">
      <Input data-test="field" defaultValue="first_view_event" />
    </Modal>,
  );

  const input = screen.getByTestId('field');
  drag(input, [200, 400], [260, 430]);

  expect(isDragged()).toBe(false);
});

test('Modal draggable dragging inside modal content does not move the modal, even after an unrelated re-render while the title was hovered', () => {
  // Regression test: the title bar used to gate dragging with a
  // hover-tracked boolean (mouseover/mouseout on `.draggable-trigger`)
  // instead of react-draggable's own `handle` prop. Because the title
  // element was defined as an inline component recreated on every
  // render, any unrelated state change while the cursor was over the
  // title (e.g. typing in any field) force-remounted it without a real
  // mouseout ever firing, leaving dragging permanently enabled -- so
  // selecting text anywhere in the modal dragged the whole modal
  // instead.
  function Harness() {
    const [tick, setTick] = useState(0);
    return (
      <Modal show onHide={() => {}} title="Edit Dataset" draggable name="test">
        <button
          type="button"
          data-test="rerender"
          onClick={() => setTick(tick + 1)}
        >
          rerender
        </button>
        <Input data-test="field" defaultValue="first_view_event" />
      </Modal>
    );
  }

  render(<Harness />);

  const trigger = document.querySelector('.draggable-trigger') as HTMLElement;
  fireEvent.mouseOver(trigger);
  fireEvent.click(screen.getByTestId('rerender'));

  const input = screen.getByTestId('field');
  drag(input, [200, 400], [260, 430]);

  expect(isDragged()).toBe(false);
});

test('Modal draggable dragging is disabled entirely when draggable is not set', () => {
  render(
    <Modal show onHide={() => {}} title="Edit Dataset" name="test">
      <Input data-test="field" defaultValue="value" />
    </Modal>,
  );

  expect(document.querySelector('.draggable-trigger')).toBeNull();
});

test('Modal draggable draggableConfig cannot re-enable dragging on a non-draggable modal', () => {
  render(
    <Modal
      show
      onHide={() => {}}
      title="Edit Dataset"
      name="test"
      draggableConfig={{ disabled: false }}
    >
      <Input data-test="field" defaultValue="value" />
    </Modal>,
  );

  expect(document.querySelector('.draggable-trigger')).toBeNull();
});

test('Modal draggable draggableConfig can still opt a draggable modal out of dragging', () => {
  render(
    <Modal
      show
      onHide={() => {}}
      title="Edit Dataset"
      draggable
      name="test"
      draggableConfig={{ disabled: true }}
    >
      <Input data-test="field" defaultValue="value" />
    </Modal>,
  );

  const trigger = document.querySelector('.draggable-trigger') as HTMLElement;
  drag(trigger, [100, 50], [150, 90]);

  expect(isDragged()).toBe(false);
});

test('Modal keeps its close icon out of the accessible name of the close button', () => {
  render(
    <Modal show onHide={() => {}} title="Edit Dataset">
      content
    </Modal>,
  );
  const icon = screen.getByTestId('close-modal-btn');
  expect(icon).toHaveAttribute('aria-hidden', 'true');
  expect(icon).toHaveStyle({ fontSize: `${supersetTheme.fontSizeLG}px` });
  expect(screen.getByRole('button', { name: 'Close' })).toContainElement(icon);
});

test.each([{ draggable: false }, { draggable: true }])(
  'Modal keeps interactive title content mounted across re-renders (draggable: $draggable)',
  ({ draggable }) => {
    const renderModal = (content: string) => (
      <Modal
        show
        onHide={() => {}}
        title={<Input data-test="title-input" defaultValue="" />}
        draggable={draggable}
        name="test"
      >
        {content}
      </Modal>
    );
    const { rerender } = render(renderModal('before'));

    const input = screen.getByTestId('title-input');
    input.focus();
    fireEvent.change(input, { target: { value: 'New name' } });
    rerender(renderModal('after'));

    expect(screen.getByText('after')).toBeInTheDocument();
    expect(screen.getByTestId('title-input')).toBe(input);
    expect(input).toHaveFocus();
    expect(input).toHaveValue('New name');
  },
);

test('Modal renders its header when the title is empty', () => {
  render(
    <Modal show onHide={() => {}} title="" name="test">
      content
    </Modal>,
  );

  expect(document.querySelector('.ant-modal-header')).toBeInTheDocument();
});

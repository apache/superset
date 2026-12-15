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
import { supersetTheme } from '@apache-superset/core/theme';
import { render, screen, waitFor } from 'spec/helpers/testing-library';
import {
  OptionControlLabel,
  DragContainer,
  OptionControlContainer,
  Label,
  CaretContainer,
  CloseContainer,
  HeaderContainer,
  LabelsContainer,
  DndLabelsContainer,
  AddControlLabel,
  AddIconButton,
} from 'src/explore/components/controls/OptionControls';

const defaultProps = {
  label: <span>Test label</span>,
  tooltipTitle: 'This is a tooltip title',
  onRemove: jest.fn(),
  onMoveLabel: jest.fn(),
  onDropLabel: jest.fn(),
  type: 'test',
  index: 0,
};

const setup = (overrides?: Record<string, any>) =>
  render(<OptionControlLabel {...defaultProps} {...overrides} />, {
    useDndKit: true,
  });

test('should render', async () => {
  const { container } = setup();
  await waitFor(() => expect(container).toBeVisible());
});

test('should display a label', async () => {
  setup();
  expect(await screen.findByText('Test label')).toBeInTheDocument();
});

// Add at the top of the file, after imports
jest.setTimeout(20000);

test('should display a certification icon if saved metric is certified', async () => {
  const { container } = setup({
    savedMetric: {
      metric_name: 'test_metric',
      is_certified: true,
    },
  });

  await waitFor(
    () => {
      expect(screen.queryByText('Test label')).not.toBeInTheDocument();
    },
    { timeout: 10000 },
  );

  await waitFor(
    () => {
      const icon = container.querySelector('.metric-option > svg');
      expect(icon).toBeInTheDocument();
    },
    { timeout: 10000 },
  );
});

test('renders multiple labels', async () => {
  render(
    <>
      <OptionControlLabel
        {...defaultProps}
        index={1}
        label={<span>Label 1</span>}
      />
      <OptionControlLabel
        {...defaultProps}
        index={2}
        label={<span>Label 2</span>}
      />
    </>,
    { useDndKit: true },
  );
  expect(await screen.findByText('Label 1')).toBeInTheDocument();
  expect(await screen.findByText('Label 2')).toBeInTheDocument();
});

test('renders DragContainer', () => {
  const { container } = render(<DragContainer />);
  expect(container).toBeInTheDocument();
});

test('renders OptionControlContainer', () => {
  const { container } = render(<OptionControlContainer />);
  expect(container).toBeInTheDocument();
});

test('renders Label', () => {
  const { container } = render(<Label />);
  expect(container).toBeInTheDocument();
});

test('renders CaretContainer', () => {
  const { container } = render(<CaretContainer />);
  expect(container).toBeInTheDocument();
});

test('renders CloseContainer', () => {
  const { container } = render(<CloseContainer />);
  expect(container).toBeInTheDocument();
});

test('renders HeaderContainer', () => {
  const { container } = render(<HeaderContainer />);
  expect(container).toBeInTheDocument();
});

test('renders LabelsContainer', () => {
  const { container } = render(<LabelsContainer />);
  expect(container).toBeInTheDocument();
});

test('renders DndLabelsContainer', () => {
  const { container } = render(<DndLabelsContainer />);
  expect(container).toBeInTheDocument();
});

test('renders AddControlLabel', () => {
  const { container } = render(<AddControlLabel />);
  expect(container).toBeInTheDocument();
});

test('renders AddIconButton', () => {
  const { container } = render(<AddIconButton />);
  expect(container).toBeInTheDocument();
});

// Selected-value pills and their "drop here" placeholder share the body font
// size used by Select and Input, so control values read at a single size
// across the Explore panel (#36670).
test('OptionControlContainer uses the body font size', () => {
  render(<OptionControlContainer data-test="pill" />);
  expect(screen.getByTestId('pill')).toHaveStyle({
    fontSize: `${supersetTheme.fontSize}px`,
  });
});

test('AddControlLabel uses the body font size', () => {
  render(<AddControlLabel data-test="add-label" />);
  expect(screen.getByTestId('add-label')).toHaveStyle({
    fontSize: `${supersetTheme.fontSize}px`,
  });
});

// The "drop here or click" prompt wraps onto a second line when the control
// panel is narrow. A fixed height would leave the wrapped text overflowing
// (vertically centered) into the selected value rendered above it, so the
// prompt may only declare a minimum height. jsdom has no layout engine, so the
// guard asserts the style rule that governs growth rather than rendered
// geometry.
test('AddControlLabel grows with wrapped text instead of using a fixed height', () => {
  render(<AddControlLabel data-test="add-label" />);
  const style = window.getComputedStyle(screen.getByTestId('add-label'));
  const singleLineHeight = `${supersetTheme.sizeUnit * 6}px`;
  expect(style.minHeight).toBe(singleLineHeight);
  expect(style.height).not.toBe(singleLineHeight);
});

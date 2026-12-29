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
import { render, screen } from 'spec/helpers/testing-library';
import { WidgetError, WidgetSkeleton } from './WidgetStates';

test('a failed query offers a retry', () => {
  render(<WidgetError message="boom" onRetry={jest.fn()} />);

  expect(
    screen.getByText("This widget's data couldn't be loaded."),
  ).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument();
});

test('a refused query says the viewer lacks access, with no retry', () => {
  render(<WidgetError forbidden message="denied" onRetry={jest.fn()} />);

  expect(
    screen.getByText("You don't have access to this widget's data."),
  ).toBeInTheDocument();
  expect(
    screen.queryByRole('button', { name: 'Retry' }),
  ).not.toBeInTheDocument();
});


test('the chart placeholder is sized on the node itself', () => {
  const { container } = render(<WidgetSkeleton shape="chart" />);
  // An inline style, because antd sizes the node from
  // `.ant-skeleton-element .ant-skeleton-node`, which outranks any rule the
  // wrapper can carry -- so a stylesheet override leaves the placeholder at
  // antd's 96px default in the corner of the widget.
  expect(container.querySelector('.ant-skeleton-node')).toHaveStyle({
    width: '100%',
    height: '100%',
  });
});

test('every shape marks itself busy', () => {
  (['chart', 'metric', 'table', 'text'] as const).forEach(shape => {
    const { unmount } = render(<WidgetSkeleton shape={shape} />);
    expect(screen.getByTestId('canvas-widget-loading')).toHaveAttribute(
      'aria-busy',
      'true',
    );
    unmount();
  });
});

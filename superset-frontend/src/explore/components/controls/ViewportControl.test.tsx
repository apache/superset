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
import ViewportControl from 'src/explore/components/controls/ViewportControl';
import { render, screen, userEvent } from 'spec/helpers/testing-library';

const defaultProps = {
  value: {
    longitude: 6.85236157047845,
    latitude: 31.222656842808707,
    zoom: 1,
    bearing: 0,
    pitch: 0,
  },
  name: 'foo',
  label: 'bar',
};
const renderedCoordinate = '6° 51\' 08.5017" | 31° 13\' 21.5646"';

beforeEach(() => {
  render(<ViewportControl {...defaultProps} />);
});

test('renders a OverlayTrigger if clicked', async () => {
  expect(screen.getByTestId('foo-header')).toBeInTheDocument(); // Presence of ControlHeader
  await userEvent.click(screen.getByText(renderedCoordinate));
  expect(screen.getByText('Viewport')).toBeInTheDocument(); // Presence of Popover
});

test('renders a Popover with 5 TextControl if clicked', async () => {
  await userEvent.click(screen.getByText(renderedCoordinate));
  expect(screen.queryAllByTestId('inline-name')).toHaveLength(5);
});

test('renders a summary in the label', () => {
  expect(screen.getByText(renderedCoordinate)).toBeInTheDocument();
});

test.each([
  ['latitude', '95', 90],
  ['latitude', '-120.5', -90],
  ['longitude', '200', 180],
  ['longitude', '-181', -180],
])(
  'clamps %s input %s to %d',
  async (ctrl: string, typed: string, expected: number) => {
    const onChange = jest.fn();
    render(
      <ViewportControl {...defaultProps} name="bounded" onChange={onChange} />,
    );
    await userEvent.click(screen.getAllByText(renderedCoordinate)[1]);
    const [input] = screen.getAllByRole('textbox', { name: ctrl });
    await userEvent.clear(input);
    await userEvent.type(input, typed);
    await userEvent.tab();
    expect(onChange).toHaveBeenLastCalledWith({
      ...defaultProps.value,
      [ctrl]: expected,
    });
  },
);

test('passes in-range latitude and longitude through unchanged', async () => {
  const onChange = jest.fn();
  render(
    <ViewportControl {...defaultProps} name="bounded" onChange={onChange} />,
  );
  await userEvent.click(screen.getAllByText(renderedCoordinate)[1]);
  const [input] = screen.getAllByRole('textbox', { name: 'latitude' });
  await userEvent.clear(input);
  await userEvent.type(input, '-45.25');
  await userEvent.tab();
  expect(onChange).toHaveBeenLastCalledWith({
    ...defaultProps.value,
    latitude: -45.25,
  });
});

test('does not clamp zoom, bearing or pitch', async () => {
  const onChange = jest.fn();
  render(
    <ViewportControl {...defaultProps} name="bounded" onChange={onChange} />,
  );
  await userEvent.click(screen.getAllByText(renderedCoordinate)[1]);
  const [input] = screen.getAllByRole('textbox', { name: 'bearing' });
  await userEvent.clear(input);
  await userEvent.type(input, '275');
  await userEvent.tab();
  expect(onChange).toHaveBeenLastCalledWith({
    ...defaultProps.value,
    bearing: 275,
  });
});

test('notes that latitude and longitude take decimal degrees', async () => {
  await userEvent.click(screen.getByText(renderedCoordinate));
  expect(
    screen.getByPlaceholderText('Decimal degrees, -90 to 90'),
  ).toBeInTheDocument();
  expect(
    screen.getByPlaceholderText('Decimal degrees, -180 to 180'),
  ).toBeInTheDocument();
  await userEvent.hover(screen.getAllByLabelText('Show info tooltip')[0]);
  expect(
    await screen.findByText(
      'Enter decimal degrees (for example 40.7128), not degrees, minutes and seconds. Longitude ranges from -180 to 180.',
    ),
  ).toBeInTheDocument();
});

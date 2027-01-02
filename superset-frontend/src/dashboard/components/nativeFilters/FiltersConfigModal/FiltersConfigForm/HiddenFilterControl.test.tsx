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
import { Form } from '@superset-ui/core/components';
import { render, screen, userEvent } from 'spec/helpers/testing-library';
import HiddenFilterControl from './HiddenFilterControl';

const renderControl = (props: { initialValue?: boolean; warning?: string }) =>
  render(
    <Form>
      <HiddenFilterControl filterId="f1" onChange={jest.fn()} {...props} />
    </Form>,
  );

afterEach(() => {
  window.featureFlags = {};
});

test('shows the hide checkbox with the help text when the flag is on', async () => {
  window.featureFlags = { HIDDEN_NATIVE_FILTERS: true };
  renderControl({});
  const toggle = screen.getByRole('checkbox', { name: /Hide from viewers/ });
  expect(toggle).not.toBeChecked();
  expect(screen.queryByTestId('hidden-filter-helper')).toBeNull();
  await userEvent.click(toggle);
  expect(toggle).toBeChecked();
  expect(screen.getByTestId('hidden-filter-helper')).toHaveTextContent(
    'Takes effect for viewers as soon as you save.',
  );
});

test('reflects a stored hidden value', () => {
  window.featureFlags = { HIDDEN_NATIVE_FILTERS: true };
  renderControl({ initialValue: true });
  expect(
    screen.getByRole('checkbox', { name: /Hide from viewers/ }),
  ).toBeChecked();
});

test('warns editors when a hidden filter has no value', () => {
  window.featureFlags = { HIDDEN_NATIVE_FILTERS: true };
  renderControl({ warning: 'No default value' });
  expect(screen.getByText('No default value')).toBeInTheDocument();
});

test('renders no control when the flag is off', () => {
  renderControl({ initialValue: true });
  expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
});

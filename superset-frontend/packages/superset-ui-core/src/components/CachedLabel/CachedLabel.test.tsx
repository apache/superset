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

import { isValidElement } from 'react';
import { render, screen, userEvent } from '@superset-ui/core/spec';
import { CachedLabel } from '.';
import type { CacheLabelProps } from './types';

const defaultProps = {
  onClick: () => {},
  cachedTimestamp: '2017-01-01',
};

const setup = (props: CacheLabelProps) => <CachedLabel {...props} />;

test('CachedLabel is valid', () => {
  expect(isValidElement(<CachedLabel {...defaultProps} />)).toBe(true);
});

test('CachedLabel renders', () => {
  render(setup(defaultProps));

  const label = screen.getByText(/cached/i);
  expect(label).toBeVisible();
});

test('CachedLabel offers a refresh only when it has a click handler', async () => {
  const { rerender } = render(setup(defaultProps));
  expect(screen.getByRole('button')).toBeInTheDocument();
  await userEvent.hover(screen.getByText('Cached'));
  expect(await screen.findByTestId('tooltip-content')).toHaveTextContent(
    'Click to force-refresh',
  );

  rerender(setup({ cachedTimestamp: '2017-01-01' }));
  expect(screen.queryByRole('button')).not.toBeInTheDocument();
  expect(screen.getByTestId('tooltip-content')).not.toHaveTextContent(
    'Click to force-refresh',
  );
});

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

import { render, screen } from '@superset-ui/core/spec';
import { extendedDayjs } from '../../utils/dates';
import { TooltipContent } from './TooltipContent';

test('Rendering TooltipContent correctly - no timestep', () => {
  render(<TooltipContent />);
  expect(screen.getByTestId('tooltip-content')?.textContent).toBe(
    'Loaded from cache. Click to force-refresh',
  );
});

test('Rendering TooltipContent correctly - with timestep', () => {
  render(<TooltipContent cachedTimestamp="01-01-2000" />);
  expect(screen.getByTestId('tooltip-content')?.textContent).toBe(
    `Loaded data cached ${extendedDayjs
      .utc('01-01-2000')
      .fromNow()}. Click to force-refresh`,
  );
});

test('Rendering TooltipContent for semantic cache', () => {
  render(<TooltipContent cacheSource="semantic" />);
  expect(screen.getByTestId('tooltip-content')).toHaveTextContent(
    'Loaded from semantic cache. Click to force-refresh',
  );
});

test('Rendering timestamped TooltipContent for semantic cache', () => {
  render(
    <TooltipContent cachedTimestamp="01-01-2000" cacheSource="semantic" />,
  );
  expect(screen.getByTestId('tooltip-content')?.textContent).toBe(
    `Loaded from semantic cache ${extendedDayjs
      .utc('01-01-2000')
      .fromNow()}. Click to force-refresh`,
  );
});

test('Rendering TooltipContent for ordinary cache', () => {
  render(<TooltipContent cacheSource="result" />);
  expect(screen.getByTestId('tooltip-content')).toHaveTextContent(
    'Loaded from cache. Click to force-refresh',
  );
});

test('Leaves out the refresh hint when the label cannot refresh', () => {
  render(<TooltipContent canRefresh={false} />);
  expect(screen.getByTestId('tooltip-content')?.textContent).toBe(
    'Loaded from cache.',
  );
});

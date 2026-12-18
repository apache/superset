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
import FilterField, { filterLabel, humanize } from './FilterField';

test('names a filter after its widget, else its column', () => {
  expect(filterLabel('Region', 'region_code')).toBe('Region');
  expect(filterLabel(undefined, 'order_date')).toBe('Order date');
  expect(humanize('order-date')).toBe('Order date');
});

test('asks for no more width than the box it was placed in', () => {
  render(
    <FilterField label="Region">
      <input aria-label="control" />
    </FilterField>,
  );

  // A filter is as wide as the box its author gave it, and the readable floor
  // applies only where there is room for it; layout itself is beyond jsdom.
  expect(screen.getByLabelText('control').parentElement).toHaveStyleRule(
    'min-width',
    'min(100%, 200px)',
  );
});

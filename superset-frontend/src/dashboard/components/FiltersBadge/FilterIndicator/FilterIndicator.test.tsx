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
/// <reference types="@emotion/jest" />
import { supersetTheme } from '@apache-superset/core/theme';
import { render, screen, userEvent } from 'spec/helpers/testing-library';
import { Indicator } from 'src/dashboard/components/nativeFilters/selectors';
import FilterIndicator from '.';

const createProps = () => ({
  indicator: {
    column: 'product_category',
    name: 'Vaccine Approach',
    value: [] as any[],
    path: [
      'ROOT_ID',
      'TABS-wUKya7eQ0Z',
      'TAB-BCIJF4NvgQ',
      'ROW-xSeNAspgw',
      'CHART-eirDduqb1A',
    ],
  } as Indicator,
  onClick: jest.fn(),
});

test('Should render', () => {
  const props = createProps();
  render(<FilterIndicator {...props} />);

  expect(
    screen.getByRole('button', { name: 'search Vaccine Approach' }),
  ).toBeInTheDocument();
  expect(screen.getByRole('img')).toBeInTheDocument();
});

test('Should call "onClick"', async () => {
  const props = createProps();
  render(<FilterIndicator {...props} />);

  expect(props.onClick).toHaveBeenCalledTimes(0);
  await userEvent.click(
    screen.getByRole('button', { name: 'search Vaccine Approach' }),
  );
  expect(props.onClick).toHaveBeenCalledTimes(1);
});

test('Should render "value"', () => {
  const props = createProps();
  props.indicator.value = ['any', 'string'];
  render(<FilterIndicator {...props} />);

  expect(
    screen.getByRole('button', {
      name: 'search Vaccine Approach: any, string',
    }),
  ).toBeInTheDocument();
});

test('Should render with default props', async () => {
  const props = createProps();
  delete props.indicator.path;
  render(<FilterIndicator indicator={props.indicator} />);

  expect(
    screen.getByRole('button', { name: 'Vaccine Approach' }),
  ).toBeInTheDocument();
  await userEvent.click(
    screen.getByRole('button', { name: 'Vaccine Approach' }),
  );
});

test('Shows a visible focus ring when focused with the keyboard', () => {
  const props = createProps();
  render(<FilterIndicator {...props} />);

  expect(
    screen.getByRole('button', { name: 'search Vaccine Approach' }),
  ).toHaveStyleRule('outline', `2px solid ${supersetTheme.colorPrimary}`, {
    target: ':focus-visible',
  });
});

test('a filter that narrows a partition column carries the ⚡ and says so', async () => {
  const props = createProps();
  render(<FilterIndicator {...props} partitionColumn="dt_epoch" />);

  const glyph = screen.getByTestId('filter-indicator-partition');
  expect(glyph).toHaveAttribute('aria-label', 'Faster: also narrows dt_epoch.');
  await userEvent.hover(glyph);
  expect(
    await screen.findByRole('tooltip', {
      name: 'Faster: also narrows dt_epoch.',
    }),
  ).toBeInTheDocument();
});

test('a filter that narrows no partition column has no ⚡', () => {
  render(<FilterIndicator {...createProps()} />);

  expect(
    screen.queryByTestId('filter-indicator-partition'),
  ).not.toBeInTheDocument();
});

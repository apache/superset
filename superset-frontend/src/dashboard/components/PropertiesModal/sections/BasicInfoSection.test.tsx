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
import { render, screen, userEvent } from 'spec/helpers/testing-library';
import { Form } from '@superset-ui/core/components';
import BasicInfoSection from './BasicInfoSection';

const defaultProps = {
  form: {
    getFieldValue: jest.fn(() => 'Test Dashboard'),
  } as any,
  validationStatus: {
    basic: { hasErrors: false, errors: [], name: 'Basic' },
  },
};

test('renders name, description and slug fields', () => {
  render(
    <Form>
      <BasicInfoSection {...defaultProps} />
    </Form>,
  );

  expect(screen.getByTestId('dashboard-name-field')).toBeInTheDocument();
  expect(screen.getByTestId('dashboard-slug-field')).toBeInTheDocument();
  expect(screen.getByTestId('dashboard-description-field')).toBeInTheDocument();
  expect(screen.getByTestId('dashboard-title-input')).toBeInTheDocument();
});

test('shows required asterisk for name field', () => {
  render(
    <Form>
      <BasicInfoSection {...defaultProps} />
    </Form>,
  );

  expect(screen.getByText('*')).toBeInTheDocument();
});

test('shows error message when name is empty and has validation errors', () => {
  const mockForm = {
    getFieldValue: jest.fn(field => (field === 'title' ? '' : 'test')),
  };

  const validationStatus = {
    basic: {
      hasErrors: true,
      errors: ['Dashboard name is required'],
      name: 'Basic',
    },
  };

  render(
    <Form>
      <BasicInfoSection
        {...defaultProps}
        form={mockForm as any}
        validationStatus={validationStatus}
      />
    </Form>,
  );

  expect(screen.getByText('Dashboard name is required')).toBeInTheDocument();
});

test('does not show error when name is provided', () => {
  const mockForm = {
    getFieldValue: jest.fn(() => 'Test Dashboard'),
  };

  const validationStatus = {
    basic: { hasErrors: true, errors: [], name: 'Basic' },
  };

  render(
    <Form>
      <BasicInfoSection
        {...defaultProps}
        form={mockForm as any}
        validationStatus={validationStatus}
      />
    </Form>,
  );

  expect(
    screen.queryByText('Dashboard name is required'),
  ).not.toBeInTheDocument();
});

test('can type in name field', async () => {
  render(
    <Form>
      <BasicInfoSection {...defaultProps} />
    </Form>,
  );

  const nameInput = screen.getByTestId('dashboard-title-input');
  await userEvent.type(nameInput, 'My Dashboard');

  expect(nameInput).toHaveValue('My Dashboard');
});

const FormWithSection = ({
  slug,
  title = 'Sales Overview (Q3)',
}: {
  slug: string;
  title?: string;
}) => {
  const [form] = Form.useForm();
  return (
    <Form form={form} initialValues={{ title, slug }}>
      <BasicInfoSection
        form={form}
        validationStatus={defaultProps.validationStatus}
      />
    </Form>
  );
};

test('suggests a slug from the title without requiring one', async () => {
  render(<FormWithSection slug="" />);

  const suggestion = await screen.findByTestId('dashboard-slug-suggestion');
  expect(suggestion).toHaveTextContent('Use suggested slug: sales-overview-q3');
  await userEvent.click(suggestion);

  expect(screen.getByTestId('dashboard-slug-input')).toHaveValue(
    'sales-overview-q3',
  );
  expect(
    screen.queryByTestId('dashboard-slug-suggestion'),
  ).not.toBeInTheDocument();
});

test('does not suggest a slug when the dashboard has one', () => {
  render(<FormWithSection slug="existing" />);

  expect(
    screen.queryByTestId('dashboard-slug-suggestion'),
  ).not.toBeInTheDocument();
});

// The dashboard URL reads an all-digit or UUID segment as an ID, so such a
// slug would open another dashboard.
test.each([
  '2026',
  '  2026 ',
  '123e4567-e89b-12d3-a456-426614174000',
  '123E4567E89B12D3A456426614174000',
  `0x${'a'.repeat(30)}`,
])('does not suggest a slug that would read as a dashboard ID: %s', title => {
  render(<FormWithSection slug="" title={title} />);

  expect(
    screen.queryByTestId('dashboard-slug-suggestion'),
  ).not.toBeInTheDocument();
});

test('suggests a slug for a title that mixes digits and words', async () => {
  render(<FormWithSection slug="" title="2026 Plan" />);

  expect(
    await screen.findByTestId('dashboard-slug-suggestion'),
  ).toHaveTextContent('Use suggested slug: 2026-plan');
});

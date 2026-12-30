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

import { ErrorLevel, ErrorSource, ErrorTypeEnum } from '@superset-ui/core';
import { render, screen, userEvent } from 'spec/helpers/testing-library';
import { DatabaseErrorMessage } from './DatabaseErrorMessage';

jest.mock(
  '@superset-ui/core/components/Icons/AsyncIcon',
  () =>
    ({ fileName }: { fileName: string }) =>
      (
        // eslint-disable-next-line jsx-a11y/prefer-tag-over-role -- mirrors AsyncIcon's real span+role="img" shape
        <span role="img" aria-label={fileName.replace('_', '-')} />
      ),
);

const mockedProps = {
  error: {
    error_type: ErrorTypeEnum.DATABASE_SECURITY_ACCESS_ERROR,
    extra: {
      engine_name: 'Engine name',
      issue_codes: [
        {
          code: 1,
          message: 'Issue code message A',
        },
        {
          code: 2,
          message: 'Issue code message B',
        },
      ],
      editors: ['Owner A', 'Owner B'],
    },
    level: 'error' as ErrorLevel,
    message: 'Error message',
  },
  source: 'dashboard' as ErrorSource,
  subtitle: 'Error message',
};

const mockedPropsWithCustomError = {
  ...mockedProps,
  error: {
    ...mockedProps.error,
    extra: {
      ...mockedProps.error.extra,
      custom_doc_links: [
        {
          label: 'Custom Doc Link 1',
          url: 'https://example.com/custom-doc-1',
        },
        {
          label: 'Custom Doc Link 2',
          url: 'https://example.com/custom-doc-2',
        },
      ],
      show_issue_info: false,
    },
  },
};

const mockedPropsWithCustomErrorAndBadLinks = {
  ...mockedProps,
  error: {
    ...mockedProps.error,
    extra: {
      ...mockedProps.error.extra,
      custom_doc_links: true,
    },
  },
};

test('should render', () => {
  const nullExtraProps = {
    ...mockedProps,
    error: {
      ...mockedProps.error,
      extra: null,
    },
  };
  const { container } = render(<DatabaseErrorMessage {...nullExtraProps} />);
  expect(container).toBeInTheDocument();
});

test('should render the error message', async () => {
  render(<DatabaseErrorMessage {...mockedProps} />, { useRedux: true });
  const button = screen.getByText('See more');
  await userEvent.click(button);
  expect(screen.getByText('Error message')).toBeInTheDocument();
});

test('should render the issue codes', async () => {
  render(<DatabaseErrorMessage {...mockedProps} />, { useRedux: true });
  const button = screen.getByText('See more');
  await userEvent.click(button);
  expect(screen.getByText(/This may be triggered by:/)).toBeInTheDocument();
  expect(screen.getByText(/Issue code message A/)).toBeInTheDocument();
  expect(screen.getByText(/Issue code message B/)).toBeInTheDocument();
});

test('should render the engine name', () => {
  render(<DatabaseErrorMessage {...mockedProps} />);
  expect(screen.getByText(/Engine name/)).toBeInTheDocument();
});

test('should render a fallback title when the engine name is missing', () => {
  const { error } = mockedProps;
  render(
    <DatabaseErrorMessage
      {...mockedProps}
      error={{ ...error, extra: { ...error.extra, engine_name: null } }}
    />,
  );
  expect(screen.getByText('DB engine Error')).toBeInTheDocument();
});

test('should render the editors', async () => {
  render(<DatabaseErrorMessage {...mockedProps} />, { useRedux: true });
  const button = screen.getByText('See more');
  await userEvent.click(button);
  expect(
    screen.getByText('Please reach out to the Chart Editors for assistance.'),
  ).toBeInTheDocument();
  expect(
    screen.getByText('Chart Editors: Owner A, Owner B'),
  ).toBeInTheDocument();
});

test('should NOT render the editors', async () => {
  const noVisualizationProps = {
    ...mockedProps,
    source: 'sqllab' as ErrorSource,
  };
  render(<DatabaseErrorMessage {...noVisualizationProps} />, {
    useRedux: true,
  });
  const button = screen.getByText('See more');
  await userEvent.click(button);
  expect(
    screen.queryByText('Chart Editors: Owner A, Owner B'),
  ).not.toBeInTheDocument();
});

test('should render custom documentation links when provided', () => {
  render(<DatabaseErrorMessage {...mockedPropsWithCustomError} />, {
    useRedux: true,
  });
  expect(screen.getByText('Custom Doc Link 1')).toBeInTheDocument();
  expect(screen.getByText('Custom Doc Link 2')).toBeInTheDocument();
});

test('should NOT render see more button when show_issue_info is false', () => {
  render(<DatabaseErrorMessage {...mockedPropsWithCustomError} />, {
    useRedux: true,
  });
  const button = screen.queryByText('See more');
  expect(button).not.toBeInTheDocument();
});

test('should render message when wrong value provided for custom_doc_urls', () => {
  // @ts-expect-error
  render(<DatabaseErrorMessage {...mockedPropsWithCustomErrorAndBadLinks} />, {
    useRedux: true,
  });
  const button = screen.queryByText('Error message');
  expect(button).toBeInTheDocument();
});

test('should hint that the dataset may be out of sync on a missing column', async () => {
  const missingColumnProps = {
    ...mockedProps,
    error: {
      ...mockedProps.error,
      error_type: ErrorTypeEnum.COLUMN_DOES_NOT_EXIST_ERROR,
    },
  };
  render(<DatabaseErrorMessage {...missingColumnProps} />, { useRedux: true });
  await userEvent.click(screen.getByText('See more'));
  expect(screen.getByText(/may be out of sync/)).toBeInTheDocument();
});

test('should NOT hint at a sync for other database errors', async () => {
  render(<DatabaseErrorMessage {...mockedProps} />, { useRedux: true });
  await userEvent.click(screen.getByText('See more'));
  expect(screen.queryByText(/may be out of sync/)).not.toBeInTheDocument();
});

test('should NOT hint that the dataset may be out of sync in SQL Lab', async () => {
  const sqlLabMissingColumnProps = {
    ...mockedProps,
    source: 'sqllab' as ErrorSource,
    error: {
      ...mockedProps.error,
      error_type: ErrorTypeEnum.COLUMN_DOES_NOT_EXIST_ERROR,
    },
  };
  render(<DatabaseErrorMessage {...sqlLabMissingColumnProps} />, {
    useRedux: true,
  });
  await userEvent.click(screen.getByText('See more'));
  expect(screen.queryByText(/may be out of sync/)).not.toBeInTheDocument();
});

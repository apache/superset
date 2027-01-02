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
import fetchMock from 'fetch-mock';
import {
  fireEvent,
  render,
  screen,
  userEvent,
  waitFor,
} from 'spec/helpers/testing-library';
import AnnotationModal, { parseDimensions } from './AnnotationModal';

jest.mock('src/core/editors', () => ({
  EditorHost: ({
    id,
    value,
    onChange,
  }: {
    id: string;
    value: string;
    onChange: (value: string) => void;
  }) => (
    <textarea
      data-test={id}
      value={value}
      onChange={event => onChange(event.target.value)}
    />
  ),
}));

const annotationRoute = 'glob:*/api/v1/annotation_layer/1/annotation/2';
const savedAnnotation = {
  id: 2,
  short_descr: 'Strike',
  long_descr: '',
  start_dttm: '2004-05-01T00:00:00',
  end_dttm: '2004-05-02T00:00:00',
  json_metadata: '',
  dimensions: { country: ['USA'] },
  layer: { id: 1, name: 'Events' },
};

const renderEditModal = () =>
  render(
    <AnnotationModal
      annotationLayerId={1}
      annotation={savedAnnotation}
      onHide={jest.fn()}
      show
    />,
    { useRedux: true },
  );

const setDimensions = (text: string) =>
  fireEvent.change(screen.getByTestId('annotation-dimensions'), {
    target: { value: text },
  });

beforeEach(() => {
  fetchMock.removeRoutes().clearHistory();
  fetchMock.get(annotationRoute, { result: savedAnnotation });
  fetchMock.put(annotationRoute, { id: 2, result: {} }, { name: 'update' });
});

test.each([
  ['', null],
  ['  ', null],
  ['{"country": ["USA", "Canada"]}', { country: ['USA', 'Canada'] }],
  ['{"year": [2004], "active": [true]}', { year: [2004], active: [true] }],
  ['{"rate": [1.5, -9007199254740991]}', { rate: [1.5, -9007199254740991] }],
  ['{"id": ["12345678901234567890"]}', { id: ['12345678901234567890'] }],
  ['{}', {}],
])('parseDimensions accepts %s', (text, value) => {
  expect(parseDimensions(text)).toEqual({ value });
});

test.each([
  '{"country": ',
  '["USA"]',
  '"USA"',
  'null',
  '{"country": "USA"}',
  '{"country": []}',
  '{"country": [null]}',
  '{"country": [["USA"]]}',
  '{"": ["USA"]}',
])('parseDimensions rejects %s', text => {
  expect(parseDimensions(text)).toEqual({ error: expect.any(String) });
});

test.each(['{"id": [12345678901234567890]}', '{"year": [1e400]}'])(
  'parseDimensions rejects %s, which JSON cannot hold exactly',
  text => {
    expect(parseDimensions(text)).toEqual({
      error: expect.stringContaining('Put larger numbers in quotes'),
    });
  },
);

test('loads the saved dimensions and saves the edited ones', async () => {
  renderEditModal();
  await waitFor(() =>
    expect(screen.getByTestId('annotation-dimensions')).toHaveValue(
      JSON.stringify(savedAnnotation.dimensions, null, 2),
    ),
  );

  setDimensions('{"country": ["France"]}');
  await userEvent.click(screen.getByRole('button', { name: 'Save' }));

  await waitFor(() =>
    expect(fetchMock.callHistory.calls('update')).toHaveLength(1),
  );
  const body = JSON.parse(
    fetchMock.callHistory.calls('update')[0].options.body as string,
  );
  expect(body.dimensions).toEqual({ country: ['France'] });
  expect(body.short_descr).toBe('Strike');
});

test('saves cleared dimensions as null', async () => {
  renderEditModal();
  await waitFor(() =>
    expect(screen.getByTestId('annotation-dimensions')).not.toHaveValue(''),
  );

  setDimensions('');
  await userEvent.click(screen.getByRole('button', { name: 'Save' }));

  await waitFor(() =>
    expect(fetchMock.callHistory.calls('update')).toHaveLength(1),
  );
  const body = JSON.parse(
    fetchMock.callHistory.calls('update')[0].options.body as string,
  );
  expect(body.dimensions).toBeNull();
});

test('blocks saving while the dimensions are invalid', async () => {
  renderEditModal();
  await waitFor(() =>
    expect(screen.getByTestId('annotation-dimensions')).not.toHaveValue(''),
  );
  expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled();

  setDimensions('{"country": "USA"}');

  expect(
    await screen.findByText(/Dimensions must be a JSON object/),
  ).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();

  setDimensions('{"country": ["USA"]}');
  await waitFor(() =>
    expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled(),
  );
});

test('opens with empty dimensions for the next annotation after one was added', async () => {
  fetchMock.post(
    'glob:*/api/v1/annotation_layer/1/annotation/',
    { id: 3, result: { ...savedAnnotation, id: 3 } },
    { name: 'create' },
  );
  render(
    <AnnotationModal
      annotationLayerId={1}
      annotation={null}
      onHide={jest.fn()}
      show
    />,
    { useRedux: true },
  );

  const [name] = screen.getAllByRole('textbox');
  await userEvent.type(name, 'Strike');
  await userEvent.type(
    screen.getByPlaceholderText('Start date'),
    '2004-05-01 00:00{enter}',
  );
  await userEvent.type(
    screen.getByPlaceholderText('End date'),
    '2004-05-02 00:00{enter}',
  );
  setDimensions('{"country": ["USA"]}');
  await waitFor(() =>
    expect(screen.getByRole('button', { name: 'Add' })).toBeEnabled(),
  );
  await userEvent.click(screen.getByRole('button', { name: 'Add' }));

  await waitFor(() =>
    expect(fetchMock.callHistory.calls('create')).toHaveLength(1),
  );
  const body = JSON.parse(
    fetchMock.callHistory.calls('create')[0].options.body as string,
  );
  expect(body.dimensions).toEqual({ country: ['USA'] });
  await waitFor(() =>
    expect(screen.getByTestId('annotation-dimensions')).toHaveValue(''),
  );
});

test('clears the dimensions when switching from editing to adding', async () => {
  const props = { annotationLayerId: 1, onHide: jest.fn(), show: true };
  const { rerender } = render(
    <AnnotationModal {...props} annotation={savedAnnotation} />,
    { useRedux: true },
  );
  await waitFor(() =>
    expect(screen.getByTestId('annotation-dimensions')).not.toHaveValue(''),
  );

  rerender(<AnnotationModal {...props} annotation={null} />);

  await waitFor(() =>
    expect(screen.getByTestId('annotation-dimensions')).toHaveValue(''),
  );
});

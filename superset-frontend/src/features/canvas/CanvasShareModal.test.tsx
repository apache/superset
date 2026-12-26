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
import { FeatureFlag, isFeatureEnabled } from '@superset-ui/core';
import {
  fireEvent,
  render,
  screen,
  waitFor,
} from 'spec/helpers/testing-library';
import { SubjectType } from 'src/types/Subject';
import CanvasShareModal from './CanvasShareModal';

jest.mock('@superset-ui/core', () => ({
  ...jest.requireActual('@superset-ui/core'),
  isFeatureEnabled: jest.fn(),
}));

const mockedIsFeatureEnabled = isFeatureEnabled as jest.Mock;

const defaultProps = {
  canvasId: 3,
  canvasTitle: 'My canvas',
  show: true,
  onHide: jest.fn(),
  addDangerToast: jest.fn(),
  addSuccessToast: jest.fn(),
};

beforeEach(() => {
  fetchMock.removeRoutes();
  fetchMock.clearHistory();
  jest.clearAllMocks();
  mockedIsFeatureEnabled.mockReturnValue(false);
  fetchMock.get('glob:*/api/v1/canvas/related/*', { count: 0, result: [] });
  fetchMock.get(
    'glob:*/api/v1/canvas/3',
    { result: { editors: [], viewers: [] } },
    { name: 'canvas-3' },
  );
  fetchMock.put('glob:*/api/v1/canvas/3', { result: {} });
});

test('renders the editors picker for the canvas', async () => {
  render(<CanvasShareModal {...defaultProps} />, { useRedux: true });

  expect(await screen.findByTestId('canvas-editors-field')).toBeInTheDocument();
});

test('hides the viewers picker when EnableViewers is off', async () => {
  render(<CanvasShareModal {...defaultProps} />, { useRedux: true });

  await screen.findByTestId('canvas-editors-field');
  expect(screen.queryByTestId('canvas-viewers-field')).not.toBeInTheDocument();
});

test('shows the viewers picker when EnableViewers is on', async () => {
  mockedIsFeatureEnabled.mockImplementation(
    (flag: FeatureFlag) => flag === FeatureFlag.EnableViewers,
  );

  // A caller that knows the canvas has no viewers passes an empty list; that
  // is a different thing from not knowing them at all.
  render(<CanvasShareModal {...defaultProps} viewers={[]} />, {
    useRedux: true,
  });

  expect(await screen.findByTestId('canvas-viewers-field')).toBeInTheDocument();
});

test('saves the subjects the canvas holds', async () => {
  mockedIsFeatureEnabled.mockImplementation(
    (flag: FeatureFlag) => flag === FeatureFlag.EnableViewers,
  );
  fetchMock.removeRoutes({ names: ['canvas-3'] });
  fetchMock.get(
    'glob:*/api/v1/canvas/3',
    {
      result: {
        editors: [{ id: 7, label: 'Alice', type: SubjectType.User }],
        viewers: [{ id: 9, label: 'Gamma', type: SubjectType.Role }],
      },
    },
    { name: 'canvas-3' },
  );
  render(<CanvasShareModal {...defaultProps} />, { useRedux: true });

  await screen.findByText('Alice');
  fireEvent.click(await screen.findByTestId('modal-confirm-button'));

  await waitFor(() =>
    expect(
      fetchMock.callHistory.calls('glob:*/api/v1/canvas/3', { method: 'PUT' }),
    ).toHaveLength(1),
  );
  const [call] = fetchMock.callHistory.calls('glob:*/api/v1/canvas/3', {
    method: 'PUT',
  });
  expect(JSON.parse(call.options.body as string)).toEqual({
    editors: [7],
    viewers: [9],
  });
});

test('leaves viewers untouched while the viewers flag is off', async () => {
  fetchMock.removeRoutes({ names: ['canvas-3'] });
  fetchMock.get(
    'glob:*/api/v1/canvas/3',
    {
      result: {
        editors: [{ id: 7, label: 'Alice', type: SubjectType.User }],
        viewers: [{ id: 9, label: 'Gamma', type: SubjectType.Role }],
      },
    },
    { name: 'canvas-3' },
  );
  render(<CanvasShareModal {...defaultProps} />, { useRedux: true });

  await screen.findByText('Alice');
  fireEvent.click(await screen.findByTestId('modal-confirm-button'));

  await waitFor(() =>
    expect(
      fetchMock.callHistory.calls('glob:*/api/v1/canvas/3', { method: 'PUT' }),
    ).toHaveLength(1),
  );
  const [call] = fetchMock.callHistory.calls('glob:*/api/v1/canvas/3', {
    method: 'PUT',
  });
  // A form that never showed viewers must not clear them.
  expect(JSON.parse(call.options.body as string)).toEqual({ editors: [7] });
});

test('saves what the canvas holds now, not what the caller last saw', async () => {
  // The page that opens this modal may have loaded its copy of the canvas
  // long ago. Saving must not resurrect subjects removed since then.
  mockedIsFeatureEnabled.mockImplementation(
    (flag: FeatureFlag) => flag === FeatureFlag.EnableViewers,
  );
  fetchMock.removeRoutes({ names: ['canvas-3'] });
  fetchMock.get(
    'glob:*/api/v1/canvas/3',
    {
      result: {
        editors: [{ id: 7, label: 'Alice', type: SubjectType.User }],
        viewers: [{ id: 9, label: 'Gamma', type: SubjectType.Role }],
      },
    },
    { name: 'canvas-3' },
  );

  render(
    <CanvasShareModal
      {...defaultProps}
      editors={[
        { id: 7, label: 'Alice', type: SubjectType.User },
        { id: 42, label: 'Removed Since', type: SubjectType.User },
      ]}
      viewers={[]}
    />,
    { useRedux: true },
  );

  await screen.findByText('Alice');
  fireEvent.click(await screen.findByTestId('modal-confirm-button'));

  await waitFor(() =>
    expect(
      fetchMock.callHistory.calls('glob:*/api/v1/canvas/3', { method: 'PUT' }),
    ).toHaveLength(1),
  );
  const [call] = fetchMock.callHistory.calls('glob:*/api/v1/canvas/3', {
    method: 'PUT',
  });
  expect(JSON.parse(call.options.body as string)).toEqual({
    editors: [7],
    viewers: [9],
  });
});

test('stays usable when the canvas cannot be read', async () => {
  // A failed read must not strand the form: it falls back to what the
  // caller had, says so, and still saves the editors.
  fetchMock.removeRoutes({ names: ['canvas-3'] });
  fetchMock.get('glob:*/api/v1/canvas/3', 500, { name: 'canvas-3' });

  render(
    <CanvasShareModal
      {...defaultProps}
      editors={[{ id: 7, label: 'Alice', type: SubjectType.User }]}
    />,
    { useRedux: true },
  );

  expect(await screen.findByTestId('canvas-share-stale')).toBeInTheDocument();
  const save = await screen.findByTestId('modal-confirm-button');
  await waitFor(() => expect(save).toBeEnabled());

  fireEvent.click(save);

  await waitFor(() =>
    expect(
      fetchMock.callHistory.calls('glob:*/api/v1/canvas/3', { method: 'PUT' }),
    ).toHaveLength(1),
  );
  const [call] = fetchMock.callHistory.calls('glob:*/api/v1/canvas/3', {
    method: 'PUT',
  });
  // Viewers were never read, so they must not be written back.
  expect(JSON.parse(call.options.body as string)).toEqual({ editors: [7] });
});

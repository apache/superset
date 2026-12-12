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
import { act, renderHook } from '@testing-library/react';
import { SupersetClient } from '@superset-ui/core';
import useSemanticLayerConnect from './useSemanticLayerConnect';

jest.mock('@superset-ui/core', () => ({
  ...jest.requireActual('@superset-ui/core'),
  SupersetClient: {
    ...jest.requireActual('@superset-ui/core').SupersetClient,
    get: jest.fn(),
    post: jest.fn(),
  },
}));

const get = jest.mocked(SupersetClient.get);
const post = jest.mocked(SupersetClient.post);
const options = {
  show: true,
  onHide: jest.fn(),
  addSuccessToast: jest.fn(),
};

beforeEach(() => {
  jest.resetAllMocks();
});

test.each([undefined, 'layer-uuid'])(
  'an inline toast callback does not reload the flow (uuid: %s)',
  async semanticLayerUuid => {
    const requested = new Set<string | undefined>();
    get.mockImplementation(({ endpoint }) => {
      // Leave duplicate requests pending so the unfixed render loop is bounded.
      if (requested.has(endpoint)) return new Promise(() => {});
      requested.add(endpoint);
      return Promise.resolve({
        json: {
          result:
            endpoint === '/api/v1/semantic_layer/types'
              ? [{ id: 'example', name: 'Example' }]
              : {
                  name: 'Saved layer',
                  type: 'example',
                  configuration: { account: 'saved' },
                },
        },
      } as never);
    });
    post.mockResolvedValue({
      json: { result: { type: 'object', properties: {} } },
    } as never);
    const { result, rerender } = renderHook(() =>
      useSemanticLayerConnect({
        ...options,
        semanticLayerUuid,
        addDangerToast: () => {},
      }),
    );
    await act(async () => {});
    const expectedGets = semanticLayerUuid ? 2 : 1;
    expect(get).toHaveBeenCalledTimes(expectedGets);
    expect(result.current.typeStatus).toBe('success');
    expect(result.current.types).toEqual([{ id: 'example', name: 'Example' }]);
    expect(post).toHaveBeenCalledTimes(semanticLayerUuid ? 1 : 0);
    if (semanticLayerUuid) {
      expect(result.current.formData).toEqual({ account: 'saved' });
      expect(result.current.configSchema).not.toBeNull();
    }

    rerender();
    act(() => result.current.setName('Edited name'));
    await act(async () => {});
    expect(get).toHaveBeenCalledTimes(expectedGets);
    expect(post).toHaveBeenCalledTimes(semanticLayerUuid ? 1 : 0);
    expect(result.current.name).toBe('Edited name');
  },
);

test('a pending request reports errors through the latest toast callback', async () => {
  let rejectRequest!: (reason: Error) => void;
  get.mockImplementation(() => new Promise(() => {}));
  get.mockImplementationOnce(
    () =>
      new Promise((_resolve, reject) => {
        rejectRequest = reject;
      }),
  );
  const originalToast = jest.fn();
  const latestToast = jest.fn();
  const { result, rerender } = renderHook(
    ({ notify }) =>
      useSemanticLayerConnect({
        ...options,
        addDangerToast: message => notify(message),
      }),
    { initialProps: { notify: originalToast } },
  );
  rerender({ notify: latestToast });
  await act(async () => rejectRequest(new Error('Request failed')));

  expect(latestToast).toHaveBeenCalledWith(
    'An error occurred while fetching semantic layer types',
  );
  expect(originalToast).not.toHaveBeenCalled();
  expect(result.current.typeStatus).toBe('error');
  expect(get).toHaveBeenCalledTimes(1);
});

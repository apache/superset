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
import { SupersetClient } from '@superset-ui/core';
import { act, renderHook } from '@testing-library/react';
import rison from 'rison';
import useAdvancedDataTypes from './useAdvancedDataTypes';

afterEach(() => {
  jest.useRealTimers();
  jest.restoreAllMocks();
});

test('keeps special characters in the values to convert', async () => {
  jest.useFakeTimers();
  const getSpy = jest.spyOn(SupersetClient, 'get').mockResolvedValue({
    json: {
      result: { display_value: '', valid_filter_operators: [] },
    },
  } as never);
  const { result } = renderHook(() => useAdvancedDataTypes(jest.fn()));

  await act(async () => {
    result.current.fetchAdvancedDataTypeValueCallback(
      ['R&D', 'Team #1', 'a+b'],
      result.current.advancedDataTypesState,
      'port',
    );
    jest.runAllTimers();
  });

  const { searchParams } = new URL(
    getSpy.mock.calls[0][0].endpoint!,
    'http://localhost',
  );
  expect(rison.decode(searchParams.get('q')!)).toEqual({
    type: 'port',
    values: ['R&D', 'Team #1', 'a+b'],
  });
});

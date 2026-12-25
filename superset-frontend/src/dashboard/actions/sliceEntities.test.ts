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
import rison from 'rison';
import { fetchSlices } from './sliceEntities';

afterEach(() => {
  jest.restoreAllMocks();
});

test('fetchSlices keeps special characters in the chart search', async () => {
  const getSpy = jest
    .spyOn(SupersetClient, 'get')
    .mockResolvedValue({ json: { result: [] } } as never);

  await fetchSlices(undefined, 'R&D #1 C++')(jest.fn());

  const { searchParams } = new URL(
    getSpy.mock.calls[0][0].endpoint!,
    'http://localhost',
  );
  expect(rison.decode(searchParams.get('q')!)).toMatchObject({
    filters: [
      { col: 'slice_name', opr: 'chart_all_text', value: 'R&D #1 C++' },
    ],
  });
});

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
import type { TagType } from 'src/components';
import { deleteTags } from './tags';

afterEach(() => {
  jest.restoreAllMocks();
});

// `+` is the dangerous one: sent raw it reaches the server as a space, so
// deleting "a+b" would delete a tag called "a b" instead.
test('deleteTags sends the exact names of the tags to delete', async () => {
  const deleteSpy = jest
    .spyOn(SupersetClient, 'delete')
    .mockResolvedValue({ json: { message: 'Deleted 3 tags' } } as never);
  const names = ['a+b', 'R&D', 'Team #1'];
  const onSuccess = jest.fn();

  deleteTags(
    names.map((name, id) => ({ id, name })) as TagType[],
    onSuccess,
    jest.fn(),
  );
  await Promise.resolve();

  const url = new URL(deleteSpy.mock.calls[0][0].endpoint!, 'http://localhost');
  expect(url.pathname).toBe('/api/v1/tag/');
  expect(rison.decode(url.searchParams.get('q')!)).toEqual(names);
  expect(onSuccess).toHaveBeenCalledWith('Deleted 3 tags');
});

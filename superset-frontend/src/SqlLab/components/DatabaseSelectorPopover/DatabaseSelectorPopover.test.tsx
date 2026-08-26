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
import { render } from 'spec/helpers/testing-library';
import DatabaseSelectorPopover from 'src/SqlLab/components/DatabaseSelectorPopover';

const mockSharedPopover = jest.fn();
const mockUseDatabaseSelector = jest.fn();

jest.mock('src/components/DatabaseSelector', () => ({
  DatabaseSelectorPopover: (props: Record<string, unknown>) => {
    mockSharedPopover(props);
    return <div data-test="shared-database-selector-popover" />;
  },
}));

jest.mock('../SqlEditorTopBar/useDatabaseSelector', () => ({
  __esModule: true,
  default: (queryEditorId: string) => mockUseDatabaseSelector(queryEditorId),
}));

const selection = { db: { id: 1 }, catalog: null, schema: 'main' };

beforeEach(() => {
  mockSharedPopover.mockClear();
  mockUseDatabaseSelector.mockReset();
  mockUseDatabaseSelector.mockReturnValue(selection);
});

test('binds the shared popover to the query editor selection', () => {
  render(<DatabaseSelectorPopover queryEditorId="qe1" />);

  expect(mockUseDatabaseSelector).toHaveBeenCalledWith('qe1');
  expect(mockSharedPopover).toHaveBeenCalledWith(
    expect.objectContaining({
      ...selection,
      compactMode: false,
      filterBySqlLab: true,
    }),
  );
});

test('compact renders the icon-only trigger', () => {
  render(<DatabaseSelectorPopover queryEditorId="qe1" compact />);

  expect(mockSharedPopover).toHaveBeenCalledWith(
    expect.objectContaining({ compactMode: true }),
  );
});

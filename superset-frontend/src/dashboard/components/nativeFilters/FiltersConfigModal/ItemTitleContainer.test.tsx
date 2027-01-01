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
import { DndContext } from '@dnd-kit/core';
import { render, screen, userEvent } from 'spec/helpers/testing-library';
import ItemTitleContainer from './ItemTitleContainer';
import { HiddenFilterIdsContext } from './HiddenFilterIdsContext';

const LONG_NAME =
  'A very long filter name that would otherwise wrap onto several lines and push the icons';

const setup = (hiddenIds: string[] = []) =>
  render(
    <DndContext>
      <HiddenFilterIdsContext.Provider value={new Set(hiddenIds)}>
        <ItemTitleContainer
          getItemTitle={() => LONG_NAME}
          onChange={jest.fn()}
          onRemove={jest.fn()}
          restoreItem={jest.fn()}
          onRearrange={jest.fn()}
          currentItemId=""
          removedItems={{}}
          items={['NATIVE_FILTER-1']}
          erroredItems={[]}
        />
      </HiddenFilterIdsContext.Provider>
    </DndContext>,
  );

test('a long name is shown in full in a tooltip', async () => {
  setup(['NATIVE_FILTER-1']);
  const name = screen.getByText(LONG_NAME);
  await userEvent.hover(name);
  expect(await screen.findByRole('tooltip')).toHaveTextContent(LONG_NAME);
});

test('a hidden filter gets the eye-off marker next to its name', () => {
  setup(['NATIVE_FILTER-1']);
  expect(screen.getByLabelText('Hidden from viewers')).toBeInTheDocument();
});

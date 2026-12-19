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
import { render } from '@testing-library/react';
import EchartsTree from '../../src/Tree/EchartsTree';
import { EventHandlers } from '../../src/types';
import {
  EchartsTreeFormData,
  TreeTransformedProps,
} from '../../src/Tree/types';

jest.mock('../../src/components/Echart', () => {
  const React = require('react');
  const mock = jest.fn((_props: unknown) => null);
  return {
    __esModule: true,
    default: React.forwardRef((props: unknown, _ref: unknown) => mock(props)),
    mock,
  };
});

const { mock: mockedEchart } = jest.requireMock(
  '../../src/components/Echart',
) as { mock: jest.Mock };

const node = { nodeId: '2', nodeName: 'first_child' };

function setup(emitCrossFilters = true) {
  const setDataMask = jest.fn();
  const props = {
    echartOptions: {},
    height: 600,
    width: 800,
    refs: {},
    emitCrossFilters,
    formData: {
      id: 'id_column',
      name: 'name_column',
      vizType: 'tree_chart',
      initialTreeDepth: 2,
    } as unknown as EchartsTreeFormData,
    setDataMask,
  } as TreeTransformedProps;
  render(<EchartsTree {...props} />);
  const lastCall = mockedEchart.mock.calls[mockedEchart.mock.calls.length - 1];
  const { eventHandlers } = lastCall[0] as { eventHandlers: EventHandlers };
  return { eventHandlers, setDataMask };
}

beforeEach(() => {
  mockedEchart.mockClear();
});

test('a second click on the same handler clears the filter', () => {
  const { eventHandlers, setDataMask } = setup();

  eventHandlers.click({ data: node });
  eventHandlers.click({ data: node });

  expect(setDataMask).toHaveBeenNthCalledWith(
    1,
    expect.objectContaining({
      extraFormData: {
        filters: [{ col: 'name_column', op: 'IN', val: ['first_child'] }],
      },
    }),
  );
  expect(setDataMask).toHaveBeenNthCalledWith(
    2,
    expect.objectContaining({
      extraFormData: { filters: [] },
      filterState: {
        label: null,
        value: null,
        selectedValues: null,
      },
    }),
  );
});

test('a click does not filter when cross-filtering is off', () => {
  const { eventHandlers, setDataMask } = setup(false);

  eventHandlers.click({ data: node });

  expect(setDataMask).not.toHaveBeenCalled();
});

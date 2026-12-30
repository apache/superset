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

import { JsonObject } from '@superset-ui/core';
import { render } from '@testing-library/react';
import '@testing-library/jest-dom';
import { getLayer } from './Grid';

// maplibre-gl 6 is ESM-only, so jest can't resolve it; DeckGLContainer.tsx
// (pulled in via factory.tsx) calls setWorkerUrl() on it at import time.
jest.mock('maplibre-gl', () => ({ setWorkerUrl: jest.fn() }), {
  virtual: true,
});

test.each([
  [0, '0'],
  [5, '5'],
  [NaN, 'N/A'],
  [undefined, 'N/A'],
])(
  'default tooltip shows a cell value of %s as %s',
  (elevationValue, expected) => {
    const setTooltip = jest.fn();
    const { onHover } = getLayer({
      formData: {
        datasource: '1__table',
        viz_type: 'deck_grid',
        slice_id: 1,
        size: { label: 'sum__sales' },
      },
      payload: { data: { features: [] } },
      setTooltip,
    }).props as unknown as { onHover: (info: JsonObject) => void };

    onHover({
      picked: true,
      x: 1,
      y: 2,
      object: { position: [1, 2], elevationValue },
    });

    const [[{ content }]] = setTooltip.mock.calls;
    const { container } = render(content);
    expect(container).toHaveTextContent(`sum__sales: ${expected}`);
  },
);

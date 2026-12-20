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
import { act, render, screen, userEvent } from 'spec/helpers/testing-library';
import { ThemeAlgorithm, themeObject } from '@apache-superset/core/theme';
import DatasourceEditor from '..';
import {
  createProps,
  setupDatasourceEditorMocks,
  cleanupAsyncOperations,
} from './DatasourceEditor.test.utils';

// jsdom normalises colours written to `style`, so compare via the same path.
const normalise = (color: string) => {
  const el = document.createElement('div');
  el.style.backgroundColor = color;
  return el.style.backgroundColor;
};

beforeEach(() => {
  fetchMock.removeRoutes().clearHistory();
  setupDatasourceEditorMocks();
});

afterEach(async () => {
  await cleanupAsyncOperations();
  fetchMock.removeRoutes().clearHistory();
});

// DatasourceModal passes a stable setter; the component's `() => {}` default
// would rebuild the memoised tab items on every render and hide the bug.
const setIsEditing = jest.fn();

test('Settings panels follow a theme switch while the editor stays open', async () => {
  // The app's ThemeController drives the module-level `themeObject` in place,
  // so mirror that here and restore it afterwards.
  const original = themeObject.toSerializedConfig();
  try {
    render(
      <themeObject.SupersetThemeProvider>
        <DatasourceEditor {...createProps()} setIsEditing={setIsEditing} />
      </themeObject.SupersetThemeProvider>,
      { useRedux: true, useRouter: true },
    );
    await userEvent.click(await screen.findByRole('tab', { name: 'Settings' }));
    const panel = screen.getByRole('tabpanel', { name: 'Settings' });
    const cards = () =>
      // eslint-disable-next-line testing-library/no-node-access
      Array.from(panel.querySelectorAll<HTMLElement>('.ant-card'));
    expect(cards().length).toBeGreaterThan(0);
    const light = normalise(themeObject.theme.colorBgLayout);
    cards().forEach(card => expect(card.style.backgroundColor).toBe(light));

    act(() => {
      themeObject.setConfig({ algorithm: ThemeAlgorithm.DARK });
    });

    const dark = normalise(themeObject.theme.colorBgLayout);
    expect(dark).not.toBe(light);
    cards().forEach(card => expect(card.style.backgroundColor).toBe(dark));
  } finally {
    act(() => {
      themeObject.setConfig(original);
    });
  }
});

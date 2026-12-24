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
import { render, screen } from 'spec/helpers/testing-library';
import type { CanvasRendererProps } from 'src/core/canvas/types';
import { BUILTIN_RENDERERS } from './builtinRenderers';

jest.mock('./useWidgetRows', () => ({
  ...jest.requireActual('./useWidgetRows'),
  useWidgetRows: () => ({
    rows: [{ name: 'France', date: '2003-01-01' }],
    loading: false,
  }),
}));

const widget: CanvasRendererProps = {
  canvasId: 1,
  nodeId: 'note',
  widgetType: 'markdown',
  props: {},
  filters: [],
  crossFilters: [],
  customizations: [],
  setFilterValue: jest.fn(),
  setCrossFilter: jest.fn(),
  crossFiltersEnabled: false,
  setCustomizationValue: jest.fn(),
  events: [],
  publish: jest.fn(),
  colors: { labelColors: {} },
  showTimestamp: false,
  refreshKey: 0,
  childNodes: [],
  renderGrid: () => null,
};

test.each([undefined, null])(
  'unbound Markdown keeps literal format examples (%p)',
  async dataBinding => {
    const Markdown = BUILTIN_RENDERERS.markdown;
    const content = 'Example: {{amount|,$,.2s}}';
    render(<Markdown {...widget} props={{ content, dataBinding }} />);
    expect(await screen.findByText(content)).toBeInTheDocument();
  },
);

test('bound Markdown ignores pipe formats for text and dates', async () => {
  const Markdown = BUILTIN_RENDERERS.markdown;
  render(
    <Markdown
      {...widget}
      props={{
        content: '{{name|upper}} {{date|%Y}}',
        dataBinding: { datasetId: 1 },
      }}
    />,
  );
  expect(await screen.findByText('France 2003-01-01')).toBeInTheDocument();
});

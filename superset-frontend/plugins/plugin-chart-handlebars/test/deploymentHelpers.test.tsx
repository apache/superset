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
import { getExtensionsRegistry } from '@superset-ui/core';
import { render, screen } from '@superset-ui/core/spec';
import HandlebarsRuntime from 'handlebars';
import Handlebars from '../src/Handlebars';
import { getDeploymentHelpers } from '../src/components/Handlebars/deploymentHelpers';
import { HandlebarsProps } from '../src/types';

// The shared test setup swaps Markdown rendering for stubs that echo their
// input. Two tests below look at the HTML the chart ends up with, so they need
// the real pipeline.
jest.mock('react-markdown', () => jest.requireActual('react-markdown'));
jest.mock('rehype-raw', () => jest.requireActual('rehype-raw'));
jest.mock('rehype-sanitize', () => jest.requireActual('rehype-sanitize'));

const registry = getExtensionsRegistry();

const renderChart = (
  formData: Partial<HandlebarsProps['formData']>,
  data: Record<string, unknown>[] = [],
) =>
  render(
    <Handlebars
      {...({
        data,
        height: 100,
        width: 100,
        formData,
      } as unknown as HandlebarsProps)}
    />,
  );

afterEach(() => {
  registry.set('chart.handlebars.helpers', undefined);
});

test('renders a helper the deployment registered', async () => {
  registry.set('chart.handlebars.helpers', {
    shout: (text: string) => `${String(text).toUpperCase()}!`,
  });
  renderChart({ handlebarsTemplate: '{{#each data}}{{shout name}}{{/each}}' }, [
    { name: 'sports' },
  ]);

  expect(await screen.findByText('SPORTS!')).toBeInTheDocument();
});

test('hands a helper its hash arguments and the block it wraps', async () => {
  registry.set('chart.handlebars.helpers', {
    // {{#repeat times=2}}...{{/repeat}}
    repeat(this: unknown, options: Handlebars.HelperOptions) {
      return Array.from({ length: options.hash.times }, () =>
        options.fn(this),
      ).join('');
    },
  });
  const { container } = renderChart({
    handlebarsTemplate: '{{#repeat times=2}}ab{{/repeat}}',
  });

  expect(await screen.findByText('abab')).toBeInTheDocument();
  expect(container).toHaveTextContent('abab');
});

test('uses the helpers in the CSS field too', async () => {
  document.getElementById('app')?.setAttribute(
    'data-bootstrap',
    JSON.stringify({
      common: {
        conf: { HTML_SANITIZATION_SCHEMA_EXTENSIONS: { tagNames: ['style'] } },
      },
    }),
  );
  registry.set('chart.handlebars.helpers', { brand: () => 'teal' });
  const { container } = renderChart({
    handlebarsTemplate: '<p>Cell</p>',
    styleTemplate: 'p { color: {{brand}}; }',
  });

  expect(await screen.findByText('Cell')).toBeInTheDocument();
  expect(container.querySelector('style')).toHaveProperty(
    'textContent',
    'p { color: teal; }',
  );
  document.getElementById('app')?.setAttribute('data-bootstrap', '');
});

test('lets a deployment helper replace a built-in one of the same name', async () => {
  registry.set('chart.handlebars.helpers', {
    formatNumber: (value: number) => `${value} units`,
  });
  renderChart({ handlebarsTemplate: '{{formatNumber 1234}}' });

  expect(await screen.findByText('1234 units')).toBeInTheDocument();
});

test('leaves the shared Handlebars environment as it was', async () => {
  const builtIn = HandlebarsRuntime.helpers.formatNumber;
  registry.set('chart.handlebars.helpers', {
    formatNumber: () => 'replaced',
    shout: () => 'added',
  });
  const first = renderChart({ handlebarsTemplate: '{{formatNumber 1234}}' });
  expect(await screen.findByText('replaced')).toBeInTheDocument();
  first.unmount();

  expect(HandlebarsRuntime.helpers.formatNumber).toBe(builtIn);
  expect(HandlebarsRuntime.helpers.shout).toBeUndefined();

  // Without the registration the built-in helper answers again.
  registry.set('chart.handlebars.helpers', undefined);
  renderChart({ handlebarsTemplate: '{{formatNumber 1234 "en-US"}}' });
  expect(await screen.findByText('1,234')).toBeInTheDocument();
});

test('reports a helper that nobody registered', async () => {
  renderChart({ handlebarsTemplate: '{{shout "a"}}' });

  expect(
    await screen.findByText('Missing helper: "shout"'),
  ).toBeInTheDocument();
});

test("shows a deployment helper's own error", async () => {
  registry.set('chart.handlebars.helpers', {
    shout: () => {
      throw new Error('shout needs a text');
    },
  });
  renderChart({ handlebarsTemplate: '{{shout}}' });

  expect(await screen.findByText('shout needs a text')).toBeInTheDocument();
});

test('escapes what a helper returns', async () => {
  registry.set('chart.handlebars.helpers', {
    tag: () => '<b data-test="from-helper">bold</b>',
  });
  const { container } = renderChart({ handlebarsTemplate: '<p>{{tag}}</p>' });

  expect(
    await screen.findByText('<b data-test="from-helper">bold</b>'),
  ).toBeInTheDocument();
  expect(
    container.querySelector('[data-test="from-helper"]'),
  ).not.toBeInTheDocument();
});

test('inserts a SafeString from a helper as is, and still sanitizes it', async () => {
  document.getElementById('app')?.setAttribute(
    'data-bootstrap',
    JSON.stringify({
      common: {
        conf: { HTML_SANITIZATION_SCHEMA_EXTENSIONS: { tagNames: ['style'] } },
      },
    }),
  );
  registry.set('chart.handlebars.helpers', {
    tag: () =>
      new HandlebarsRuntime.SafeString(
        '<b data-test="from-helper" onclick="alert(1)">bold</b><script>alert(1)</script>',
      ),
    quoted: () => new HandlebarsRuntime.SafeString('"a" > "b"'),
  });
  const { container } = renderChart({
    handlebarsTemplate: '<p>{{tag}}</p>',
    styleTemplate: 'p::after { content: {{quoted}}; }',
  });

  // Not escaped: the markup arrives as an element, not as text.
  expect(await screen.findByText('bold')).toBeInTheDocument();
  const bold = container.querySelector('b');
  expect(bold).toBeInTheDocument();
  // Sanitized all the same.
  expect(bold).not.toHaveAttribute('onclick');
  expect(container.querySelector('script')).not.toBeInTheDocument();
  expect(container).not.toHaveTextContent('alert(1)');
  // A plain string would have reached the CSS as &quot;a&quot; &gt; ...
  expect(container.querySelector('style')).toHaveProperty(
    'textContent',
    'p::after { content: "a" > "b"; }',
  );
  document.getElementById('app')?.setAttribute('data-bootstrap', '');
});

test('prefers a helper to a column of the same name', async () => {
  registry.set('chart.handlebars.helpers', { brand: () => 'from helper' });
  const { container } = renderChart(
    {
      handlebarsTemplate: '{{#each data}}[{{brand}}|{{this.brand}}]{{/each}}',
    },
    [{ brand: 'from column' }],
  );

  expect(
    await screen.findByText('[from helper|from column]'),
  ).toBeInTheDocument();
  expect(container).toHaveTextContent('[from helper|from column]');
});

test('shows what a helper throws when it is not an Error', async () => {
  registry.set('chart.handlebars.helpers', {
    shout: () => {
      throw 'oops';
    },
  });
  renderChart({ handlebarsTemplate: '{{shout}}' });

  expect(await screen.findByText('oops')).toBeInTheDocument();
  expect(screen.queryByText('Loading...')).not.toBeInTheDocument();
});

test('skips entries that are not functions', () => {
  const shout = () => 'x';
  registry.set('chart.handlebars.helpers', {
    shout,
    broken: 'not a function',
  } as never);

  expect(getDeploymentHelpers()).toEqual({ shout });
});

test('has no helpers when nothing or something else is registered', () => {
  expect(getDeploymentHelpers()).toEqual({});

  registry.set('chart.handlebars.helpers', 'shout' as never);
  expect(getDeploymentHelpers()).toEqual({});
});

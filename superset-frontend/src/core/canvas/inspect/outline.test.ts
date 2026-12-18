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
import { outline } from './outline';

const mount = (html: string): HTMLElement => {
  const root = document.createElement('div');
  root.innerHTML = html;
  document.body.appendChild(root);
  return root;
};

const noRefs = () => '';

let refs: Map<Element, string>;
const numbered = (element: Element) => {
  if (!refs.has(element)) refs.set(element, `e${refs.size + 1}`);
  return refs.get(element)!;
};

beforeEach(() => {
  refs = new Map();
});

afterEach(() => {
  document.body.innerHTML = '';
});

test('a form reads as roles, names, values and states', () => {
  const root = mount(`
    <h3>Filters</h3>
    <label for="region">Region</label>
    <input id="region" value="EMEA" />
    <label>Country
      <select><option>France</option><option selected>Spain</option></select>
    </label>
    <label><input type="checkbox" checked /> Show totals</label>
    <button type="button" aria-pressed="true">Apply</button>
    <a href="/canvas/sales/">Open</a>
  `);

  expect(outline(root, numbered)).toBe(
    [
      '- heading "Filters" [level=3]',
      '- text: Region',
      '- textbox "Region" [ref=e1]: EMEA',
      '- text: Country',
      '- combobox "Country" [ref=e2]:',
      '  - option "France" [ref=e3]',
      '  - option "Spain" [selected] [ref=e4]',
      '- checkbox "Show totals" [checked] [ref=e5]',
      '- text: Show totals',
      '- button "Apply" [pressed] [ref=e6]',
      '- link "Open" [ref=e7]:',
      '  - /url: /canvas/sales/',
    ].join('\n'),
  );
});

test('a table reads row by row, with its caption as its name', () => {
  const root = mount(`
    <table>
      <caption>Sales</caption>
      <thead><tr><th>Region</th><th>Revenue</th></tr></thead>
      <tbody><tr><td>EMEA</td><td>1,200</td></tr></tbody>
    </table>
  `);

  expect(outline(root, noRefs)).toBe(
    [
      '- table "Sales":',
      '  - caption: Sales',
      '  - rowgroup:',
      '    - row "Region Revenue":',
      '      - columnheader "Region"',
      '      - columnheader "Revenue"',
      '  - rowgroup:',
      '    - row "EMEA 1,200":',
      '      - cell "EMEA"',
      '      - cell "1,200"',
    ].join('\n'),
  );
});

test('content hidden from assistive technology stays out', () => {
  const root = mount(`
    <p>Shown</p>
    <p aria-hidden="true">Decoration</p>
    <p style="display: none">Collapsed</p>
    <p hidden>Hidden</p>
    <p style="visibility: hidden">Invisible</p>
    <script>ignored()</script>
  `);

  expect(outline(root, noRefs)).toBe('- paragraph: Shown');
});

test('pictures read by their names; a bare canvas has none', () => {
  const root = mount(`
    <img alt="Company logo" src="logo.png" />
    <img alt="" src="spacer.png" />
    <svg><title>Revenue trend</title><path d="M0 0" /></svg>
    <div role="img" aria-label="Bar chart of revenue by region"><canvas></canvas></div>
    <canvas></canvas>
  `);

  expect(outline(root, noRefs)).toBe(
    [
      '- img "Company logo"',
      '- img "Revenue trend"',
      '- img "Bar chart of revenue by region"',
    ].join('\n'),
  );
});

test('a password field never shows what was typed', () => {
  const root = mount(
    `<input type="password" aria-label="Secret" value="hunter2" />`,
  );

  expect(outline(root, noRefs)).toBe('- textbox "Secret"');
});

test('states follow ARIA: disabled, expanded, invalid, checked=mixed', () => {
  const root = mount(`
    <button disabled>Save</button>
    <div role="combobox" aria-label="Region" aria-expanded="true" tabindex="0"></div>
    <input aria-label="Email" aria-invalid="true" value="not-an-email" />
    <div role="checkbox" aria-checked="mixed" aria-label="All"></div>
  `);

  expect(outline(root, numbered)).toBe(
    [
      '- button "Save" [disabled] [ref=e1]',
      '- combobox "Region" [expanded] [ref=e2]',
      '- textbox "Email" [invalid] [ref=e3]: not-an-email',
      '- checkbox "All" [checked=mixed] [ref=e4]',
    ].join('\n'),
  );
});

test('strings that YAML would misread are quoted', () => {
  const root = mount(`
    <p>1200</p>
    <p>Total: 42</p>
    <p>- leading dash</p>
    <button>yes</button>
  `);

  expect(outline(root, noRefs)).toBe(
    [
      '- paragraph: "1200"',
      '- paragraph: "Total: 42"',
      '- paragraph: "- leading dash"',
      '- button "yes"',
    ].join('\n'),
  );
});

test('a labelled group and the elements it owns elsewhere read together', () => {
  const root = mount(`
    <span id="caption">Pick a year</span>
    <div role="radiogroup" aria-labelledby="caption" aria-owns="later">
      <div role="radio" aria-checked="true" tabindex="0">2024</div>
    </div>
  `);
  const later = document.createElement('div');
  later.id = 'later';
  later.setAttribute('role', 'radio');
  later.setAttribute('aria-checked', 'false');
  later.textContent = '2025';
  document.body.appendChild(later);

  expect(outline(root, noRefs)).toBe(
    [
      '- text: Pick a year',
      '- radiogroup "Pick a year":',
      '  - radio "2024" [checked]',
      '  - radio "2025"',
    ].join('\n'),
  );
});

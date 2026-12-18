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
import { useState } from 'react';
import domToImage from 'dom-to-image-more';
import { render } from 'spec/helpers/testing-library';
import { Select } from '@superset-ui/core/components';
import { act, inspect, placementElement } from '.';

jest.mock('dom-to-image-more', () => ({
  __esModule: true,
  default: {
    toPng: jest.fn(() => Promise.resolve('data:image/png;base64,cGljdHVyZQ==')),
    toJpeg: jest.fn(),
  },
}));

// Read at once: these widgets have nothing to wait for.
const NO_WAIT = { timeout: 0 };

/** The ref the outline gives the line starting with `line`. */
const refIn = (outline: string | undefined, line: string): string => {
  const found = outline
    ?.split('\n')
    .find(text => text.trimStart().startsWith(`- ${line}`));
  const ref = found && /\[ref=(e\d+)\]/.exec(found)?.[1];
  if (!ref) throw new Error(`No ref for ${line} in:\n${outline}`);
  return ref;
};

// The kit drives the page as a person does, outside React's test `act`.
const reactTest = globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean };
let actEnvironment: boolean | undefined;

beforeAll(() => {
  actEnvironment = reactTest.IS_REACT_ACT_ENVIRONMENT;
  reactTest.IS_REACT_ACT_ENVIRONMENT = false;
});

afterAll(() => {
  reactTest.IS_REACT_ACT_ENVIRONMENT = actEnvironment;
});

afterEach(() => {
  jest.clearAllMocks();
});

test('typing into a React-controlled field reaches its state', async () => {
  function Search() {
    const [query, setQuery] = useState('');
    return (
      <>
        <input
          aria-label="Search"
          value={query}
          onChange={event => setQuery(event.target.value)}
        />
        <output>{query || 'nothing yet'}</output>
      </>
    );
  }
  const { container } = render(<Search />);

  const before = await inspect(container, NO_WAIT);
  expect(before.outline).toContain('- status: nothing yet');

  const after = await act(
    refIn(before.outline, 'textbox "Search"'),
    { type: 'type', text: 'EMEA' },
    NO_WAIT,
  );

  expect(after.outline).toMatch(/- textbox "Search" \[ref=e\d+\]: EMEA/);
  expect(after.outline).toContain('- status: EMEA');
});

test('a click reaches a React handler, and the new outline shows it', async () => {
  function Counter() {
    const [count, setCount] = useState(0);
    return (
      <button type="button" onClick={() => setCount(count + 1)}>
        Clicked {count} times
      </button>
    );
  }
  const { container } = render(<Counter />);
  const { outline } = await inspect(container, NO_WAIT);

  const after = await act(
    refIn(outline, 'button "Clicked 0 times"'),
    { type: 'click' },
    NO_WAIT,
  );

  expect(after.outline).toMatch(/- button "Clicked 1 times" \[ref=e\d+\]/);
});

test('a React-controlled select takes a pick by label or value', async () => {
  const picked = jest.fn();
  function Region() {
    const [region, setRegion] = useState('emea');
    return (
      <label>
        Region
        <select
          value={region}
          onChange={event => {
            setRegion(event.target.value);
            picked(event.target.value);
          }}
        >
          <option value="emea">Europe</option>
          <option value="apac">Asia Pacific</option>
        </select>
      </label>
    );
  }
  const { container } = render(<Region />);
  const { outline } = await inspect(container, NO_WAIT);

  const after = await act(
    refIn(outline, 'combobox "Region"'),
    { type: 'select', values: ['Asia Pacific'] },
    NO_WAIT,
  );

  expect(picked).toHaveBeenCalledWith('apac');
  expect(after.outline).toMatch(/option "Asia Pacific" \[selected\]/);
});

test("Superset's Select takes a pick by keyboard, as the ARIA pattern has it", async () => {
  const onChange = jest.fn();
  const { container } = render(
    <Select
      ariaLabel="Country"
      options={[
        { label: 'France', value: 'fr' },
        { label: 'Spain', value: 'es' },
        { label: 'Italy', value: 'it' },
      ]}
      onChange={onChange}
    />,
  );
  const { outline } = await inspect(container, NO_WAIT);

  await act(
    refIn(outline, 'combobox "Country"'),
    { type: 'select', values: ['Italy'] },
    NO_WAIT,
  );

  expect(onChange).toHaveBeenCalledWith(
    'it',
    expect.objectContaining({ label: 'Italy' }),
  );
});

test('a choice in a radio group is picked by clicking it', async () => {
  function Period() {
    const [period, setPeriod] = useState('Month');
    return (
      <div role="radiogroup" aria-label="Period">
        {['Week', 'Month', 'Year'].map(option => (
          <div
            key={option}
            // A custom radio on purpose: the kit reads roles, not tags.
            // eslint-disable-next-line jsx-a11y/prefer-tag-over-role
            role="radio"
            aria-checked={period === option}
            tabIndex={0}
            onClick={() => setPeriod(option)}
            onKeyDown={() => {}}
          >
            {option}
          </div>
        ))}
      </div>
    );
  }
  const { container } = render(<Period />);
  const { outline } = await inspect(container, NO_WAIT);

  const after = await act(
    refIn(outline, 'radiogroup "Period"'),
    { type: 'select', values: ['year'] },
    NO_WAIT,
  );

  expect(outline).toContain('- radio "Month" [checked]');
  expect(after.outline).toMatch(/- radio "Year" \[checked\]/);
});

test('acting on a ref that left the page, or a disabled element, is refused', async () => {
  const { container, rerender } = render(<button type="button">Save</button>);
  const { outline } = await inspect(container, NO_WAIT);
  const ref = refIn(outline, 'button "Save"');

  rerender(
    <button type="button" disabled>
      Save
    </button>,
  );
  await expect(act(ref, { type: 'click' }, NO_WAIT)).rejects.toThrow(
    'The button "Save" is disabled.',
  );

  rerender(<p>Gone</p>);
  await expect(act(ref, { type: 'click' }, NO_WAIT)).rejects.toThrow(
    `Nothing on the page has the ref ${ref} any more`,
  );
});

test('a widget is read once it stops loading', async () => {
  const { container } = render(<div aria-busy="true">Loading</div>);
  const box = container.firstElementChild!;
  setTimeout(() => {
    box.removeAttribute('aria-busy');
    box.textContent = 'Revenue: 1,200';
  }, 50);

  const { outline } = await inspect(container, { timeout: 2000 });

  expect(outline).toBe('- text: "Revenue: 1,200"');
});

test('a widget still loading when the wait runs out says so', async () => {
  const { container } = render(<div aria-busy="true">Loading</div>);

  const { checks } = await inspect(container, { timeout: 150 });

  expect(checks?.[0]).toEqual({
    kind: 'busy',
    message:
      'Still loading: part of the widget is marked busy. Inspect it again shortly.',
  });
});

test('a picture is taken only when asked for, through Download as image', async () => {
  const { container } = render(
    <div style={{ backgroundColor: 'rgb(20, 20, 20)' }}>
      <p>Revenue</p>
    </div>,
  );
  const widget = container.firstElementChild!;

  const textOnly = await inspect(widget, NO_WAIT);
  expect(textOnly.picture).toBeUndefined();
  expect(domToImage.toPng).not.toHaveBeenCalled();

  const { picture, outline } = await inspect(widget, {
    ...NO_WAIT,
    layers: ['picture'],
  });

  expect(picture).toBe('data:image/png;base64,cGljdHVyZQ==');
  expect(outline).toBeUndefined();
  expect(domToImage.toPng).toHaveBeenCalledWith(
    expect.any(HTMLElement),
    expect.objectContaining({ bgcolor: 'rgb(20, 20, 20)' }),
  );
});

test("a placement's element is its content, without the canvas's handles", () => {
  const { container } = render(
    <div data-node-id="revenue">
      <div className="canvas-interactive">
        <div className="canvas-content">
          <p>Revenue</p>
        </div>
        <button type="button">Move widget</button>
      </div>
    </div>,
  );

  expect(placementElement('revenue', container)).toBe(
    container.querySelector('.canvas-content'),
  );
  expect(placementElement('missing', container)).toBeUndefined();
});

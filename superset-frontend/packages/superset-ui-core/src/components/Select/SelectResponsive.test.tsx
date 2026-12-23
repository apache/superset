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
import { render, screen } from '@superset-ui/core/spec';
import { Select } from '.';

// Lives in its own file: rc-resize-observer creates one module-level
// ResizeObserver on first use, so the fake must be installed before any
// other Select in the module registry has rendered.
const widthOf = (el: HTMLElement) => {
  const classes = el.classList;
  if (classes.contains('ant-select-content-item-rest')) return 40;
  if (classes.contains('ant-select-content-item-suffix')) return 10;
  if (classes.contains('ant-select-content-item')) return 50;
  if (classes.contains('ant-select-content')) return 200;
  return 0;
};

class ImmediateResizeObserver {
  constructor(private callback: ResizeObserverCallback) {}

  observe(target: Element) {
    setTimeout(() =>
      this.callback(
        [{ target } as ResizeObserverEntry],
        this as unknown as ResizeObserver,
      ),
    );
  }

  unobserve() {}

  disconnect() {}
}

const OriginalResizeObserver = window.ResizeObserver;

beforeAll(() => {
  window.ResizeObserver =
    ImmediateResizeObserver as unknown as typeof ResizeObserver;
});

afterAll(() => {
  window.ResizeObserver = OriginalResizeObserver;
});

beforeEach(() => {
  jest
    .spyOn(HTMLElement.prototype, 'getBoundingClientRect')
    .mockImplementation(function getRect(this: HTMLElement) {
      return { width: widthOf(this), height: 20 } as DOMRect;
    });
  jest
    .spyOn(HTMLElement.prototype, 'offsetWidth', 'get')
    .mockImplementation(function getOffsetWidth(this: HTMLElement) {
      return widthOf(this);
    });
  jest
    .spyOn(HTMLElement.prototype, 'clientWidth', 'get')
    .mockImplementation(function getClientWidth(this: HTMLElement) {
      return widthOf(this);
    });
});

afterEach(() => {
  jest.restoreAllMocks();
});

test('counts the hidden tags in the overflow tag with responsive maxTagCount', async () => {
  const options = [1, 2, 3, 4, 5].map(value => ({
    label: `Tag ${value}`,
    value,
  }));
  render(
    <Select
      ariaLabel="responsive"
      mode="multiple"
      options={options}
      value={[1, 2, 3, 4, 5]}
      maxTagCount="responsive"
    />,
  );
  // 200px fits three 50px tags plus the 40px overflow tag; two are hidden.
  expect(await screen.findByText('+ 2 ...')).toBeVisible();
  expect(screen.getByText('Tag 3')).toBeVisible();
  expect(screen.getByText('Tag 4')).not.toBeVisible();
});

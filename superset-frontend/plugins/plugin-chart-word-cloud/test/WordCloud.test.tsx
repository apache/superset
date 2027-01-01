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
import WordCloud from '../src/chart/WordCloud';
import type { PlainObject } from '../src/chart/WordCloud';

// Shared state for the d3-cloud mock; `mock` prefix allows use inside
// the hoisted jest.mock factory
const mockCloudState = {
  // One entry per layout pass (each pass clears the layout first)
  sizes: [] as Array<[number, number]>,
  // When true, the first layout pass places only one word, forcing the
  // component to retry at a larger scale factor
  dropFirstLayout: false,
};

jest.mock('d3-cloud', () => {
  type MockSprite = {
    text: string;
    datum: PlainObject;
    font: string;
    weight: string | number;
  };
  return class MockCloudLayout {
    private layoutSize: [number, number] = [0, 0];

    private placedCount = 0;

    overflow() {
      return this;
    }

    size(s: [number, number]) {
      this.layoutSize = s;
      return this;
    }

    clear() {
      mockCloudState.sizes.push(this.layoutSize);
      this.placedCount = 0;
      return this;
    }

    getSprite(
      text: string,
      options: Omit<MockSprite, 'text'>,
    ): MockSprite | null {
      return { text, ...options };
    }

    place(sprite: MockSprite) {
      const isFirstPass = mockCloudState.sizes.length === 1;
      if (
        mockCloudState.dropFirstLayout &&
        isFirstPass &&
        this.placedCount > 0
      ) {
        return null;
      }
      const i = this.placedCount;
      this.placedCount += 1;
      return {
        ...sprite,
        size: 20,
        x: i * 10,
        y: i * 10,
        rotate: 0,
      };
    }
  };
});

beforeEach(() => {
  mockCloudState.sizes = [];
  mockCloudState.dropFirstLayout = false;
});

const defaultProps = {
  data: [{ text: 'alpha' }, { text: 'beta' }, { text: 'gamma' }],
  encoding: { text: { field: 'text' } },
  width: 200,
  height: 100,
  sliceId: 1,
  colorScheme: 'supersetColors',
};

test('renders a text element for each word', () => {
  render(<WordCloud {...defaultProps} />);

  expect(screen.getByText('alpha')).toBeInTheDocument();
  expect(screen.getByText('beta')).toBeInTheDocument();
  expect(screen.getByText('gamma')).toBeInTheDocument();
});

test('uses a 1x viewBox when the first layout fits all top words', () => {
  const { container } = render(<WordCloud {...defaultProps} />);

  expect(mockCloudState.sizes).toEqual([[200, 100]]);
  expect(container.querySelector('svg')).toHaveAttribute(
    'viewBox',
    '-100 -50 200 100',
  );
});

test('retries at a larger scale factor and matches the viewBox to it', () => {
  mockCloudState.dropFirstLayout = true;

  const { container } = render(<WordCloud {...defaultProps} />);

  // First run at 1x drops words, so the layout escalates to 1.5x
  expect(mockCloudState.sizes).toEqual([
    [200, 100],
    [300, 150],
  ]);
  expect(container.querySelector('svg')).toHaveAttribute(
    'viewBox',
    '-150 -75 300 150',
  );
});

test('recomputes the layout when data changes', () => {
  const { rerender } = render(<WordCloud {...defaultProps} />);
  expect(mockCloudState.sizes).toHaveLength(1);

  rerender(<WordCloud {...defaultProps} data={[{ text: 'delta' }]} />);

  expect(mockCloudState.sizes).toHaveLength(2);
  expect(screen.getByText('delta')).toBeInTheDocument();
  expect(screen.queryByText('alpha')).not.toBeInTheDocument();
});

test('does not recompute the layout for an unchanged rerender', () => {
  const { rerender } = render(<WordCloud {...defaultProps} />);
  expect(mockCloudState.sizes).toHaveLength(1);

  rerender(<WordCloud {...defaultProps} />);

  expect(mockCloudState.sizes).toHaveLength(1);
});

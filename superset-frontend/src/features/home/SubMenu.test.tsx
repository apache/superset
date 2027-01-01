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
import { BrowserRouter } from 'react-router-dom';
import { Button, Dropdown } from '@superset-ui/core/components';
import {
  fireEvent,
  render,
  screen,
  userEvent,
  waitFor,
  within,
} from 'spec/helpers/testing-library';
import SubMenu, { ButtonProps } from './SubMenu';

const mockedProps = {
  name: 'Title',
  tabs: [
    {
      name: 'Page1',
      label: 'Page1',
      url: '/page1',
      usesRouter: true,
    },
    {
      name: 'Page2',
      label: 'Page2',
      url: '/page2',
      usesRouter: true,
    },
    {
      name: 'Page3',
      label: 'Page3',
      url: '/page3',
      usesRouter: false,
    },
  ],
  dropDownLinks: [
    {
      label: 'test an upload',
      childs: [
        {
          label: 'Upload Test',
          name: 'Upload Test',
          url: '/test/form',
          perm: true,
        },
      ],
    },
  ],
};

const setup = (overrides: Record<string, any> = {}) => {
  const props = {
    ...mockedProps,
    ...overrides,
  };
  return render(
    <BrowserRouter>
      <SubMenu {...props} />
    </BrowserRouter>,
  );
};

test('should render', async () => {
  const { container } = setup();
  expect(await screen.findByText(/title/i)).toBeInTheDocument();
  expect(container).toBeInTheDocument();
});

test('should render the navigation', async () => {
  setup();
  expect(await screen.findByRole('navigation')).toBeInTheDocument();
});

test('should render the brand', async () => {
  setup();
  expect(await screen.findByText('Title')).toBeInTheDocument();
});

test('should render the right number of tabs', async () => {
  setup();
  expect(await screen.findAllByRole('tab')).toHaveLength(3);
});

test('should render all the tabs links', async () => {
  const { tabs } = mockedProps;
  setup();
  expect(await screen.findAllByRole('tab')).toHaveLength(3);
  tabs.forEach(tab => {
    const tabItem = screen.getByText(tab.label);
    expect(tabItem).toHaveAttribute('href', tab.url);
  });
});

test('should render plain links for router tabs when there is no router', async () => {
  const { tabs } = mockedProps;
  render(<SubMenu {...mockedProps} />);
  expect(await screen.findAllByRole('tab')).toHaveLength(3);
  tabs.forEach(tab => {
    const tabItem = screen.getByText(tab.label);
    expect(tabItem).toHaveAttribute('href', tab.url);
  });
});

test('should render dropdownlinks', async () => {
  setup();
  await userEvent.hover(screen.getByText('test an upload'));
  const label = await screen.findByText('test an upload');
  expect(label).toBeInTheDocument();
});

test('should render the buttons', async () => {
  const mockFunc = jest.fn();
  const buttons = [
    {
      name: 'test_button',
      onClick: mockFunc,
      buttonStyle: 'primary' as ButtonProps['buttonStyle'],
    },
    {
      name: 'danger_button',
      onClick: mockFunc,
      buttonStyle: 'danger' as ButtonProps['buttonStyle'],
    },
  ];
  setup({ buttons });
  const testButton = screen.getByText(buttons[0].name);
  expect(await screen.findAllByRole('button')).toHaveLength(2);
  await userEvent.click(testButton);
  expect(mockFunc).toHaveBeenCalled();
});

// Mobile support tests
test('should render leftIcon when provided', async () => {
  setup({
    leftIcon: (
      <button type="button" data-test="left-icon-button">
        Search
      </button>
    ),
  });
  expect(await screen.findByTestId('left-icon-button')).toBeInTheDocument();
});

test('should render rightIcon when provided', async () => {
  setup({
    rightIcon: (
      <button type="button" data-test="right-icon-button">
        Menu
      </button>
    ),
  });
  expect(await screen.findByTestId('right-icon-button')).toBeInTheDocument();
});

test('should render both leftIcon and rightIcon together', async () => {
  setup({
    leftIcon: <span data-test="mobile-left">Left</span>,
    rightIcon: <span data-test="mobile-right">Right</span>,
  });
  expect(await screen.findByTestId('mobile-left')).toBeInTheDocument();
  expect(await screen.findByTestId('mobile-right')).toBeInTheDocument();
});

// Button spaces neighbouring buttons with the emotion rule
// `& + .superset-button:not(.ant-btn-compact-item) { margin-left }`, which
// applies only when the next button is the immediately following DOM sibling
// of the previous one. Jest does not process the emotion `css` prop, so the
// rendered gap itself cannot be measured here; these tests assert the DOM
// condition under which that rule applies, not the resulting pixel gap.
const BUTTON_SIBLING_SELECTOR = '.superset-button:not(.ant-btn-compact-item)';

const expectButtonSiblingRuleApplies = (
  previous: HTMLElement,
  next: HTMLElement,
) => {
  expect(previous).toHaveClass('superset-button');
  expect(next.previousElementSibling).toBe(previous);
  expect(next.matches(BUTTON_SIBLING_SELECTOR)).toBe(true);
};

const bulkSelectButton: ButtonProps = {
  name: 'Bulk select',
  buttonStyle: 'secondary',
  onClick: jest.fn(),
};

const newDropdownButton: ButtonProps = {
  name: 'New',
  buttonStyle: 'primary',
  component: (
    <Dropdown
      menu={{ items: [{ key: 'dataset', label: 'Dataset' }] }}
      trigger={['click']}
    >
      <Button data-test="btn-create-new" buttonStyle="primary">
        New
      </Button>
    </Dropdown>
  ),
};

test('plain header buttons are adjacent siblings so Button spacing applies', async () => {
  setup({
    buttons: [
      bulkSelectButton,
      { name: 'New', buttonStyle: 'primary', onClick: jest.fn() },
    ],
  });
  const previous = await screen.findByRole('button', { name: 'Bulk select' });
  const next = screen.getByRole('button', { name: 'New' });
  expectButtonSiblingRuleApplies(previous, next);
});

test('component button stays an adjacent sibling so Button spacing applies', async () => {
  setup({ buttons: [bulkSelectButton, newDropdownButton] });
  const previous = await screen.findByRole('button', { name: 'Bulk select' });
  const trigger = screen.getByTestId('btn-create-new');
  expectButtonSiblingRuleApplies(previous, trigger);
});

test('component button stays an adjacent sibling in the collapsed layout', async () => {
  const originalWidth = window.innerWidth;
  window.innerWidth = 700;
  try {
    const { container } = setup({
      buttons: [
        { name: 'Import', buttonStyle: 'link', onClick: jest.fn() },
        bulkSelectButton,
        newDropdownButton,
      ],
    });
    const previous = await screen.findByRole('button', {
      name: 'Bulk select',
    });
    expect(container.querySelector('.nav-right-collapse')).toBeInTheDocument();
    const trigger = screen.getByTestId('btn-create-new');
    expectButtonSiblingRuleApplies(previous, trigger);
  } finally {
    window.innerWidth = originalWidth;
  }
});

test('dropdown children that share a label keep distinct keys and stay keyboard reachable', async () => {
  setup({
    dropDownLinks: [
      {
        label: 'Upload file to database',
        childs: [
          {
            label: 'Upload Shared',
            name: 'upload:acme.one',
            url: '#',
            perm: true,
          },
          {
            label: 'Upload Shared',
            name: 'upload:acme.two',
            url: '#',
            perm: true,
          },
        ],
      },
    ],
  });
  await userEvent.click(screen.getByText('Upload file to database'));
  const items = await screen.findAllByRole('menuitem', {
    name: 'Upload Shared',
  });
  expect(items).toHaveLength(2);
  const menuIds = items.map(item => item.getAttribute('data-menu-id'));
  expect(new Set(menuIds).size).toBe(2);

  // rc-menu only walks to items it considers visible, which it checks
  // through offsetParent; jsdom has no layout and leaves that null.
  const offsetParent = jest
    .spyOn(HTMLElement.prototype, 'offsetParent', 'get')
    .mockImplementation(function getOffsetParent(this: HTMLElement) {
      return this.parentElement;
    });
  // rc-menu reads `which`, which userEvent.keyboard leaves at 0.
  const pressArrowDown = () =>
    fireEvent.keyDown(document.activeElement as Element, {
      key: 'ArrowDown',
      keyCode: 40,
      which: 40,
    });
  try {
    // The first ArrowDown enters the popup, the second moves to the sibling
    // that shares the first item's label.
    pressArrowDown();
    await waitFor(() =>
      expect(within(items[0]).getByRole('link')).toHaveFocus(),
    );
    pressArrowDown();
    await waitFor(() =>
      expect(within(items[1]).getByRole('link')).toHaveFocus(),
    );
  } finally {
    offsetParent.mockRestore();
  }
});

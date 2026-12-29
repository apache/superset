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
import { render, screen, userEvent } from 'spec/helpers/testing-library';
import type { WidgetEditModalProps } from './WidgetEditModal';
import WidgetEditModal from './WidgetEditModal';

const renderModal = (
  props: Partial<Parameters<typeof WidgetEditModal>[0]> = {},
) => {
  const onSave = jest.fn();
  render(
    <WidgetEditModal
      title="Revenue"
      widgetType="metric-tile"
      props={{ dataBinding: { datasetId: 1 }, numberFormat: '.2s' }}
      saving={false}
      onHide={jest.fn()}
      onSave={onSave}
      {...props}
    />,
    {
      useRedux: true,
      initialState: { common: { currencies: ['USD', 'EUR'] } },
    },
  );
  return onSave;
};

test('a renamed widget saves only its new name', async () => {
  const onSave = renderModal();

  const title = screen.getByRole('textbox', { name: 'Title' });
  await userEvent.clear(title);
  await userEvent.type(title, 'Net revenue');
  await userEvent.click(screen.getByRole('button', { name: 'Apply' }));

  expect(onSave).toHaveBeenCalledWith({ name: 'Net revenue' });
});

test('a cleared number format is dropped from the props, which keep the rest', async () => {
  const onSave = renderModal();

  await userEvent.click(
    screen
      .getByTestId('canvas-widget-edit-number-format')
      .querySelector('.ant-select-clear') as Element,
  );
  await userEvent.click(screen.getByRole('button', { name: 'Apply' }));

  expect(onSave).toHaveBeenCalledWith({
    props: { dataBinding: { datasetId: 1 } },
  });
});

test('nothing changed saves nothing', async () => {
  const onSave = renderModal();

  await userEvent.click(screen.getByRole('button', { name: 'Apply' }));

  expect(onSave).toHaveBeenCalledWith({});
});

test('a widget type without number formats offers only its title', () => {
  renderModal({ widgetType: 'echarts', props: {} });

  expect(screen.getByRole('textbox', { name: 'Title' })).toBeInTheDocument();
  expect(screen.queryByTestId('canvas-widget-edit-number-format')).toBeNull();
});

test('an empty title cannot be applied', async () => {
  renderModal();

  await userEvent.clear(screen.getByRole('textbox', { name: 'Title' }));

  expect(screen.getByRole('button', { name: 'Apply' })).toBeDisabled();
});

test('a currency is saved with its position', async () => {
  const onSave = renderModal();

  await userEvent.click(
    screen.getByRole('combobox', { name: 'Currency symbol' }),
  );
  await userEvent.click(await screen.findByText('€ (EUR)'));
  await userEvent.click(
    screen.getByRole('combobox', { name: 'Currency prefix or suffix' }),
  );
  await userEvent.click(await screen.findByText('Suffix'));
  await userEvent.click(screen.getByRole('button', { name: 'Apply' }));

  expect(onSave).toHaveBeenCalledWith({
    props: {
      dataBinding: { datasetId: 1 },
      numberFormat: '.2s',
      currencyFormat: { symbol: 'EUR', symbolPosition: 'suffix' },
    },
  });
});

test('a change to the widget while the editor is open is not overwritten', async () => {
  const base: WidgetEditModalProps = {
    title: 'Sales',
    widgetType: 'metric-tile',
    props: { numberFormat: ',.2f' },
    saving: false,
    onHide: jest.fn(),
    onSave: jest.fn(),
  };
  const { rerender } = render(<WidgetEditModal {...base} />, {
    useRedux: true,
    initialState: { common: { currencies: ['USD', 'EUR'] } },
  });

  rerender(
    <WidgetEditModal
      {...base}
      title="Revenue"
      props={{ numberFormat: ',.1f' }}
    />,
  );

  expect(
    screen.getByText(/This widget was changed while the editor was open/),
  ).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Apply' })).toBeDisabled();
});

test('a refresh that leaves the widget as it was keeps the editor open to save', async () => {
  const onSave = jest.fn();
  const base: WidgetEditModalProps = {
    title: 'Sales',
    widgetType: 'metric-tile',
    props: { numberFormat: ',.2f' },
    saving: false,
    onHide: jest.fn(),
    onSave,
  };
  const { rerender } = render(<WidgetEditModal {...base} />, {
    useRedux: true,
    initialState: { common: { currencies: ['USD', 'EUR'] } },
  });
  rerender(<WidgetEditModal {...base} props={{ numberFormat: ',.2f' }} />);

  await userEvent.click(screen.getByRole('button', { name: 'Apply' }));

  expect(onSave).toHaveBeenCalledWith({});
});

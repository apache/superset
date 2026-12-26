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
import { render, screen, userEvent } from '@apache-superset/core/testing';
import { SetupDialog } from './SetupDialog';
import type { ChatAssistantConfig, SetupState } from './session';

const CONFIG: ChatAssistantConfig = {
  provider: 'webllm',
  webllm_model: 'Qwen3-4B-q4f16_1-MLC',
  endpoint_url: 'http://admin-llm/v1',
  endpoint_model: 'admin-model',
  mcp_url: '/mcp',
};

const setupState = (patch: Partial<SetupState> = {}): SetupState => ({
  config: CONFIG,
  initial: { provider: 'webllm', model: 'Qwen3-4B-q4f16_1-MLC' },
  webGpu: true,
  cancellable: false,
  ...patch,
});

const renderDialog = (patch: Partial<SetupState> = {}) => {
  const onChoose = jest.fn();
  const onCancel = jest.fn();
  render(
    <SetupDialog
      setup={setupState(patch)}
      onChoose={onChoose}
      onCancel={onCancel}
    />,
  );
  return { onChoose, onCancel };
};

test('picks an in-browser model', async () => {
  const { onChoose } = renderDialog();
  expect(screen.getByRole('dialog', { name: 'Choose a model' })).toBeVisible();
  expect(screen.getByRole('radio', { name: /In your browser/ })).toBeChecked();
  expect(
    screen.queryByRole('button', { name: 'Cancel' }),
  ).not.toBeInTheDocument();

  await userEvent.selectOptions(
    screen.getByRole('combobox', { name: /Model/ }),
    'Qwen3-8B-q4f16_1-MLC',
  );
  await userEvent.click(screen.getByRole('button', { name: 'Use this model' }));
  expect(onChoose).toHaveBeenCalledWith({
    provider: 'webllm',
    model: 'Qwen3-8B-q4f16_1-MLC',
  });
});

test('configures a model server, starting from the deployment settings', async () => {
  const { onChoose } = renderDialog();
  await userEvent.click(screen.getByRole('radio', { name: /A model server/ }));

  const baseUrl = screen.getByRole('textbox', { name: 'Base URL' });
  const model = screen.getByRole('textbox', { name: 'Model name' });
  expect(baseUrl).toHaveValue('http://admin-llm/v1');
  expect(model).toHaveValue('admin-model');

  await userEvent.clear(baseUrl);
  await userEvent.type(baseUrl, 'http://localhost:11434/v1');
  await userEvent.clear(model);
  const submit = screen.getByRole('button', { name: 'Use this model' });
  expect(submit).toBeDisabled();
  await userEvent.type(model, 'qwen3:4b');
  await userEvent.click(submit);
  expect(onChoose).toHaveBeenCalledWith({
    provider: 'endpoint',
    baseUrl: 'http://localhost:11434/v1',
    model: 'qwen3:4b',
  });
});

test('in-browser models are unavailable without WebGPU', () => {
  renderDialog({
    webGpu: false,
    initial: { provider: 'endpoint', baseUrl: '', model: '' },
  });
  expect(screen.getByRole('radio', { name: /In your browser/ })).toBeDisabled();
  expect(screen.getByText('This browser has no WebGPU.')).toBeVisible();
  expect(screen.getByRole('radio', { name: /A model server/ })).toBeChecked();
});

test('in-browser models are unavailable when the deployment does not serve them', () => {
  renderDialog({
    config: { ...CONFIG, provider: 'endpoint' },
    initial: { provider: 'webllm', model: 'Qwen3-4B-q4f16_1-MLC' },
  });
  expect(screen.getByRole('radio', { name: /In your browser/ })).toBeDisabled();
  expect(screen.getByRole('radio', { name: /A model server/ })).toBeChecked();
});

test('changing the model can be cancelled', async () => {
  const { onCancel } = renderDialog({ cancellable: true });
  await userEvent.click(screen.getByRole('button', { name: 'Cancel' }));
  expect(onCancel).toHaveBeenCalledTimes(1);
  await userEvent.keyboard('{Escape}');
  expect(onCancel).toHaveBeenCalledTimes(2);
});

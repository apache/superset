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
import { ReactNode, useEffect, useId, useRef, useState } from 'react';
import { t } from '@apache-superset/core/translation';
import { css, useTheme } from '@apache-superset/core/theme';
import { Button } from '@apache-superset/core/components';
import {
  canRunInBrowser,
  isModelChoice,
  ModelChoice,
  webLlmModelOptions,
} from './modelChoice';
import type { SetupState } from './session';

// Examples (Ollama's defaults), not prose: nothing to translate.
const EXAMPLE_ENDPOINT_URL = 'http://localhost:11434/v1';
const EXAMPLE_ENDPOINT_MODEL = 'qwen3:4b';

interface SetupDialogProps {
  setup: SetupState;
  onChoose: (choice: ModelChoice) => void;
  onCancel: () => void;
}

/**
 * Where the assistant's model runs: in this browser (WebGPU), or on an
 * OpenAI-compatible server. Shown over the chat panel on first use and from
 * "Change model".
 */
export const SetupDialog = ({
  setup,
  onChoose,
  onCancel,
}: SetupDialogProps) => {
  const theme = useTheme();
  const titleId = useId();
  const firstFieldRef = useRef<HTMLInputElement>(null);
  const { config, initial, webGpu, cancellable } = setup;
  const inBrowser = canRunInBrowser(config, webGpu);
  const models = webLlmModelOptions(config);

  const [provider, setProvider] = useState<ModelChoice['provider']>(
    initial.provider === 'webllm' && !inBrowser ? 'endpoint' : initial.provider,
  );
  const [webLlmModel, setWebLlmModel] = useState(
    initial.provider === 'webllm' ? initial.model : models[0].id,
  );
  const [baseUrl, setBaseUrl] = useState(
    initial.provider === 'endpoint'
      ? initial.baseUrl
      : (config.endpoint_url ?? ''),
  );
  const [endpointModel, setEndpointModel] = useState(
    initial.provider === 'endpoint'
      ? initial.model
      : (config.endpoint_model ?? ''),
  );

  useEffect(() => {
    firstFieldRef.current?.focus();
  }, []);

  useEffect(() => {
    if (!cancellable) return undefined;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onCancel();
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [cancellable, onCancel]);

  const choice: ModelChoice =
    provider === 'webllm'
      ? { provider, model: webLlmModel }
      : { provider, baseUrl, model: endpointModel };
  const valid = isModelChoice(choice);

  const fieldCss = css`
    font: inherit;
    color: ${theme.colorText};
    background: ${theme.colorBgContainer};
    border: 1px solid ${theme.colorBorder};
    border-radius: ${theme.borderRadius}px;
    padding: ${theme.sizeUnit}px ${theme.sizeUnit * 2}px;
    width: 100%;
  `;
  const hintCss = css`
    font-size: ${theme.fontSizeSM}px;
    color: ${theme.colorTextSecondary};
  `;
  const labelCss = css`
    display: flex;
    flex-direction: column;
    gap: ${theme.sizeUnit}px;
  `;

  const option = (
    value: ModelChoice['provider'],
    title: string,
    hint: string,
    body: ReactNode,
    disabled = false,
  ) => (
    <div
      css={css`
        border: 1px solid
          ${provider === value ? theme.colorPrimary : theme.colorBorderSecondary};
        border-radius: ${theme.borderRadiusLG}px;
        padding: ${theme.sizeUnit * 3}px;
        opacity: ${disabled ? 0.6 : 1};
      `}
    >
      <label
        aria-label={title}
        css={css`
          display: flex;
          gap: ${theme.sizeUnit * 2}px;
          align-items: baseline;
          cursor: ${disabled ? 'not-allowed' : 'pointer'};
        `}
      >
        <input
          ref={provider === value ? firstFieldRef : undefined}
          type="radio"
          name={`${titleId}-provider`}
          value={value}
          checked={provider === value}
          disabled={disabled}
          aria-describedby={`${titleId}-${value}-hint`}
          onChange={() => setProvider(value)}
        />
        <span>
          <span
            css={css`
              font-weight: ${theme.fontWeightStrong};
            `}
          >
            {title}
          </span>
          <div id={`${titleId}-${value}-hint`} css={hintCss}>
            {hint}
          </div>
        </span>
      </label>
      {provider === value && (
        <div
          css={css`
            display: flex;
            flex-direction: column;
            gap: ${theme.sizeUnit * 2}px;
            margin-top: ${theme.sizeUnit * 3}px;
          `}
        >
          {body}
        </div>
      )}
    </div>
  );

  const inBrowserHint = (() => {
    if (config.provider !== 'webllm') {
      return t('This Superset is not set up for in-browser models.');
    }
    if (!webGpu) return t('This browser has no WebGPU.');
    return t(
      'Free and private: nothing leaves your browser. The model downloads once, then loads from the browser cache.',
    );
  })();

  return (
    // Rendered in place of the transcript rather than over the page, so it
    // works in every display mode the chat panel has.
    <dialog
      open
      aria-labelledby={titleId}
      data-test="chat-assistant-setup"
      css={css`
        position: static;
        flex: 1;
        min-height: 0;
        width: auto;
        max-width: none;
        max-height: none;
        margin: 0;
        border: none;
        overflow-y: auto;
        color: inherit;
        background: transparent;
        padding: ${theme.sizeUnit * 4}px;
      `}
    >
      <form
        onSubmit={event => {
          event.preventDefault();
          if (valid) onChoose(choice);
        }}
        css={css`
          display: flex;
          flex-direction: column;
          gap: ${theme.sizeUnit * 3}px;
        `}
      >
        <div>
          <div
            id={titleId}
            css={css`
              font-weight: ${theme.fontWeightStrong};
              font-size: ${theme.fontSizeLG}px;
            `}
          >
            {t('Choose a model')}
          </div>
          <div css={hintCss}>
            {t('You can change this later from the assistant’s header.')}
          </div>
        </div>
        {option(
          'webllm',
          t('In your browser'),
          inBrowserHint,
          <label css={labelCss}>
            {t('Model')}
            <select
              value={webLlmModel}
              onChange={event => setWebLlmModel(event.target.value)}
              css={fieldCss}
            >
              {models.map(model => (
                <option key={model.id} value={model.id}>
                  {model.memory
                    ? t(
                        '%s (needs %s of GPU memory)',
                        model.label,
                        model.memory,
                      )
                    : model.label}
                </option>
              ))}
            </select>
            <span css={hintCss}>
              {t(
                'Bigger models handle tools better but need more GPU memory and a longer first download.',
              )}
            </span>
          </label>,
          !inBrowser,
        )}
        {option(
          'endpoint',
          t('A model server'),
          t(
            'Any OpenAI-compatible endpoint, such as Ollama, vLLM or llama.cpp. Your browser calls it directly, without credentials.',
          ),
          <>
            <label css={labelCss}>
              {t('Base URL')}
              <input
                type="text"
                value={baseUrl}
                placeholder={EXAMPLE_ENDPOINT_URL}
                onChange={event => setBaseUrl(event.target.value)}
                css={fieldCss}
              />
            </label>
            <label css={labelCss}>
              {t('Model name')}
              <input
                type="text"
                value={endpointModel}
                placeholder={EXAMPLE_ENDPOINT_MODEL}
                onChange={event => setEndpointModel(event.target.value)}
                css={fieldCss}
              />
            </label>
            <span css={hintCss}>
              {t(
                'The server must accept requests from this site (CORS), and Superset’s content security policy must allow it, unless it is on this site’s own address.',
              )}
            </span>
          </>,
        )}
        <div
          css={css`
            display: flex;
            gap: ${theme.sizeUnit * 2}px;
            justify-content: flex-end;
          `}
        >
          {cancellable && (
            <Button buttonStyle="secondary" onClick={onCancel}>
              {t('Cancel')}
            </Button>
          )}
          <Button buttonStyle="primary" htmlType="submit" disabled={!valid}>
            {t('Use this model')}
          </Button>
        </div>
      </form>
    </dialog>
  );
};

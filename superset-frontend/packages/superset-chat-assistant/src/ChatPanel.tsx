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
import {
  ComponentType,
  useEffect,
  useRef,
  useState,
  useSyncExternalStore,
} from 'react';
import { t } from '@apache-superset/core/translation';
import { css, useTheme } from '@apache-superset/core/theme';
import { Button } from '@apache-superset/core/components';
import type { TranscriptEntry } from './agent';
import type { ChatAssistantHost } from './index';
import type { ChatSession } from './session';
import { SetupDialog } from './SetupDialog';

type ChatControls = Pick<ChatAssistantHost['chat'], 'open' | 'close'>;

interface ChatProps {
  session: ChatSession;
  chat: ChatControls;
}

function useSession(session: ChatSession) {
  return useSyncExternalStore(session.subscribe, session.getSnapshot);
}

const describeArgs = (args: Record<string, unknown>) =>
  Object.entries(args)
    .map(([key, value]) => `${key}: ${JSON.stringify(value)}`)
    .join(', ');

const errorText = (result: unknown): string | undefined => {
  const error = (result as { error?: unknown } | undefined)?.error;
  return typeof error === 'string' ? error : undefined;
};

const Entry = ({ entry }: { entry: TranscriptEntry }) => {
  const theme = useTheme();
  if (entry.kind === 'tool') {
    const icon = {
      pending: '…',
      done: '✓',
      error: '!',
      declined: '×',
    }[entry.status];
    return (
      <details
        data-test="chat-assistant-tool"
        css={css`
          font-family: ${theme.fontFamilyCode};
          font-size: ${theme.fontSizeSM}px;
          color: ${theme.colorTextSecondary};
          border-left: 2px solid
            ${
              entry.status === 'error'
                ? theme.colorError
                : theme.colorBorderSecondary
            };
          padding: 0 ${theme.sizeUnit * 2}px;
          summary {
            cursor: pointer;
            white-space: nowrap;
            overflow: hidden;
            text-overflow: ellipsis;
          }
          pre {
            white-space: pre-wrap;
            word-break: break-word;
            margin: ${theme.sizeUnit}px 0;
          }
        `}
      >
        <summary>
          {icon} {entry.name}({describeArgs(entry.args)})
        </summary>
        {entry.status !== 'done' && errorText(entry.result) && (
          <div
            data-test="chat-assistant-tool-error"
            css={css`
              color: ${
                entry.status === 'error'
                  ? theme.colorError
                  : theme.colorTextSecondary
              };
              font-family: ${theme.fontFamily};
              white-space: normal;
            `}
          >
            {errorText(entry.result)}
          </div>
        )}
        <pre>{JSON.stringify(entry.result ?? null, null, 2)}</pre>
      </details>
    );
  }
  const isUser = entry.kind === 'user';
  return (
    <div
      css={css`
        align-self: ${isUser ? 'flex-end' : 'flex-start'};
        max-width: 85%;
        padding: ${theme.sizeUnit * 2}px ${theme.sizeUnit * 3}px;
        border-radius: ${theme.borderRadiusLG}px;
        background: ${isUser ? theme.colorPrimaryBg : theme.colorFillTertiary};
        color: ${theme.colorText};
        white-space: pre-wrap;
      `}
    >
      {entry.text}
    </div>
  );
};

export const ChatAssistantPanel = ({ session, chat }: ChatProps) => {
  const theme = useTheme();
  const { entries, status, pending, providerLabel, setup } =
    useSession(session);
  const [draft, setDraft] = useState('');
  const endRef = useRef<HTMLDivElement>(null);

  // Read the saved model choice; opens the setup screen on first use.
  useEffect(() => {
    session.prepare();
  }, [session]);

  useEffect(() => {
    endRef.current?.scrollIntoView?.({ block: 'end' });
  }, [entries.length, pending, status]);

  const submit = () => {
    const text = draft;
    setDraft('');
    session.send(text);
  };

  const busy = status.state === 'thinking' || status.state === 'loading';

  return (
    <div
      data-test="chat-assistant-panel"
      css={css`
        display: flex;
        flex-direction: column;
        height: 100%;
        min-height: 0;
        background: ${theme.colorBgContainer};
      `}
    >
      <div
        css={css`
          display: flex;
          align-items: center;
          justify-content: space-between;
          padding: ${theme.sizeUnit * 3}px ${theme.sizeUnit * 4}px;
          border-bottom: 1px solid ${theme.colorBorderSecondary};
        `}
      >
        <div>
          <div
            css={css`
              font-weight: ${theme.fontWeightStrong};
            `}
          >
            {t('Assistant')}
          </div>
          <div
            css={css`
              font-size: ${theme.fontSizeSM}px;
              color: ${theme.colorTextSecondary};
            `}
          >
            {providerLabel ?? t('Runs a small model in your browser')}
          </div>
        </div>
        <div>
          {session.canChangeModel && !setup && (
            <Button
              buttonStyle="link"
              disabled={busy || !!pending}
              onClick={() => session.changeModel()}
            >
              {t('Change model')}
            </Button>
          )}
          <Button buttonStyle="link" onClick={() => chat.close()}>
            {t('Close')}
          </Button>
        </div>
      </div>
      {setup ? (
        <SetupDialog
          setup={setup}
          onChoose={choice => session.choose(choice)}
          onCancel={() => session.cancelSetup()}
        />
      ) : (
        <div
          css={css`
            flex: 1;
            min-height: 0;
            overflow-y: auto;
            display: flex;
            flex-direction: column;
            gap: ${theme.sizeUnit * 2}px;
            padding: ${theme.sizeUnit * 4}px;
          `}
        >
          {entries.length === 0 && (
            <div
              css={css`
                color: ${theme.colorTextSecondary};
              `}
            >
              {t(
                'Ask for data or a canvas, e.g. "Make a canvas about video game sales with a chart by genre."',
              )}
            </div>
          )}
          {entries.map((entry, index) => (
            // eslint-disable-next-line react/no-array-index-key
            <Entry key={index} entry={entry} />
          ))}
          {pending && (
            <div
              data-test="chat-assistant-confirm"
              css={css`
                border: 1px solid ${theme.colorWarningBorder};
                background: ${theme.colorWarningBg};
                border-radius: ${theme.borderRadiusLG}px;
                padding: ${theme.sizeUnit * 3}px;
              `}
            >
              <div>{t('The assistant wants to run:')}</div>
              <code>
                {pending.name}({describeArgs(pending.arguments)})
              </code>
              <div
                css={css`
                  display: flex;
                  gap: ${theme.sizeUnit * 2}px;
                  margin-top: ${theme.sizeUnit * 2}px;
                `}
              >
                <Button
                  buttonStyle="primary"
                  onClick={() => session.answer(true)}
                >
                  {t('Run')}
                </Button>
                <Button
                  buttonStyle="secondary"
                  onClick={() => session.answer(false)}
                >
                  {t('Cancel')}
                </Button>
              </div>
            </div>
          )}
          {status.state === 'loading' && (
            <div
              css={css`
                color: ${theme.colorTextSecondary};
                font-size: ${theme.fontSizeSM}px;
              `}
            >
              {t('Loading model: %s', `${Math.round(status.progress * 100)}%`)}
            </div>
          )}
          {status.state === 'thinking' && !pending && (
            <div
              css={css`
                color: ${theme.colorTextSecondary};
              `}
            >
              {t('Thinking…')}
            </div>
          )}
          {status.state === 'error' && (
            <div
              css={css`
                color: ${theme.colorError};
              `}
            >
              {status.message}
            </div>
          )}
          <div ref={endRef} />
        </div>
      )}
      <form
        onSubmit={event => {
          event.preventDefault();
          submit();
        }}
        css={css`
          display: flex;
          gap: ${theme.sizeUnit * 2}px;
          padding: ${theme.sizeUnit * 3}px ${theme.sizeUnit * 4}px;
          border-top: 1px solid ${theme.colorBorderSecondary};
        `}
      >
        <textarea
          aria-label={t('Message')}
          value={draft}
          disabled={!!setup}
          rows={2}
          placeholder={t('Ask the assistant')}
          onChange={event => setDraft(event.target.value)}
          onKeyDown={event => {
            if (event.key === 'Enter' && !event.shiftKey) {
              event.preventDefault();
              submit();
            }
          }}
          css={css`
            flex: 1;
            resize: none;
            font: inherit;
            color: ${theme.colorText};
            background: ${theme.colorBgContainer};
            border: 1px solid ${theme.colorBorder};
            border-radius: ${theme.borderRadius}px;
            padding: ${theme.sizeUnit * 2}px;
          `}
        />
        <Button
          buttonStyle="primary"
          htmlType="submit"
          disabled={busy || !!setup || !draft.trim()}
        >
          {t('Send')}
        </Button>
      </form>
    </div>
  );
};

export const ChatAssistantTrigger = ({ chat }: Pick<ChatProps, 'chat'>) => (
  <Button buttonStyle="primary" onClick={() => chat.open()}>
    {t('Assistant')}
  </Button>
);

/**
 * The trigger and panel for one session, as the argument-less components
 * `chat.registerChat` takes.
 */
export function createChatComponents(
  session: ChatSession,
  chat: ChatControls,
): { Trigger: ComponentType; Panel: ComponentType } {
  const Trigger = () => <ChatAssistantTrigger chat={chat} />;
  const Panel = () => <ChatAssistantPanel session={session} chat={chat} />;
  return { Trigger, Panel };
}

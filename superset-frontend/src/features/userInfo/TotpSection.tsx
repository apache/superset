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
import { useEffect, useState } from 'react';
import { getClientErrorObject, SupersetClient } from '@superset-ui/core';
import { t, tn } from '@apache-superset/core/translation';
import { css, useTheme } from '@apache-superset/core/theme';
import { Alert } from '@apache-superset/core/components';
import { Button, Input, QRCode, Space } from '@superset-ui/core/components';

type TotpStatus = { enrolled: boolean; recovery_codes_left?: number };
type PendingSecret = { secret: string; otpauth_uri: string };

const ENDPOINT = '/api/v1/security/totp';

/** Enroll in, or disable, the authenticator app second sign-in factor. */
export function TotpSection() {
  const theme = useTheme();
  const [status, setStatus] = useState<TotpStatus>();
  const [pending, setPending] = useState<PendingSecret>();
  const [recoveryCodes, setRecoveryCodes] = useState<string[]>();
  const [code, setCode] = useState('');
  const [error, setError] = useState<string>();

  const report = async (response: Response) => {
    const { error: message } = await getClientErrorObject(response);
    setError(message);
  };

  const run = (action: () => Promise<void>) => {
    setError(undefined);
    action().catch(report);
  };

  const refresh = async () => {
    const { json } = await SupersetClient.get({
      endpoint: `${ENDPOINT}/status`,
    });
    setStatus(json.result);
  };

  useEffect(() => {
    refresh().catch(report);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const post = async (path: string, body: Record<string, string> = {}) => {
    const { json } = await SupersetClient.post({
      endpoint: `${ENDPOINT}/${path}`,
      jsonPayload: body,
    });
    return json.result;
  };

  const start = () => run(async () => setPending(await post('start')));

  const confirm = () =>
    run(async () => {
      const result = await post('confirm', { code });
      setRecoveryCodes(result.recovery_codes);
      setPending(undefined);
      setCode('');
      await refresh();
    });

  const disable = () =>
    run(async () => {
      await post('disable', { code });
      setCode('');
      setRecoveryCodes(undefined);
      await refresh();
    });

  const codeInput = (
    <Input
      value={code}
      onChange={event => setCode(event.target.value)}
      placeholder="123456"
      autoComplete="one-time-code"
      aria-label={t('Code')}
      css={css`
        width: ${theme.sizeUnit * 50}px;
      `}
    />
  );

  return (
    <Space direction="vertical" size="middle">
      {error && <Alert type="error" message={error} />}
      {recoveryCodes && (
        <Alert
          type="warning"
          message={t(
            'Save these recovery codes now. Each works once, and they are not shown again.',
          )}
          description={<pre>{recoveryCodes.join('\n')}</pre>}
        />
      )}
      {status?.enrolled && (
        <>
          <div>
            {tn(
              'Enabled. %s recovery code left.',
              'Enabled. %s recovery codes left.',
              status.recovery_codes_left ?? 0,
              status.recovery_codes_left ?? 0,
            )}
          </div>
          <div>
            {t(
              'To turn it off, enter a code from your app or a recovery code.',
            )}
          </div>
          <Space>
            {codeInput}
            <Button buttonStyle="danger" onClick={disable}>
              {t('Disable')}
            </Button>
          </Space>
        </>
      )}
      {status && !status.enrolled && !pending && (
        <>
          <div>
            {t('Ask for a code from an authenticator app at every sign-in.')}
          </div>
          <Button buttonStyle="primary" onClick={start}>
            {t('Set up')}
          </Button>
        </>
      )}
      {pending && (
        <>
          <div>
            {t(
              'Scan this code with your authenticator app, or enter the key by hand.',
            )}
          </div>
          <QRCode value={pending.otpauth_uri} />
          <div>
            {t('Key')}: <code>{pending.secret}</code>
          </div>
          <div>{t('Then enter the code the app shows.')}</div>
          <Space>
            {codeInput}
            <Button buttonStyle="primary" onClick={confirm}>
              {t('Confirm')}
            </Button>
            <Button
              buttonStyle="secondary"
              onClick={() => setPending(undefined)}
            >
              {t('Cancel')}
            </Button>
          </Space>
        </>
      )}
    </Space>
  );
}

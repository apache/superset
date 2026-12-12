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

import { t } from '@apache-superset/core/translation';
import { SupersetClient } from '@superset-ui/core';
import { css } from '@apache-superset/core/theme';
import { Alert } from '@apache-superset/core/components';
import {
  Button,
  Flex,
  Form,
  Input,
  Loading,
  Result,
  Typography,
} from '@superset-ui/core/components';
import { useEffect, useState } from 'react';
import { ensureAppRoot, redirect } from 'src/utils/navigationUtils';
import { RoutePaths } from 'src/views/routePaths';
import { StyledCard, StyledLabel } from 'src/pages/Login/styles';

export const SECOND_FACTOR_ENDPOINT = '/api/v1/security/second_factor/';

interface Prompt {
  factor: string;
  label: string;
  code_length: number | null;
  can_resend: boolean;
}

interface CodeForm {
  code: string;
}

// The endpoints answer 401 while no sign-in is pending; that must not trigger
// the client's default redirect to the login page.
const request = { ignoreUnauthorized: true };

async function readError(response: unknown) {
  const { status } = (response ?? {}) as Partial<Response>;
  let body: { message?: unknown; start_over?: boolean } = {};
  try {
    body = await (response as Response).json();
  } catch {
    // not a JSON error response
  }
  return {
    startOver: body.start_over === true,
    message:
      status === 429
        ? t('Too many requests. Please wait and try again.')
        : typeof body.message === 'string'
          ? body.message
          : t('Something went wrong. Please try again later.'),
  };
}

export default function SecondFactor() {
  const [form] = Form.useForm<CodeForm>();
  const [prompt, setPrompt] = useState<Prompt | null>(null);
  const [startOver, setStartOver] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  const fail = async (response: unknown) => {
    const error = await readError(response);
    if (error.startOver) {
      setStartOver(error.message);
    } else {
      setErrorMessage(error.message);
    }
  };

  useEffect(() => {
    SupersetClient.get({
      ...request,
      endpoint: `${SECOND_FACTOR_ENDPOINT}prompt`,
    })
      .then(({ json }) => setPrompt(json.result))
      .catch(fail);
  }, []);

  const onFinish = async ({ code }: CodeForm) => {
    setLoading(true);
    setErrorMessage(null);
    setNotice(null);
    try {
      const { json } = await SupersetClient.post({
        ...request,
        endpoint: `${SECOND_FACTOR_ENDPOINT}verify`,
        jsonPayload: { factor: prompt?.factor, code },
      });
      // Stay on this site whatever the server answers: the URL parser reads
      // backslashes and stray whitespace the way the browser will.
      const target = new URL(json.redirect, window.location.href);
      redirect(
        target.origin === window.location.origin
          ? `${target.pathname}${target.search}${target.hash}`
          : '/',
      );
    } catch (response) {
      form.setFieldsValue({ code: '' });
      await fail(response);
    } finally {
      setLoading(false);
    }
  };

  const onResend = async () => {
    setErrorMessage(null);
    setNotice(null);
    try {
      await SupersetClient.post({
        ...request,
        endpoint: `${SECOND_FACTOR_ENDPOINT}resend`,
      });
      setNotice(t('A new code has been sent.'));
    } catch (response) {
      await fail(response);
    }
  };

  const backToLogin = (
    <Typography.Link
      href={ensureAppRoot(RoutePaths.LOGIN)}
      data-test="back-to-login-link"
    >
      {t('Back to sign in')}
    </Typography.Link>
  );

  if (startOver) {
    return (
      <Flex justify="center" data-test="second-factor-start-over">
        <Result status="warning" title={startOver} extra={backToLogin} />
      </Flex>
    );
  }

  return (
    <Flex
      justify="center"
      align="center"
      data-test="second-factor-form"
      css={css`
        width: 100%;
        height: calc(100vh - 200px);
      `}
    >
      <StyledCard title={t('Verify your sign-in')} padded>
        <Flex justify="center" vertical gap="middle">
          {errorMessage && (
            <Alert type="error" showIcon message={errorMessage} />
          )}
          {notice && <Alert type="info" showIcon message={notice} />}
          {prompt && (
            <Form
              layout="vertical"
              requiredMark="optional"
              form={form}
              onFinish={onFinish}
            >
              <Form.Item<CodeForm>
                label={<StyledLabel>{prompt.label}</StyledLabel>}
                name="code"
                rules={[
                  { required: true, message: t('Please enter the code') },
                ]}
              >
                <Input
                  autoFocus
                  autoComplete="one-time-code"
                  inputMode="numeric"
                  maxLength={prompt.code_length ?? undefined}
                  data-test="code-input"
                />
              </Form.Item>
              <Form.Item label={null}>
                <Button
                  block
                  buttonStyle="primary"
                  htmlType="submit"
                  loading={loading}
                  data-test="verify-button"
                >
                  {t('Verify')}
                </Button>
              </Form.Item>
            </Form>
          )}
          {prompt?.can_resend && (
            <Button
              buttonStyle="link"
              onClick={onResend}
              data-test="resend-button"
            >
              {t('Send a new code')}
            </Button>
          )}
          {!prompt && !errorMessage && <Loading position="inline-centered" />}
          {backToLogin}
        </Flex>
      </StyledCard>
    </Flex>
  );
}

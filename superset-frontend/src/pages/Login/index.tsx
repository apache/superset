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
import { css, useTheme } from '@apache-superset/core/theme';
import {
  Button,
  Flex,
  Form,
  Input,
  Typography,
  Icons,
} from '@superset-ui/core/components';
import { useState, useEffect, useMemo } from 'react';
import { capitalize } from 'lodash-es';
import {
  addDangerToast,
  addInfoToast,
  addSuccessToast,
  addWarningToast,
} from 'src/components/MessageToasts/actions';
import { useDispatch } from 'react-redux';
import getBootstrapData from 'src/utils/getBootstrapData';
import { ensureAppRoot } from 'src/utils/navigationUtils';
import { ensureStaticPrefix } from 'src/utils/assetUrl';
import { RoutePaths } from 'src/views/routePaths';
import {
  StyledBackground,
  StyledBrandLogo,
  StyledCard,
  StyledLabel,
} from './styles';

type OAuthProvider = {
  name: string;
  icon: string;
};

type OIDProvider = {
  name: string;
  url: string;
};

type Provider = OAuthProvider | OIDProvider;

interface LoginForm {
  username: string;
  password: string;
}

enum AuthType {
  AuthOID = 0,
  AuthDB = 1,
  AuthLDAP = 2,
  AuthOauth = 4,
  AuthSAML = 5,
}

export default function Login() {
  const theme = useTheme();
  const [form] = Form.useForm<LoginForm>();
  const [loading, setLoading] = useState(false);
  const dispatch = useDispatch();

  const bootstrapData = getBootstrapData();
  const nextUrl = useMemo(() => {
    try {
      const params = new URLSearchParams(window.location.search);
      return params.get('next') || '';
    } catch (_error) {
      return '';
    }
  }, []);

  const loginEndpoint = useMemo(
    () =>
      ensureAppRoot(
        nextUrl ? `/login/?next=${encodeURIComponent(nextUrl)}` : '/login/',
      ),
    [nextUrl],
  );

  const buildProviderLoginUrl = (providerName: string) => {
    const base = `/login/${encodeURIComponent(providerName)}`;
    return ensureAppRoot(
      nextUrl ? `${base}?next=${encodeURIComponent(nextUrl)}` : base,
    );
  };

  const authType: AuthType = bootstrapData.common.conf.AUTH_TYPE;
  const providers: Provider[] = bootstrapData.common.conf.AUTH_PROVIDERS;
  const authRegistration: boolean =
    bootstrapData.common.conf.AUTH_USER_REGISTRATION;
  // The backend only sets this for AUTH_DB deployments whose operator has
  // enabled self-service password recovery.
  const passwordRecoveryEnabled =
    authType === AuthType.AuthDB &&
    Boolean(bootstrapData.common.conf.PASSWORD_RECOVERY_ENABLED);

  // Flashed auth messages (failed logins, session invalidation, forced
  // password change) are drained by the login view into the bootstrap
  // payload - surface them here, once, on mount.
  const authMessages = bootstrapData.auth_messages ?? [];
  useEffect(() => {
    authMessages.forEach(([category, message]) => {
      if (category === 'success') {
        dispatch(addSuccessToast(message));
      } else if (category === 'info' || category === 'message') {
        dispatch(addInfoToast(message));
      } else if (category === 'warning') {
        dispatch(addWarningToast(message));
      } else {
        dispatch(addDangerToast(message));
      }
      // Clear the password field on auth failures, independent of toast color
      if (['warning', 'danger', 'error'].includes(category)) {
        form.setFieldsValue({ password: '' });
      }
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dispatch, form]);

  const onFinish = (values: LoginForm) => {
    setLoading(true);

    // Use standard form submission for Flask-AppBuilder compatibility
    SupersetClient.postForm(ensureAppRoot(loginEndpoint), values, '');
  };

  const getAuthIconElement = (
    providerName: string,
  ): React.ReactElement | undefined => {
    if (!providerName || typeof providerName !== 'string') {
      return undefined;
    }
    const iconComponentName = `${capitalize(providerName)}Outlined`;
    const IconComponent = (Icons as Record<string, React.ComponentType<any>>)[
      iconComponentName
    ];

    if (IconComponent && typeof IconComponent === 'function') {
      return <IconComponent />;
    }
    return undefined;
  };

  return (
    <>
      <StyledBackground />
      <Flex
        justify="center"
        align="center"
        data-test="login-form"
        css={css`
          width: 100%;
          height: calc(100vh - 200px);
        `}
      >
        <StyledCard
          padded
          title={
            <Flex vertical align="start" gap="middle">
              {theme.loginFormBrandLogoUrl && (
                <StyledBrandLogo
                  src={ensureStaticPrefix(theme.loginFormBrandLogoUrl)}
                  alt={theme.brandLogoAlt || 'Apache Superset'}
                  style={{ marginTop: theme.sizeUnit * 4 }}
                />
              )}
              <Typography.Title
                level={4}
                style={{
                  marginTop: 0,
                  marginBottom: theme.loginFormBrandLogoUrl
                    ? theme.sizeUnit * 2
                    : 0,
                  marginLeft: 0,
                  marginRight: 0,
                }}
              >
                {t('Sign in')}
              </Typography.Title>
            </Flex>
          }
        >
          {authType === AuthType.AuthOID && (
            <Flex justify="center" vertical gap="middle">
              <Form layout="vertical" requiredMark="optional" form={form}>
                {providers.map((provider: OIDProvider) => (
                  <Form.Item<LoginForm> key={provider.name}>
                    <Button
                      href={buildProviderLoginUrl(provider.name)}
                      block
                      iconPosition="start"
                      icon={getAuthIconElement(provider.name)}
                    >
                      {t('Sign in with')} {capitalize(provider.name)}
                    </Button>
                  </Form.Item>
                ))}
              </Form>
            </Flex>
          )}
          {(authType === AuthType.AuthOauth ||
            authType === AuthType.AuthSAML) && (
            <Flex justify="center" gap={0} vertical>
              <Form layout="vertical" requiredMark="optional" form={form}>
                {providers.map((provider: OAuthProvider) => (
                  <Form.Item<LoginForm> key={provider.name}>
                    <Button
                      href={buildProviderLoginUrl(provider.name)}
                      block
                      iconPosition="start"
                      icon={getAuthIconElement(provider.name)}
                    >
                      {t('Sign in with')} {capitalize(provider.name)}
                    </Button>
                  </Form.Item>
                ))}
              </Form>
            </Flex>
          )}

          {(authType === AuthType.AuthDB || authType === AuthType.AuthLDAP) && (
            <Flex justify="center" vertical gap="middle">
              <Typography.Text type="secondary">
                {t('Enter your login and password below:')}
              </Typography.Text>
              <Form
                layout="vertical"
                requiredMark="optional"
                form={form}
                onFinish={onFinish}
              >
                <Form.Item<LoginForm>
                  label={<StyledLabel>{t('Username:')}</StyledLabel>}
                  name="username"
                  rules={[
                    {
                      required: true,
                      message: t('Please enter your username'),
                    },
                  ]}
                >
                  <Input
                    autoFocus
                    autoComplete="username"
                    prefix={<Icons.UserOutlined iconSize="l" />}
                    data-test="username-input"
                  />
                </Form.Item>
                <Form.Item<LoginForm>
                  label={<StyledLabel>{t('Password:')}</StyledLabel>}
                  name="password"
                  rules={[
                    {
                      required: true,
                      message: t('Please enter your password'),
                    },
                  ]}
                  extra={
                    passwordRecoveryEnabled && (
                      <Typography.Link
                        href={ensureAppRoot(RoutePaths.FORGOT_PASSWORD)}
                        data-test="forgot-password-link"
                      >
                        {t('Forgot password?')}
                      </Typography.Link>
                    )
                  }
                >
                  <Input.Password
                    autoComplete="current-password"
                    prefix={<Icons.KeyOutlined iconSize="l" />}
                    data-test="password-input"
                  />
                </Form.Item>
                <Form.Item label={null}>
                  <Flex
                    css={css`
                      width: 100%;
                    `}
                  >
                    <Button
                      block
                      type="primary"
                      htmlType="submit"
                      loading={loading}
                      data-test="login-button"
                    >
                      {t('Sign in')}
                    </Button>
                    {/* LDAP deployments enable AUTH_USER_REGISTRATION for
                    first-login provisioning, not for self-registration. */}
                    {authRegistration && authType === AuthType.AuthDB && (
                      <Button
                        block
                        type="default"
                        href={ensureAppRoot('/register/')}
                        data-test="register-button"
                      >
                        {t('Register')}
                      </Button>
                    )}
                  </Flex>
                </Form.Item>
              </Form>
            </Flex>
          )}
        </StyledCard>
      </Flex>
    </>
  );
}

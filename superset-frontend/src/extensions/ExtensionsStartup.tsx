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
import { useEffect } from 'react';
import {
  FeatureFlag,
  getClientErrorObject,
  isFeatureEnabled,
} from '@superset-ui/core';
// eslint-disable-next-line no-restricted-syntax
import * as supersetCore from '@apache-superset/core';
import { t } from '@apache-superset/core/translation';
import {
  authentication,
  canvas,
  charts,
  chat,
  core,
  commands,
  dashboard,
  deferredWrites,
  editors,
  extensions,
  menus,
  navigation,
  useNavigationTracker,
  sqlLab,
  theme,
  views,
} from 'src/core';
import { useSelector, useDispatch } from 'react-redux';
import { RootState } from 'src/views/store';
import { addWarningToast } from 'src/components/MessageToasts/actions';
import { registerChatAssistant } from 'src/features/chatAssistant';
import getBootstrapData from 'src/utils/getBootstrapData';
import ExtensionsLoader from './ExtensionsLoader';
import 'src/extensions/Namespaces';

const ExtensionsStartup: React.FC<{ children?: React.ReactNode }> = ({
  children,
}) => {
  useNavigationTracker();

  const dispatch = useDispatch();
  const userId = useSelector<RootState, number | undefined>(
    ({ user }) => user.userId,
  );

  useEffect(() => {
    if (userId == null) return;

    // Provide the implementations for @apache-superset/core.
    // Namespaces are listed explicitly — do not spread the core package here,
    // as that would leak un-contracted symbols onto window.superset.
    window.superset = {
      ...supersetCore,
      authentication,
      canvas,
      charts,
      chat,
      core,
      commands,
      dashboard,
      deferredWrites,
      editors,
      extensions,
      menus,
      navigation,
      sqlLab,
      theme,
      views,
    };

    // Load extensions without blocking the initial render (see #40915);
    // surface any load failure as a warning toast instead of failing silently.
    // ExtensionsLoader already logs the details of each failure, so only the
    // user-facing toast is raised here.
    // The built-in chat assistant (BUILTIN_CHAT_ASSISTANT) registers first,
    // so an installed chat extension, registered later, takes over (the host
    // keeps the last one).
    const chatAssistant = getBootstrapData().common?.conf
      ?.BUILTIN_CHAT_ASSISTANT_ENABLED
      ? registerChatAssistant()
      : undefined;

    if (isFeatureEnabled(FeatureFlag.EnableExtensions)) {
      ExtensionsLoader.getInstance()
        .initializeExtensions()
        .then(failed => {
          if (failed.length > 0) {
            dispatch(
              addWarningToast(
                t('Some extensions failed to load: %s', failed.join(', ')),
              ),
            );
          }
        })
        .catch(async (error: unknown) => {
          if (
            error instanceof Response &&
            (error.status === 403 || error.status === 404)
          ) {
            return;
          }
          // A failed list fetch rejects with a Response-like object whose
          // String() form is just "[object Response]"; pull the actual
          // message/status out of it so the toast says what went wrong.
          const { error: detail, message } = await getClientErrorObject(
            error as Parameters<typeof getClientErrorObject>[0],
          );
          dispatch(
            addWarningToast(
              t(
                'Extensions failed to load: %s',
                detail || message || String(error),
              ),
            ),
          );
        });
    }
    return () => chatAssistant?.dispose();
    // dispatch is stable; intentionally only re-run when the user changes
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [userId]);

  return <>{children}</>;
};

export default ExtensionsStartup;

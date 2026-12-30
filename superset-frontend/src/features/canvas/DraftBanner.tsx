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
import { useState } from 'react';
import { t } from '@apache-superset/core/translation';
import { css, styled } from '@apache-superset/core/theme';
import { Alert } from '@apache-superset/core/components';
import { useChat } from 'src/core';
import getBootstrapData from 'src/utils/getBootstrapData';
import {
  getItem,
  LocalStorageKeys,
  setItem,
} from 'src/utils/localStorageHelpers';

const FadeIn = styled.div`
  ${({ theme }) => css`
    @media (prefers-reduced-motion: no-preference) {
      animation: canvas-banner-in ${theme.motionDurationMid} ease-out;
    }

    @keyframes canvas-banner-in {
      from {
        opacity: 0;
      }
    }
  `}
`;

const userKey = (): string => String(getBootstrapData().user?.userId ?? '');

const dismissed = (): boolean =>
  Boolean(getItem(LocalStorageKeys.CanvasEditBannerDismissed, {})[userKey()]);

const dismiss = () =>
  setItem(LocalStorageKeys.CanvasEditBannerDismissed, {
    ...getItem(LocalStorageKeys.CanvasEditBannerDismissed, {}),
    [userKey()]: true,
  });

/**
 * Says that edits are private until saved, and how else changes can be made.
 * Closed once, it stays closed for this user.
 */
export default function DraftBanner() {
  const { chat: registeredChat } = useChat();
  const [hidden, setHidden] = useState(dismissed);
  if (hidden) return null;
  return (
    <FadeIn>
      <Alert
        type="info"
        showIcon
        closable
        onClose={() => {
          dismiss();
          setHidden(true);
        }}
        message={
          registeredChat
            ? t(
                "You're editing. Only you can see changes until you save. You can also ask the AI assistant or use MCP to make changes.",
              )
            : t(
                "You're editing. Only you can see changes until you save. You can also use MCP to make changes.",
              )
        }
        data-test="canvas-draft-banner"
      />
    </FadeIn>
  );
}

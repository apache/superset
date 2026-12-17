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
import { css, styled, type SupersetTheme } from '@apache-superset/core/theme';
import { Typography } from '@superset-ui/core/components';

/**
 * A help, notice or status line in the partition filter UI.
 *
 * One style for all of them, at the size of the link buttons that sit in the
 * same lines. colorTextSecondary rather than `type="secondary"`: that is
 * colorTextDescription, which is under 4.5:1 on a light background.
 */
const StatusText = styled(Typography.Text)`
  ${({ theme }) => css`
    color: ${theme.colorTextSecondary};
    font-size: ${theme.fontSizeSM}px;
  `}
`;

/**
 * antd's own keyboard focus ring, for the few focusable elements here that
 * are not antd controls and would otherwise get the browser's.
 */
export const focusRing = (theme: SupersetTheme) => css`
  &:focus-visible {
    outline: ${theme.lineWidthFocus}px solid ${theme.colorPrimaryBorder};
    outline-offset: 1px;
  }
`;

export default StatusText;

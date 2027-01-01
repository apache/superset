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
import { memo, useMemo } from 'react';
import { uniqueId } from 'lodash-es';
import { t } from '@apache-superset/core/translation';
import { styled, useTheme } from '@apache-superset/core/theme';
import { Tooltip } from '@superset-ui/core/components';
import { Icons } from '@superset-ui/core/components/Icons';
import { TooltipPlacement } from '@superset-ui/core/components/Tooltip';
import { VisuallyHidden } from 'src/components/Accessibility';

const InfoButton = styled.button`
  ${({ theme }) => `
    appearance: none;
    border: none;
    background: none;
    padding: 0;
    margin: 0;
    font: inherit;
    line-height: 0;
    display: inline-flex;
    align-items: center;
    color: inherit;
    cursor: pointer;
    border-radius: ${theme.borderRadiusSM}px;
    &:focus-visible {
      outline: 2px solid ${theme.colorPrimary};
      outline-offset: 2px;
    }
  `}
`;

type HiddenFiltersInfoButtonProps = {
  /** The explanation, shown on hover and focus and read as the description. */
  tooltip: string;
  type?: 'info' | 'warning';
  placement?: TooltipPlacement;
  /**
   * Set to false when an ancestor already provides the tooltip: focus and
   * hover on this button then open that one.
   */
  ownTooltip?: boolean;
  'data-test'?: string;
};

/**
 * A focusable info button for the explanations of hidden filters. Unlike a
 * bare icon it can be reached with the keyboard, opens its tooltip on focus,
 * and is tied to the explanation text for screen readers.
 */
const HiddenFiltersInfoButton = ({
  tooltip,
  type = 'info',
  placement = 'bottom',
  ownTooltip = true,
  'data-test': dataTest,
}: HiddenFiltersInfoButtonProps) => {
  const theme = useTheme();
  const descriptionId = useMemo(() => uniqueId('hidden-filters-info-'), []);
  const Icon =
    type === 'warning' ? Icons.WarningOutlined : Icons.InfoCircleOutlined;
  const button = (
    <InfoButton
      type="button"
      aria-label={t('Show info tooltip')}
      aria-describedby={descriptionId}
      data-test={dataTest}
    >
      <Icon
        aria-hidden
        iconSize={type === 'warning' ? 'm' : 's'}
        iconColor={type === 'warning' ? theme.colorWarning : undefined}
      />
    </InfoButton>
  );
  return (
    <>
      {ownTooltip ? (
        <Tooltip
          title={tooltip}
          placement={placement}
          trigger={['hover', 'focus']}
        >
          {/* The tooltip adds its own attributes to its child, so the
              button sits one level down to keep its description. */}
          <span css={{ display: 'inline-flex' }}>{button}</span>
        </Tooltip>
      ) : (
        button
      )}
      <VisuallyHidden id={descriptionId}>{tooltip}</VisuallyHidden>
    </>
  );
};

export default memo(HiddenFiltersInfoButton);

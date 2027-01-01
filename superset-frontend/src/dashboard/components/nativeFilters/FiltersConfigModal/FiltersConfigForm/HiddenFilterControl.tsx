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
import { memo } from 'react';
import { t } from '@apache-superset/core/translation';
import { styled } from '@apache-superset/core/theme';
import { Alert } from '@apache-superset/core/components';
import { FormItem, InfoTooltip, Switch } from '@superset-ui/core/components';
import {
  getHiddenFilterHelpText,
  isHiddenNativeFiltersEnabled,
} from '../../hiddenFilters';

const Row = styled.div`
  ${({ theme }) => `
    display: flex;
    align-items: center;
    gap: ${theme.sizeUnit * 2}px;
    margin: ${theme.sizeUnit * 2}px 0;
  `}
`;

const WarningWrapper = styled.div`
  ${({ theme }) => `
    margin-bottom: ${theme.sizeUnit * 4}px;
  `}
`;

type HiddenFilterControlProps = {
  filterId: string;
  initialValue?: boolean;
  /** Human-readable reason the hidden filter may not give viewers a value. */
  warning?: string | null;
  onChange: () => void;
};

/**
 * "Hide from viewers" control for a native filter's settings. With the feature
 * flag off the value is kept in the form (not editable) so that saving does not
 * drop a stored setting.
 */
const HiddenFilterControl = ({
  filterId,
  initialValue,
  warning,
  onChange,
}: HiddenFilterControlProps) => {
  if (!isHiddenNativeFiltersEnabled()) {
    return (
      <FormItem
        name={['filters', filterId, 'hidden']}
        initialValue={initialValue}
        hidden
      />
    );
  }
  return (
    <>
      <Row data-test="hidden-filter-control">
        <FormItem
          name={['filters', filterId, 'hidden']}
          initialValue={Boolean(initialValue)}
          valuePropName="checked"
          noStyle
        >
          <Switch
            size="small"
            aria-label={t('Hide from viewers')}
            onChange={onChange}
          />
        </FormItem>
        <span>{t('Hide from viewers')}</span>
        <InfoTooltip placement="top" tooltip={getHiddenFilterHelpText()} />
      </Row>
      {warning && (
        <WarningWrapper>
          <Alert type="warning" showIcon message={warning} closable={false} />
        </WarningWrapper>
      )}
    </>
  );
};

export default memo(HiddenFilterControl);

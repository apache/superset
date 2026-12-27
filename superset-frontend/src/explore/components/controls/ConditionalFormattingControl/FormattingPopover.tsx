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
import { useCallback, useState } from 'react';
import { Popover } from '@superset-ui/core/components';
import { FormattingPopoverContent } from './FormattingPopoverContent';
import { ConditionalFormattingConfig, FormattingPopoverProps } from './types';

export const FormattingPopover = ({
  title,
  columns,
  onChange,
  config,
  children,
  extraColorChoices,
  allColumns,
  metricOnly,
  serverPagination,
  allowAdditionalCondition,
  showFormattingIcon,
  ...props
}: FormattingPopoverProps) => {
  const [visible, setVisible] = useState(false);
  // The popover keeps its content mounted while closed, so remount it on every
  // open to start from the saved rule instead of the previous edit's state.
  const [openCycle, setOpenCycle] = useState(0);
  const handleOpenChange = useCallback((open: boolean) => {
    if (open) {
      setOpenCycle(cycle => cycle + 1);
    }
    setVisible(open);
  }, []);

  const handleSave = useCallback(
    (newConfig: ConditionalFormattingConfig) => {
      setVisible(false);
      onChange(newConfig);
    },
    [onChange],
  );

  return (
    <Popover
      title={title}
      content={
        <FormattingPopoverContent
          key={openCycle}
          onChange={handleSave}
          config={config}
          columns={columns}
          extraColorChoices={extraColorChoices}
          allColumns={allColumns}
          metricOnly={metricOnly}
          serverPagination={serverPagination}
          allowAdditionalCondition={allowAdditionalCondition}
          showFormattingIcon={showFormattingIcon}
        />
      }
      open={visible}
      onOpenChange={handleOpenChange}
      trigger={['click']}
      overlayStyle={{ width: '450px' }}
      {...props}
    >
      {children}
    </Popover>
  );
};

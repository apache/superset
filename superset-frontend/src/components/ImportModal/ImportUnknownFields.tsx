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
import { useDispatch } from 'react-redux';
import { t } from '@apache-superset/core/translation';
import { Alert } from '@apache-superset/core/components';
import { SupersetTheme } from '@apache-superset/core/theme';
import { Checkbox } from '@superset-ui/core/components';
import type { CheckboxChangeEvent } from '@superset-ui/core/components/Checkbox/types';
import { addWarningToast } from 'src/components/MessageToasts/actions';
import { antdWarningAlertStyles } from './styles';

interface ImportUnknownFieldsProps {
  unknownFields: string[];
  ignoreUnknownFields: boolean;
  onIgnoreUnknownFieldsChange: (ignore: boolean) => void;
}

/**
 * Lists the fields an import was rejected for, with a checkbox to skip them.
 */
export const ImportUnknownFields = ({
  unknownFields,
  ignoreUnknownFields,
  onIgnoreUnknownFieldsChange,
}: ImportUnknownFieldsProps) => (
  <>
    <Alert
      closable={false}
      css={(theme: SupersetTheme) => antdWarningAlertStyles(theme)}
      type="warning"
      showIcon
      message={t(
        'This file contains fields this version of Superset does not recognize',
      )}
      description={
        <ul data-test="unknown-fields-list">
          {unknownFields.map(field => (
            <li key={field}>{field}</li>
          ))}
        </ul>
      }
    />
    <Checkbox
      data-test="ignore-unknown-fields-checkbox"
      checked={ignoreUnknownFields}
      onChange={(e: CheckboxChangeEvent) =>
        onIgnoreUnknownFieldsChange(e.target.checked)
      }
    >
      {t('Ignore unrecognized fields and import the rest')}
    </Checkbox>
  </>
);

/**
 * Shows warning toasts for a successful import.
 *
 * Warnings come in two kinds: fields skipped because this version of
 * Superset does not recognize them, reported as `<file>: <field path>`
 * (the only warnings in that format), and everything else as a full
 * sentence -- for example a canvas reference that could not be
 * resolved and was kept as a placeholder. Each kind gets its own
 * toast so neither is described as the other.
 */
export const useImportWarningsToast = (importWarnings: string[]) => {
  // Dispatch directly rather than via useToasts(): many list-page tests mock
  // the withToasts module, and these modals render inside those pages.
  const dispatch = useDispatch();
  // Each import resets the warnings, so every non-empty list is a new result.
  useEffect(() => {
    const skippedFields = importWarnings.filter(warning =>
      /^\S+\.ya?ml: \S+$/.test(warning),
    );
    const otherWarnings = importWarnings.filter(
      warning => !skippedFields.includes(warning),
    );
    if (skippedFields.length > 0) {
      dispatch(
        addWarningToast(
          t(
            'Imported, but skipped fields not recognized by this version of Superset: %s',
            skippedFields.join(', '),
          ),
        ),
      );
    }
    if (otherWarnings.length > 0) {
      dispatch(
        addWarningToast(
          t('Imported with warnings: %s', otherWarnings.join(', ')),
        ),
      );
    }
  }, [importWarnings, dispatch]);
};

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
import { t } from '@apache-superset/core/translation';
import { Alert } from '@apache-superset/core/components';
import { SupersetTheme } from '@apache-superset/core/theme';
import { Checkbox } from '@superset-ui/core/components';
import type { CheckboxChangeEvent } from '@superset-ui/core/components/Checkbox/types';
import { useToasts } from 'src/components/MessageToasts/withToasts';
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
 * Shows a warning toast listing the fields a successful import skipped.
 */
export const useImportWarningsToast = (importWarnings: string[]) => {
  const { addWarningToast } = useToasts();
  // Each import resets the warnings, so every non-empty list is a new result.
  useEffect(() => {
    if (importWarnings.length > 0) {
      addWarningToast(
        t(
          'Imported, but skipped fields not recognized by this version of Superset: %s',
          importWarnings.join(', '),
        ),
      );
    }
  }, [importWarnings, addWarningToast]);
};

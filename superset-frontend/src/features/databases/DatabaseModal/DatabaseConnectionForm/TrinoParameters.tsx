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
import type { ChangeEvent } from 'react';
import { t } from '@apache-superset/core/translation';
import { SupersetTheme } from '@apache-superset/core/theme';
import { Switch } from '@superset-ui/core/components/Switch';
import {
  InfoTooltip,
  Typography,
  LabeledErrorBoundInput as ValidatedInput,
} from '@superset-ui/core/components';
import { FieldPropTypes } from '../../types';
import { toggleStyle, infoTooltip } from '../styles';

/**
 * Trino-specific variants of the common connection form fields.
 *
 * In a Trino SQLAlchemy URI (``trino://user@host:port/<catalog>[/schema]``)
 * the ``database`` component is the Trino catalog, the coordinator listens on
 * 8080 by default (443 behind HTTPS), and the encryption toggle switches the
 * client to HTTPS rather than setting a Postgres-style SSL mode.
 */
export const TRINO_ENGINE = 'trino';

export const trinoCatalogField = ({
  required,
  changeMethods,
  getValidation,
  validationErrors,
  description,
  db,
  isValidating,
}: FieldPropTypes) => (
  <ValidatedInput
    isValidating={isValidating}
    id="database"
    name="database"
    required={required}
    value={db?.parameters?.database}
    validationMethods={{ onBlur: getValidation }}
    errorMessage={validationErrors?.database}
    placeholder={t('e.g. hive or hive/sales')}
    label={description || t('Catalog name')}
    onChange={changeMethods.onParametersChange}
    helpText={t(
      'The Trino catalog to connect to (e.g. hive, iceberg). To also set a default schema, enter it as catalog/schema (e.g. hive/sales).',
    )}
  />
);

export const trinoPortField = ({
  required,
  changeMethods,
  getValidation,
  validationErrors,
  db,
  isValidating,
}: FieldPropTypes) => (
  <ValidatedInput
    id="port"
    name="port"
    type="number"
    isValidating={isValidating}
    required={required}
    value={db?.parameters?.port as number}
    validationMethods={{ onBlur: getValidation }}
    errorMessage={validationErrors?.port}
    placeholder={t('e.g. 8080 (443 for HTTPS)')}
    className="form-group-w-50"
    label={t('Port')}
    onChange={changeMethods.onParametersChange}
  />
);

export const trinoEncryptionField = ({
  isEditMode,
  changeMethods,
  db,
  sslForced,
  validationErrors,
}: FieldPropTypes) => {
  const sslEnabled = !!(db?.parameters?.encryption || sslForced);
  return (
    <div>
      <div css={(theme: SupersetTheme) => infoTooltip(theme)}>
        <Switch
          disabled={sslForced && !isEditMode}
          checked={sslEnabled}
          onChange={changed => {
            changeMethods.onParametersChange({
              target: {
                type: 'toggle',
                name: 'encryption',
                checked: true,
                value: changed,
              },
            });
            // The backend forces HTTPS whenever a root certificate is saved,
            // so turning SSL off must also drop the stored certificate.
            if (!changed && db?.server_cert) {
              changeMethods.onChange({
                target: { name: 'server_cert', value: '' },
              });
            }
          }}
        />
        <span css={toggleStyle}>{t('SSL')}</span>
        <InfoTooltip
          tooltip={t('HTTPS will be used to connect to the Trino coordinator.')}
          placement="right"
        />
      </div>
      {validationErrors?.encryption && (
        <Typography.Text type="danger">
          {validationErrors.encryption}
        </Typography.Text>
      )}
      {sslEnabled && (
        <ValidatedInput
          id="server_cert"
          name="server_cert"
          value={db?.server_cert || ''}
          placeholder={t('Optional: CA certificate (PEM)')}
          label={t('Root certificate')}
          // A PEM bundle spans several lines, which a single-line input would
          // collapse on paste.
          renderAsTextArea
          validationMethods={{ onBlur: () => {} }}
          onChange={(event: ChangeEvent<HTMLTextAreaElement>) =>
            changeMethods.onChange({
              target: { name: 'server_cert', value: event.target.value },
            })
          }
          helpText={t(
            'Only needed when the server uses a private CA or a self-signed certificate. Paste the CA_BUNDLE contents.',
          )}
        />
      )}
    </div>
  );
};

export const TRINO_FORM_FIELD_MAP = {
  database: trinoCatalogField,
  port: trinoPortField,
  encryption: trinoEncryptionField,
};

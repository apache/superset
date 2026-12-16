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
import { LabeledErrorBoundInput as ValidatedInput } from '@superset-ui/core/components';
import { DatabaseParameters, FieldPropTypes } from '../../types';

interface FieldText {
  label: string;
  placeholder: string;
  helpText?: string;
  tooltip?: string;
  className?: string;
}

const FIELD_TEXT_MAP: Record<string, FieldText> = {
  account: {
    label: t('Account identifier'),
    tooltip: t(
      'Copy the identifier of the account you are trying to connect to.',
    ),
    placeholder: t('e.g. myorg-myaccount'),
  },
  materializedb_cluster: {
    label: t('Cluster'),
    placeholder: t('e.g. quickstart'),
    helpText: t('Materialize cluster to run queries on.'),
  },
  warehouse: {
    label: t('Warehouse'),
    placeholder: t('e.g. compute_wh'),
    className: 'form-group-w-50',
  },
  role: {
    label: t('Role'),
    placeholder: t('e.g. analyst'),
    className: 'form-group-w-50',
  },
  aws_access_key_id: {
    label: t('AWS Access Key ID'),
    placeholder: t('e.g. AKIAIOSFODNN7EXAMPLE'),
  },
  region_name: {
    label: t('Region'),
    placeholder: t('e.g. us-east-1'),
    className: 'form-group-w-50',
  },
  s3_staging_dir: {
    label: t('S3 query results location'),
    placeholder: t('e.g. s3://my-bucket/athena-results/'),
    helpText: t('Optional if your workgroup sets a result location.'),
  },
  schema_name: {
    label: t('Schema'),
    placeholder: t('e.g. default'),
    className: 'form-group-w-50',
  },
  work_group: {
    label: t('Work Group'),
    placeholder: t('e.g. primary'),
    className: 'form-group-w-50',
  },
};

export const validatedInputField = ({
  required,
  changeMethods,
  getValidation,
  validationErrors,
  db,
  field,
  isValidating,
}: FieldPropTypes) => {
  const text: Partial<FieldText> = FIELD_TEXT_MAP[field] ?? {};
  return (
    <ValidatedInput
      id={field}
      name={field}
      required={required}
      isValidating={isValidating}
      value={db?.parameters?.[field as keyof DatabaseParameters]}
      validationMethods={{ onBlur: getValidation }}
      errorMessage={validationErrors?.[field]}
      placeholder={text.placeholder}
      helpText={text.helpText}
      hasTooltip={!!text.tooltip}
      tooltipText={text.tooltip}
      label={text.label || field}
      onChange={changeMethods.onParametersChange}
      className={text.className || field}
    />
  );
};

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
import {
  Form,
  FormItem,
  Input,
  FormInstance,
} from '@superset-ui/core/components';
import { Typography } from '@superset-ui/core/components/Typography';
import { slugifyTitle } from 'src/dashboard/util/tabUrlNames';
import { ModalFormField } from 'src/components/Modal';
import { ValidationObject } from 'src/components/Modal/useModalValidation';

/**
 * Whether the dashboard URL would read this slug as an ID instead: the
 * server's `id_or_slug_filter` treats an integer or anything Python's
 * `uuid.UUID` parses (hyphens optional, a `0x` prefix allowed) as one, so
 * such a slug would open another dashboard.
 */
const readsAsDashboardId = (slug: string) =>
  /^\d+$/.test(slug) ||
  /^(?:[0-9a-f]{32}|0x[0-9a-f]{30})$/.test(slug.replace(/-/g, ''));

interface BasicInfoSectionProps {
  form: FormInstance;
  validationStatus: ValidationObject;
}

const BasicInfoSection = ({
  form,
  validationStatus,
}: BasicInfoSectionProps) => {
  const titleValue = form.getFieldValue('title');
  const watchedTitle = Form.useWatch('title');
  const watchedSlug = Form.useWatch('slug');
  // Slugs stay optional; a readable one is only suggested from the title
  const titleSlug = slugifyTitle(watchedTitle);
  const suggestedSlug =
    watchedSlug?.trim() || readsAsDashboardId(titleSlug) ? '' : titleSlug;
  const hasError =
    validationStatus.basic?.hasErrors &&
    (!titleValue || titleValue.trim().length === 0);

  return (
    <>
      <ModalFormField
        label={t('Name')}
        required
        testId="dashboard-name-field"
        error={hasError ? t('Dashboard name is required') : undefined}
      >
        <FormItem
          name="title"
          noStyle
          rules={[
            {
              required: true,
              message: t('Dashboard name is required'),
              whitespace: true,
            },
          ]}
        >
          <Input
            placeholder={t('The display name of your dashboard')}
            data-test="dashboard-title-input"
            type="text"
          />
        </FormItem>
      </ModalFormField>
      <ModalFormField
        label={t('URL Slug')}
        testId="dashboard-slug-field"
        bottomSpacing={false}
      >
        <FormItem name="slug" noStyle>
          <Input
            placeholder={t('A readable URL for your dashboard')}
            data-test="dashboard-slug-input"
            type="text"
          />
        </FormItem>
        {suggestedSlug && (
          <Typography.Link
            data-test="dashboard-slug-suggestion"
            onClick={() => form.setFieldsValue({ slug: suggestedSlug })}
          >
            {t('Use suggested slug: %s', suggestedSlug)}
          </Typography.Link>
        )}
      </ModalFormField>
      <ModalFormField
        label={t('Description')}
        testId="dashboard-description-field"
        bottomSpacing={false}
      >
        <FormItem name="description" noStyle>
          <Input.TextArea
            placeholder={t('A description for your dashboard')}
            data-test="dashboard-description-input"
          />
        </FormItem>
      </ModalFormField>
    </>
  );
};

export default BasicInfoSection;

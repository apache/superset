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
import { useEffect, useState } from 'react';
import { t } from '@apache-superset/core/translation';
import { SupersetClient } from '@superset-ui/core';

export interface UploadFormat {
  id: string;
  name: string;
  extensions: string[];
}

interface UploadFormatsResponse {
  result: UploadFormat[];
}

export const isBuiltInUploadFormat = (
  id: string,
): id is 'csv' | 'excel' | 'columnar' =>
  id === 'csv' || id === 'excel' || id === 'columnar';

export function useUploadFormats(canUpload: boolean): UploadFormat[] {
  const [formats, setFormats] = useState<UploadFormat[]>([]);

  useEffect(() => {
    if (!canUpload) {
      setFormats([]);
      return undefined;
    }
    const controller = new AbortController();
    SupersetClient.get({
      endpoint: '/api/v1/database/upload_formats/',
      signal: controller.signal,
    })
      .then(({ json }) => {
        if (!controller.signal.aborted) {
          const { result } = json as UploadFormatsResponse;
          setFormats(result.filter(format => format.extensions.length > 0));
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) {
          setFormats([]);
        }
      });
    return () => controller.abort();
  }, [canUpload]);

  return canUpload ? formats : [];
}

export function uploadMenuLabel(format: UploadFormat, navbar = false) {
  // Keep the established translations for built-in menu entries.
  switch (format.id) {
    case 'csv':
      return navbar ? t('Upload CSV to database') : t('Upload CSV');
    case 'excel':
      return navbar ? t('Upload Excel to database') : t('Upload Excel');
    case 'columnar':
      return navbar
        ? t('Upload Columnar file to database')
        : t('Upload Columnar');
    default:
      return navbar
        ? t('Upload %(format)s to database', { format: format.name })
        : t('Upload %(format)s', { format: format.name });
  }
}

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
import { Label, Tooltip } from '@superset-ui/core/components';
import type Subject from 'src/types/Subject';
import { SubjectPile } from 'src/features/subjects/SubjectPile';

export function ViewersCell({
  viewers = [],
  published = true,
}: {
  viewers?: Subject[];
  published?: boolean;
}) {
  if (viewers.length > 0) return <SubjectPile subjects={viewers} />;
  // Only published dashboards fall back to everyone with datasource access;
  // a draft without viewers stays limited to its editors.
  if (!published) return null;
  return (
    <Tooltip
      title={t(
        'No viewers are defined, so this is accessible to all users with appropriate datasource permissions.',
      )}
    >
      <Label>{t('All users')}</Label>
    </Tooltip>
  );
}

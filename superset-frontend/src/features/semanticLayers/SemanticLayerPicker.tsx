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
import { Alert } from '@apache-superset/core/components';
import {
  Button,
  Flex,
  IconButton,
  Select,
  Typography,
} from '@superset-ui/core/components';
import {
  providerLabel,
  providerLogo,
  type SemanticLayerType,
} from './providerDisplay';
import SemanticLayerSetupHelp, {
  getSemanticLayerDocsUrl,
} from './SemanticLayerSetupHelp';
import type { SemanticLayerTypeStatus } from './useSemanticLayerConnect';

/** More providers than this are also listed in a searchable select. */
export const FEATURED_TILE_LIMIT = 6;

interface SemanticLayerPickerProps {
  types: SemanticLayerType[];
  status: SemanticLayerTypeStatus;
  onSelect: (type: string) => void;
  onRetry: () => void;
}

function PickerContent({
  types,
  status,
  onSelect,
  onRetry,
}: SemanticLayerPickerProps) {
  if (status === 'loading')
    return (
      <div className="available">
        <Typography.Text type="secondary">
          <output>{t('Loading semantic layer types…')}</output>
        </Typography.Text>
      </div>
    );
  if (status === 'error')
    return (
      <Flex className="available" vertical gap="small" align="flex-start">
        <Alert
          type="error"
          role="alert"
          showIcon
          closable={false}
          message={t(
            'Unable to load semantic layer types. Try again or ask your administrator for help.',
          )}
        />
        <Button buttonStyle="secondary" onClick={onRetry}>
          {t('Try again')}
        </Button>
      </Flex>
    );
  if (types.length === 0)
    return (
      <div className="available">
        <Typography.Text type="secondary">
          <output>
            {t(
              'No semantic layer types are available. Ask your administrator to check the semantic layer setup for this deployment.',
            )}
          </output>
        </Typography.Text>
      </div>
    );
  return (
    <>
      <div className="preferred">
        {types.slice(0, FEATURED_TILE_LIMIT).map(type => (
          <IconButton
            key={type.id}
            className="preferred-item"
            buttonText={providerLabel(type)}
            altText={type.name}
            icon={providerLogo(type)}
            onClick={() => onSelect(type.id)}
          />
        ))}
      </div>
      {types.length > FEATURED_TILE_LIMIT && (
        <div className="available">
          <h4 className="available-label">
            {t('Or choose from all semantic layer types')}
          </h4>
          <Select
            className="available-select"
            ariaLabel={t('Semantic layer type')}
            placeholder={t('Select a semantic layer type')}
            onChange={value => onSelect(value as string)}
            options={types.map(type => ({ value: type.id, label: type.name }))}
            showSearch
            getPopupContainer={() => document.body}
          />
        </div>
      )}
    </>
  );
}

/**
 * Step 1 for semantic layers, laid out like the database picker: a tile per
 * provider with the name and logo it declares, then a searchable list once
 * there are more providers than tiles.
 */
export default function SemanticLayerPicker(props: SemanticLayerPickerProps) {
  return (
    <>
      <PickerContent {...props} />
      {getSemanticLayerDocsUrl() && (
        <div className="available">
          <SemanticLayerSetupHelp />
        </div>
      )}
    </>
  );
}

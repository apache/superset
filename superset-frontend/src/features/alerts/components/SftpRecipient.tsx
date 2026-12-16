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
import { Alert } from '@apache-superset/core/components';
import { SupersetClient } from '@superset-ui/core';
import { Input, Select } from '@superset-ui/core/components';
import { StyledInputContainer } from '../AlertReportModal';
import { SftpServer } from '../types';

interface SftpRecipientProps {
  server: string;
  folder: string;
  supported: boolean;
  available: boolean;
  onChange: (changes: { recipients?: string; path?: string }) => void;
}

export default function SftpRecipient({
  server,
  folder,
  supported,
  available,
  onChange,
}: SftpRecipientProps) {
  const [servers, setServers] = useState<SftpServer[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadFailed, setLoadFailed] = useState(false);

  useEffect(() => {
    let cancelled = false;
    SupersetClient.get({ endpoint: '/api/v1/report/sftp_servers/' })
      .then(({ json }) => {
        if (!cancelled) setServers(json.result);
      })
      .catch(() => {
        if (!cancelled) setLoadFailed(true);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const isKnownServer = servers.some(({ key }) => key === server);
  const isRemovedServer =
    Boolean(server) && !loading && !loadFailed && !isKnownServer;
  const options = servers.map(({ key, label }) => ({
    value: key,
    label,
    disabled: false,
  }));
  if (server && !isKnownServer) {
    options.push({
      value: server,
      label: isRemovedServer ? t('%s (Unavailable)', server) : server,
      disabled: isRemovedServer,
    });
  }

  return (
    <>
      {!supported && (
        <Alert
          type="warning"
          message={t(
            'SFTP delivery requires a report in PNG, PDF, CSV or Excel format. Dashboards only support PNG and PDF.',
          )}
        />
      )}
      {available && isRemovedServer && (
        <Alert
          type="warning"
          message={t(
            'This SFTP server is no longer configured. Choose another server or contact your administrator.',
          )}
        />
      )}
      {!available && (
        <Alert
          type="warning"
          message={t(
            'SFTP delivery is not configured. Contact your administrator.',
          )}
        />
      )}
      {loadFailed && (
        <Alert
          type="error"
          message={t('Unable to load SFTP servers. Try reopening this dialog.')}
        />
      )}
      <div className="inline-container">
        <StyledInputContainer>
          <div className="control-label">
            {t('SFTP server')}
            <span className="required">*</span>
          </div>
          <div className="input-container">
            <Select
              ariaLabel={t('SFTP server')}
              placeholder={t('Select an SFTP server')}
              options={options}
              value={server || undefined}
              onChange={(value: string) => onChange({ recipients: value })}
              loading={loading}
              disabled={loadFailed}
              showSearch
            />
          </div>
        </StyledInputContainer>
      </div>
      <div className="inline-container">
        <StyledInputContainer>
          <div className="control-label">{t('Folder')}</div>
          <div className="input-container">
            <Input
              aria-label={t('Folder')}
              placeholder={t('For example, daily/sales')}
              value={folder}
              onChange={event => onChange({ path: event.target.value })}
            />
          </div>
          <div className="input-container">
            <div className="helper">
              {t('A missing folder is created on the server')}
            </div>
          </div>
        </StyledInputContainer>
      </div>
    </>
  );
}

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
import { styled } from '@apache-superset/core/theme';
import {
  Button,
  Flex,
  Popover,
  Typography,
} from '@superset-ui/core/components';
import { CopyToClipboard } from 'src/components/CopyToClipboard';
import { getConnectionAlert } from 'src/views/CRUD/hooks';

const Note = styled.div`
  padding: ${({ theme }) => `${theme.sizeUnit * 3}px ${theme.sizeUnit * 4}px 0`};
  font-size: ${({ theme }) => theme.fontSizeSM}px;

  .ant-typography,
  .ant-btn {
    font-size: inherit;
  }

  .ant-btn {
    padding: 0;
    height: auto;
    font-weight: ${({ theme }) => theme.fontWeightNormal};
  }
`;

const PopoverBody = styled.div`
  max-width: ${({ theme }) => theme.sizeUnit * 70}px;
`;

const IpList = styled.ul`
  margin: ${({ theme }) => theme.sizeUnit * 2}px 0;
  padding: 0;
  list-style: none;
  font-family: ${({ theme }) => theme.fontFamilyCode};
`;

export const regionalIpAddresses = (
  hostname = window.location.hostname,
): string[] => {
  const regionalIPs: Record<string, string | string[]> =
    getConnectionAlert()?.REGIONAL_IPS || {};
  // As in earlier releases, every key (``default`` included) is a hostname
  // pattern and the last match wins, so existing configurations keep
  // showing the same addresses.
  let ipRange: string | string[] = regionalIPs.default ?? '';
  Object.entries(regionalIPs).forEach(([region, range]) => {
    if (hostname.match(new RegExp(region))) ipRange = range;
  });
  // Addresses are separated by " / ", commas or new lines; a bare "/" belongs
  // to a CIDR range such as 203.0.113.0/24.
  return [ipRange]
    .flat()
    .join('\n')
    .split(/\s+\/\s+|[,\n]/)
    .map(ip => ip.trim())
    .filter(Boolean);
};

/**
 * One quiet line on the connection form whose link opens the network addresses
 * to allow, from `DB_CONNECTION_ALERTS` in `superset_text.yml`. The older
 * `message` and `description` keys still work as the popover title and text.
 * Without any addresses, the note is just the text, as the old alert was.
 */
export default function NetworkAccessNote() {
  const alert = getConnectionAlert()?.DEFAULT;
  if (!alert) return null;
  const ips = regionalIpAddresses();
  if (!ips.length) {
    const text = alert.lead || alert.description || alert.message;
    return text ? (
      <Note>
        <Typography.Text type="secondary">{text}</Typography.Text>
      </Note>
    ) : null;
  }

  const content = (
    <PopoverBody>
      <Typography.Text type="secondary">
        {alert.popover_description ||
          alert.description ||
          t('Allow these addresses in your firewall or network policy.')}
      </Typography.Text>
      <IpList aria-label={t('IP addresses')}>
        {ips.map(ip => (
          <li key={ip}>{ip}</li>
        ))}
      </IpList>
      <CopyToClipboard
        text={ips.join('\n')}
        shouldShowText={false}
        wrapped={false}
        hideTooltip
        copyNode={
          <Button buttonStyle="secondary" buttonSize="small">
            {t('Copy IP addresses')}
          </Button>
        }
      />
    </PopoverBody>
  );

  return (
    <Note>
      <Flex gap={4} align="center" wrap>
        <Typography.Text type="secondary">
          {alert.lead || t('Using a firewall?')}
        </Typography.Text>
        <Popover
          content={content}
          trigger="click"
          placement="bottomLeft"
          title={
            alert.popover_title || alert.message || t('IP addresses to allow')
          }
        >
          <Button buttonStyle="link">
            {alert.link || t('Show the IP addresses to allow')}
          </Button>
        </Popover>
      </Flex>
    </Note>
  );
}

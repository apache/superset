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
import rison from 'rison';
import { waitFor } from '@testing-library/react';
import { getItem, LocalStorageKeys } from 'src/utils/localStorageHelpers';
import { SupersetClient } from '@superset-ui/core';
import { Chart } from 'src/types/Chart';
import { onDeferred } from 'src/core/deferredWrites';
import type { Dashboard } from 'src/views/CRUD/types';
import {
  checkUploadExtensions,
  handleChartDelete,
  handleDashboardDelete,
  getAlreadyExists,
  getEncryptedExtraFieldsNeeded,
  getFilteredChartsandDashboards,
  getFilterValues,
  getPasswordsNeeded,
  getSSHPasswordsNeeded,
  getSSHPrivateKeysNeeded,
  getSSHPrivateKeyPasswordsNeeded,
  getTimeRangeAdjustments,
  getTimeRangeAdjustmentsFingerprint,
  getUnknownFields,
  hasTerminalValidation,
  isTimeRangeAdjustments,
  isAlreadyExists,
  isNavigationHandledByLink,
  isNeedsEncryptedExtraField,
  isNeedsPassword,
  isNeedsSSHPassword,
  isNeedsSSHPrivateKey,
  isNeedsSSHPrivateKeyPassword,
} from 'src/views/CRUD/utils';
import { User } from 'src/types/bootstrapTypes';
import { WelcomeTable } from 'src/features/home/types';
import { Filter, TableTab } from './types';

const terminalErrors = {
  errors: [
    {
      message: 'Error importing database',
      error_type: 'GENERIC_COMMAND_ERROR',
      level: 'warning',
      extra: {
        'metadata.yaml': { type: ['Must be equal to Database.'] },
        issue_codes: [
          {
            code: 1010,
            message:
              'Issue 1010 - Superset encountered an error while running a command.',
          },
        ],
      },
    },
  ],
};

const terminalErrorsWithOnlyIssuesCode = {
  errors: [
    {
      message: 'Error importing database',
      error_type: 'GENERIC_COMMAND_ERROR',
      level: 'warning',
      extra: {
        issue_codes: [
          {
            code: 1010,
            message:
              'Issue 1010 - Superset encountered an error while running a command.',
          },
        ],
      },
    },
  ],
};

const overwriteNeededErrors = {
  errors: [
    {
      message: 'Error importing database',
      error_type: 'GENERIC_COMMAND_ERROR',
      level: 'warning',
      extra: {
        'databases/imported_database.yaml':
          'Database already exists and `overwrite=true` was not passed',
        issue_codes: [
          {
            code: 1010,
            message:
              'Issue 1010 - Superset encountered an error while running a command.',
          },
        ],
      },
    },
  ],
};

const passwordNeededErrors = {
  errors: [
    {
      message: 'Error importing database',
      error_type: 'GENERIC_COMMAND_ERROR',
      level: 'warning',
      extra: {
        'databases/imported_database.yaml': {
          _schema: ['Must provide a password for the database'],
        },
        issue_codes: [
          {
            code: 1010,
            message:
              'Issue 1010 - Superset encountered an error while running a command.',
          },
        ],
      },
    },
  ],
};

const sshTunnelPasswordNeededErrors = {
  errors: [
    {
      message: 'Error importing database',
      error_type: 'GENERIC_COMMAND_ERROR',
      level: 'warning',
      extra: {
        'databases/imported_database.yaml': {
          _schema: ['Must provide a password for the ssh tunnel'],
        },
        issue_codes: [
          {
            code: 1010,
            message:
              'Issue 1010 - Superset encountered an error while running a command.',
          },
        ],
      },
    },
  ],
};

const sshTunnelPrivateKeyNeededErrors = {
  errors: [
    {
      message: 'Error importing database',
      error_type: 'GENERIC_COMMAND_ERROR',
      level: 'warning',
      extra: {
        'databases/imported_database.yaml': {
          _schema: ['Must provide a private key for the ssh tunnel'],
        },
        issue_codes: [
          {
            code: 1010,
            message:
              'Issue 1010 - Superset encountered an error while running a command.',
          },
        ],
      },
    },
  ],
};

const sshTunnelPrivateKeyPasswordNeededErrors = {
  errors: [
    {
      message: 'Error importing database',
      error_type: 'GENERIC_COMMAND_ERROR',
      level: 'warning',
      extra: {
        'databases/imported_database.yaml': {
          _schema: ['Must provide a private key password for the ssh tunnel'],
        },
        issue_codes: [
          {
            code: 1010,
            message:
              'Issue 1010 - Superset encountered an error while running a command.',
          },
        ],
      },
    },
  ],
};

const encryptedExtraFieldNeededErrors = {
  errors: [
    {
      message: 'Error importing database',
      error_type: 'GENERIC_COMMAND_ERROR',
      level: 'warning',
      extra: {
        'databases/imported_database.yaml': {
          _schema: [
            'Must provide value for masked_encrypted_extra field: $.credentials_info.private_key (Service Account Private Key)',
          ],
        },
        issue_codes: [
          {
            code: 1010,
            message:
              'Issue 1010 - Superset encountered an error while running a command.',
          },
        ],
      },
    },
  ],
};

const multipleEncryptedExtraFieldsNeededErrors = {
  errors: [
    {
      message: 'Error importing database',
      error_type: 'GENERIC_COMMAND_ERROR',
      level: 'warning',
      extra: {
        'databases/snowflake_db.yaml': {
          _schema: [
            'Must provide value for masked_encrypted_extra field: $.auth_params.privatekey_body (Private Key Body)',
            'Must provide value for masked_encrypted_extra field: $.auth_params.privatekey_pass (Private Key Password)',
          ],
        },
        issue_codes: [
          {
            code: 1010,
            message:
              'Issue 1010 - Superset encountered an error while running a command.',
          },
        ],
      },
    },
  ],
};

const encryptedExtraFieldNoLabelErrors = {
  errors: [
    {
      message: 'Error importing database',
      error_type: 'GENERIC_COMMAND_ERROR',
      level: 'warning',
      extra: {
        'databases/imported_database.yaml': {
          _schema: [
            'Must provide value for masked_encrypted_extra field: $.some.field',
          ],
        },
        issue_codes: [
          {
            code: 1010,
            message:
              'Issue 1010 - Superset encountered an error while running a command.',
          },
        ],
      },
    },
  ],
};

test('identifies clicks a link has already navigated', () => {
  document.body.innerHTML = `
    <div id="card">
      <a id="cover" href="/explore/?slice_id=1"><img id="thumbnail" alt="" /></a>
      <span id="title">Chart</span>
      <a id="anchorWithoutHref"><span id="inertLabel">Label</span></a>
    </div>
  `;
  const target = (id: string) => ({ target: document.getElementById(id) });

  // the link itself and anything nested inside it
  expect(isNavigationHandledByLink(target('cover'))).toBe(true);
  expect(isNavigationHandledByLink(target('thumbnail'))).toBe(true);

  // the rest of the card still navigates through its own click handler
  expect(isNavigationHandledByLink(target('title'))).toBe(false);
  expect(isNavigationHandledByLink(target('card'))).toBe(false);

  // an anchor with no href does not navigate, so it must not suppress the card
  expect(isNavigationHandledByLink(target('anchorWithoutHref'))).toBe(false);
  expect(isNavigationHandledByLink(target('inertLabel'))).toBe(false);

  // targets that are not elements
  expect(isNavigationHandledByLink({ target: null })).toBe(false);
  expect(
    isNavigationHandledByLink({ target: document.createTextNode('text') }),
  ).toBe(false);

  document.body.innerHTML = '';
});

test('identifies error payloads indicating that password is needed', () => {
  let needsPassword;

  needsPassword = isNeedsPassword({
    _schema: ['Must provide a password for the database'],
  });
  expect(needsPassword).toBe(true);

  needsPassword = isNeedsPassword(
    'Database already exists and `overwrite=true` was not passed',
  );
  expect(needsPassword).toBe(false);

  needsPassword = isNeedsPassword({ type: ['Must be equal to Database.'] });
  expect(needsPassword).toBe(false);
});

test('identifies error payloads indicating that ssh_tunnel password is needed', () => {
  let needsSSHTunnelPassword;

  needsSSHTunnelPassword = isNeedsSSHPassword({
    _schema: ['Must provide a password for the ssh tunnel'],
  });
  expect(needsSSHTunnelPassword).toBe(true);

  needsSSHTunnelPassword = isNeedsSSHPassword(
    'Database already exists and `overwrite=true` was not passed',
  );
  expect(needsSSHTunnelPassword).toBe(false);

  needsSSHTunnelPassword = isNeedsSSHPassword({
    type: ['Must be equal to Database.'],
  });
  expect(needsSSHTunnelPassword).toBe(false);
});

test('identifies error payloads indicating that ssh_tunnel private_key is needed', () => {
  let needsSSHTunnelPrivateKey;

  needsSSHTunnelPrivateKey = isNeedsSSHPrivateKey({
    _schema: ['Must provide a private key for the ssh tunnel'],
  });
  expect(needsSSHTunnelPrivateKey).toBe(true);

  needsSSHTunnelPrivateKey = isNeedsSSHPrivateKey(
    'Database already exists and `overwrite=true` was not passed',
  );
  expect(needsSSHTunnelPrivateKey).toBe(false);

  needsSSHTunnelPrivateKey = isNeedsSSHPrivateKey({
    type: ['Must be equal to Database.'],
  });
  expect(needsSSHTunnelPrivateKey).toBe(false);
});

test('identifies error payloads indicating that ssh_tunnel private_key_password is needed', () => {
  let needsSSHTunnelPrivateKeyPassword;

  needsSSHTunnelPrivateKeyPassword = isNeedsSSHPrivateKeyPassword({
    _schema: ['Must provide a private key password for the ssh tunnel'],
  });
  expect(needsSSHTunnelPrivateKeyPassword).toBe(true);

  needsSSHTunnelPrivateKeyPassword = isNeedsSSHPrivateKeyPassword(
    'Database already exists and `overwrite=true` was not passed',
  );
  expect(needsSSHTunnelPrivateKeyPassword).toBe(false);

  needsSSHTunnelPrivateKeyPassword = isNeedsSSHPrivateKeyPassword({
    type: ['Must be equal to Database.'],
  });
  expect(needsSSHTunnelPrivateKeyPassword).toBe(false);
});

test('identifies error payloads indicating that overwrite confirmation is needed', () => {
  let alreadyExists;

  alreadyExists = isAlreadyExists(
    'Database already exists and `overwrite=true` was not passed',
  );
  expect(alreadyExists).toBe(true);

  alreadyExists = isAlreadyExists({
    _schema: ['Must provide a password for the database'],
  });
  expect(alreadyExists).toBe(false);

  alreadyExists = isAlreadyExists({ type: ['Must be equal to Database.'] });
  expect(alreadyExists).toBe(false);
});

test('extracts DB configuration files that need passwords', () => {
  const passwordsNeeded = getPasswordsNeeded(passwordNeededErrors.errors);
  expect(passwordsNeeded).toEqual(['databases/imported_database.yaml']);
});

test('extracts DB configuration files that need ssh_tunnel passwords', () => {
  const sshPasswordsNeeded = getSSHPasswordsNeeded(
    sshTunnelPasswordNeededErrors.errors,
  );
  expect(sshPasswordsNeeded).toEqual(['databases/imported_database.yaml']);
});

test('extracts DB configuration files that need ssh_tunnel private_keys', () => {
  const sshPrivateKeysNeeded = getSSHPrivateKeysNeeded(
    sshTunnelPrivateKeyNeededErrors.errors,
  );
  expect(sshPrivateKeysNeeded).toEqual(['databases/imported_database.yaml']);
});

test('extracts DB configuration files that need ssh_tunnel private_key_passwords', () => {
  const sshPrivateKeyPasswordsNeeded = getSSHPrivateKeyPasswordsNeeded(
    sshTunnelPrivateKeyPasswordNeededErrors.errors,
  );
  expect(sshPrivateKeyPasswordsNeeded).toEqual([
    'databases/imported_database.yaml',
  ]);
});

test('extracts files that need overwrite confirmation', () => {
  const alreadyExists = getAlreadyExists(overwriteNeededErrors.errors);
  expect(alreadyExists).toEqual(['databases/imported_database.yaml']);
});

test('detects if the error message is terminal or if it requires uses intervention', () => {
  let isTerminal;

  isTerminal = hasTerminalValidation(terminalErrors.errors);
  expect(isTerminal).toBe(true);

  isTerminal = hasTerminalValidation(overwriteNeededErrors.errors);
  expect(isTerminal).toBe(false);

  isTerminal = hasTerminalValidation(passwordNeededErrors.errors);
  expect(isTerminal).toBe(false);

  isTerminal = hasTerminalValidation(sshTunnelPasswordNeededErrors.errors);
  expect(isTerminal).toBe(false);

  isTerminal = hasTerminalValidation(sshTunnelPrivateKeyNeededErrors.errors);
  expect(isTerminal).toBe(false);

  isTerminal = hasTerminalValidation(
    sshTunnelPrivateKeyPasswordNeededErrors.errors,
  );
  expect(isTerminal).toBe(false);
});

test('error message is terminal when the "extra" field contains only the "issue_codes" key', () => {
  expect(hasTerminalValidation(terminalErrorsWithOnlyIssuesCode.errors)).toBe(
    true,
  );
});

test('does not ask for password when the import type is wrong', () => {
  const error = {
    errors: [
      {
        message: 'Error importing database',
        error_type: 'GENERIC_COMMAND_ERROR',
        level: 'warning',
        extra: {
          'metadata.yaml': {
            type: ['Must be equal to Database.'],
          },
          'databases/examples.yaml': {
            _schema: ['Must provide a password for the database'],
          },
          issue_codes: [
            {
              code: 1010,
              message:
                'Issue 1010 - Superset encountered an error while running a command.',
            },
          ],
        },
      },
    ],
  };
  expect(hasTerminalValidation(error.errors)).toBe(true);
});

test('identifies error payloads indicating that encrypted extra fields are needed', () => {
  expect(
    isNeedsEncryptedExtraField({
      _schema: [
        'Must provide value for masked_encrypted_extra field: $.credentials_info.private_key (Service Account Private Key)',
      ],
    }),
  ).toBe(true);

  expect(
    isNeedsEncryptedExtraField(
      'Database already exists and `overwrite=true` was not passed',
    ),
  ).toBe(false);

  expect(
    isNeedsEncryptedExtraField({ type: ['Must be equal to Database.'] }),
  ).toBe(false);

  expect(
    isNeedsEncryptedExtraField({
      _schema: ['Must provide a password for the database'],
    }),
  ).toBe(false);
});

test('extracts encrypted extra fields needed with path and label', () => {
  const result = getEncryptedExtraFieldsNeeded(
    encryptedExtraFieldNeededErrors.errors,
  );
  expect(result).toEqual([
    {
      fileName: 'databases/imported_database.yaml',
      fields: [
        {
          path: '$.credentials_info.private_key',
          label: 'Service Account Private Key',
        },
      ],
    },
  ]);
});

test('extracts multiple encrypted extra fields from a single file', () => {
  const result = getEncryptedExtraFieldsNeeded(
    multipleEncryptedExtraFieldsNeededErrors.errors,
  );
  expect(result).toEqual([
    {
      fileName: 'databases/snowflake_db.yaml',
      fields: [
        { path: '$.auth_params.privatekey_body', label: 'Private Key Body' },
        {
          path: '$.auth_params.privatekey_pass',
          label: 'Private Key Password',
        },
      ],
    },
  ]);
});

test('falls back to path as label when no parenthetical label is present', () => {
  const result = getEncryptedExtraFieldsNeeded(
    encryptedExtraFieldNoLabelErrors.errors,
  );
  expect(result).toEqual([
    {
      fileName: 'databases/imported_database.yaml',
      fields: [{ path: '$.some.field', label: '$.some.field' }],
    },
  ]);
});

test('encrypted extra field errors are non-terminal', () => {
  expect(hasTerminalValidation(encryptedExtraFieldNeededErrors.errors)).toBe(
    false,
  );
});

test('successfully modified rison to encode correctly', () => {
  const problemCharacters = '& # ? ^ { } [ ] | " = + `';

  problemCharacters.split(' ').forEach(char => {
    const testObject = { test: char };

    const actualEncoding = rison.encode(testObject);
    const expectedEncoding = `(test:'${char}')`; // Ex: (test:'&')

    expect(actualEncoding).toEqual(expectedEncoding);
    expect(rison.decode(actualEncoding)).toEqual(testObject);
  });
});

test('checkUploadExtensions should return valid upload extensions', () => {
  const uploadExtensionTest = ['a', 'b', 'c'];
  const randomExtension = ['a', 'c'];
  const randomExtensionTwo = ['c'];
  const randomExtensionThree: Array<any> = [];
  expect(
    checkUploadExtensions(randomExtension, uploadExtensionTest),
  ).toBeTruthy();
  expect(
    checkUploadExtensions(randomExtensionTwo, uploadExtensionTest),
  ).toBeTruthy();
  expect(
    checkUploadExtensions(randomExtensionThree, uploadExtensionTest),
  ).toBeFalsy();
});

test('getFilterValues', () => {
  const userId = 1234;
  const mockUser: User = {
    firstName: 'foo',
    lastName: 'bar',
    username: 'baz',
    userId,
    isActive: true,
    isAnonymous: false,
  };
  const testCases: [
    TableTab,
    WelcomeTable,
    User | undefined,
    Filter[] | undefined,
    ReturnType<typeof getFilterValues>,
  ][] = [
    [
      TableTab.Mine,
      WelcomeTable.SavedQueries,
      mockUser,
      undefined,
      [
        {
          id: 'created_by',
          operator: 'rel_o_m',
          value: `${userId}`,
        },
      ],
    ],
    [
      TableTab.Favorite,
      WelcomeTable.SavedQueries,
      mockUser,
      undefined,
      [
        {
          id: 'id',
          operator: 'saved_query_is_fav',
          value: true,
        },
      ],
    ],
    [
      TableTab.Created,
      WelcomeTable.Charts,
      mockUser,
      undefined,
      [
        {
          id: 'created_by',
          operator: 'rel_o_m',
          value: `${userId}`,
        },
      ],
    ],
    [
      TableTab.Created,
      WelcomeTable.Dashboards,
      mockUser,
      undefined,
      [
        {
          id: 'created_by',
          operator: 'rel_o_m',
          value: `${userId}`,
        },
      ],
    ],
    [
      TableTab.Created,
      WelcomeTable.Recents,
      mockUser,
      undefined,
      [
        {
          id: 'created_by',
          operator: 'rel_o_m',
          value: `${userId}`,
        },
      ],
    ],
    [
      TableTab.Mine,
      WelcomeTable.Charts,
      mockUser,
      undefined,
      [
        {
          id: 'id',
          operator: 'is_editable',
          value: true,
        },
      ],
    ],
    [
      TableTab.Mine,
      WelcomeTable.Dashboards,
      mockUser,
      undefined,
      [
        {
          id: 'id',
          operator: 'is_editable',
          value: true,
        },
      ],
    ],
    [
      TableTab.Favorite,
      WelcomeTable.Dashboards,
      mockUser,
      undefined,
      [
        {
          id: 'id',
          operator: 'dashboard_is_favorite',
          value: true,
        },
      ],
    ],
    [
      TableTab.Favorite,
      WelcomeTable.Charts,
      mockUser,
      undefined,
      [
        {
          id: 'id',
          operator: 'chart_is_favorite',
          value: true,
        },
      ],
    ],
    [
      TableTab.Other,
      WelcomeTable.Charts,
      mockUser,
      [
        {
          col: 'created_by',
          opr: 'rel_o_m',
          value: 0,
        },
      ],
      [
        {
          id: 'created_by',
          operator: 'rel_o_m',
          value: 0,
        },
      ],
    ],
  ];
  testCases.forEach(testCase => {
    const [tab, welcomeTable, user, otherTabFilters, expectedValue] = testCase;
    expect(getFilterValues(tab, welcomeTable, user, otherTabFilters)).toEqual(
      expectedValue,
    );
  });
});

test('getFilteredChartsandDashboards shows the reason and returns no items on failure', async () => {
  const getSpy = jest.spyOn(SupersetClient, 'get').mockRejectedValue(
    new Response(JSON.stringify({ message: 'Access is denied' }), {
      status: 403,
    }),
  );
  const addDangerToast = jest.fn();
  try {
    await expect(
      getFilteredChartsandDashboards(addDangerToast, []),
    ).resolves.toEqual({ other: [] });
    expect(addDangerToast).toHaveBeenCalledTimes(1);
    expect(addDangerToast).toHaveBeenCalledWith(
      'There was an error fetching the filtered charts and dashboards: Access is denied',
    );
  } finally {
    getSpy.mockRestore();
  }
});

test('handleChartDelete surfaces the blocking alert/report names from a 422', async () => {
  const guardMessage =
    'There are associated alerts or reports: TC-081 rerun report';
  const deleteSpy = jest
    .spyOn(SupersetClient, 'delete')
    .mockRejectedValue(
      new Response(JSON.stringify({ message: guardMessage }), { status: 422 }),
    );
  const addDangerToast = jest.fn();
  try {
    handleChartDelete(
      { id: 1, slice_name: 'blocked chart' } as Chart,
      jest.fn(),
      addDangerToast,
      jest.fn(),
    );
    await waitFor(() => expect(addDangerToast).toHaveBeenCalledTimes(1));
    expect(addDangerToast.mock.calls[0][0]).toContain('TC-081 rerun report');
    expect(addDangerToast.mock.calls[0][0]).toContain('blocked chart');
  } finally {
    deleteSpy.mockRestore();
  }
});

test.each([true, false])(
  'chart delete remembers its type only after archive success (soft delete %s)',
  async enabled => {
    const previousFlags = window.featureFlags;
    window.featureFlags = { ...previousFlags, SOFT_DELETE: enabled };
    localStorage.removeItem(LocalStorageKeys.LastArchivedType);
    let completeDelete: ((response: Response) => void) | undefined;
    const deleteSpy = jest.spyOn(SupersetClient, 'delete').mockImplementation(
      () =>
        new Promise<Response>(resolve => {
          completeDelete = resolve;
        }),
    );
    const addSuccessToast = jest.fn();
    try {
      handleChartDelete(
        { id: 1, slice_name: 'Chart' } as Chart,
        addSuccessToast,
        jest.fn(),
        jest.fn(),
      );
      expect(getItem(LocalStorageKeys.LastArchivedType, null)).toBeNull();
      completeDelete?.(new Response());
      await waitFor(() => expect(addSuccessToast).toHaveBeenCalledTimes(1));
      expect(getItem(LocalStorageKeys.LastArchivedType, null)).toBe(
        enabled ? 'chart' : null,
      );
    } finally {
      deleteSpy.mockRestore();
      window.featureFlags = previousFlags;
      localStorage.removeItem(LocalStorageKeys.LastArchivedType);
    }
  },
);

test('treats import errors without extra metadata as terminal', () => {
  expect(hasTerminalValidation([{ message: 'Import failed' }])).toBe(true);
});

const adjustment = {
  kind: 'filter_default',
  dashboard: 'Sales',
  name: 'Date',
  field: 'default',
  old: null,
  new: 'Last week',
  old_label: 'No filter',
  new_label: 'Last week',
};

test('reads time range adjustments and their fingerprint from import errors', () => {
  const errors = [
    {
      message: 'Adjust',
      extra: {
        'dashboards/a.yaml': { time_range_adjustments: [adjustment] },
        time_range_adjustments_fingerprint: 'abc',
      },
    },
  ];

  expect(getTimeRangeAdjustments(errors)).toEqual([adjustment]);
  expect(getTimeRangeAdjustmentsFingerprint(errors)).toBe('abc');
  expect(hasTerminalValidation(errors)).toBe(false);
});

test('treats a fingerprint without changes as a prompt, not a failure', () => {
  const errors = [
    {
      message: 'No longer needed',
      extra: { time_range_adjustments_fingerprint: 'abc' },
    },
  ];

  expect(hasTerminalValidation(errors)).toBe(false);
  expect(getTimeRangeAdjustments(errors)).toEqual([]);
  expect(getTimeRangeAdjustmentsFingerprint(errors)).toBe('abc');
});

test('ignores malformed time range adjustment payloads', () => {
  const malformed = [
    { extra: { 'dashboards/a.yaml': { time_range_adjustments: [{}] } } },
    { extra: { 'dashboards/b.yaml': { time_range_adjustments: 'x' } } },
    { extra: { time_range_adjustments_fingerprint: 3 } },
    { extra: null },
    'error',
  ];

  expect(getTimeRangeAdjustments(malformed)).toEqual([]);
  expect(getTimeRangeAdjustmentsFingerprint(malformed)).toBeUndefined();
  expect(getTimeRangeAdjustments(undefined)).toEqual([]);
  expect(isTimeRangeAdjustments({ time_range_adjustments: [{}] })).toBe(false);
  expect(
    hasTerminalValidation([
      { extra: { 'dashboards/a.yaml': { time_range_adjustments: [{}] } } },
    ]),
  ).toBe(true);
});

test('getUnknownFields reads only the top-level unknown_fields lists', () => {
  expect(
    getUnknownFields([
      {
        message: 'Error importing dashboard',
        extra: {
          'databases/x.yaml': { cluster: ['Unknown field.'] },
          unknown_fields: [
            'databases/x.yaml: extra.cluster',
            'datasets/y.yaml: columns.2.foo',
          ],
        },
      },
      { message: 'Import failed' },
      { message: 'Import failed', extra: null },
    ]),
  ).toEqual([
    'databases/x.yaml: extra.cluster',
    'datasets/y.yaml: columns.2.foo',
  ]);
});

test.each([
  {
    name: 'unknown fields alone',
    fileErrors: {},
    terminal: false,
  },
  {
    name: 'unknown fields with already-exists and password errors',
    fileErrors: {
      'dashboards/z.yaml':
        'Dashboard already exists and `overwrite=true` was not passed',
      'databases/x.yaml': {
        _schema: ['Must provide a password for the database'],
      },
    },
    terminal: false,
  },
  {
    name: 'unknown fields with a real error in a file',
    fileErrors: {
      'databases/x.yaml': {
        database_name: ['Missing data for required field.'],
      },
    },
    terminal: true,
  },
])('hasTerminalValidation: $name -> $terminal', ({ fileErrors, terminal }) => {
  expect(
    hasTerminalValidation([
      {
        message: 'Error importing database',
        extra: {
          ...fileErrors,
          unknown_fields: ['databases/x.yaml: cluster'],
          issue_codes: [{ code: 1010, message: 'Issue 1010' }],
        },
      },
    ]),
  ).toBe(terminal);
});

// A write the server accepted without applying: `202` with `deferred: true`
// and no `result`. Nothing was archived, so the row is still there.
const heldDelete = {
  response: { status: 202 },
  json: {
    deferred: true,
    message: 'Delete saved as a draft. Nothing has been removed.',
    id: 21,
    count: 1,
  },
} as unknown as Response;

test('a held chart delete says so and does not remember an archive', async () => {
  const previousFlags = window.featureFlags;
  // With SOFT_DELETE off, `rememberArchivedType` is a no-op and asserting
  // that nothing was remembered would pass for the wrong reason.
  window.featureFlags = { ...previousFlags, SOFT_DELETE: true };
  localStorage.removeItem(LocalStorageKeys.LastArchivedType);
  const deleteSpy = jest
    .spyOn(SupersetClient, 'delete')
    .mockResolvedValue(heldDelete);
  const addSuccessToast = jest.fn();
  const refreshData = jest.fn();
  const heard: unknown[] = [];
  const subscription = onDeferred(write => heard.push(write));
  try {
    handleChartDelete(
      { id: 1, slice_name: 'Chart' } as Chart,
      addSuccessToast,
      jest.fn(),
      refreshData,
    );
    await waitFor(() => expect(addSuccessToast).toHaveBeenCalledTimes(1));

    expect(addSuccessToast).toHaveBeenCalledWith(
      'Delete saved as a draft. Nothing has been removed.',
    );
    // Remembering an archive is what sends the reader to an empty
    // Recently Archived for something that was never removed.
    expect(getItem(LocalStorageKeys.LastArchivedType, null)).toBeNull();
    expect(refreshData).toHaveBeenCalled();
    expect(heard).toHaveLength(1);
  } finally {
    subscription.dispose();
    deleteSpy.mockRestore();
    window.featureFlags = previousFlags;
  }
});

test('a held dashboard delete says so and does not remember an archive', async () => {
  const previousFlags = window.featureFlags;
  // With SOFT_DELETE off, `rememberArchivedType` is a no-op and asserting
  // that nothing was remembered would pass for the wrong reason.
  window.featureFlags = { ...previousFlags, SOFT_DELETE: true };
  localStorage.removeItem(LocalStorageKeys.LastArchivedType);
  const deleteSpy = jest
    .spyOn(SupersetClient, 'delete')
    .mockResolvedValue(heldDelete);
  const addSuccessToast = jest.fn();
  const heard: unknown[] = [];
  const subscription = onDeferred(write => heard.push(write));
  try {
    await handleDashboardDelete(
      { id: 1, dashboard_title: 'Dashboard' } as Dashboard,
      jest.fn(),
      addSuccessToast,
      jest.fn(),
    );

    expect(addSuccessToast).toHaveBeenCalledWith(
      'Delete saved as a draft. Nothing has been removed.',
    );
    expect(getItem(LocalStorageKeys.LastArchivedType, null)).toBeNull();
    expect(heard).toHaveLength(1);
  } finally {
    subscription.dispose();
    deleteSpy.mockRestore();
    window.featureFlags = previousFlags;
  }
});

test('an applied delete is unaffected by the deferred-write guard', async () => {
  const previousFlags = window.featureFlags;
  // With SOFT_DELETE off, `rememberArchivedType` is a no-op and asserting
  // that nothing was remembered would pass for the wrong reason.
  window.featureFlags = { ...previousFlags, SOFT_DELETE: true };
  localStorage.removeItem(LocalStorageKeys.LastArchivedType);
  const deleteSpy = jest
    .spyOn(SupersetClient, 'delete')
    .mockResolvedValue(new Response());
  const addSuccessToast = jest.fn();
  try {
    handleChartDelete(
      { id: 1, slice_name: 'Chart' } as Chart,
      addSuccessToast,
      jest.fn(),
      jest.fn(),
    );
    await waitFor(() => expect(addSuccessToast).toHaveBeenCalledTimes(1));
    expect(addSuccessToast.mock.calls[0][0]).toContain('Chart');
    expect(getItem(LocalStorageKeys.LastArchivedType, null)).not.toBeNull();
  } finally {
    deleteSpy.mockRestore();
    window.featureFlags = previousFlags;
  }
});

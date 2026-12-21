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
import { renderHook } from '@testing-library/react';
import { waitFor } from '@testing-library/dom';
import { SupersetClient, JsonResponse } from '@superset-ui/core';
import rison from 'rison';
import useDatasetsList from './useDatasetLists';

const mockAddDangerToast = jest.fn();
jest.mock('src/components/MessageToasts/actions', () => ({
  addDangerToast: (msg: string) => mockAddDangerToast(msg),
}));

// Shared test fixtures
const mockDb = {
  id: 1,
  database_name: 'test_db',
  editors: [1] as [number],
};

const mockDatasets = [
  { id: 1, table_name: 'table1', schema: 'public' },
  { id: 2, table_name: 'table2', schema: 'public' },
];

beforeEach(() => {
  jest.clearAllMocks();
});

afterEach(() => {
  jest.restoreAllMocks();
});

test('useDatasetsList fetches first page of datasets successfully', async () => {
  const getSpy = jest.spyOn(SupersetClient, 'get').mockResolvedValue({
    json: {
      count: 2,
      result: mockDatasets,
    },
  } as unknown as JsonResponse);

  const { result } = renderHook(() => useDatasetsList(mockDb, 'public'));

  await waitFor(() => {
    expect(result.current.datasets).toEqual(mockDatasets);
  });

  expect(result.current.datasetNames).toEqual(['table1', 'table2']);
  expect(getSpy).toHaveBeenCalledTimes(1);
});

test('useDatasetsList fetches multiple pages (pagination) until count reached', async () => {
  const page1Data = [
    { id: 1, table_name: 'table1', schema: 'public' },
    { id: 2, table_name: 'table2', schema: 'public' },
  ];
  const page2Data = [{ id: 3, table_name: 'table3', schema: 'public' }];

  const getSpy = jest
    .spyOn(SupersetClient, 'get')
    .mockResolvedValueOnce({
      json: {
        count: 3,
        result: page1Data,
      },
    } as unknown as JsonResponse)
    .mockResolvedValueOnce({
      json: {
        count: 3,
        result: page2Data,
      },
    } as unknown as JsonResponse);

  const { result } = renderHook(() => useDatasetsList(mockDb, 'public'));

  await waitFor(() => {
    expect(result.current.datasets).toEqual([...page1Data, ...page2Data]);
  });

  expect(result.current.datasetNames).toEqual(['table1', 'table2', 'table3']);
  expect(getSpy).toHaveBeenCalledTimes(2);
});

test('useDatasetsList extracts dataset names correctly', async () => {
  const getSpy = jest.spyOn(SupersetClient, 'get').mockResolvedValue({
    json: {
      count: 3,
      result: [
        { id: 1, table_name: 'users' },
        { id: 2, table_name: 'orders' },
        { id: 3, table_name: 'products' },
      ],
    },
  } as unknown as JsonResponse);

  const { result } = renderHook(() => useDatasetsList(mockDb, 'public'));

  await waitFor(() => {
    expect(result.current.datasetNames).toEqual([
      'users',
      'orders',
      'products',
    ]);
  });

  expect(getSpy).toHaveBeenCalledTimes(1);
});

test('useDatasetsList handles API 500 error gracefully', async () => {
  // Mock error - loop should break immediately
  const getSpy = jest
    .spyOn(SupersetClient, 'get')
    .mockRejectedValue(new Error('Internal Server Error'));

  const { result } = renderHook(() => useDatasetsList(mockDb, 'public'));

  await waitFor(() => {
    expect(mockAddDangerToast).toHaveBeenCalledWith(
      'There was an error fetching dataset',
    );
  });

  expect(result.current.datasets).toEqual([]);
  expect(result.current.datasetNames).toEqual([]);
  // Should only be called once - error causes break
  expect(getSpy).toHaveBeenCalledTimes(1);
});

test('useDatasetsList handles empty dataset response', async () => {
  const getSpy = jest.spyOn(SupersetClient, 'get').mockResolvedValue({
    json: {
      count: 0,
      result: [],
    },
  } as unknown as JsonResponse);

  const { result } = renderHook(() => useDatasetsList(mockDb, 'public'));

  await waitFor(() => {
    expect(getSpy).toHaveBeenCalledTimes(1);
  });

  expect(result.current.datasets).toEqual([]);
  expect(result.current.datasetNames).toEqual([]);
});

test('useDatasetsList stops pagination when results reach count', async () => {
  // First page returns 2 items, second page returns empty (no more results)
  const getSpy = jest
    .spyOn(SupersetClient, 'get')
    .mockResolvedValueOnce({
      json: {
        count: 2,
        result: [
          { id: 1, table_name: 'table1' },
          { id: 2, table_name: 'table2' },
        ],
      },
    } as unknown as JsonResponse)
    .mockResolvedValueOnce({
      json: {
        count: 2,
        result: [], // No more results
      },
    } as unknown as JsonResponse);

  const { result } = renderHook(() => useDatasetsList(mockDb, 'public'));

  await waitFor(() => {
    expect(result.current.datasets).toHaveLength(2);
  });

  expect(result.current.datasetNames).toEqual(['table1', 'table2']);
  // Should stop after results.length >= count
  expect(getSpy).toHaveBeenCalledTimes(1);
});

test('useDatasetsList resets datasets when schema changes', async () => {
  const getSpy = jest
    .spyOn(SupersetClient, 'get')
    .mockResolvedValueOnce({
      json: {
        count: 2,
        result: [
          { id: 1, table_name: 'public_table1' },
          { id: 2, table_name: 'public_table2' },
        ],
      },
    } as unknown as JsonResponse)
    .mockResolvedValueOnce({
      json: {
        count: 1,
        result: [{ id: 3, table_name: 'private_table1' }],
      },
    } as unknown as JsonResponse);

  const { result, rerender } = renderHook(
    ({ db, schema }) => useDatasetsList(db, schema),
    {
      initialProps: { db: mockDb, schema: 'public' },
    },
  );

  await waitFor(() => {
    expect(result.current.datasetNames).toEqual([
      'public_table1',
      'public_table2',
    ]);
  });

  // Change schema
  rerender({ db: mockDb, schema: 'private' });

  await waitFor(() => {
    // Should have new datasets from private schema
    expect(result.current.datasetNames).toEqual(['private_table1']);
  });

  expect(getSpy).toHaveBeenCalledTimes(2);
});

test('useDatasetsList handles network timeout gracefully', async () => {
  // Mock timeout/abort error (status: 0)
  const timeoutError = new Error('Network timeout') as Error & {
    status: number;
  };
  timeoutError.status = 0;

  const getSpy = jest
    .spyOn(SupersetClient, 'get')
    .mockRejectedValue(timeoutError);

  const { result } = renderHook(() => useDatasetsList(mockDb, 'public'));

  await waitFor(() => {
    expect(mockAddDangerToast).toHaveBeenCalledWith(
      'There was an error fetching dataset',
    );
  });

  expect(result.current.datasets).toEqual([]);
  expect(result.current.datasetNames).toEqual([]);
  // Should only be called once - error causes break
  expect(getSpy).toHaveBeenCalledTimes(1);
});

test('useDatasetsList breaks pagination loop on persistent API errors', async () => {
  // Mock API that always fails (persistent error)
  const getSpy = jest
    .spyOn(SupersetClient, 'get')
    .mockRejectedValue(new Error('Persistent server error'));

  const { result } = renderHook(() => useDatasetsList(mockDb, 'public'));

  await waitFor(() => {
    expect(mockAddDangerToast).toHaveBeenCalledWith(
      'There was an error fetching dataset',
    );
  });

  // Should only attempt once, then break (not infinite loop)
  expect(getSpy).toHaveBeenCalledTimes(1);
  expect(result.current.datasets).toEqual([]);
  expect(result.current.datasetNames).toEqual([]);
  expect(mockAddDangerToast).toHaveBeenCalledTimes(1);
});

test('useDatasetsList handles error on second page gracefully', async () => {
  // First page succeeds, second page fails
  const getSpy = jest
    .spyOn(SupersetClient, 'get')
    .mockResolvedValueOnce({
      json: {
        count: 3, // Indicates more data exists
        result: [{ id: 1, table_name: 'table1' }],
      },
    } as unknown as JsonResponse)
    .mockRejectedValue(new Error('Second page error'));

  const { result } = renderHook(() => useDatasetsList(mockDb, 'public'));

  await waitFor(() => {
    expect(mockAddDangerToast).toHaveBeenCalledWith(
      'There was an error fetching dataset',
    );
  });

  // Should have first page data, then stop on error
  expect(getSpy).toHaveBeenCalledTimes(2);
  expect(result.current.datasets).toHaveLength(1);
  expect(result.current.datasets[0].table_name).toBe('table1');
  expect(result.current.datasetNames).toEqual(['table1']);
  expect(mockAddDangerToast).toHaveBeenCalledTimes(1);
});

test('useDatasetsList skips fetching when schema is null or undefined', () => {
  const getSpy = jest.spyOn(SupersetClient, 'get');

  // Test with null schema
  const { result: resultNull, rerender } = renderHook(
    ({ db, schema }) => useDatasetsList(db, schema),
    { initialProps: { db: mockDb, schema: null as unknown as string } },
  );

  // Schema is null - should NOT call API
  expect(getSpy).not.toHaveBeenCalled();
  expect(resultNull.current.datasets).toEqual([]);
  expect(resultNull.current.datasetNames).toEqual([]);

  // Change to undefined - still should NOT call API
  rerender({ db: mockDb, schema: undefined as unknown as string });
  expect(getSpy).not.toHaveBeenCalled();
  expect(resultNull.current.datasets).toEqual([]);
  expect(resultNull.current.datasetNames).toEqual([]);
});

test('useDatasetsList skips fetching when db is undefined', () => {
  const getSpy = jest.spyOn(SupersetClient, 'get');

  const { result } = renderHook(() => useDatasetsList(undefined, 'public'));

  // db is undefined - should NOT call API
  expect(getSpy).not.toHaveBeenCalled();
  expect(result.current.datasets).toEqual([]);
  expect(result.current.datasetNames).toEqual([]);
});

test('useDatasetsList skips fetching when db.id is undefined', () => {
  const getSpy = jest.spyOn(SupersetClient, 'get');

  // Create db object without id property
  const dbWithoutId = {
    database_name: 'test_db',
    editors: [1] as [number],
  } as typeof mockDb;

  const { result } = renderHook(() => useDatasetsList(dbWithoutId, 'public'));

  // db.id is undefined - should NOT call API
  expect(getSpy).not.toHaveBeenCalled();
  expect(result.current.datasets).toEqual([]);
  expect(result.current.datasetNames).toEqual([]);
});

test('useDatasetsList fetches datasets for schema-less databases without schema filter', async () => {
  const schemalessDb = {
    id: 2,
    database_name: 'ydb',
    editors: [1] as [number],
    supports_schemas: false,
  };

  const getSpy = jest.spyOn(SupersetClient, 'get').mockResolvedValue({
    json: {
      count: 1,
      result: [{ id: 10, table_name: 'my_table', schema: null }],
    },
  } as unknown as JsonResponse);

  const { result } = renderHook(() => useDatasetsList(schemalessDb, null));

  await waitFor(() => {
    expect(result.current.datasets).toHaveLength(1);
  });

  expect(result.current.datasetNames).toEqual(['my_table']);
  expect(getSpy).toHaveBeenCalledTimes(1);

  // Verify the API was called without a schema filter
  const callArg = getSpy.mock.calls[0]?.[0]?.endpoint;
  expect(callArg).toBeDefined();

  const risonParam = new URL(callArg!, 'http://localhost').searchParams.get(
    'q',
  );
  expect(risonParam).toBeTruthy();
  const decoded = rison.decode(risonParam!) as {
    filters: Array<{ col: string; opr: string; value: unknown }>;
  };

  // Only database filter and sql filter — no schema filter
  const schemaFilter = decoded.filters.find(f => f.col === 'schema');
  expect(schemaFilter).toBeUndefined();

  const dbFilter = decoded.filters.find(f => f.col === 'database');
  expect(dbFilter).toEqual({ col: 'database', opr: 'rel_o_m', value: 2 });
});

test('useDatasetsList skips fetching when schema-less database id is undefined', () => {
  const getSpy = jest.spyOn(SupersetClient, 'get');

  const schemalessDb = {
    database_name: 'ydb',
    editors: [1] as [number],
    supports_schemas: false,
  };

  const { result } = renderHook(() => useDatasetsList(schemalessDb, null));

  // No db.id — should NOT call API even for schema-less DB
  expect(getSpy).not.toHaveBeenCalled();
  expect(result.current.datasets).toEqual([]);
});

test('useDatasetsList encodes schemas with spaces and special characters in endpoint URL', async () => {
  const getSpy = jest.spyOn(SupersetClient, 'get').mockResolvedValue({
    json: { count: 0, result: [] },
  } as unknown as JsonResponse);

  renderHook(() => useDatasetsList(mockDb, 'sales analytics'));

  await waitFor(() => {
    expect(getSpy).toHaveBeenCalledTimes(1);
  });

  // Verify API was called with encoded schema
  const callArg = getSpy.mock.calls[0]?.[0]?.endpoint;
  expect(callArg).toBeDefined();

  // Verify the encoded schema is present in the URL (double-encoded by rison)
  // Schema 'sales analytics' -> encodeURIComponent -> 'sales%20analytics' -> rison.encode_uri -> 'sales%2520analytics'
  expect(callArg).toContain('sales%2520analytics');

  // Decode rison to verify filter structure using URL parser
  // searchParams.get() already URL-decodes, so pass directly to rison.decode
  const risonParam = new URL(callArg!, 'http://localhost').searchParams.get(
    'q',
  );
  expect(risonParam).toBeTruthy();
  const decoded = rison.decode(risonParam!) as {
    filters: Array<{ col: string; opr: string; value: string }>;
  };

  // After rison decoding, the schema should be the encoded version (encodeURIComponent output)
  expect(decoded.filters[1]).toEqual({
    col: 'schema',
    opr: 'eq',
    value: 'sales%20analytics', // This is what encodeURIComponent produces
  });
});

test('useDatasetsList fetches datasets for an empty-string schema (e.g. Spanner default schema)', async () => {
  const getSpy = jest.spyOn(SupersetClient, 'get').mockResolvedValue({
    json: {
      count: 1,
      result: [{ id: 20, table_name: 'people', schema: '' }],
    },
  } as unknown as JsonResponse);

  const { result } = renderHook(() => useDatasetsList(mockDb, ''));

  await waitFor(() => {
    expect(result.current.datasetNames).toEqual(['people']);
  });

  expect(getSpy).toHaveBeenCalledTimes(1);

  const callArg = getSpy.mock.calls[0]?.[0]?.endpoint;
  expect(callArg).toBeDefined();

  const risonParam = new URL(callArg!, 'http://localhost').searchParams.get(
    'q',
  );
  expect(risonParam).toBeTruthy();
  const decoded = rison.decode(risonParam!) as {
    filters: Array<{ col: string; opr: string; value: unknown }>;
  };

  // The empty schema is still sent as a filter
  expect(decoded.filters.find(f => f.col === 'schema')).toEqual({
    col: 'schema',
    opr: 'eq',
    value: '',
  });
});

test('useDatasetsList only filters on catalog when one is selected', async () => {
  const getSpy = jest.spyOn(SupersetClient, 'get').mockResolvedValue({
    json: { count: 0, result: [] },
  } as unknown as JsonResponse);
  const catalogFilters = (call: number) => {
    const endpoint = getSpy.mock.calls[call]?.[0]?.endpoint;
    const { filters } = rison.decode(
      new URL(endpoint!, 'http://localhost').searchParams.get('q')!,
    ) as { filters: Array<{ col: string; value: unknown }> };
    return filters.filter(f => f.col === 'catalog');
  };

  const { rerender } = renderHook(
    ({ catalog }: { catalog: string | null }) =>
      useDatasetsList(mockDb, undefined, 0, catalog, true),
    { initialProps: { catalog: null as string | null } },
  );
  await waitFor(() => expect(getSpy).toHaveBeenCalledTimes(1));
  expect(catalogFilters(0)).toEqual([]);

  rerender({ catalog: 'main' });
  await waitFor(() => expect(getSpy).toHaveBeenCalledTimes(2));
  expect(catalogFilters(1)).toEqual([
    { col: 'catalog', opr: 'eq', value: 'main' },
  ]);
});

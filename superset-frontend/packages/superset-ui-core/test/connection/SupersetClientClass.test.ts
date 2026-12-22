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
import fetchMock from 'fetch-mock';
import { SupersetClientClass, ClientConfig, CallApi } from '@superset-ui/core';
import { LOGIN_GLOB } from './fixtures/constants';

beforeAll(() => fetchMock.mockGlobal());
afterAll(() => fetchMock.hardReset());

describe('SupersetClientClass', () => {
  beforeEach(() => {
    fetchMock.clearHistory().removeRoutes();
    fetchMock.get(LOGIN_GLOB, { result: '' }, { name: LOGIN_GLOB });
  });

  describe('new SupersetClientClass()', () => {
    test('fallback protocol to https when setting only host', () => {
      const client = new SupersetClientClass({ host: 'TEST-HOST' });
      expect(client.protocol).toEqual('https:');
      expect(client.host).toEqual('test-host');
    });
  });

  describe('.getUrl()', () => {
    let client = new SupersetClientClass();

    beforeEach(() => {
      client = new SupersetClientClass({
        protocol: 'https:',
        host: 'CONFIG_HOST',
      });
    });

    test('uses url if passed', () => {
      expect(
        client.getUrl({ url: 'myUrl', endpoint: 'blah', host: 'blah' }),
      ).toBe('myUrl');
    });

    test('constructs a valid url from config.protocol + host + endpoint if passed', () => {
      expect(client.getUrl({ endpoint: '/test', host: 'myhost' })).toBe(
        'https://myhost/test',
      );
      expect(client.getUrl({ endpoint: '/test', host: 'myhost/' })).toBe(
        'https://myhost/test',
      );
      expect(client.getUrl({ endpoint: 'test', host: 'myhost' })).toBe(
        'https://myhost/test',
      );
      expect(client.getUrl({ endpoint: '/test/test//', host: 'myhost/' })).toBe(
        'https://myhost/test/test//',
      );
    });

    test('constructs a valid url from config.host + endpoint if host is omitted', () => {
      expect(client.getUrl({ endpoint: '/test' })).toBe(
        'https://config_host/test',
      );
    });

    test('constructs a valid url if url, endpoint, and host are all empty and appRoot is defined', () => {
      client = new SupersetClientClass({
        protocol: 'https:',
        host: 'config_host',
        appRoot: '/prefix',
      });
      expect(client.getUrl()).toBe('https://config_host/prefix/');
    });

    test('does not throw if url, endpoint, and host are all empty', () => {
      client = new SupersetClientClass({ protocol: 'https:', host: '' });
      expect(client.getUrl()).toBe('https://localhost/');
    });
  });

  describe('.init()', () => {
    beforeEach(() => {
      fetchMock.removeRoute(LOGIN_GLOB);
      fetchMock.get(LOGIN_GLOB, { result: 1234 }, { name: LOGIN_GLOB });
    });
    afterEach(() => fetchMock.clearHistory().removeRoutes());

    test('calls api/v1/security/csrf_token/ when init() is called if no CSRF token is passed', async () => {
      // expect.assertions(1);
      await new SupersetClientClass().init();
      expect(fetchMock.callHistory.calls(LOGIN_GLOB)).toHaveLength(1);
    });

    test('does NOT call api/v1/security/csrf_token/ when init() is called if a CSRF token is passed', async () => {
      expect.assertions(1);
      await new SupersetClientClass({ csrfToken: 'abc' }).init();
      expect(fetchMock.callHistory.calls(LOGIN_GLOB)).toHaveLength(0);
    });

    test('getCSRFToken() returns existing csrfToken without fetching when already set', async () => {
      const client = new SupersetClientClass({ csrfToken: 'existing_token' });
      const token = await client.getCSRFToken();
      expect(token).toBe('existing_token');
      expect(fetchMock.callHistory.calls(LOGIN_GLOB)).toHaveLength(0);
    });

    test('getCSRFToken() calls fetchCSRFToken when csrfToken is not set (line 261 || branch)', async () => {
      const client = new SupersetClientClass({});
      const token = await client.getCSRFToken();
      expect(fetchMock.callHistory.calls(LOGIN_GLOB)).toHaveLength(1);
      expect(token).toBe(1234);
    });

    test('calls api/v1/security/csrf_token/ when init(force=true) is called even if a CSRF token is passed', async () => {
      expect.assertions(4);
      const initialToken = 'initial_token';
      const client = new SupersetClientClass({ csrfToken: initialToken });

      await client.init();
      expect(fetchMock.callHistory.calls(LOGIN_GLOB)).toHaveLength(0);
      expect(client.csrfToken).toBe(initialToken);

      await client.init(true);
      expect(fetchMock.callHistory.calls(LOGIN_GLOB)).toHaveLength(1);
      expect(client.csrfToken).not.toBe(initialToken);
    });

    test('throws if api/v1/security/csrf_token/ returns an error', async () => {
      expect.assertions(1);
      const rejectError = { status: 403 };
      fetchMock.removeRoute(LOGIN_GLOB);
      fetchMock.get(LOGIN_GLOB, { throws: rejectError }, { name: LOGIN_GLOB });

      let error;
      try {
        await new SupersetClientClass({}).init();
      } catch (err) {
        error = err;
      } finally {
        expect(error as typeof rejectError).toEqual(rejectError);
      }
    });

    const invalidCsrfTokenError = { error: 'Failed to fetch CSRF token' };

    test('throws if api/v1/security/csrf_token/ does not return a token', async () => {
      expect.assertions(1);
      fetchMock.modifyRoute(LOGIN_GLOB, { response: {} });

      let error;
      try {
        await new SupersetClientClass({}).init();
      } catch (err) {
        error = err;
      } finally {
        expect(error as typeof invalidCsrfTokenError).toEqual(
          invalidCsrfTokenError,
        );
      }
    });

    test('does not set csrfToken when json response is a non-object primitive (line 245 false branch)', async () => {
      expect.assertions(1);
      fetchMock.removeRoute(LOGIN_GLOB);
      // String '123' is used as raw body text; response.json() parses it to the
      // number 123, so typeof json === 'object' is false
      fetchMock.get(LOGIN_GLOB, '123', { name: LOGIN_GLOB });

      let error;
      try {
        await new SupersetClientClass({}).init();
      } catch (err) {
        error = err;
      } finally {
        expect(error as typeof invalidCsrfTokenError).toEqual(
          invalidCsrfTokenError,
        );
      }
    });

    test('does not set csrfToken if response is not json', async () => {
      expect.assertions(1);
      fetchMock.removeRoute(LOGIN_GLOB);
      fetchMock.get(LOGIN_GLOB, { response: '123' }, { name: LOGIN_GLOB });

      let error;
      try {
        await new SupersetClientClass({}).init();
      } catch (err) {
        error = err;
      } finally {
        expect(error as typeof invalidCsrfTokenError).toEqual(
          invalidCsrfTokenError,
        );
      }
    });
  });

  describe('.isAuthenticated()', () => {
    afterEach(() => fetchMock.clearHistory().removeRoutes());

    test('returns true if there is a token and false if not', async () => {
      expect.assertions(2);
      const client = new SupersetClientClass({});
      expect(client.isAuthenticated()).toBe(false);
      await client.init();
      expect(client.isAuthenticated()).toBe(true);
    });

    test('returns true if a token is passed at configuration', () => {
      expect.assertions(2);
      const clientWithoutToken = new SupersetClientClass({
        csrfToken: undefined,
      });
      const clientWithToken = new SupersetClientClass({ csrfToken: 'token' });
      expect(clientWithoutToken.isAuthenticated()).toBe(false);
      expect(clientWithToken.isAuthenticated()).toBe(true);
    });
  });

  describe('.ensureAuth()', () => {
    test(`returns a promise that rejects if .init() has not been called`, async () => {
      expect.assertions(2);

      const client = new SupersetClientClass({});
      let error;

      try {
        await client.ensureAuth();
      } catch (err) {
        error = err;
      } finally {
        expect(error).toEqual({ error: expect.any(String) });
      }
      expect(client.isAuthenticated()).toBe(false);
    });

    test('returns a promise that resolves if .init() resolves successfully', async () => {
      expect.assertions(1);

      const client = new SupersetClientClass({});
      await client.init();
      await client.ensureAuth();

      expect(client.isAuthenticated()).toBe(true);
    });

    test(`returns a promise that rejects if .init() is unsuccessful`, async () => {
      expect.assertions(4);

      const rejectValue = { status: 403 };
      fetchMock.removeRoutes();
      fetchMock.get(LOGIN_GLOB, { throws: rejectValue }, { name: LOGIN_GLOB });

      const client = new SupersetClientClass({});
      let error;
      let error2;

      try {
        await client.init();
      } catch (err) {
        error = err;
      } finally {
        expect(error).toEqual(expect.objectContaining(rejectValue));
        expect(client.isAuthenticated()).toBe(false);
        try {
          await client.ensureAuth();
        } catch (err) {
          error2 = err;
        } finally {
          expect(error2).toEqual(expect.objectContaining(rejectValue));
          expect(client.isAuthenticated()).toBe(false);
        }
      }

      // reset
      fetchMock.removeRoutes();
      fetchMock.get(
        LOGIN_GLOB,
        { result: 1234 },
        {
          name: LOGIN_GLOB,
        },
      );
    });
  });

  describe('requests', () => {
    afterEach(() => fetchMock.clearHistory().removeRoutes());

    const protocol = 'https:';
    const host = 'host';
    const mockGetEndpoint = '/get/url';
    const mockRequestEndpoint = '/request/url';
    const mockPostEndpoint = '/post/url';
    const mockPutEndpoint = '/put/url';
    const mockDeleteEndpoint = '/delete/url';
    const mockTextEndpoint = '/text/endpoint';
    const mockGetUrl = `${protocol}//${host}${mockGetEndpoint}`;
    const mockRequestUrl = `${protocol}//${host}${mockRequestEndpoint}`;
    const mockPostUrl = `${protocol}//${host}${mockPostEndpoint}`;
    const mockTextUrl = `${protocol}//${host}${mockTextEndpoint}`;
    const mockPutUrl = `${protocol}//${host}${mockPutEndpoint}`;
    const mockDeleteUrl = `${protocol}//${host}${mockDeleteEndpoint}`;
    const mockTextJsonResponse = '{ "value": 9223372036854775807 }';
    const mockPayload = { json: () => Promise.resolve('payload') };

    beforeEach(() => {
      fetchMock.get(mockGetUrl, mockPayload);
      fetchMock.post(mockPostUrl, mockPayload);
      fetchMock.put(mockPutUrl, mockPayload);
      fetchMock.delete(mockDeleteUrl, mockPayload);
      fetchMock.delete(mockRequestUrl, mockPayload);
      fetchMock.get(mockTextUrl, mockTextJsonResponse);
      fetchMock.post(mockTextUrl, mockTextJsonResponse);
    });

    test('checks for authentication before every get and post request', async () => {
      expect.assertions(6);

      const authSpy = jest.spyOn(SupersetClientClass.prototype, 'ensureAuth');
      const client = new SupersetClientClass({ protocol, host });

      await client.init();
      await client.get({ url: mockGetUrl });
      await client.post({ url: mockPostUrl });
      await client.put({ url: mockPutUrl });
      await client.delete({ url: mockDeleteUrl });
      await client.request({ url: mockRequestUrl, method: 'DELETE' });

      expect(fetchMock.callHistory.calls(mockGetUrl)).toHaveLength(1);
      expect(fetchMock.callHistory.calls(mockPostUrl)).toHaveLength(1);
      expect(fetchMock.callHistory.calls(mockDeleteUrl)).toHaveLength(1);
      expect(fetchMock.callHistory.calls(mockPutUrl)).toHaveLength(1);
      expect(fetchMock.callHistory.calls(mockRequestUrl)).toHaveLength(1);

      expect(authSpy).toHaveBeenCalledTimes(5);
      authSpy.mockRestore();
    });

    test('sets protocol, host, headers, mode, and credentials from config', async () => {
      expect.assertions(3);

      const clientConfig: ClientConfig = {
        host,
        protocol,
        mode: 'cors',
        credentials: 'include',
        headers: { my: 'header' },
      };

      const client = new SupersetClientClass(clientConfig);
      await client.init();
      await client.get({ url: mockGetUrl });

      const fetchRequest = fetchMock.callHistory.calls(mockGetUrl)[0]
        .options as CallApi;
      expect(fetchRequest.mode).toBe(clientConfig.mode);
      expect(fetchRequest.credentials).toBe(clientConfig.credentials);
      expect(fetchRequest.headers).toEqual(
        expect.objectContaining(
          clientConfig.headers,
        ) as typeof fetchRequest.headers,
      );
    });

    test('uses a guest token when provided', async () => {
      expect.assertions(2);

      const client = new SupersetClientClass({
        protocol,
        host,
        guestToken: 'abc123',
        guestTokenHeaderName: 'guestTokenHeader',
      });
      expect(client.getGuestToken()).toBe('abc123');

      await client.init();
      await client.get({ url: mockGetUrl });
      const fetchRequest = fetchMock.callHistory.calls(mockGetUrl)[0]
        .options as CallApi;
      expect(fetchRequest.headers).toEqual(
        expect.objectContaining({
          guesttokenheader: 'abc123',
        }),
      );
    });

    describe('.get()', () => {
      test('makes a request using url or endpoint', async () => {
        expect.assertions(2);

        const client = new SupersetClientClass({ protocol, host });
        await client.init();

        await client.get({ url: mockGetUrl });
        expect(fetchMock.callHistory.calls(mockGetUrl)).toHaveLength(1);

        await client.get({ endpoint: mockGetEndpoint });
        expect(fetchMock.callHistory.calls(mockGetUrl)).toHaveLength(2);
      });

      test('supports parsing a response as text', async () => {
        expect.assertions(2);
        const client = new SupersetClientClass({ protocol, host });
        await client.init();
        const { text } = await client.get({
          url: mockTextUrl,
          parseMethod: 'text',
        });
        expect(fetchMock.callHistory.calls(mockTextUrl)).toHaveLength(1);
        expect(text).toBe(mockTextJsonResponse);
      });

      test('allows overriding host, headers, mode, and credentials per-request', async () => {
        expect.assertions(3);

        const clientConfig: ClientConfig = {
          host,
          protocol,
          mode: 'cors',
          credentials: 'include',
          headers: { my: 'header' },
        };
        const overrideConfig: ClientConfig = {
          host: 'override_host',
          mode: 'no-cors',
          credentials: 'omit',
          headers: { my: 'override', another: 'header' },
        };

        const client = new SupersetClientClass(clientConfig);
        await client.init();
        await client.get({ url: mockGetUrl, ...overrideConfig });

        const fetchRequest = fetchMock.callHistory.calls(mockGetUrl)[0]
          .options as CallApi;
        expect(fetchRequest.mode).toBe(overrideConfig.mode);
        expect(fetchRequest.credentials).toBe(overrideConfig.credentials);
        expect(fetchRequest.headers).toEqual(
          expect.objectContaining(
            overrideConfig.headers,
          ) as typeof fetchRequest.headers,
        );
      });
    });

    describe('.post()', () => {
      test('makes a request using url or endpoint', async () => {
        expect.assertions(2);

        const client = new SupersetClientClass({ protocol, host });
        await client.init();

        await client.post({ url: mockPostUrl });
        expect(fetchMock.callHistory.calls(mockPostUrl)).toHaveLength(1);

        await client.post({ endpoint: mockPostEndpoint });
        expect(fetchMock.callHistory.calls(mockPostUrl)).toHaveLength(2);
      });

      test('allows overriding host, headers, mode, and credentials per-request', async () => {
        expect.assertions(3);
        const clientConfig: ClientConfig = {
          host,
          protocol,
          mode: 'cors',
          credentials: 'include',
          headers: { my: 'header' },
        };
        const overrideConfig: ClientConfig = {
          host: 'override_host',
          mode: 'no-cors',
          credentials: 'omit',
          headers: { my: 'override', another: 'header' },
        };

        const client = new SupersetClientClass(clientConfig);
        await client.init();
        await client.post({ url: mockPostUrl, ...overrideConfig });

        const fetchRequest = fetchMock.callHistory.calls(mockPostUrl)[0]
          .options as CallApi;

        expect(fetchRequest.mode).toBe(overrideConfig.mode);
        expect(fetchRequest.credentials).toBe(overrideConfig.credentials);
        expect(fetchRequest.headers).toEqual(
          expect.objectContaining(
            overrideConfig.headers,
          ) as typeof fetchRequest.headers,
        );
      });

      test('supports parsing a response as text', async () => {
        expect.assertions(2);
        const client = new SupersetClientClass({ protocol, host });
        await client.init();
        const { text } = await client.post({
          url: mockTextUrl,
          parseMethod: 'text',
        });
        expect(fetchMock.callHistory.calls(mockTextUrl)).toHaveLength(1);
        expect(text).toBe(mockTextJsonResponse);
      });

      test('passes postPayload key,values in the body', async () => {
        expect.assertions(3);

        const postPayload = { number: 123, array: [1, 2, 3] };
        const client = new SupersetClientClass({ protocol, host });
        await client.init();
        await client.post({ url: mockPostUrl, postPayload });

        const fetchRequest = fetchMock.callHistory.calls(mockPostUrl)[0]
          .options as CallApi;
        const formData = fetchRequest.body as FormData;

        expect(fetchMock.callHistory.calls(mockPostUrl)).toHaveLength(1);
        Object.entries(postPayload).forEach(([key, value]) => {
          expect(formData.get(key)).toBe(JSON.stringify(value));
        });
      });

      test('respects the stringify parameter for postPayload key,values', async () => {
        expect.assertions(3);

        const postPayload = { number: 123, array: [1, 2, 3] };
        const client = new SupersetClientClass({ protocol, host });
        await client.init();
        await client.post({ url: mockPostUrl, postPayload, stringify: false });

        const fetchRequest = fetchMock.callHistory.calls(mockPostUrl)[0]
          .options as CallApi;
        const formData = fetchRequest.body as FormData;

        expect(fetchMock.callHistory.calls(mockPostUrl)).toHaveLength(1);
        Object.entries(postPayload).forEach(([key, value]) => {
          expect(formData.get(key)).toBe(String(value));
        });
      });
    });
  });

  describe('when unauthorized', () => {
    let authSpy: jest.SpyInstance;
    let locationSpy: jest.SpyInstance;
    let mockHrefValue: string;
    const mockRequestUrl = 'https://host/get/url';
    const mockRequestPath = '/get/url';
    const mockRequestSearch = '?param=1&param=2';
    const mockHref = mockRequestUrl + mockRequestSearch;

    beforeEach(() => {
      mockHrefValue = mockHref;
      locationSpy = jest.spyOn(window, 'location', 'get').mockReturnValue({
        pathname: mockRequestPath,
        search: mockRequestSearch,
        get href() {
          return mockHrefValue;
        },
        set href(v: string) {
          mockHrefValue = v;
        },
      } as unknown as Location);
      authSpy = jest
        .spyOn(SupersetClientClass.prototype, 'ensureAuth')
        .mockImplementation();
      const rejectValue = { status: 401 };
      fetchMock.get(mockRequestUrl, () => Promise.reject(rejectValue));
    });

    afterEach(() => {
      authSpy.mockReset();
      locationSpy.mockRestore();
    });

    test('should redirect', async () => {
      const client = new SupersetClientClass({});

      let error;
      try {
        await client.request({ url: mockRequestUrl, method: 'GET' });
      } catch (err) {
        error = err;
      } finally {
        const redirectURL = window.location.href;
        expect(redirectURL).toBe(`/login?next=${encodeURIComponent(mockHref)}`);
        expect(
          new URL(redirectURL, 'https://host').searchParams.get('next'),
        ).toBe(mockHref);
        expect(error.status).toBe(401);
      }
    });

    test('should not redirect again if already on login page', async () => {
      const client = new SupersetClientClass({});

      mockHrefValue = '/login?next=something';
      locationSpy.mockReturnValue({
        get href() {
          return mockHrefValue;
        },
        set href(v: string) {
          mockHrefValue = v;
        },
        pathname: '/login',
        search: '?next=something',
      } as unknown as Location);

      let error;
      try {
        await client.request({ url: mockRequestUrl, method: 'GET' });
      } catch (err) {
        error = err;
      } finally {
        expect(window.location.href).toBe('/login?next=something');
        expect(error.status).toBe(401);
      }
    });
    test('does nothing if instructed to ignoreUnauthorized', async () => {
      const client = new SupersetClientClass({});

      let error;
      try {
        await client.request({
          url: mockRequestUrl,
          method: 'GET',
          ignoreUnauthorized: true,
        });
      } catch (err) {
        error = err;
      } finally {
        // unchanged href, no redirect
        expect(window.location.href).toBe(mockHref);
        expect(error.status).toBe(401);
      }
    });

    test('accepts an unauthorizedHandler to override redirect behavior', async () => {
      const unauthorizedHandler = jest.fn();
      const client = new SupersetClientClass({ unauthorizedHandler });

      let error;
      try {
        await client.request({
          url: mockRequestUrl,
          method: 'GET',
        });
      } catch (err) {
        error = err;
      } finally {
        // unchanged href, no redirect
        expect(window.location.href).toBe(mockHref);
        expect(error.status).toBe(401);
        expect(unauthorizedHandler).toHaveBeenCalledTimes(1);
      }
    });
  });

  describe('.postForm()', () => {
    const protocol = 'https:';
    const host = 'host';
    const mockPostFormEndpoint = '/post_form/url';
    const mockPostFormUrl = `${protocol}//${host}${mockPostFormEndpoint}`;
    const guestToken = 'test-guest-token';
    const postFormPayload = { number: 123, array: [1, 2, 3] };

    let authSpy: jest.SpyInstance;
    let client: SupersetClientClass;
    let appendChild: any;
    let removeChild: any;
    let submit: any;
    let createElement: any;

    beforeEach(async () => {
      fetchMock.removeRoute(LOGIN_GLOB);
      fetchMock.get(LOGIN_GLOB, { result: 1234 }, { name: LOGIN_GLOB });

      client = new SupersetClientClass({ protocol, host });
      authSpy = jest.spyOn(SupersetClientClass.prototype, 'ensureAuth');
      await client.init();
      appendChild = jest.fn();
      removeChild = jest.fn();
      submit = jest.fn();
      createElement = jest.fn(() => ({
        appendChild: jest.fn(),
        submit,
      }));

      document.createElement = createElement as any;
      document.body.appendChild = appendChild;
      document.body.removeChild = removeChild;
    });

    afterEach(() => {
      jest.restoreAllMocks();
    });

    test.each(['', '/prefix'])(
      "makes postForm request when appRoot is '%s'",
      async appRoot => {
        if (appRoot !== '') {
          client = new SupersetClientClass({ protocol, host, appRoot });
          authSpy = jest.spyOn(SupersetClientClass.prototype, 'ensureAuth');
          await client.init();
        }
        await client.postForm(mockPostFormEndpoint, {});

        const hiddenForm = createElement.mock.results[0].value;
        const csrfTokenInput = createElement.mock.results[1].value;

        expect(createElement.mock.calls).toHaveLength(2);

        expect(hiddenForm.action).toBe(
          `${protocol}//${host}${appRoot}${mockPostFormEndpoint}`,
        );
        expect(hiddenForm.method).toBe('POST');
        expect(hiddenForm.target).toBe('_blank');

        expect(csrfTokenInput.type).toBe('hidden');
        expect(csrfTokenInput.name).toBe('csrf_token');
        expect(csrfTokenInput.value).toBe(1234);

        expect(appendChild.mock.calls).toHaveLength(1);
        expect(removeChild.mock.calls).toHaveLength(1);
        expect(authSpy).toHaveBeenCalledTimes(1);
      },
    );

    test('makes postForm request to an absolute url without adding the app root', async () => {
      client = new SupersetClientClass({ protocol, host, appRoot: '/prefix' });
      await client.init();
      await client.postForm({ url: 'http://localhost/explore/' }, {});

      const hiddenForm = createElement.mock.results[0].value;
      expect(hiddenForm.action).toBe('http://localhost/explore/');
    });

    test('makes postForm request to an absolute url on the configured client host', async () => {
      client = new SupersetClientClass({ protocol, host });
      await client.init();
      await client.postForm({ url: 'https://host/explore/' }, {});

      const hiddenForm = createElement.mock.results[0].value;
      expect(hiddenForm.action).toBe('https://host/explore/');
    });

    test('rejects postForm to a cross-origin url', async () => {
      client = new SupersetClientClass({ protocol, host });
      await client.init();
      await expect(
        client.postForm({ url: 'https://evil.example.com/steal' }, {}),
      ).rejects.toThrow('same-origin');
      expect(createElement).not.toHaveBeenCalled();
    });

    test('makes postForm request with guest token', async () => {
      client = new SupersetClientClass({ protocol, host, guestToken });
      await client.init();

      await client.postForm(mockPostFormUrl, {});

      const guestTokenInput = createElement.mock.results[2].value;

      expect(createElement.mock.calls).toHaveLength(3);

      expect(guestTokenInput.type).toBe('hidden');
      expect(guestTokenInput.name).toBe('guest_token');
      expect(guestTokenInput.value).toBe(guestToken);

      expect(appendChild.mock.calls).toHaveLength(1);
      expect(removeChild.mock.calls).toHaveLength(1);
      expect(authSpy).toHaveBeenCalledTimes(1);
    });

    test('makes postForm request with payload', async () => {
      await client.postForm(mockPostFormUrl, { form_data: postFormPayload });

      const postFormPayloadInput = createElement.mock.results[1].value;

      expect(createElement.mock.calls).toHaveLength(3);

      expect(postFormPayloadInput.type).toBe('hidden');
      expect(postFormPayloadInput.name).toBe('form_data');
      expect(postFormPayloadInput.value).toBe(postFormPayload);

      expect(appendChild.mock.calls).toHaveLength(1);
      expect(removeChild.mock.calls).toHaveLength(1);
      expect(submit.mock.calls).toHaveLength(1);
      expect(authSpy).toHaveBeenCalledTimes(1);
    });

    test('should do nothing when url is empty string', async () => {
      const result = await client.postForm('', {});
      expect(result).toBeUndefined();
      expect(createElement.mock.calls).toHaveLength(0);
      expect(appendChild.mock.calls).toHaveLength(0);
      expect(removeChild.mock.calls).toHaveLength(0);
      expect(authSpy).toHaveBeenCalledTimes(0);
    });
  });

  describe('.postBlob()', () => {
    const protocol = 'https:';
    const host = 'host';
    const mockPostBlobEndpoint = '/api/v1/chart/data';
    const mockPostBlobUrl = `${protocol}//${host}${mockPostBlobEndpoint}`;
    const postBlobPayload = { form_data: '{"viz_type":"table"}' };

    let authSpy: jest.SpyInstance;
    let client: SupersetClientClass;

    beforeEach(async () => {
      fetchMock.removeRoute(LOGIN_GLOB);
      fetchMock.get(LOGIN_GLOB, { result: 1234 }, { name: LOGIN_GLOB });

      client = new SupersetClientClass({ protocol, host });
      await client.init();
      authSpy = jest.spyOn(SupersetClientClass.prototype, 'ensureAuth');
    });

    afterEach(() => {
      jest.restoreAllMocks();
    });

    test('calls ensureAuth and delegates to post with raw parseMethod', async () => {
      const mockResponse = new Response('csv data', { status: 200 });
      const postSpy = jest
        .spyOn(client, 'post')
        .mockResolvedValue(mockResponse);

      const response = await client.postBlob(
        mockPostBlobEndpoint,
        postBlobPayload,
      );

      expect(authSpy).toHaveBeenCalledTimes(1);
      expect(postSpy).toHaveBeenCalledWith({
        endpoint: mockPostBlobEndpoint,
        postPayload: postBlobPayload,
        parseMethod: 'raw',
        stringify: false,
        fetchRetryOptions: { retries: 0 },
      });
      expect(response).toBe(mockResponse);
    });

    test('passes payload in request body', async () => {
      fetchMock.post(mockPostBlobUrl, {
        status: 200,
        body: 'csv data',
      });

      await client.postBlob(mockPostBlobEndpoint, postBlobPayload);

      const fetchRequest = fetchMock.callHistory.calls(mockPostBlobUrl)[0]
        .options as CallApi;
      const formData = fetchRequest.body as FormData;

      expect(formData.get('form_data')).toBe(postBlobPayload.form_data);
    });

    test('rejects when response is not ok', async () => {
      fetchMock.post(mockPostBlobUrl, {
        status: 413,
        body: 'Payload Too Large',
      });

      await expect(
        client.postBlob(mockPostBlobEndpoint, postBlobPayload),
      ).rejects.toMatchObject({ status: 413 });
    });

    describe('with the retry options the app configures', () => {
      // Mirrors setupClient: retry network errors and 502/503/504 three times.
      const appRetryOptions = {
        retries: 3,
        retryDelay: 0,
        retryOn: [502, 503, 504],
      };

      beforeEach(async () => {
        client = new SupersetClientClass({
          protocol,
          host,
          fetchRetryOptions: appRetryOptions,
        });
        await client.init();
      });

      test('does not retry an export that fails with a network error', async () => {
        fetchMock.post(mockPostBlobUrl, {
          throws: new TypeError('Failed to fetch'),
        });

        await expect(
          client.postBlob(mockPostBlobEndpoint, postBlobPayload),
        ).rejects.toThrow('Failed to fetch');
        expect(fetchMock.callHistory.calls(mockPostBlobUrl)).toHaveLength(1);
      });

      test('does not retry an export that fails with a gateway timeout', async () => {
        fetchMock.post(mockPostBlobUrl, { status: 504, body: 'timeout' });

        await expect(
          client.postBlob(mockPostBlobEndpoint, postBlobPayload),
        ).rejects.toMatchObject({ status: 504 });
        expect(fetchMock.callHistory.calls(mockPostBlobUrl)).toHaveLength(1);
      });

      test('still retries an ordinary request that fails with a network error', async () => {
        fetchMock.post(mockPostBlobUrl, {
          throws: new TypeError('Failed to fetch'),
        });

        await expect(
          client.post({ endpoint: mockPostBlobEndpoint }),
        ).rejects.toThrow('Failed to fetch');
        expect(fetchMock.callHistory.calls(mockPostBlobUrl)).toHaveLength(4);
      });
    });
  });
});

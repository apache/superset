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

import { render, userEvent, waitFor } from '@superset-ui/core/spec';
import { useState } from 'react';
import * as ReactCronPicker from 'react-js-cron';
import { CronPicker } from '.';

const spy = jest.spyOn(ReactCronPicker, 'default');

test('Should send correct props to ReactCronPicker', () => {
  const props = {
    myCustomProp: 'myCustomProp',
  };
  render(<CronPicker {...(props as any)} />);
  // React 19 calls function components with a single props argument, so assert
  // on the props rather than the whole call signature.
  expect(spy.mock.calls.map(call => call[0])).toContainEqual(
    expect.objectContaining({
      className: expect.any(String),
      locale: expect.anything(),
      myCustomProp: 'myCustomProp',
    }),
  );
});

// The invalid-cron error styling was silently dead under antd 6 until
// react-js-cron was bumped to v6 (its v5 stylesheet targeted antd 5 Select
// classes that no longer exist). Pin the error contract: an invalid value
// must fire onError and apply the vendor's error class — the hook that both
// the vendor stylesheet and Superset's overrides style the error state
// through.
test('flags an invalid cron value with the error state', async () => {
  const onError = jest.fn();
  const { container } = render(
    <CronPicker value="not a cron" setValue={jest.fn()} onError={onError} />,
  );
  await waitFor(() =>
    expect(onError).toHaveBeenCalledWith(
      expect.objectContaining({ type: expect.any(String) }),
    ),
  );
  expect(
    // eslint-disable-next-line testing-library/no-node-access
    container.querySelector('.react-js-cron-error'),
  ).toBeInTheDocument();
});

// Choosing "minute" as the period yields `* * * * *`, which react-js-cron v6
// considers "empty" and, by default, flags as invalid unless it was the initial
// value. It is a valid schedule, so it must not get the error state.
test('does not flag "Every minute" as invalid when switching to it', async () => {
  const onError = jest.fn();
  const Wrapper = () => {
    const [value, setValue] = useState('0 0 * * *');
    return (
      <>
        <button type="button" onClick={() => setValue('* * * * *')}>
          every minute
        </button>
        <CronPicker value={value} setValue={setValue} onError={onError} />
      </>
    );
  };
  const { container, getByRole } = render(<Wrapper />);
  await userEvent.click(getByRole('button', { name: 'every minute' }));
  await waitFor(() => expect(onError).toHaveBeenLastCalledWith(undefined));
  expect(
    // eslint-disable-next-line testing-library/no-node-access
    container.querySelector('.react-js-cron-error'),
  ).not.toBeInTheDocument();
});

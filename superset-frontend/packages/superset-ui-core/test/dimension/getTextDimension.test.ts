/*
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

import { promiseTimeout, getTextDimension } from '@superset-ui/core';
import { addDummyFill, removeDummyFill, SAMPLE_TEXT } from './getBBoxDummyFill';

test('getTextDimension(input) returns default dimension if getBBox() is not available returns default value for default dimension', () => {
  expect(
    getTextDimension({
      text: SAMPLE_TEXT[0],
    }),
  ).toEqual({
    height: 20,
    width: 100,
  });
});
test('getTextDimension(input) returns default dimension if getBBox() is not available return specified value if specified', () => {
  expect(
    getTextDimension(
      {
        text: SAMPLE_TEXT[0],
      },
      {
        height: 30,
        width: 400,
      },
    ),
  ).toEqual({
    height: 30,
    width: 400,
  });
});

test('getTextDimension(input) returns dimension of the given text takes text as argument', () => {
  addDummyFill();
  try {
    expect(
      getTextDimension({
        text: SAMPLE_TEXT[0],
      }),
    ).toEqual({
      height: 20,
      width: 200,
    });
  } finally {
    removeDummyFill();
  }
});
test('getTextDimension(input) returns dimension of the given text accepts provided class via className', () => {
  addDummyFill();
  try {
    expect(
      getTextDimension({
        text: SAMPLE_TEXT[0],
        className: 'test-class',
      }),
    ).toEqual({
      height: 20,
      width: 100, // width is 100 after adding class
    });
  } finally {
    removeDummyFill();
  }
});
test('getTextDimension(input) returns dimension of the given text accepts provided style.font', () => {
  addDummyFill();
  try {
    expect(
      getTextDimension({
        text: SAMPLE_TEXT[0],
        style: {
          font: 'italic 700 30px Lobster',
        },
      }),
    ).toEqual({
      height: 30, // 20 * (30/20) [fontSize=30]
      width: 1125, // 250 [fontFamily=Lobster] * (30/20) [fontSize=30] * 1.5 [fontStyle=italic] * 2 [fontWeight=700]
    });
  } finally {
    removeDummyFill();
  }
});
test('getTextDimension(input) returns dimension of the given text accepts provided style.fontFamily', () => {
  addDummyFill();
  try {
    expect(
      getTextDimension({
        text: SAMPLE_TEXT[0],
        style: {
          fontFamily: 'Lobster',
        },
      }),
    ).toEqual({
      height: 20,
      width: 250, // (250 [fontFamily=Lobster]
    });
  } finally {
    removeDummyFill();
  }
});
test('getTextDimension(input) returns dimension of the given text accepts provided style.fontSize', () => {
  addDummyFill();
  try {
    expect(
      getTextDimension({
        text: SAMPLE_TEXT[0],
        style: {
          fontSize: '40px',
        },
      }),
    ).toEqual({
      height: 40, // 20 [baseHeight] * (40/20) [fontSize=40]
      width: 400, // 200 [baseWidth] * (40/20) [fontSize=40]
    });
  } finally {
    removeDummyFill();
  }
});
test('getTextDimension(input) returns dimension of the given text accepts provided style.fontStyle', () => {
  addDummyFill();
  try {
    expect(
      getTextDimension({
        text: SAMPLE_TEXT[0],
        style: {
          fontStyle: 'italic',
        },
      }),
    ).toEqual({
      height: 20,
      width: 300, // 200 [baseWidth] * 1.5 [fontStyle=italic]
    });
  } finally {
    removeDummyFill();
  }
});
test('getTextDimension(input) returns dimension of the given text accepts provided style.fontWeight', () => {
  addDummyFill();
  try {
    expect(
      getTextDimension({
        text: SAMPLE_TEXT[0],
        style: {
          fontWeight: 700,
        },
      }),
    ).toEqual({
      height: 20,
      width: 400, // 200 [baseWidth] * 2 [fontWeight=700]
    });
  } finally {
    removeDummyFill();
  }
});
test('getTextDimension(input) returns dimension of the given text accepts provided style.letterSpacing', () => {
  addDummyFill();
  try {
    expect(
      getTextDimension({
        text: SAMPLE_TEXT[0],
        style: {
          letterSpacing: '1.1',
        },
      }),
    ).toEqual({
      height: 20,
      width: 221, // Ceiling(200 [baseWidth] * 1.1 [letterSpacing=1.1])
    });
  } finally {
    removeDummyFill();
  }
});
test('getTextDimension(input) returns dimension of the given text handle empty text', () => {
  addDummyFill();
  try {
    expect(
      getTextDimension({
        text: '',
      }),
    ).toEqual({
      height: 0,
      width: 0,
    });
  } finally {
    removeDummyFill();
  }
});

test('getTextDimension(input) cleans up DOM', async () => {
  getTextDimension({
    text: SAMPLE_TEXT[0],
  });

  expect(document.querySelectorAll('svg')).toHaveLength(1);
  await promiseTimeout(() => {}, 501);
  expect(document.querySelector('svg')).toBeNull();
});

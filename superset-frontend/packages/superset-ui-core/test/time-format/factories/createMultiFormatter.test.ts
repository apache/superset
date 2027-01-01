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

import { createMultiFormatter } from '@superset-ui/core';
import { TimeLocaleDefinition } from 'd3-time-format';

const utcFormatter = createMultiFormatter({
  id: 'my_format',
  useLocalTime: false,
});
test('createMultiFormatter() creates a multi-step formatter when locale is undefined and use local time is false formats millisecond', () => {
  expect(utcFormatter(new Date(2018, 10, 20, 11, 22, 33, 100))).toEqual('.100');
});
test('createMultiFormatter() creates a multi-step formatter when locale is undefined and use local time is false formats second', () => {
  expect(utcFormatter(new Date(2018, 10, 20, 11, 22, 33))).toEqual(':33');
});
test('createMultiFormatter() creates a multi-step formatter when locale is undefined and use local time is false format minutes', () => {
  expect(utcFormatter(new Date(2018, 10, 20, 11, 22))).toEqual('04:22');
});
test('createMultiFormatter() creates a multi-step formatter when locale is undefined and use local time is false format hours', () => {
  expect(utcFormatter(new Date('2018-11-18 11:00 UTC'))).toEqual('11 AM');
});
test('createMultiFormatter() creates a multi-step formatter when locale is undefined and use local time is false format first day of week', () => {
  expect(utcFormatter(new Date('2018-11-18 UTC'))).toEqual('Nov 18');
});
test('createMultiFormatter() creates a multi-step formatter when locale is undefined and use local time is false format other day of week', () => {
  expect(utcFormatter(new Date('2018-11-20 UTC'))).toEqual('Tue 20');
});
test('createMultiFormatter() creates a multi-step formatter when locale is undefined and use local time is false format month', () => {
  expect(utcFormatter(new Date('2018-11-1 UTC'))).toEqual('November');
});
test('createMultiFormatter() creates a multi-step formatter when locale is undefined and use local time is false format year', () => {
  expect(utcFormatter(new Date('2018-1-1 UTC'))).toEqual('2018');
});

const localTimeFormatter = createMultiFormatter({
  id: 'my_format',
  useLocalTime: true,
});
test('createMultiFormatter() creates a multi-step formatter when locale is undefined and use local time is true formats millisecond', () => {
  expect(localTimeFormatter(new Date(2018, 10, 20, 11, 22, 33, 100))).toEqual(
    '.100',
  );
});
test('createMultiFormatter() creates a multi-step formatter when locale is undefined and use local time is true formats second', () => {
  expect(localTimeFormatter(new Date(2018, 10, 20, 11, 22, 33))).toEqual(':33');
});
test('createMultiFormatter() creates a multi-step formatter when locale is undefined and use local time is true format minutes', () => {
  expect(localTimeFormatter(new Date(2018, 10, 20, 11, 22))).toEqual('11:22');
});
test('createMultiFormatter() creates a multi-step formatter when locale is undefined and use local time is true format hours', () => {
  expect(localTimeFormatter(new Date(2018, 10, 20, 11))).toEqual('11 AM');
});
test('createMultiFormatter() creates a multi-step formatter when locale is undefined and use local time is true format first day of week', () => {
  expect(localTimeFormatter(new Date(2018, 10, 18))).toEqual('Nov 18');
});
test('createMultiFormatter() creates a multi-step formatter when locale is undefined and use local time is true format other day of week', () => {
  expect(localTimeFormatter(new Date(2018, 10, 20))).toEqual('Tue 20');
});
test('createMultiFormatter() creates a multi-step formatter when locale is undefined and use local time is true format month', () => {
  expect(localTimeFormatter(new Date(2018, 10))).toEqual('November');
});
test('createMultiFormatter() creates a multi-step formatter when locale is undefined and use local time is true format year', () => {
  expect(localTimeFormatter(new Date(2018, 0))).toEqual('2018');
});

const locale: TimeLocaleDefinition = {
  dateTime: '%A, %e de %B de %Y. %X',
  date: '%d/%m/%Y',
  time: '%H:%M:%S',
  periods: ['AM', 'PM'],
  days: ['Domingo', 'Segunda', 'Terça', 'Quarta', 'Quinta', 'Sexta', 'Sábado'],
  shortDays: ['Dom', 'Seg', 'Ter', 'Qua', 'Qui', 'Sex', 'Sáb'],
  months: [
    'Janeiro',
    'Fevereiro',
    'Março',
    'Abril',
    'Maio',
    'Junho',
    'Julho',
    'Agosto',
    'Setembro',
    'Outubro',
    'Novembro',
    'Dezembro',
  ],
  shortMonths: [
    'Jan',
    'Fev',
    'Mar',
    'Abr',
    'Mai',
    'Jun',
    'Jul',
    'Ago',
    'Set',
    'Out',
    'Nov',
    'Dez',
  ],
};

const localeUtcFormatter = createMultiFormatter({
  id: 'my_format',
  useLocalTime: false,
  locale,
});
test('createMultiFormatter() when locale is not default and use local time is false formats millisecond', () => {
  expect(localeUtcFormatter(new Date(2018, 10, 20, 11, 22, 33, 100))).toEqual(
    '.100',
  );
});
test('createMultiFormatter() when locale is not default and use local time is false formats second', () => {
  expect(localeUtcFormatter(new Date(2018, 10, 20, 11, 22, 33))).toEqual(':33');
});
test('createMultiFormatter() when locale is not default and use local time is false format minutes', () => {
  expect(localeUtcFormatter(new Date(2018, 10, 20, 11, 22))).toEqual('04:22');
});
test('createMultiFormatter() when locale is not default and use local time is false format hours', () => {
  expect(localeUtcFormatter(new Date('2018-11-18 11:00 UTC'))).toEqual('11 AM');
});
test('createMultiFormatter() when locale is not default and use local time is false format first day of week', () => {
  expect(localeUtcFormatter(new Date('2018-11-18 UTC'))).toEqual('Nov 18');
});
test('createMultiFormatter() when locale is not default and use local time is false format other day of week', () => {
  expect(localeUtcFormatter(new Date('2018-11-20 UTC'))).toEqual('Ter 20');
});
test('createMultiFormatter() when locale is not default and use local time is false format month', () => {
  expect(localeUtcFormatter(new Date('2018-11-1 UTC'))).toEqual('Novembro');
});
test('createMultiFormatter() when locale is not default and use local time is false format year', () => {
  expect(localeUtcFormatter(new Date('2018-1-1 UTC'))).toEqual('2018');
});

const localeLocalTimeFormatter = createMultiFormatter({
  id: 'my_format',
  useLocalTime: true,
  locale,
});
test('createMultiFormatter() when locale is not default and use local time is true formats millisecond', () => {
  expect(
    localeLocalTimeFormatter(new Date(2018, 10, 20, 11, 22, 33, 100)),
  ).toEqual('.100');
});
test('createMultiFormatter() when locale is not default and use local time is true formats second', () => {
  expect(localeLocalTimeFormatter(new Date(2018, 10, 20, 11, 22, 33))).toEqual(
    ':33',
  );
});
test('createMultiFormatter() when locale is not default and use local time is true format minutes', () => {
  expect(localeLocalTimeFormatter(new Date(2018, 10, 20, 11, 22))).toEqual(
    '11:22',
  );
});
test('createMultiFormatter() when locale is not default and use local time is true format hours', () => {
  expect(localeLocalTimeFormatter(new Date(2018, 10, 20, 11))).toEqual('11 AM');
});
test('createMultiFormatter() when locale is not default and use local time is true format first day of week', () => {
  expect(localeLocalTimeFormatter(new Date(2018, 10, 18))).toEqual('Nov 18');
});
test('createMultiFormatter() when locale is not default and use local time is true format other day of week', () => {
  expect(localeLocalTimeFormatter(new Date(2018, 10, 20))).toEqual('Ter 20');
});
test('createMultiFormatter() when locale is not default and use local time is true format month', () => {
  expect(localeLocalTimeFormatter(new Date(2018, 10))).toEqual('Novembro');
});
test('createMultiFormatter() when locale is not default and use local time is true format year', () => {
  expect(localeLocalTimeFormatter(new Date(2018, 0))).toEqual('2018');
});

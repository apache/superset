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
import { useSyncExternalStore } from 'react';
import { logging } from '@apache-superset/core/utils';
import { commands as commandsApi } from '@apache-superset/core';
import { Disposable } from '../models';
import { onExtensionFailure, setRegistration } from '../utils';

type Command = commandsApi.Command;

const commandsMap: Map<string, Command> = new Map();

const commandRegistry: Map<string, (...args: any[]) => any> = new Map();

const syncListeners = new Set<() => void>();
const subscribe = (listener: () => void) => {
  syncListeners.add(listener);
  return () => syncListeners.delete(listener);
};
let snapshot: Command[] = [];
const notifyChanged = () => {
  snapshot = Array.from(commandsMap.values());
  syncListeners.forEach(l => l());
};

export const registerCommand: typeof commandsApi.registerCommand = (
  command: Command,
  callback: (...args: any[]) => any,
  thisArg?: any,
): Disposable => {
  const { id } = command;

  if (commandRegistry.has(id)) {
    logging.warn(
      `Command "${id}" is already registered. Overwriting the existing command.`,
    );
  }

  const boundCallback = thisArg ? callback.bind(thisArg) : callback;
  onExtensionFailure(notifyChanged);
  setRegistration(commandsMap, id, command);
  setRegistration(commandRegistry, id, boundCallback);
  notifyChanged();

  return new Disposable(() => {
    commandsMap.delete(id);
    commandRegistry.delete(id);
    notifyChanged();
  });
};

const executeCommand: typeof commandsApi.executeCommand = async <T>(
  command: string,
  ...args: any[]
): Promise<T> => {
  const callback = commandRegistry.get(command);
  if (!callback) {
    throw new Error(`Command "${command}" not found.`);
  }
  return callback(...args) as T;
};

const getCommands: typeof commandsApi.getCommands = (): Command[] =>
  Array.from(commandsMap.values());

const getCommand: typeof commandsApi.getCommand = (
  id: string,
): Command | undefined => commandsMap.get(id);

export const resetContributions = (): void => {
  commandsMap.clear();
  commandRegistry.clear();
  notifyChanged();
};

/** The registered commands, re-rendering the caller as they come and go. */
export const useCommands = (): Command[] =>
  useSyncExternalStore(
    subscribe,
    () => snapshot,
    () => snapshot,
  );

export const commands: typeof commandsApi = {
  registerCommand,
  executeCommand,
  getCommands,
  getCommand,
};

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

import { ComponentType } from 'react';
import type { chat as chatApi } from '@apache-superset/core';
import {
  LocalStorageKeys,
  getItem,
  setItem,
} from 'src/utils/localStorageHelpers';
import { Disposable } from '../models';
import { createValueEventEmitter, createEventEmitter } from '../utils';

type Chat = chatApi.Chat;
type DisplayMode = chatApi.DisplayMode;

interface ChatEntry {
  chat: Chat;
  trigger: ComponentType;
  panel: ComponentType;
}

/**
 * Singleton manager for the chat provider.
 * Handles registration, open/close state, and display mode.
 *
 * Registrations come in two tiers (SIP-219): a default, set by the host for
 * a built-in chat, and an override, registered by an extension through the
 * public API. The active chat is `override ?? default`, so an extension
 * replaces the built-in, and disposing the extension brings the built-in
 * back.
 */
class ChatProvider {
  private static instance: ChatProvider;

  private defaultEntry: ChatEntry | undefined;

  private overrideEntry: ChatEntry | undefined;

  private opened: boolean;

  private stateSubscribers = new Set<() => void>();

  private registerEmitter = createEventEmitter<Chat>();

  private unregisterEmitter = createEventEmitter<Chat>();

  private openEmitter = createEventEmitter<void>();

  private closeEmitter = createEventEmitter<void>();

  private resizePanelEmitter = createEventEmitter<{ width: number }>();

  private modeEmitter: ReturnType<typeof createValueEventEmitter<DisplayMode>>;

  private constructor() {
    const persisted = getItem(LocalStorageKeys.ChatState, {
      open: false,
      mode: 'floating',
    });
    const mode = (
      persisted.mode === 'panel' ? 'panel' : 'floating'
    ) as DisplayMode;
    this.opened = persisted.open === true;
    this.modeEmitter = createValueEventEmitter<DisplayMode>(mode);
  }

  public static getInstance(): ChatProvider {
    if (!ChatProvider.instance) {
      ChatProvider.instance = new ChatProvider();
    }
    return ChatProvider.instance;
  }

  public subscribe = (listener: () => void): (() => void) => {
    this.stateSubscribers.add(listener);
    return () => this.stateSubscribers.delete(listener);
  };

  private notifyState(): void {
    setItem(LocalStorageKeys.ChatState, {
      open: this.opened,
      mode: this.modeEmitter.getCurrent(),
    });
    this.stateSubscribers.forEach(fn => fn());
  }

  private closePanel(): void {
    this.opened = false;
    this.closeEmitter.fire();
  }

  private get active(): ChatEntry | undefined {
    return this.overrideEntry ?? this.defaultEntry;
  }

  /**
   * Fires the register/unregister events and closes the panel when the
   * active chat changed from `previous`.
   */
  private activeChanged(previous: ChatEntry | undefined): void {
    const next = this.active;
    if (next === previous) return;
    if (previous) {
      this.unregisterEmitter.fire(previous.chat);
      if (this.opened) this.closePanel();
    }
    if (next) this.registerEmitter.fire(next.chat);
    this.notifyState();
  }

  public registerChat(
    chat: Chat,
    trigger: ComponentType,
    panel: ComponentType,
  ): Disposable {
    if (this.overrideEntry) {
      // eslint-disable-next-line no-console
      console.warn(
        `[Superset] Multiple chat extensions registered. Using "${chat.id}"; discarding "${this.overrideEntry.chat.id}".`,
      );
    }

    const previous = this.active;
    const entry = { chat, trigger, panel };
    this.overrideEntry = entry;
    this.activeChanged(previous);

    return new Disposable(() => {
      if (this.overrideEntry !== entry) return;
      const before = this.active;
      this.overrideEntry = undefined;
      this.activeChanged(before);
    });
  }

  /**
   * Host-internal: sets the built-in chat, used whenever no extension has
   * registered one. Not exposed to extensions.
   */
  public registerDefaultChat(
    chat: Chat,
    trigger: ComponentType,
    panel: ComponentType,
  ): Disposable {
    const previous = this.active;
    const entry = { chat, trigger, panel };
    this.defaultEntry = entry;
    this.activeChanged(previous);

    return new Disposable(() => {
      if (this.defaultEntry !== entry) return;
      const before = this.active;
      this.defaultEntry = undefined;
      this.activeChanged(before);
    });
  }

  public getChat(): Chat | undefined {
    return this.active?.chat;
  }

  public getTrigger(): ComponentType | undefined {
    return this.active?.trigger;
  }

  public getPanel(): ComponentType | undefined {
    return this.active?.panel;
  }

  public open(): void {
    if (this.opened || !this.active) return;
    this.opened = true;
    this.openEmitter.fire();
    this.notifyState();
  }

  public close(): void {
    if (!this.opened || !this.active) return;
    this.closePanel();
    this.notifyState();
  }

  public isOpen(): boolean {
    return this.opened;
  }

  public getDisplayMode(): DisplayMode {
    return this.modeEmitter.getCurrent();
  }

  public setDisplayMode(displayMode: DisplayMode): void {
    if (displayMode === this.modeEmitter.getCurrent()) return;
    this.modeEmitter.fire(displayMode);
    this.notifyState();
  }

  public get onDidRegisterChat() {
    return this.registerEmitter.subscribe;
  }

  public get onDidUnregisterChat() {
    return this.unregisterEmitter.subscribe;
  }

  public get onDidOpen() {
    return this.openEmitter.subscribe;
  }

  public get onDidClose() {
    return this.closeEmitter.subscribe;
  }

  public get onDidChangeDisplayMode() {
    return this.modeEmitter.subscribe;
  }

  public get onDidResizePanel() {
    return this.resizePanelEmitter.subscribe;
  }

  public reset(): void {
    this.defaultEntry = undefined;
    this.overrideEntry = undefined;
    this.opened = false;
    this.registerEmitter = createEventEmitter<Chat>();
    this.unregisterEmitter = createEventEmitter<Chat>();
    this.openEmitter = createEventEmitter<void>();
    this.closeEmitter = createEventEmitter<void>();
    this.resizePanelEmitter = createEventEmitter<{ width: number }>();
    this.modeEmitter = createValueEventEmitter<DisplayMode>('floating');
    this.stateSubscribers.clear();
    setItem(LocalStorageKeys.ChatState, { open: false, mode: 'floating' });
  }
}

export default ChatProvider;

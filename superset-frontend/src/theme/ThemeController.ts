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
import {
  type AnyThemeConfig,
  type SupersetThemeConfig,
  type ThemeControllerOptions,
  type ThemeStorage,
  isThemeConfigDark,
  Theme,
  ThemeMode,
  themeObject as supersetThemeObject,
  normalizeThemeConfig,
} from '@apache-superset/core/theme';
import { isEqual } from 'lodash-es';
import { makeApi, SupersetClient } from '@superset-ui/core';
import type {
  BootstrapThemeData,
  BootstrapThemeDataConfig,
} from 'src/types/bootstrapTypes';
import getBootstrapData from 'src/utils/getBootstrapData';

const STORAGE_KEYS = {
  THEME_MODE: 'superset-theme-mode',
  CRUD_THEME_ID: 'superset-crud-theme-id',
  DEV_THEME_OVERRIDE: 'superset-dev-theme-override',
  APPLIED_THEME_ID: 'superset-applied-theme-id',
} as const;

const MEDIA_QUERY_DARK_SCHEME = '(prefers-color-scheme: dark)';

export class LocalStorageAdapter implements ThemeStorage {
  getItem(key: string): string | null {
    try {
      return localStorage.getItem(key);
    } catch (error) {
      console.warn('Failed to read from localStorage:', error);
      return null;
    }
  }

  setItem(key: string, value: string): void {
    try {
      localStorage.setItem(key, value);
    } catch (error) {
      console.warn('Failed to write to localStorage:', error);
    }
  }

  removeItem(key: string): void {
    try {
      localStorage.removeItem(key);
    } catch (error) {
      console.warn('Failed to remove from localStorage:', error);
    }
  }
}

export class ThemeController {
  // The controller owns and manages Theme object lifecycles
  private globalTheme: Theme;

  private storage: ThemeStorage;

  private modeStorageKey: string;

  private defaultTheme: AnyThemeConfig | null;

  private darkTheme: AnyThemeConfig | null;

  // Workspace default baseline for setThemeConfig's override check. Separate from
  // the mutable defaultTheme/darkTheme slots, which setThemeConfig reassigns.
  private workspaceDefaultTheme: AnyThemeConfig | null;

  private workspaceDarkTheme: AnyThemeConfig | null;

  // The built-in/config fallback default theme captured at construction. Used
  // when no system default theme is set, so a live refresh reproduces the
  // constructor's default-theme fallback without a page reload.
  private builtInDefaultTheme: AnyThemeConfig | null;

  private systemMode: ThemeMode.DARK | ThemeMode.DEFAULT;

  private currentMode: ThemeMode;

  private onChangeCallbacks: Set<(theme: Theme) => void> = new Set();

  private mediaQuery: MediaQueryList | undefined;

  private crudThemeId: string | null = null;

  private devThemeOverride: AnyThemeConfig | null = null;

  private bootstrapDefaultMode: ThemeMode = ThemeMode.DEFAULT;

  // Dashboard themes managed by controller
  private dashboardThemes: Map<string, Theme> = new Map();

  // In-flight theme loads keyed by theme id, so concurrent requests for the
  // same theme (e.g. many dashboard components sharing one component theme)
  // share a single fetch instead of racing the cache.
  private pendingDashboardThemes: Map<string, Promise<Theme | null>> =
    new Map();

  private dashboardCrudTheme: AnyThemeConfig | null = null;

  // Tracks whether an explicit theme config override has been applied via
  // setThemeConfig (e.g. from the Embedded SDK). When set, it must take
  // precedence over a dashboard-level theme.
  private themeConfigOverride = false;

  // Track loaded font URLs to avoid duplicate injections
  private loadedFontUrls: Set<string> = new Set();

  private initialMode: ThemeMode | undefined;

  // Assigns a monotonically increasing id to each refreshSystemThemes call, and
  // tracks the highest id that has actually applied a slice, so out-of-order or
  // superseded /system responses can be dropped ("newest applied wins").
  private refreshSeq = 0;

  private appliedRefreshSeq = 0;

  constructor({
    storage = new LocalStorageAdapter(),
    modeStorageKey = STORAGE_KEYS.THEME_MODE,
    themeObject = supersetThemeObject,
    defaultTheme = (supersetThemeObject.theme as AnyThemeConfig) ?? {},
    onChange = undefined,
    initialMode = undefined,
  }: ThemeControllerOptions & { initialMode?: ThemeMode } = {}) {
    this.storage = storage;
    this.modeStorageKey = modeStorageKey;
    this.initialMode = initialMode;

    // Controller creates and owns the global theme
    this.globalTheme = themeObject;

    // Initialize bootstrap data and themes
    const {
      bootstrapDefaultTheme,
      bootstrapDarkTheme,
      bootstrapDefaultMode,
    }: BootstrapThemeData = this.loadBootstrapData();

    // Capture the built-in/config fallback default theme so a live refresh can
    // reproduce this same fallback (see refreshSystemThemes).
    this.builtInDefaultTheme = defaultTheme;

    // Set themes from bootstrap data
    // These will be the THEME_DEFAULT and THEME_DARK from config
    this.defaultTheme =
      bootstrapDefaultTheme || this.builtInDefaultTheme || null;
    this.darkTheme = bootstrapDarkTheme;
    this.workspaceDefaultTheme = this.defaultTheme;
    this.workspaceDarkTheme = this.darkTheme;
    this.bootstrapDefaultMode = bootstrapDefaultMode;

    // Initialize system theme detection
    this.systemMode = ThemeController.getSystemPreferredMode();

    // Only initialize media query listener if OS preference is allowed
    if (this.shouldInitializeMediaQueryListener())
      this.initializeMediaQueryListener();

    // Load CRUD theme and dev override from storage
    this.loadCrudThemeId();
    this.loadDevThemeOverride();

    // Initialize theme and mode
    this.currentMode = this.determineInitialMode();
    const initialTheme =
      this.getThemeForMode(this.currentMode) || this.defaultTheme || {};

    // Setup change callback
    if (onChange) this.onChangeCallbacks.add(onChange);

    // Apply initial theme with recovery for corrupted stored themes
    try {
      this.applyTheme(initialTheme);
    } catch (error) {
      // Corrupted dev override or CRUD theme in storage - clear and retry with defaults
      console.warn(
        'Failed to apply stored theme, clearing invalid overrides:',
        error,
      );
      this.devThemeOverride = null;
      this.crudThemeId = null;
      this.storage.removeItem(STORAGE_KEYS.DEV_THEME_OVERRIDE);
      this.storage.removeItem(STORAGE_KEYS.CRUD_THEME_ID);
      this.storage.removeItem(STORAGE_KEYS.APPLIED_THEME_ID);

      // Retry with clean default theme
      this.currentMode = ThemeMode.DEFAULT;
      const safeTheme = this.defaultTheme || {};
      this.applyTheme(safeTheme);
    }
    this.persistMode();
  }

  // Public Methods

  /**
   * Cleans up listeners and references. Should be called when the controller is no longer needed.
   */
  public destroy(): void {
    if (this.mediaQuery)
      this.mediaQuery.removeEventListener(
        'change',
        this.handleSystemThemeChange,
      );

    this.onChangeCallbacks.clear();

    // Clean up injected font styles
    document
      .querySelectorAll('style[data-superset-fonts]')
      .forEach(el => el.remove());
    this.loadedFontUrls.clear();
  }

  /**
   * Check if the user can update the theme.
   * Always true now - theme enforcement is done via THEME_DARK = None
   */
  public canSetTheme(): boolean {
    return true;
  }

  /**
   * Check if the user can update the theme mode.
   * Only possible if dark theme is available
   */
  public canSetMode(): boolean {
    return this.darkTheme !== null;
  }

  /**
   * Returns the current global theme object.
   */
  public getTheme(): Theme {
    return this.globalTheme;
  }

  /**
   * Gets the theme configuration for a specific context (global vs dashboard).
   * Dashboard themes are always merged with base theme.
   * @param forDashboard - Whether to get the dashboard theme or global theme
   * @returns The theme configuration for the specified context
   */
  public getThemeForContext(
    forDashboard: boolean = false,
  ): AnyThemeConfig | null {
    // For dashboard context, prioritize dashboard CRUD theme
    if (forDashboard && this.dashboardCrudTheme) {
      // Dashboard CRUD themes should be merged with base theme
      const normalizedTheme = this.normalizeTheme(this.dashboardCrudTheme);
      const isDarkMode = isThemeConfigDark(normalizedTheme);
      const baseTheme = isDarkMode ? this.darkTheme : this.defaultTheme;

      if (baseTheme) {
        const mergedTheme = Theme.fromConfig(normalizedTheme, baseTheme);
        return mergedTheme.toSerializedConfig();
      }
      return normalizedTheme;
    }

    // For global context or when no dashboard theme, use mode-based theme
    return this.getThemeForMode(this.currentMode);
  }

  /**
   * Creates a theme provider for a specific dashboard theme.
   * The controller manages dashboard theme lifecycles - creates them on demand
   * and caches them for reuse.
   * @param themeId - The dashboard theme ID to create provider for
   * @returns A theme object configured for the dashboard theme
   */
  public async createDashboardThemeProvider(
    themeId: string,
  ): Promise<Theme | null> {
    // Check if we already have this dashboard theme cached
    if (this.dashboardThemes.has(themeId)) {
      return this.dashboardThemes.get(themeId)!;
    }
    const pending = this.pendingDashboardThemes.get(themeId);
    if (pending) return pending;
    const load = this.loadDashboardTheme(themeId).finally(() => {
      this.pendingDashboardThemes.delete(themeId);
    });
    this.pendingDashboardThemes.set(themeId, load);
    return load;
  }

  private async loadDashboardTheme(themeId: string): Promise<Theme | null> {
    try {
      // Use the enhanced fetchCrudTheme method which includes validation if feature flag is enabled
      const themeConfig = await this.fetchCrudTheme(themeId);

      if (themeConfig) {
        // Controller creates and owns the dashboard theme
        const { Theme } = await import('@apache-superset/core/theme');
        const normalizedConfig = this.normalizeTheme(themeConfig);

        // Determine if this is a dark theme and get appropriate base
        const isDarkMode = isThemeConfigDark(normalizedConfig);
        const baseTheme = isDarkMode ? this.darkTheme : this.defaultTheme;

        const dashboardTheme = Theme.fromConfig(
          normalizedConfig,
          baseTheme || undefined,
        );

        // Load custom fonts if specified in dashboard theme config
        const fontUrls = (normalizedConfig?.token as Record<string, unknown>)
          ?.fontUrls as string[] | undefined;
        this.loadFonts(fontUrls);

        // Cache the theme for reuse
        this.dashboardThemes.set(themeId, dashboardTheme);

        return dashboardTheme;
      }
      return null;
    } catch (error) {
      console.error('Failed to create dashboard theme provider:', error);
      return null;
    }
  }

  /**
   * Clears a cached dashboard theme when no longer needed.
   * @param themeId - The dashboard theme ID to clear
   */
  public clearDashboardTheme(themeId: string): void {
    this.dashboardThemes.delete(themeId);
  }

  /**
   * Clears all cached dashboard themes.
   */
  public clearAllDashboardThemes(): void {
    this.dashboardThemes.clear();
  }

  /**
   * Returns the current theme mode.
   */
  public getCurrentMode(): ThemeMode {
    return this.currentMode;
  }

  /**
   * Returns the resolved theme mode as 'dark' or 'light'.
   * Takes into account SYSTEM mode and returns the actual resolved preference.
   */
  public getCurrentModeResolved(): 'dark' | 'light' {
    const activeTheme = this.getThemeForMode(this.currentMode);
    if (activeTheme) {
      const normalizedTheme = this.normalizeTheme(activeTheme);
      return isThemeConfigDark(normalizedTheme) ? 'dark' : 'light';
    }

    return this.currentMode === ThemeMode.DARK ? 'dark' : 'light';
  }

  /**
   * Sets new theme.
   * @param theme - The new theme to apply
   * @throws {Error} If the user does not have permission to update the theme
   */
  public setTheme(theme: AnyThemeConfig): void {
    this.validateThemeUpdatePermission();

    const normalizedTheme = this.normalizeTheme(theme);
    this.currentMode = this.determineInitialMode();

    this.updateTheme(normalizedTheme);
  }

  /**
   * Sets the theme mode (light, dark, or system).
   * @param mode - The new theme mode to apply
   * @throws {Error} If the user does not have permission to update the theme mode
   */
  public setThemeMode(mode: ThemeMode): void {
    this.validateModeUpdatePermission();

    if (
      this.currentMode === mode &&
      !this.devThemeOverride &&
      !this.crudThemeId
    )
      return;

    // Clear any local overrides when explicitly selecting a theme mode
    // This ensures the selected mode takes effect and provides clear UX
    this.devThemeOverride = null;
    this.crudThemeId = null;
    this.storage.removeItem(STORAGE_KEYS.DEV_THEME_OVERRIDE);
    this.storage.removeItem(STORAGE_KEYS.CRUD_THEME_ID);

    const theme: AnyThemeConfig | null = this.getThemeForMode(mode);
    if (!theme) {
      this.fallbackToDefaultMode();
      return;
    }

    this.currentMode = mode;
    this.updateTheme(theme);
  }

  /**
   * Resets the theme to the default theme.
   */
  public resetTheme(): void {
    this.currentMode = ThemeMode.DEFAULT;
    const defaultTheme: AnyThemeConfig =
      this.getThemeForMode(ThemeMode.DEFAULT) || this.defaultTheme || {};

    this.updateTheme(defaultTheme);
  }

  /**
   * Sets a CRUD theme by ID. This will fetch the theme from the API and cache it for dashboard contexts.
   * @param themeId - The ID of the CRUD theme to apply
   */
  public async setCrudTheme(themeId: string | null): Promise<void> {
    this.crudThemeId = themeId;

    if (themeId) {
      this.storage.setItem(STORAGE_KEYS.CRUD_THEME_ID, themeId);
      try {
        const themeConfig = await this.fetchCrudTheme(themeId);
        if (themeConfig) {
          // Cache the dashboard theme but don't apply it globally
          this.dashboardCrudTheme = themeConfig;
          // Notify listeners that theme data has changed
          this.notifyListeners();
        }
      } catch (error) {
        console.error('Failed to load CRUD theme:', error);
        this.dashboardCrudTheme = null;
        this.notifyListeners();
      }
    } else {
      this.storage.removeItem(STORAGE_KEYS.CRUD_THEME_ID);
      this.dashboardCrudTheme = null;
      this.notifyListeners();
    }
  }

  /**
   * Sets a temporary theme override for development purposes.
   * This does not persist the theme but allows live preview.
   * @param theme - The theme configuration to apply temporarily
   * @param themeId - Optional theme ID to track which theme was applied (for UI display)
   */
  public setTemporaryTheme(
    theme: AnyThemeConfig,
    themeId?: number | null,
  ): boolean {
    this.validateThemeUpdatePermission();

    if (this.isDarkThemeUnavailable(theme)) {
      console.warn(
        'Dark themes cannot be applied locally while dark mode is unavailable',
      );
      return false;
    }

    this.devThemeOverride = theme;
    this.storage.setItem(
      STORAGE_KEYS.DEV_THEME_OVERRIDE,
      JSON.stringify(theme),
    );

    // Store the theme ID if provided
    if (themeId !== undefined) {
      this.setAppliedThemeId(themeId);
    }

    const mergedTheme = this.getThemeForMode(this.currentMode);
    if (mergedTheme) this.updateTheme(mergedTheme);

    return true;
  }

  /**
   * Clears all local overrides and CRUD theme selections.
   * This allows developers to see what regular users see.
   */
  public clearLocalOverrides(): void {
    this.devThemeOverride = null;
    this.crudThemeId = null;
    this.dashboardCrudTheme = null;
    this.themeConfigOverride = false;

    this.storage.removeItem(STORAGE_KEYS.DEV_THEME_OVERRIDE);
    this.storage.removeItem(STORAGE_KEYS.CRUD_THEME_ID);
    this.storage.removeItem(STORAGE_KEYS.APPLIED_THEME_ID);

    // Clear dashboard themes cache
    this.dashboardThemes.clear();

    this.resetTheme();
  }

  /**
   * Gets the current CRUD theme ID if any is selected.
   */
  public getCurrentCrudThemeId(): string | null {
    return this.crudThemeId;
  }

  /**
   * Checks if there's a development theme override active.
   */
  public hasDevOverride(): boolean {
    return this.devThemeOverride !== null;
  }

  /**
   * Checks if an explicit theme config override has been applied via
   * setThemeConfig (e.g. from the Embedded SDK). When true, this override
   * takes precedence over any dashboard-level theme.
   */
  public hasThemeConfigOverride(): boolean {
    return this.themeConfigOverride;
  }

  /**
   * Gets the applied theme ID (for UI display purposes).
   */
  public getAppliedThemeId(): number | null {
    try {
      const storedId = this.storage.getItem(STORAGE_KEYS.APPLIED_THEME_ID);
      return storedId ? parseInt(storedId, 10) : null;
    } catch (error) {
      console.warn('Failed to get applied theme ID:', error);
      return null;
    }
  }

  /**
   * Sets the applied theme ID (for UI display purposes).
   */
  public setAppliedThemeId(themeId: number | null): void {
    try {
      if (themeId !== null) {
        this.storage.setItem(STORAGE_KEYS.APPLIED_THEME_ID, themeId.toString());
      } else {
        this.storage.removeItem(STORAGE_KEYS.APPLIED_THEME_ID);
      }
    } catch (error) {
      console.warn('Failed to set applied theme ID:', error);
    }
  }

  /**
   * Checks if OS preference detection is allowed.
   * Allowed when dark theme is available (including base dark theme)
   */
  public canDetectOSPreference(): boolean {
    return this.darkTheme !== null;
  }

  /**
   * Sets an entire new theme configuration, replacing all existing theme data and settings.
   * This method is designed for use cases like embedded dashboards where themes are provided
   * dynamically from external sources.
   * @param config - The complete theme configuration object
   */
  public setThemeConfig(config: SupersetThemeConfig): void {
    // An override only when the config differs from the workspace default, so an
    // auto-forwarded default does not suppress the dashboard theme. Compare against
    // the retained baseline, not the slots reassigned just below.
    const isExplicitOverride =
      !isEqual(config.theme_default, this.workspaceDefaultTheme) ||
      !isEqual(config.theme_dark || null, this.workspaceDarkTheme);

    this.defaultTheme = config.theme_default;
    this.darkTheme = config.theme_dark || null;
    this.themeConfigOverride = isExplicitOverride;

    let newMode: ThemeMode;
    try {
      this.validateModeUpdatePermission();
      const hasRequiredTheme = this.isValidThemeMode(this.currentMode);
      newMode = hasRequiredTheme
        ? this.currentMode
        : this.determineInitialMode();
    } catch {
      newMode = this.determineInitialMode();
    }

    this.currentMode = newMode;

    const themeToApply =
      this.getThemeForMode(this.currentMode) || this.defaultTheme;

    this.updateTheme(themeToApply);
  }

  /**
   * Re-reads the persisted system default/dark themes from the server and
   * re-applies them live, so changes made on the Themes admin page take effect
   * without a full page reload. The endpoint returns the same resolved theme
   * slice used to bootstrap the page, so the live result matches a reload.
   *
   * Bails before applying whenever an explicit theme-config override is active
   * (e.g. from the Embedded SDK) — checked both at entry and again after the
   * fetch resolves — so it does not overwrite an externally-provided theme.
   *
   * Non-throwing: the server mutation has already succeeded by the time this
   * runs, so a failed refresh must not surface a failure to the caller. A
   * failed fetch or parse logs and leaves the current theme unchanged; if a
   * fetched slice is valid-shaped but throws while applying, updateTheme's own
   * recovery path handles the fallback.
   */
  public async refreshSystemThemes(): Promise<void> {
    // An explicit theme-config override takes precedence over system themes.
    if (this.themeConfigOverride) return;

    // Assign this refresh a monotonically increasing id so out-of-order
    // responses can be resolved by "newest successfully-applied wins".
    this.refreshSeq += 1;
    const seq = this.refreshSeq;

    try {
      const response = await SupersetClient.get({
        endpoint: '/api/v1/theme/system',
      });
      // Drop this response if a newer refresh has already applied a slice (so a
      // slow older request can't clobber it, and a newer request that fails to
      // fetch can't discard this valid one), or if an embedded theme-config
      // override took over while this request was in flight.
      if (seq <= this.appliedRefreshSeq || this.themeConfigOverride) return;

      const themeConfig = response.json?.result as
        | BootstrapThemeDataConfig
        | undefined;
      if (!themeConfig) return;

      // This response wins; record it before mutating so an older in-flight
      // response can't overwrite it.
      this.appliedRefreshSeq = seq;

      const {
        bootstrapDefaultTheme,
        bootstrapDarkTheme,
        bootstrapDefaultMode,
      } = this.parseThemeConfig(themeConfig);

      // Reproduce the constructor's slot assignments so live == reload.
      this.defaultTheme =
        bootstrapDefaultTheme || this.builtInDefaultTheme || null;
      this.darkTheme = bootstrapDarkTheme;
      // Keep the workspace baseline in sync with the live default.
      this.workspaceDefaultTheme = this.defaultTheme;
      this.workspaceDarkTheme = this.darkTheme;
      this.bootstrapDefaultMode = bootstrapDefaultMode;

      // Dark-theme availability may have changed (set or unset); re-sync the
      // prefers-color-scheme listener so SYSTEM-mode OS switching stays correct,
      // and let go of a local override that has just become unservable.
      this.reconcileMediaQueryListener();
      this.releaseUnavailableDarkOverride();

      // Recompute the mode exactly as the constructor would on a reload.
      this.currentMode = this.determineInitialMode();

      // No-arg updateTheme re-resolves via getThemeForMode(currentMode) and
      // notifies subscribers, repainting the app without a reload. It honors an
      // active devThemeOverride and never sets themeConfigOverride.
      await this.updateTheme();
    } catch (error) {
      console.warn('Failed to refresh system themes:', error);
    }
  }

  /**
   * Handles system theme changes with error recovery.
   */
  private handleSystemThemeChange = (): void => {
    try {
      const newSystemMode: ThemeMode.DEFAULT | ThemeMode.DARK =
        ThemeController.getSystemPreferredMode();

      // Update systemMode regardless of current mode
      const oldSystemMode: ThemeMode.DEFAULT | ThemeMode.DARK = this.systemMode;
      this.systemMode = newSystemMode;

      // Only update theme if currently in SYSTEM mode and the preference changed
      if (
        this.currentMode === ThemeMode.SYSTEM &&
        oldSystemMode !== newSystemMode
      ) {
        const newTheme: AnyThemeConfig | null = this.getThemeForMode(
          ThemeMode.SYSTEM,
        );

        if (newTheme) this.updateTheme(newTheme);
      }
    } catch (error) {
      console.error('Failed to handle system theme change:', error);
    }
  };

  /**
   * Updates the theme.
   * @param theme - The new theme to apply
   */
  private async updateTheme(theme?: AnyThemeConfig): Promise<void> {
    try {
      // If no config provided, use current mode to get theme
      if (!theme) {
        // No theme provided, use the current mode's theme
        const modeTheme =
          this.getThemeForMode(this.currentMode) || this.defaultTheme || {};
        this.applyTheme(modeTheme);
      } else {
        // Theme provided, apply it directly
        this.applyTheme(theme);
      }

      this.persistMode();
      this.notifyListeners();
    } catch (error) {
      // Clear potentially corrupted overrides before fallback
      // This mirrors the constructor's recovery logic to prevent
      // repeated failures from a malformed devThemeOverride or crudThemeId
      this.devThemeOverride = null;
      this.crudThemeId = null;
      this.storage.removeItem(STORAGE_KEYS.DEV_THEME_OVERRIDE);
      this.storage.removeItem(STORAGE_KEYS.CRUD_THEME_ID);
      this.storage.removeItem(STORAGE_KEYS.APPLIED_THEME_ID);

      await this.fallbackToDefaultMode();
    }
  }

  /**
   * Fallback to default mode with runtime error recovery.
   * Tries to fetch a fresh system default theme from the API.
   */
  private async fallbackToDefaultMode(): Promise<void> {
    this.currentMode = ThemeMode.DEFAULT;

    // Try to fetch fresh system default theme from server
    const freshSystemTheme = await this.fetchSystemDefaultTheme();

    if (freshSystemTheme) {
      try {
        await this.applyThemeWithRecovery(freshSystemTheme);
        this.persistMode();
        this.notifyListeners();
        return;
      } catch (error) {
        // Fresh theme also failed, continue to final fallback
      }
    }

    // Final fallback: use cached default theme or built-in theme
    const defaultTheme: AnyThemeConfig =
      this.getThemeForMode(ThemeMode.DEFAULT) || this.defaultTheme || {};

    this.applyTheme(defaultTheme);
    this.persistMode();
    this.notifyListeners();
  }

  /**
   * Registers a callback to be called when the theme changes.
   * @param callback - The callback to be called on theme change
   * @returns A function to unsubscribe from the theme change events
   */
  public onChange(callback: (theme: Theme) => void): () => void {
    this.onChangeCallbacks.add(callback);
    return () => this.onChangeCallbacks.delete(callback);
  }

  // Private Helper Methods

  /**
   * Determines whether the MediaQueryList listener for system theme changes should be initialized.
   * This checks if both themes are available to enable OS preference detection.
   * @returns {boolean} True if the media query listener should be initialized, false otherwise
   */
  private shouldInitializeMediaQueryListener(): boolean {
    return this.darkTheme !== null;
  }

  /**
   * Initializes media query listeners if OS preference is allowed
   */
  private initializeMediaQueryListener(): void {
    try {
      this.mediaQuery = window.matchMedia(MEDIA_QUERY_DARK_SCHEME);
      this.mediaQuery.addEventListener('change', this.handleSystemThemeChange);
    } catch (error) {
      console.warn('Failed to initialize media query listener:', error);
    }
  }

  /**
   * Re-syncs the prefers-color-scheme listener with the current dark-theme
   * availability. Idempotent: always removes any existing listener before
   * conditionally re-adding one, so repeated refreshes never double-register.
   */
  private reconcileMediaQueryListener(): void {
    if (this.mediaQuery) {
      this.mediaQuery.removeEventListener(
        'change',
        this.handleSystemThemeChange,
      );
      this.mediaQuery = undefined;
    }
    if (this.shouldInitializeMediaQueryListener())
      this.initializeMediaQueryListener();
  }

  /**
   * Loads and validates bootstrap theme data.
   */
  private loadBootstrapData(): BootstrapThemeData {
    const {
      common: { theme = {} as BootstrapThemeDataConfig },
    } = getBootstrapData();

    return this.parseThemeConfig(theme);
  }

  /**
   * Parses and validates a resolved theme config slice (the shape shared by the
   * page bootstrap and the /api/v1/theme/system endpoint) into the controller's
   * internal theme representation.
   */
  private parseThemeConfig(
    theme: BootstrapThemeDataConfig,
  ): BootstrapThemeData {
    const { default: defaultTheme, dark: darkTheme, defaultMode } = theme;

    const hasValidDefault: boolean = this.isNonEmptyObject(defaultTheme);
    const hasValidDark: boolean = this.isNonEmptyObject(darkTheme);

    // Check if themes have actual custom tokens (not just empty or algorithm-only)
    const hasCustomDefault =
      hasValidDefault && !this.isEmptyTheme(defaultTheme);
    const hasCustomDark = hasValidDark && !this.isEmptyTheme(darkTheme);

    const modeMap: Record<string, ThemeMode> = {
      default: ThemeMode.DEFAULT,
      dark: ThemeMode.DARK,
      system: ThemeMode.SYSTEM,
    };
    const bootstrapDefaultMode: ThemeMode =
      (defaultMode &&
        Object.hasOwn(modeMap, defaultMode) &&
        modeMap[defaultMode]) ||
      ThemeMode.SYSTEM;

    return {
      bootstrapDefaultTheme: hasCustomDefault ? defaultTheme : null,
      bootstrapDarkTheme: hasCustomDark ? darkTheme : null,
      bootstrapDefaultMode,
      hasCustomThemes: hasCustomDefault || hasCustomDark,
    };
  }

  /**
   * Checks if an object is non-empty (has at least one property).
   */
  private isNonEmptyObject(
    obj: Record<string, any> | undefined | null,
  ): boolean {
    return Boolean(
      obj && typeof obj === 'object' && Object.keys(obj).length > 0,
    );
  }

  /**
   * Drops an active local override that dark mode can no longer serve. Called
   * wherever dark-theme availability is established or changes, since an
   * override is applied ahead of the mode and would otherwise outlive it.
   */
  private releaseUnavailableDarkOverride(): void {
    if (!this.isDarkThemeUnavailable(this.devThemeOverride ?? undefined))
      return;

    this.devThemeOverride = null;
    this.storage.removeItem(STORAGE_KEYS.DEV_THEME_OVERRIDE);
    this.storage.removeItem(STORAGE_KEYS.APPLIED_THEME_ID);
  }

  /**
   * Whether a theme would render dark on a deployment that has no dark theme.
   * Nothing is allowed to put dark on screen once dark mode is turned off, so
   * local overrides are held to the same rule as the theme mode itself.
   */
  private isDarkThemeUnavailable(theme: AnyThemeConfig | undefined): boolean {
    if (this.darkTheme !== null || !theme) return false;

    try {
      return isThemeConfigDark(this.normalizeTheme(theme));
    } catch (error) {
      console.warn('Failed to inspect theme for dark mode:', error);
      return false;
    }
  }

  /**
   * Checks if a theme is truly empty (not even an algorithm).
   * A theme with just an algorithm is still valid and should be used.
   */
  private isEmptyTheme(theme: AnyThemeConfig | undefined): boolean {
    if (!theme) return true;

    return !(
      theme.algorithm ||
      (theme.token && Object.keys(theme.token).length > 0) ||
      (theme.components && Object.keys(theme.components).length > 0)
    );
  }

  /**
   * Normalizes the theme configuration to ensure it has a valid algorithm.
   * @param theme - The theme configuration to normalize
   * @returns An object with normalized mode and algorithm.
   */
  private normalizeTheme(theme: AnyThemeConfig): AnyThemeConfig {
    const normalizedTheme = normalizeThemeConfig(theme);
    return normalizedTheme;
  }

  /**
   * Returns the appropriate theme configuration for a given mode.
   * @param mode - The theme mode to get the configuration for
   * @returns The theme configuration for the specified mode or null if not available
   */
  private getThemeForMode(mode: ThemeMode): AnyThemeConfig | null {
    if (this.devThemeOverride) {
      const normalizedOverride = this.normalizeTheme(this.devThemeOverride);
      const isDarkMode = isThemeConfigDark(normalizedOverride);
      const baseTheme = isDarkMode ? this.darkTheme : this.defaultTheme;

      if (baseTheme) {
        const mergedTheme = Theme.fromConfig(normalizedOverride, baseTheme);
        return mergedTheme.toSerializedConfig();
      }

      return normalizedOverride;
    }

    let resolvedMode: ThemeMode = mode;

    if (mode === ThemeMode.SYSTEM) {
      if (this.darkTheme === null) return null;
      resolvedMode = ThemeController.getSystemPreferredMode();
    }

    if (resolvedMode === ThemeMode.DARK) return this.darkTheme;

    return this.defaultTheme;
  }

  /**
   * Determines the initial theme mode with error recovery.
   */
  private determineInitialMode(): ThemeMode {
    // Try to restore saved mode first
    const savedMode: ThemeMode | null = this.loadSavedMode();
    if (savedMode && this.isValidThemeMode(savedMode)) return savedMode;

    // No dark theme: the mode is forced to light. A stored "dark" or "system"
    // is left in place -- it is the user's own choice from when dark mode was
    // available, and discarding it would make re-enabling dark mode silently
    // reset everyone to light. persistMode leaves it alone for the same reason.
    if (this.darkTheme === null) return ThemeMode.DEFAULT;

    // Use explicit initial mode if provided (e.g. embedded dashboards default to light)
    if (
      this.initialMode !== undefined &&
      this.isValidThemeMode(this.initialMode)
    )
      return this.initialMode;

    // Fall back to the deployment-configured default mode
    return this.bootstrapDefaultMode;
  }

  /**
   * Safely loads saved theme mode from storage.
   */
  private loadSavedMode(): ThemeMode | null {
    try {
      const stored: string | null = this.storage.getItem(this.modeStorageKey);
      if (stored && Object.values(ThemeMode).includes(stored as ThemeMode))
        return stored as ThemeMode;

      return null;
    } catch (error) {
      console.warn('Failed to load saved theme mode:', error);
      return null;
    }
  }

  /**
   * Validates if a theme mode is valid and supported.
   * This checks if the mode is one of the known ThemeMode values.
   * @param mode - The theme mode to validate
   * @returns {boolean} True if the mode is valid, false otherwise
   */
  private isValidThemeMode(mode: ThemeMode): boolean {
    if (!Object.values(ThemeMode).includes(mode)) return false;

    // Validate that we have the required theme data for the mode
    switch (mode) {
      case ThemeMode.DARK:
        // Dark mode is valid if we have a dark theme
        return !!this.darkTheme;
      case ThemeMode.DEFAULT:
        // Default mode is valid if we have a default theme
        return !!this.defaultTheme;
      case ThemeMode.SYSTEM:
        // System mode is valid if dark mode is available
        return !!this.darkTheme;
      default:
        return true;
    }
  }

  /**
   * Validates permission to update theme.
   */
  private validateThemeUpdatePermission(): void {
    if (!this.canSetTheme())
      throw new Error('User does not have permission to update the theme');
  }

  /**
   * Validates permission to update mode.
   * @throws {Error} If the user does not have permission to update the theme mode
   */
  private validateModeUpdatePermission(): void {
    // Check if user can set a new theme mode (dark theme must exist)
    if (!this.canSetMode())
      throw new Error(
        'Theme mode changes are not allowed when only one theme is available',
      );
  }

  /**
   * Applies the current theme configuration to the global theme.
   * This method sets the theme on the globalTheme and applies it to the Theme.
   * It also handles any errors that may occur during the application of the theme.
   * @param theme - The theme configuration to apply (may already include base theme tokens)
   */
  private applyTheme(theme: AnyThemeConfig): void {
    try {
      const normalizedConfig = normalizeThemeConfig(theme);

      // Simply apply the theme - it should already be properly merged if needed
      // The merging with base theme happens in getThemeForMode() and other methods
      // that prepare themes before passing them to applyTheme()
      this.globalTheme.setConfig(normalizedConfig);

      // Load custom fonts if specified in theme config
      const fontUrls = (normalizedConfig?.token as Record<string, unknown>)
        ?.fontUrls as string[] | undefined;
      this.loadFonts(fontUrls);
    } catch (error) {
      console.error('Failed to apply theme:', error);
      // Re-throw the error so updateTheme can handle fallback logic
      throw error;
    }
  }

  private async applyThemeWithRecovery(theme: AnyThemeConfig): Promise<void> {
    // Note: This method re-throws errors to the caller instead of calling
    // fallbackToDefaultMode directly, to avoid infinite recursion since
    // fallbackToDefaultMode calls this method. The caller's try/catch
    // handles the fallback flow.
    const normalizedConfig = normalizeThemeConfig(theme);
    this.globalTheme.setConfig(normalizedConfig);

    // Load custom fonts if specified, mirroring applyTheme() behavior
    const fontUrls = (normalizedConfig?.token as Record<string, unknown>)
      ?.fontUrls as string[] | undefined;
    this.loadFonts(fontUrls);
  }

  /**
   * Loads custom fonts from theme configuration.
   * Injects CSS @import statements for font URLs that haven't been loaded yet.
   * @param fontUrls - Array of font URLs to load (e.g., Google Fonts, Adobe Fonts)
   */
  private loadFonts(fontUrls?: string[]): void {
    if (!fontUrls?.length) return;

    // Filter out already loaded fonts
    const newUrls = fontUrls.filter(url => !this.loadedFontUrls.has(url));
    if (newUrls.length === 0) return;

    // Use CSS @import for font loading
    // JSON.stringify provides safe escaping to prevent CSS injection attacks
    const css = newUrls
      .map(url => `@import url(${JSON.stringify(url)});`)
      .join('\n');

    const style = document.createElement('style');
    style.setAttribute('data-superset-fonts', 'true');
    style.textContent = css;
    document.head.appendChild(style);

    // Track loaded fonts to avoid duplicates
    newUrls.forEach(url => this.loadedFontUrls.add(url));
  }

  /**
   * Persists the current theme mode to storage.
   */
  private persistMode(): void {
    // While no dark theme exists the mode is forced rather than chosen, so
    // nothing is written: a saved preference keeps standing, and a user who
    // never chose one is left to the deployment default if dark mode returns.
    if (this.darkTheme === null) return;

    try {
      this.storage.setItem(this.modeStorageKey, this.currentMode);
    } catch (error) {
      console.warn('Failed to persist theme mode:', error);
    }
  }

  /**
   * Notifies all registered listeners about global theme changes.
   */
  private notifyListeners(): void {
    this.onChangeCallbacks.forEach(callback => {
      try {
        callback(this.globalTheme);
      } catch (error) {
        console.error('Error in theme change callback:', error);
      }
    });
  }

  /**
   * Gets the system's preferred theme mode.
   * @returns {ThemeMode.DARK | ThemeMode.DEFAULT} The system's preferred theme mode
   */
  static getSystemPreferredMode(): ThemeMode.DARK | ThemeMode.DEFAULT {
    try {
      return window.matchMedia(MEDIA_QUERY_DARK_SCHEME).matches
        ? ThemeMode.DARK
        : ThemeMode.DEFAULT;
    } catch (error) {
      console.warn('Failed to detect system theme preference:', error);
      return ThemeMode.DEFAULT;
    }
  }

  /**
   * Loads the saved CRUD theme ID from storage.
   */
  private loadCrudThemeId(): void {
    try {
      this.crudThemeId = this.storage.getItem(STORAGE_KEYS.CRUD_THEME_ID);
    } catch (error) {
      console.warn('Failed to load CRUD theme ID:', error);
      this.crudThemeId = null;
    }
  }

  /**
   * Loads the saved development theme override from storage.
   */
  private loadDevThemeOverride(): void {
    try {
      const stored = this.storage.getItem(STORAGE_KEYS.DEV_THEME_OVERRIDE);
      if (stored) {
        // A dark override stored while dark mode was still available would
        // otherwise survive it being turned off, since an override bypasses
        // the mode entirely. Dropping it here also releases anyone already
        // holding one, who has no way back once the theme menu is gone.
        this.devThemeOverride = JSON.parse(stored);
        this.releaseUnavailableDarkOverride();
      }
    } catch (error) {
      console.warn('Failed to load dev theme override:', error);
      this.devThemeOverride = null;
    }
  }

  /**
   * Fetches a theme configuration from the CRUD API.
   * @param themeId - The ID of the theme to fetch
   * @returns The theme configuration or null if fetch fails
   */
  private async fetchCrudTheme(
    themeId: string,
  ): Promise<AnyThemeConfig | null> {
    try {
      // Use SupersetClient for proper authentication handling
      const getTheme = makeApi<
        void,
        { result: { json_data: string; theme_name?: string } }
      >({
        method: 'GET',
        endpoint: `/api/v1/theme/${themeId}`,
      });

      const { result } = await getTheme();
      const themeConfig = JSON.parse(result.json_data);

      if (!themeConfig || typeof themeConfig !== 'object') {
        console.error(`Invalid theme configuration for theme ${themeId}`);
        return null;
      }

      // Return theme as-is
      // Invalid tokens will be handled by Ant Design at runtime
      // Runtime errors will be caught by applyThemeWithRecovery()
      return themeConfig;
    } catch (error) {
      console.error('Failed to fetch CRUD theme:', error);
      return null;
    }
  }

  /**
   * Constructs the guest token authorization header using the configured
   * header name from SupersetClient or bootstrap config, falling back to 'X-GuestToken'.
   */
  private getGuestTokenHeader(): Record<string, string> {
    const headers: Record<string, string> = {};
    try {
      const guestToken = SupersetClient.getGuestToken();
      if (guestToken) {
        let headerName = 'X-GuestToken';
        try {
          if (SupersetClient.guestTokenHeaderName) {
            headerName = SupersetClient.guestTokenHeaderName;
          }
        } catch {
          const bootstrapData = getBootstrapData();
          headerName =
            bootstrapData.config?.GUEST_TOKEN_HEADER_NAME || 'X-GuestToken';
        }
        headers[headerName] = guestToken;
      }
    } catch (tokenError) {
      // Ignore token retrieval error
    }
    return headers;
  }

  /**
   * Fetches a fresh system default theme from the API for runtime recovery.
   * Tries multiple fallback strategies to find a valid theme.
   *
   * Note: First tries to use SupersetClient. If SupersetClient is not yet
   * fully configured/initialized or if the request fails (e.g. in embedded
   * guest-token environments where SupersetClient bootstrap is still in progress),
   * it falls back to using raw fetch() with custom guest token headers.
   *
   * @returns The system default theme configuration or null if not found
   */
  private async fetchSystemDefaultTheme(): Promise<AnyThemeConfig | null> {
    try {
      // Try to use SupersetClient first if it has been configured
      try {
        const response = await SupersetClient.get({
          endpoint:
            '/api/v1/theme/?q=(filters:!((col:is_system_default,opr:eq,value:!t)))',
        });
        if (response.json?.result?.length > 0) {
          const themeConfig = JSON.parse(response.json.result[0].json_data);
          if (themeConfig && typeof themeConfig === 'object') {
            return themeConfig;
          }
        }
      } catch (clientError) {
        // If SupersetClient is not configured yet or request fails, fall back to native fetch
        const headers = this.getGuestTokenHeader();

        const defaultResponse = await fetch(
          '/api/v1/theme/?q=(filters:!((col:is_system_default,opr:eq,value:!t)))',
          { headers },
        );
        if (defaultResponse.ok) {
          const data = await defaultResponse.json();
          if (data.result?.length > 0) {
            const themeConfig = JSON.parse(data.result[0].json_data);
            if (themeConfig && typeof themeConfig === 'object') {
              return themeConfig;
            }
          }
        }
      }

      // Fallback: Try to fetch system theme named 'THEME_DEFAULT'
      try {
        const response = await SupersetClient.get({
          endpoint:
            '/api/v1/theme/?q=(filters:!((col:theme_name,opr:eq,value:THEME_DEFAULT),(col:is_system,opr:eq,value:!t)))',
        });
        if (response.json?.result?.length > 0) {
          const themeConfig = JSON.parse(response.json.result[0].json_data);
          if (themeConfig && typeof themeConfig === 'object') {
            return themeConfig;
          }
        }
      } catch (clientError) {
        const headers = this.getGuestTokenHeader();

        const fallbackResponse = await fetch(
          '/api/v1/theme/?q=(filters:!((col:theme_name,opr:eq,value:THEME_DEFAULT),(col:is_system,opr:eq,value:!t)))',
          { headers },
        );
        if (fallbackResponse.ok) {
          const fallbackData = await fallbackResponse.json();
          if (fallbackData.result?.length > 0) {
            const themeConfig = JSON.parse(fallbackData.result[0].json_data);
            if (themeConfig && typeof themeConfig === 'object') {
              return themeConfig;
            }
          }
        }
      }
    } catch (error) {
      // Log for debugging but don't fail - fallback to cached theme will be used
      console.warn('Failed to fetch system default theme:', error);
    }

    return null;
  }
}

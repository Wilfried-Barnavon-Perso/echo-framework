// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

export type SettingsTabId =
	| 'general'
	| 'interface'
	| 'notifications'
	| 'shortcuts'
	| 'llm_auth'
	| 'audio'
	| 'data_controls'
	| 'account'
	| 'about';

export type SettingsGroupId = 'Basics' | 'Preferences' | 'Data' | 'Profile';

export interface SettingsTabMeta {
	id: SettingsTabId;
	group: SettingsGroupId;
	labelKey: string;
	fallbackLabel: string;
	keywords: readonly string[];
}

export const SETTINGS_TABS: readonly SettingsTabMeta[] = [
	{
		id: 'general',
		group: 'Basics',
		labelKey: 'echo.settings.tab_general',
		fallbackLabel: 'Général',
		keywords: ['theme', 'language', 'locale', 'currency', 'devise', 'langue', 'thème', 'system', 'oled', 'light', 'dark']
	},
	{
		id: 'interface',
		group: 'Basics',
		labelKey: 'echo.settings.tab_interface',
		fallbackLabel: 'Interface',
		keywords: ['ui', 'chat', 'input', 'voice', 'file', 'bubble', 'widescreen', 'markdown', 'font', 'contrast', 'scale']
	},
	{
		id: 'notifications',
		group: 'Preferences',
		labelKey: 'echo.settings.tab_notifications',
		fallbackLabel: 'Notifications',
		keywords: ['notification', 'sound', 'son', 'audio', 'alert', 'browser', 'hey', 'chime', 'soft', 'bell', 'tap']
	},
	{
		id: 'shortcuts',
		group: 'Preferences',
		labelKey: 'echo.settings.tab_shortcuts',
		fallbackLabel: 'Raccourcis',
		keywords: ['shortcut', 'keyboard', 'keybinding', 'raccourci', 'clavier', 'ctrl', 'cmd']
	},
	{
		id: 'llm_auth',
		group: 'Preferences',
		labelKey: 'echo.llm_auth.title',
		fallbackLabel: 'Moteurs IA',
		keywords: ['llm', 'auth', 'engine', 'model', 'moteur', 'oauth', 'api key', 'quota', 'pantheon']
	},
	{
		id: 'audio',
		group: 'Preferences',
		labelKey: 'echo.settings.tab_audio',
		fallbackLabel: 'Audio',
		keywords: ['audio', 'stt', 'tts', 'voice', 'speech', 'voix', 'micro', 'speed', 'pitch', 'hermes', 'peitho']
	},
	{
		id: 'data_controls',
		group: 'Data',
		labelKey: 'echo.settings.tab_data_controls',
		fallbackLabel: 'Données',
		keywords: ['data', 'export', 'import', 'archive', 'delete', 'shared', 'files', 'json', 'données', 'partage']
	},
	{
		id: 'account',
		group: 'Profile',
		labelKey: 'echo.settings.tab_account',
		fallbackLabel: 'Compte',
		keywords: ['account', 'profile', 'avatar', 'name', 'gender', 'genre', 'sso', 'mfa', 'compte', 'profil']
	},
	{
		id: 'about',
		group: 'Profile',
		labelKey: 'echo.settings.tab_about',
		fallbackLabel: 'À propos',
		keywords: ['about', 'version', 'license', 'apache', 'twemoji', 'build', 'apropos', 'licence']
	}
] as const;

const normalize = (value: string): string =>
	value
		.normalize('NFD')
		.replace(/[\u0300-\u036f]/g, '')
		.toLowerCase()
		.trim();

export function searchSettingsTabs(
	query: string,
	t: (key: string, opts?: { defaultValue?: string }) => string,
	enCatalog?: Record<string, string>
): SettingsTabMeta[] {
	const needle = normalize(query);
	if (!needle) return [...SETTINGS_TABS];

	return SETTINGS_TABS.filter((tab) => {
		const localizedLabel = t(tab.labelKey, { defaultValue: tab.fallbackLabel });
		const enLabel = enCatalog?.[tab.labelKey] ?? '';
		const haystack = normalize(
			[tab.id, tab.group, tab.fallbackLabel, localizedLabel, enLabel, ...tab.keywords].join(' ')
		);
		return haystack.includes(needle);
	});
}

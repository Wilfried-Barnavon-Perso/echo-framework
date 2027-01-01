// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { describe, expect, it } from 'vitest';
import { SETTINGS_TABS, searchSettingsTabs } from '$lib/utils/settings-search';

const frT = (key: string, opts?: { defaultValue?: string }) => {
	const map: Record<string, string> = {
		'echo.settings.tab_general': 'Général',
		'echo.settings.tab_interface': 'Interface',
		'echo.settings.tab_notifications': 'Notifications',
		'echo.settings.tab_shortcuts': 'Raccourcis',
		'echo.llm_auth.title': 'Moteurs IA',
		'echo.settings.tab_audio': 'Audio',
		'echo.settings.tab_data_controls': 'Données',
		'echo.settings.tab_account': 'Compte',
		'echo.settings.tab_about': 'À propos'
	};
	return map[key] ?? opts?.defaultValue ?? key;
};

const enCatalog: Record<string, string> = {
	'echo.settings.tab_general': 'General',
	'echo.settings.tab_data_controls': 'Data Controls',
	'echo.settings.tab_account': 'Account',
	'echo.settings.tab_about': 'About'
};

describe('SETTINGS_TABS & searchSettingsTabs', () => {
	it('defines exactly 9 sovereign settings tabs across 4 groups', () => {
		expect(SETTINGS_TABS).toHaveLength(9);
		expect(SETTINGS_TABS.map((t) => t.id)).toEqual([
			'general',
			'interface',
			'notifications',
			'shortcuts',
			'llm_auth',
			'audio',
			'data_controls',
			'account',
			'about'
		]);
		expect(new Set(SETTINGS_TABS.map((t) => t.group))).toEqual(
			new Set(['Basics', 'Preferences', 'Data', 'Profile'])
		);
	});

	it('returns all 9 tabs on empty query', () => {
		expect(searchSettingsTabs('', frT, enCatalog)).toHaveLength(9);
		expect(searchSettingsTabs('   ', frT, enCatalog)).toHaveLength(9);
	});

	it('matches French labels accent-insensitively', () => {
		expect(searchSettingsTabs('donnees', frT).map((t) => t.id)).toContain('data_controls');
		expect(searchSettingsTabs('a propos', frT).map((t) => t.id)).toContain('about');
		expect(searchSettingsTabs('moteurs', frT).map((t) => t.id)).toContain('llm_auth');
	});

	it('falls back to English catalog labels', () => {
		expect(searchSettingsTabs('Data Controls', frT, enCatalog).map((t) => t.id)).toEqual([
			'data_controls'
		]);
	});
});

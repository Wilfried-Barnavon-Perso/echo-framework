// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import fs from 'node:fs';
import path from 'node:path';
import { describe, expect, it } from 'vitest';
import { SOVEREIGN_THEMES } from '$lib/constants';
import languages from '$lib/i18n/locales/languages.json';
import { SETTINGS_TABS } from '$lib/utils/settings-search';

const SILO_C_ROOTS = [
	'src/lib/apis/tasks',
	'src/lib/apis/admin',
	'src/lib/components/settings',
	'src/lib/components/admin',
	'src/lib/components/common/EchoOnBoarding.svelte',
	'src/lib/components/common/EchoChangelogModal.svelte',
	'src/lib/components/common/EchoNotificationToast.svelte',
	'src/routes/(app)/admin'
];

function collectFiles(target: string): string[] {
	const full = path.resolve(process.cwd(), target);
	if (!fs.existsSync(full)) return [];
	const stat = fs.statSync(full);
	if (stat.isFile()) return [full];
	return fs.readdirSync(full, { withFileTypes: true }).flatMap((entry) => {
		const next = path.join(full, entry.name);
		return entry.isDirectory() ? collectFiles(next) : [next];
	});
}

describe('Silo C admin & settings sovereignty parity', () => {
	it('exposes exactly 4 admin settings sub-tabs', () => {
		const adminSettingsSrc = fs.readFileSync(
			path.resolve(process.cwd(), 'src/lib/components/admin/AdminSettings.svelte'),
			'utf-8'
		);
		expect(adminSettingsSrc).toContain("'general'");
		expect(adminSettingsSrc).toContain("'interface'");
		expect(adminSettingsSrc).toContain("'models'");
		expect(adminSettingsSrc).toContain("'observability'");
		expect(adminSettingsSrc).toContain('EchoAdminModels');
		expect(adminSettingsSrc).toContain('EchoCortexAuditPanel');
		expect(adminSettingsSrc).not.toContain('Analytics.svelte');
	});

	it('excludes forbidden legacy features and themes across Silo C files', () => {
		expect(SOVEREIGN_THEMES).not.toContain('her');
		expect(languages.map((l) => l.code)).not.toContain('dg-DG');
		expect(SETTINGS_TABS.map((t) => t.id)).not.toContain('webhooks');

		const files = SILO_C_ROOTS.flatMap(collectFiles);
		expect(files.length).toBeGreaterThanOrEqual(20);

		const forbiddenPatterns = [
			'Analytics.svelte',
			'Events.svelte',
			'CommunityDiscover',
			'FunctionHistory',
			'ENABLE_COMMENTS',
			'ENABLE_USER_WEBHOOKS',
			'openWebUiLicenseText',
			'dual_license',
			'dg-DG'
		];

		for (const file of files) {
			const content = fs.readFileSync(file, 'utf-8');
			for (const token of forbiddenPatterns) {
				expect(content, `${path.basename(file)} must not reference ${token}`).not.toContain(token);
			}
			if (file.endsWith('.svelte')) {
				const norm = file.replace(/\\/g, '/');
				if (norm.endsWith('/lib/components/admin/Settings/EchoAdminModels.svelte')) {
					continue;
				}
				const lines = content.split(/\r?\n/).length;
				expect(lines, `${path.basename(file)} exceeds 600 lines`).toBeLessThanOrEqual(600);
				expect(content, `${path.basename(file)} must not call fetch(`).not.toMatch(/\bfetch\s*\(/);
			}
		}
	});
});

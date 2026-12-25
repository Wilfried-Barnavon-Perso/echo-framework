import { describe, it, expect } from 'vitest';
import fs from 'node:fs';
import path from 'node:path';

describe('Static checks on EchoChannelHeaderControls.svelte and stores/echo/index.ts', () => {
	const repoRoot = path.resolve(__dirname, '..', '..');
	const controlsPath = path.join(
		repoRoot,
		'16-docker-echo-webui',
		'src',
		'lib',
		'components',
		'echo',
		'channels',
		'EchoChannelHeaderControls.svelte'
	);
	const echoStorePath = path.join(
		repoRoot,
		'16-docker-echo-webui',
		'src',
		'lib',
		'stores',
		'echo',
		'index.ts'
	);

	it('EchoChannelHeaderControls.svelte uses composedPath() in handleWindowClick', () => {
		const src = fs.readFileSync(controlsPath, 'utf-8');
		const match = src.match(/const handleWindowClick\s*=\s*\(e:\s*MouseEvent\)\s*=>\s*\{[\s\S]*?\n\t\};/);
		expect(match).not.toBeNull();
		expect(match![0]).toContain('composedPath()');
	});

	it('EchoChannelHeaderControls.svelte uses on:click|stopPropagation on all 4 confirmation toggles', () => {
		const src = fs.readFileSync(controlsPath, 'utf-8');
		expect(src).toMatch(/on:click\|stopPropagation=\{\(\)\s*=>\s*\(confirmDeleteChannel\s*=\s*true\)\}/);
		expect(src).toMatch(/on:click\|stopPropagation=\{\(\)\s*=>\s*\(confirmDeleteChannel\s*=\s*false\)\}/);
		expect(src).toMatch(/on:click\|stopPropagation=\{\(\)\s*=>\s*\(confirmLeaveChannel\s*=\s*true\)\}/);
		expect(src).toMatch(/on:click\|stopPropagation=\{\(\)\s*=>\s*\(confirmLeaveChannel\s*=\s*false\)\}/);
	});

	it('EchoChannelHeaderControls.svelte has no premature if (!token) return; guard (SSO cookie-only)', () => {
		const src = fs.readFileSync(controlsPath, 'utf-8');
		expect(src).not.toContain('if (!token) return;');
	});

	it('stores/echo/index.ts does not block clearEchoChannelUnread or refreshEchoChannelState on !token', () => {
		const src = fs.readFileSync(echoStorePath, 'utf-8');
		const clearMatch = src.match(/export const clearEchoChannelUnread[\s\S]*?\n\};/);
		expect(clearMatch).not.toBeNull();
		expect(clearMatch![0]).not.toContain('if (!token) return;');

		const refreshMatch = src.match(/export const refreshEchoChannelState[\s\S]*?\n\};/);
		expect(refreshMatch).not.toBeNull();
		expect(refreshMatch![0]).toContain('if (!cid || !isSavedChatId(cid)) return null;');
		expect(refreshMatch![0]).not.toContain('!token');
	});
});

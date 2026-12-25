import { describe, it, expect, vi } from 'vitest';
import fs from 'node:fs';
import path from 'node:path';

vi.mock('$lib/constants', () => ({
	WEBUI_BASE_URL: ''
}));

vi.mock('$lib/i18n', () => ({
	default: {
		subscribe: (fn: (val: { t: (k: string) => string }) => void) => {
			fn({ t: (k: string) => k });
			return () => {};
		}
	}
}));

import {
	parseSideChatSseBuffer,
	buildVerbatimMergeContent,
	type SideChatMessage
} from '$lib/apis/echo/side_chat';

describe('parseSideChatSseBuffer', () => {
	it('parses a single complete LF frame', () => {
		const raw = 'data: {"type":"delta","delta":"Bonjour"}\n\n';
		const { events, rest } = parseSideChatSseBuffer(raw);
		expect(rest).toBe('');
		expect(events).toEqual([{ type: 'delta', delta: 'Bonjour' }]);
	});

	it('handles fragmented chunks via rest buffer', () => {
		const chunk1 = 'data: {"type":"thinking","delta":"Ana';
		const res1 = parseSideChatSseBuffer(chunk1);
		expect(res1.events).toEqual([]);
		expect(res1.rest).toBe(chunk1);

		const chunk2 = 'lyse"}\n\ndata: {"type":"done","cancelled":false,"active_model":"gemini"}\n\n';
		const res2 = parseSideChatSseBuffer(res1.rest + chunk2);
		expect(res2.rest).toBe('');
		expect(res2.events).toEqual([
			{ type: 'thinking', delta: 'Analyse' },
			{ type: 'done', cancelled: false, active_model: 'gemini' }
		]);
	});

	it('parses multiple CRLF frames', () => {
		const raw =
			'data: {"type":"meta","side_id":"s1","active_model":"m1","title":"T1","step_index":1}\r\n\r\n' +
			'data: {"type":"delta","delta":"OK"}\r\n\r\n';
		const { events, rest } = parseSideChatSseBuffer(raw);
		expect(rest).toBe('');
		expect(events).toHaveLength(2);
		expect(events[0]).toMatchObject({ type: 'meta', side_id: 's1', title: 'T1' });
		expect(events[1]).toEqual({ type: 'delta', delta: 'OK' });
	});

	it('ignores comments, empty frames, and malformed JSON without throwing', () => {
		const raw =
			': keepalive\n\n' +
			'\n\n' +
			'data: {not valid json}\n\n' +
			'data: {"type":"delta","delta":"valid"}\n\n';
		const { events, rest } = parseSideChatSseBuffer(raw);
		expect(rest).toBe('');
		expect(events).toEqual([{ type: 'delta', delta: 'valid' }]);
	});
});

describe('buildVerbatimMergeContent', () => {
	const sampleMessages: SideChatMessage[] = [
		{ step_index: 2, role: 'assistant', text: '  Réponse A  ' },
		{ step_index: 1, role: 'user', text: '  Question 1  ' },
		{ step_index: 3, role: 'user', text: '   ' },
		{ step_index: 4, role: 'model', text: 'Réponse B' }
	];

	it('returns empty string when selection is empty or only whitespace', () => {
		expect(buildVerbatimMergeContent(sampleMessages, [])).toBe('');
		expect(buildVerbatimMergeContent(sampleMessages, [3])).toBe('');
	});

	it('returns trimmed raw text without prefix when a single message is selected', () => {
		expect(buildVerbatimMergeContent(sampleMessages, [2])).toBe('Réponse A');
	});

	it('sorts multi-selection by step_index ascending with separator and role prefixes', () => {
		const result = buildVerbatimMergeContent(sampleMessages, [4, 1, 2]);
		expect(result).toBe(
			'[user]\nQuestion 1\n\n---\n\n[assistant]\nRéponse A\n\n---\n\n[assistant]\nRéponse B'
		);
	});
});

describe('Static checks on EchoSideChatTab.svelte and ChatTabs.svelte', () => {
	const repoRoot = path.resolve(__dirname, '..', '..');
	const sideChatTabPath = path.join(
		repoRoot,
		'16-docker-echo-webui',
		'src',
		'lib',
		'components',
		'echo',
		'EchoSideChatTab.svelte'
	);
	const chatTabsPath = path.join(
		repoRoot,
		'16-docker-echo-webui',
		'src',
		'lib',
		'components',
		'chat',
		'ChatTabs.svelte'
	);

	it('EchoSideChatTab.svelte uses no native confirm()/prompt() and references echo.side_chat.merge', () => {
		const src = fs.readFileSync(sideChatTabPath, 'utf-8');
		expect(src).not.toMatch(/\b(?:window\.)?(?:confirm|prompt)\s*\(/);
		expect(src).toContain('echo.side_chat.merge');
		expect(src).toContain('getEchoModelBadge');
		expect(src).toContain('echoActiveModel');
	});

	it('ChatTabs.svelte wires echo-side-chat without dismissing auto-tabs on close', () => {
		const src = fs.readFileSync(chatTabsPath, 'utf-8');
		expect(src).toContain('echo-side-chat');
		expect(src).toContain('EchoSideChatTab');
		expect(src).toContain('deleteSideChat');
		expect(src).toContain('skippedSideChatDeleteIds');
		expect(src).not.toMatch(/if\s*\(\s*tab\.kind\?\.\s*startsWith\('echo-'\)\s*\)\s*\{/);
	});
});

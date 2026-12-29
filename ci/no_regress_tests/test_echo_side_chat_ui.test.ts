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
	buildSideChatOutputItems,
	buildSideChatHistory,
	type SideChatMessage,
	type UiSideChatMessage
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

describe('buildSideChatOutputItems', () => {
	it('returns empty array for an empty message without thinking or tools', () => {
		const msg: UiSideChatMessage = {
			step_index: 1,
			role: 'assistant',
			text: '',
			streaming: true
		};
		expect(buildSideChatOutputItems(msg, 'm1')).toEqual([]);
	});

	it('keeps reasoning in_progress without empty message or duration while streaming alone', () => {
		const msg: UiSideChatMessage = {
			step_index: 1,
			role: 'assistant',
			text: '',
			thinking: 'Analyse en cours',
			thinking_duration: 4,
			streaming: true
		};
		const items = buildSideChatOutputItems(msg, 'm1');
		expect(items).toEqual([
			{
				type: 'reasoning',
				id: 'm1-reasoning',
				status: 'in_progress',
				summary: [{ type: 'summary_text', text: 'Analyse en cours' }]
			}
		]);
		expect(items[0]).not.toHaveProperty('duration');
	});

	it('closes reasoning with duration as soon as text arrives', () => {
		const msg: UiSideChatMessage = {
			step_index: 1,
			role: 'assistant',
			text: 'Réponse',
			thinking: 'Plan',
			thinking_duration: 3,
			streaming: true
		};
		const items = buildSideChatOutputItems(msg, 'm2');
		expect(items).toEqual([
			{
				type: 'reasoning',
				id: 'm2-reasoning',
				status: 'completed',
				summary: [{ type: 'summary_text', text: 'Plan' }],
				duration: 3
			},
			{
				type: 'message',
				id: 'm2-msg',
				role: 'assistant',
				status: 'in_progress',
				content: [{ type: 'output_text', text: 'Réponse' }]
			}
		]);
	});

	it('closes reasoning with duration as soon as a tool call arrives', () => {
		const msg: UiSideChatMessage = {
			step_index: 1,
			role: 'assistant',
			text: '',
			thinking: 'Vérification',
			thinking_duration: 2,
			tools: [{ name: 'search', args: { q: 'echo' }, status: 'running' }],
			streaming: true
		};
		const items = buildSideChatOutputItems(msg, 'm3');
		expect(items[0]).toMatchObject({
			type: 'reasoning',
			status: 'completed',
			duration: 2
		});
		expect(items[1]).toEqual({
			type: 'function_call',
			id: 'm3-tool-0',
			call_id: 'm3-tool-0',
			name: 'search',
			arguments: { q: 'echo' },
			status: 'completed'
		});
		expect(items).toHaveLength(2);
	});

	it('maps tool states: running/pending/empty-streaming omit output, ok/done emit output, error/failed mark failed without output', () => {
		const msg: UiSideChatMessage = {
			step_index: 1,
			role: 'assistant',
			text: 'Terminé',
			streaming: true,
			tools: [
				{ name: 't_running', status: 'running' },
				{ name: 't_pending', status: 'pending' },
				{ name: 't_empty', status: '' },
				{ name: 't_ok', status: 'ok' },
				{ name: 't_done', status: 'done' },
				{ name: 't_error', status: 'error' },
				{ name: 't_failed', status: 'failed' }
			]
		};
		const items = buildSideChatOutputItems(msg, 'm4');
		const calls = items.filter((i) => i.type === 'function_call');
		const outputs = items.filter((i) => i.type === 'function_call_output');

		expect(calls).toHaveLength(7);
		expect(calls.find((c) => c.name === 't_error')?.status).toBe('failed');
		expect(calls.find((c) => c.name === 't_failed')?.status).toBe('failed');
		expect(calls.find((c) => c.name === 't_running')?.status).toBe('completed');
		expect(calls.find((c) => c.name === 't_ok')?.status).toBe('completed');

		expect(outputs).toEqual([
			{
				type: 'function_call_output',
				id: 'm4-tool-3-out',
				call_id: 'm4-tool-3',
				output: [{ type: 'output_text', text: 'ok' }]
			},
			{
				type: 'function_call_output',
				id: 'm4-tool-4-out',
				call_id: 'm4-tool-4',
				output: [{ type: 'output_text', text: 'done' }]
			}
		]);
		expect(items.at(-1)).toMatchObject({
			type: 'message',
			id: 'm4-msg',
			status: 'in_progress'
		});
	});
});

describe('buildSideChatHistory', () => {
	it('returns empty history for an empty message list', () => {
		expect(buildSideChatHistory([])).toEqual({ messages: {}, currentId: null });
	});

	it('builds linear parentId/childrenIds chain and normalizes roles', () => {
		const msgs: UiSideChatMessage[] = [
			{ step_index: 0, role: 'user', text: 'Q1', updated_at: 100 },
			{ step_index: 1, role: 'model', text: 'R1', updated_at: 105 },
			{ step_index: 2, role: 'user', text: 'Q2', streaming: false },
			{ step_index: 3, role: 'assistant', text: 'R2', streaming: true }
		];
		const history = buildSideChatHistory(msgs, {
			sideId: 's1',
			parentModelId: 'echo-parent',
			modelLabel: 'Athena'
		});

		const id0 = 's1-s0-0';
		const id1 = 's1-s1-1';
		const id2 = 's1-s2-2';
		const id3 = 's1-s3-3';

		expect(history.currentId).toBe(id3);
		expect(history.messages[id0]).toMatchObject({
			id: id0,
			parentId: null,
			childrenIds: [id1],
			role: 'user',
			content: 'Q1',
			timestamp: 100,
			done: true
		});
		expect(history.messages[id1]).toMatchObject({
			id: id1,
			parentId: id0,
			childrenIds: [id2],
			role: 'assistant',
			content: 'R1',
			model: 'echo-parent',
			modelName: 'Athena',
			timestamp: 105,
			done: true
		});
		expect(history.messages[id2]).toMatchObject({
			id: id2,
			parentId: id1,
			childrenIds: [id3],
			role: 'user',
			timestamp: 0,
			done: true
		});
		expect(history.messages[id3]).toMatchObject({
			id: id3,
			parentId: id2,
			childrenIds: [],
			role: 'assistant',
			model: 'echo-parent',
			modelName: 'Athena',
			timestamp: 0,
			done: false
		});
	});

	it('keeps client_id invariant when server reindexes step_index', () => {
		const before = buildSideChatHistory([
			{ client_id: 'sc-1', step_index: 1, role: 'user', text: 'Hi', updated_at: 42 },
			{ client_id: 'sc-2', step_index: 2, role: 'assistant', text: 'Yo', updated_at: 43 }
		]);
		const after = buildSideChatHistory([
			{ client_id: 'sc-1', step_index: 0, role: 'user', text: 'Hi', updated_at: 42 },
			{ client_id: 'sc-2', step_index: 1, role: 'assistant', text: 'Yo', updated_at: 43 }
		]);

		expect(Object.keys(before.messages)).toEqual(['sc-1', 'sc-2']);
		expect(Object.keys(after.messages)).toEqual(['sc-1', 'sc-2']);
		expect(after.currentId).toBe('sc-2');
		expect(after.messages['sc-1'].childrenIds).toEqual(['sc-2']);
		expect(after.messages['sc-2'].parentId).toBe('sc-1');
	});

	it('maps non-empty error to { content } on assistant messages and omits it when empty or absent', () => {
		const history = buildSideChatHistory(
			[
				{ client_id: 'sc-err', step_index: 0, role: 'assistant', text: '', error: 'Boom' },
				{ client_id: 'sc-empty', step_index: 1, role: 'assistant', text: 'OK', error: '' },
				{ client_id: 'sc-none', step_index: 2, role: 'assistant', text: 'OK' }
			],
			{ sideId: 's1' }
		);

		expect(history.messages['sc-err'].error).toEqual({ content: 'Boom' });
		expect(history.messages['sc-empty']).not.toHaveProperty('error');
		expect(history.messages['sc-none']).not.toHaveProperty('error');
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

	it('EchoSideChatTab.svelte mounts Messages/Modal, drops custom details, uses no native confirm()/prompt() and references echo.side_chat.merge', () => {
		const src = fs.readFileSync(sideChatTabPath, 'utf-8');
		expect(src).toContain("import EchoModal from '$lib/components/echo/ui/EchoModal.svelte';");
		expect(src).toContain("import { echoHostComponents } from '$lib/stores/echo/hostComponents';");
		expect(src).toContain('$echoHostComponents.Messages');
		expect(src).toContain('readOnly={true}');
		expect(src).toContain('chatId=""');
		expect(src).toContain('messagesContainerId={containerId}');
		expect(src).toContain('<EchoModal');
		expect(src).not.toContain('$lib/components/common/');
		expect(src).not.toContain('$lib/components/chat/Messages.svelte');
		expect(src).not.toMatch(/<details\b/);
		expect(src).not.toMatch(/\b(?:window\.)?(?:confirm|prompt)\s*\(/);
		expect(src).toContain('echo.side_chat.merge');
		expect(src).toContain('getEchoModelBadge');
		expect(src).toContain('echoActiveModel');
	});

	it('ChatTabs.svelte wires echo-side-chat with parentModelId without dismissing auto-tabs on close', () => {
		const src = fs.readFileSync(chatTabsPath, 'utf-8');
		expect(src).toContain('echo-side-chat');
		expect(src).toContain('EchoSideChatTab');
		expect(src).toContain('parentModelId');
		expect(src).toContain('deleteSideChat');
		expect(src).toContain('skippedSideChatDeleteIds');
		expect(src).not.toMatch(/if\s*\(\s*tab\.kind\?\.\s*startsWith\('echo-'\)\s*\)\s*\{/);
	});

	it('Zone B cleanup migrates showTabs to echo-side-chat, purges legacy side tabs, orphan shortcuts and placebo side_chat permission', () => {
		const webuiRoot = path.join(repoRoot, '16-docker-echo-webui', 'src', 'lib');
		const storesIndex = fs.readFileSync(path.join(webuiRoot, 'stores', 'index.ts'), 'utf-8');
		const messageInput = fs.readFileSync(
			path.join(webuiRoot, 'components', 'chat', 'MessageInput.svelte'),
			'utf-8'
		);
		const chatTabs = fs.readFileSync(chatTabsPath, 'utf-8');
		const chat = fs.readFileSync(path.join(webuiRoot, 'components', 'chat', 'Chat.svelte'), 'utf-8');
		const chatViewStates = fs.readFileSync(
			path.join(webuiRoot, 'stores', 'chatViewStates.ts'),
			'utf-8'
		);
		const shortcuts = fs.readFileSync(path.join(webuiRoot, 'shortcuts.ts'), 'utf-8');
		const permissions = fs.readFileSync(
			path.join(webuiRoot, 'constants', 'permissions.ts'),
			'utf-8'
		);
		const permissionsView = fs.readFileSync(
			path.join(webuiRoot, 'components', 'admin', 'Users', 'Groups', 'Permissions.svelte'),
			'utf-8'
		);

		expect(storesIndex).toContain("'echo-side-chat'");
		expect(storesIndex).not.toMatch(/showTabs\s*=\s*writable<[\s\S]*?'side'/);
		expect(messageInput).toContain("showTabs.set('echo-side-chat')");
		expect(messageInput).not.toContain("showTabs.set('side')");
		expect(chatTabs).toContain("$showTabs === 'echo-side-chat'");
		expect(chatTabs).not.toContain("$showTabs === 'side'");
		expect(chatTabs).not.toContain("side: 'chat-lines'");
		expect(chat).toContain("$showTabs === 'echo-side-chat'");
		expect(chat).not.toContain("$showTabs === 'side'");

		expect(chatViewStates).toContain("tab.kind === 'side'");
		expect(chatViewStates).toContain("['voice', 'preview', 'echo-vault', 'side'].includes(tab.kind)");
		expect(chatViewStates).toContain("(tab.kind === 'echo-side-chat' && !tab.sideChatId)");

		for (const content of [shortcuts, chatTabs]) {
			expect(content).not.toContain('VOICE_NOTE');
			expect(content).not.toContain('NEW_CHAT_TAB');
		}

		expect(permissions).not.toContain('side_chat');
		expect(permissionsView).not.toContain('side_chat');
	});
});

describe('DIP RichTextInput & Markdown parity contract checks', () => {
	const repoRoot = path.resolve(__dirname, '..', '..');
	const hostComponentsPath = path.join(
		repoRoot,
		'16-docker-echo-webui',
		'src',
		'lib',
		'stores',
		'echo',
		'hostComponents.ts'
	);
	const appLayoutPath = path.join(
		repoRoot,
		'16-docker-echo-webui',
		'src',
		'routes',
		'(app)',
		'+layout.svelte'
	);
	const sideChatTabPath = path.join(
		repoRoot,
		'16-docker-echo-webui',
		'src',
		'lib',
		'components',
		'echo',
		'EchoSideChatTab.svelte'
	);
	const whisperBarPath = path.join(
		repoRoot,
		'16-docker-echo-webui',
		'src',
		'lib',
		'components',
		'echo',
		'channels',
		'EchoPartnerWhisperBar.svelte'
	);

	it('hostComponents.ts exposes EchoHostRichTextInputHandle and RichTextInput, and +layout.svelte registers RichTextInput', () => {
		const hostSrc = fs.readFileSync(hostComponentsPath, 'utf-8');
		const layoutSrc = fs.readFileSync(appLayoutPath, 'utf-8');

		expect(hostSrc).toContain('export interface EchoHostRichTextInputHandle');
		expect(hostSrc).toContain('RichTextInput:');
		expect(hostSrc).toContain('RichTextInput: null');
		expect(layoutSrc).toContain('RichTextInput: EchoHostRichTextInput');
	});

	it('EchoSideChatTab.svelte integrates $echoHostComponents.RichTextInput honoring editor and send settings', () => {
		const src = fs.readFileSync(sideChatTabPath, 'utf-8');

		expect(src).toContain('$echoHostComponents.RichTextInput');
		expect(src).toContain('$settings?.richTextInput');
		expect(src).toContain('$settings?.showFormattingToolbar');
		expect(src).toContain('$settings?.ctrlEnterToSend');
		expect(src).toContain("setText('')");
	});

	it('EchoPartnerWhisperBar.svelte integrates Markdown settings, RichTextInput, and keeps strict HTML/remote content sanitization', () => {
		const src = fs.readFileSync(whisperBarPath, 'utf-8');

		expect(src).toContain('markdown-prose');
		expect(src).toContain('prose-invert');
		expect(src).toContain('$settings?.renderMarkdownInUserMessages');
		expect(src).toContain('$settings?.renderMarkdownInAssistantMessages');
		expect(src).toContain('$echoHostComponents.RichTextInput');
		expect(src).toContain('allowHtml={false}');
		expect(src).toContain('allowRemoteContent={false}');
		expect(src).not.toContain('allowHtml={true}');
		expect(src).not.toContain('allowRemoteContent={true}');
	});
});

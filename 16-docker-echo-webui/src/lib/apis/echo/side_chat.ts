// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 6.68.22.1
import { get } from 'svelte/store';
import i18n from '$lib/i18n';
import {
	ECHO_API_BASE_URL,
	echoRequestJson,
	extractEchoErrorMessage,
	getEchoAcceptLanguage
} from '$lib/apis/echo';
import type { OutputItem } from '$lib/utils/echo/structuredOutput';

export type SideChatMeta = {
	side_id: string;
	title: string;
	created_at: number;
	updated_at: number;
	active_model: string;
	model_policy: string;
	step_count?: number;
	engine_id?: string;
	allow_cognition_adapt?: boolean;
};

export type SideChatToolCallSummary = {
	name: string;
	args?: Record<string, unknown>;
	status?: string;
};

export type SideChatMessage = {
	step_index: number;
	role: 'user' | 'model' | 'assistant' | string;
	text: string;
	thinking?: string;
	model_id?: string | null;
	updated_at?: number;
	tools?: SideChatToolCallSummary[];
};

export type SideChatDetail = {
	meta: SideChatMeta;
	messages: SideChatMessage[];
};

export type SideChatSseEvent =
	| { type: 'meta'; side_id: string; active_model: string; title: string; step_index: number }
	| { type: 'thinking'; delta: string }
	| { type: 'delta'; delta: string }
	| { type: 'tool_start'; name: string; args?: Record<string, unknown> }
	| { type: 'tool_done'; name: string; status?: string }
	| { type: 'model_switch'; previous_model: string; model: string }
	| {
			type: 'done';
			cancelled: boolean;
			active_model: string;
			step_index?: number;
			usage?: Record<string, number>;
			max_rounds_reached?: boolean;
	  }
	| { type: 'error'; error: string };

export type SideChatMergeResult = {
	status: string;
	event_id: string;
	deleted: boolean;
};

export type UiSideChatMessage = SideChatMessage & {
	client_id?: string;
	streaming?: boolean;
	thinking_duration?: number;
	error?: string;
};

export type SideChatHistoryMessage = {
	id: string;
	parentId: string | null;
	childrenIds: string[];
	role: 'user' | 'assistant';
	content: string;
	output?: OutputItem[];
	error?: { content: string };
	model?: string;
	modelName?: string;
	timestamp: number;
	done: boolean;
};

export type SideChatHistory = {
	messages: Record<string, SideChatHistoryMessage>;
	currentId: string | null;
};

export function buildSideChatOutputItems(msg: UiSideChatMessage, msgId: string): OutputItem[] {
	const items: OutputItem[] = [];
	const isStreaming = Boolean(msg.streaming);
	const hasTools = Boolean(msg.tools && msg.tools.length > 0);
	const hasText = msg.text.length > 0;

	if (msg.thinking && msg.thinking.length > 0) {
		// Ne pas clore le reasoning tant que le stream n'a ni outil ni texte.
		const reasoningDone = !isStreaming || hasTools || hasText;
		const reasoningItem: OutputItem = {
			type: 'reasoning',
			id: `${msgId}-reasoning`,
			status: reasoningDone ? 'completed' : 'in_progress',
			summary: [{ type: 'summary_text', text: msg.thinking }]
		};
		if (reasoningDone && typeof msg.thinking_duration === 'number') {
			reasoningItem.duration = msg.thinking_duration;
		}
		items.push(reasoningItem);
	}

	if (hasTools && msg.tools) {
		for (let idx = 0; idx < msg.tools.length; idx++) {
			const tool = msg.tools[idx];
			const callId = `${msgId}-tool-${idx}`;
			const rawStatus = (tool.status ?? '').toLowerCase();
			const isRunning =
				rawStatus === 'running' || rawStatus === 'pending' || (!rawStatus && isStreaming);
			const isError = rawStatus === 'error' || rawStatus === 'failed';

			items.push({
				type: 'function_call',
				id: callId,
				call_id: callId,
				name: tool.name,
				arguments: tool.args ?? '',
				status: isError ? 'failed' : 'completed'
			});

			// Sans function_call_output, ToolCallDisplay affiche Executing... + spinner.
			if (!isRunning && !isError) {
				items.push({
					type: 'function_call_output',
					id: `${callId}-out`,
					call_id: callId,
					output: [{ type: 'output_text', text: rawStatus || 'ok' }]
				});
			}
		}
	}

	// Ne jamais pousser un item message vide en début de stream pour ne pas fermer le reasoning.
	if (hasText) {
		items.push({
			type: 'message',
			id: `${msgId}-msg`,
			role: 'assistant',
			status: isStreaming ? 'in_progress' : 'completed',
			content: [{ type: 'output_text', text: msg.text }]
		});
	}

	return items;
}

export function buildSideChatHistory(
	messages: UiSideChatMessage[],
	options: { sideId?: string; parentModelId?: string; modelLabel?: string } = {}
): SideChatHistory {
	const prefix = options.sideId || 'side';
	const map: Record<string, SideChatHistoryMessage> = {};
	let prevId: string | null = null;

	for (let i = 0; i < messages.length; i++) {
		const msg = messages[i];
		// Identifiant client stable face à la réindexation serveur de step_index.
		const id = msg.client_id || `${prefix}-s${msg.step_index}-${i}`;
		const role: 'user' | 'assistant' = msg.role === 'user' ? 'user' : 'assistant';
		// Timestamp déterministe (sans Date.now()) pour éviter tout churn réactif.
		const timestamp = msg.updated_at ?? 0;

		if (role === 'user') {
			map[id] = {
				id,
				parentId: prevId,
				childrenIds: [],
				role: 'user',
				content: msg.text,
				timestamp,
				done: true
			};
		} else {
			map[id] = {
				id,
				parentId: prevId,
				childrenIds: [],
				role: 'assistant',
				content: msg.text,
				output: buildSideChatOutputItems(msg, id),
				...(msg.error ? { error: { content: msg.error } } : {}),
				model: options.parentModelId || msg.model_id || 'echo',
				modelName: options.modelLabel || msg.model_id || undefined,
				timestamp,
				done: !msg.streaming
			};
		}

		if (prevId !== null) {
			map[prevId].childrenIds.push(id);
		}
		prevId = id;
	}

	return { messages: map, currentId: prevId };
}

export function parseSideChatSseBuffer(buffer: string): {
	events: SideChatSseEvent[];
	rest: string;
} {
	const blocks = buffer.split(/\r?\n\r?\n/);
	const rest = blocks.pop() ?? '';
	const events: SideChatSseEvent[] = [];

	for (const block of blocks) {
		const trimmed = block.trim();
		if (!trimmed) continue;

		const dataLines: string[] = [];
		for (const rawLine of block.split(/\r?\n/)) {
			if (rawLine.startsWith(':')) continue;
			if (rawLine.startsWith('data:')) {
				dataLines.push(rawLine.slice(5).trimStart());
			}
		}

		if (dataLines.length === 0) continue;
		const payload = dataLines.join('\n').trim();
		if (!payload) continue;

		try {
			const parsed = JSON.parse(payload);
			if (parsed && typeof parsed === 'object' && typeof parsed.type === 'string') {
				events.push(parsed as SideChatSseEvent);
			}
		} catch {
			// Ignore malformed JSON frames
		}
	}

	return { events, rest };
}

export function buildVerbatimMergeContent(
	messages: SideChatMessage[],
	selectedIndices: number[]
): string {
	const selectedSet = new Set(selectedIndices);
	const filtered = messages
		.filter((m) => selectedSet.has(m.step_index) && m.text.trim().length > 0)
		.sort((a, b) => a.step_index - b.step_index);

	if (filtered.length === 0) {
		return '';
	}
	if (filtered.length === 1) {
		return filtered[0].text.trim();
	}
	return filtered
		.map((m) => {
			const roleLabel = m.role === 'user' ? 'user' : 'assistant';
			return `[${roleLabel}]\n${m.text.trim()}`;
		})
		.join('\n\n---\n\n');
}

export const listSideChats = async (
	token: string,
	chatId: string
): Promise<{ items: SideChatMeta[] }> => {
	return echoRequestJson<{ items: SideChatMeta[] }>(
		`/side-chat/${encodeURIComponent(chatId)}`,
		token,
		{ method: 'GET' },
		get(i18n).t('echo.side_chat.request_error')
	);
};

export const createSideChat = async (
	token: string,
	chatId: string,
	title?: string
): Promise<SideChatMeta> => {
	return echoRequestJson<SideChatMeta>(
		`/side-chat/${encodeURIComponent(chatId)}`,
		token,
		{
			method: 'POST',
			body: JSON.stringify(title !== undefined ? { title } : {})
		},
		get(i18n).t('echo.side_chat.request_error')
	);
};

export const getSideChatDetail = async (
	token: string,
	chatId: string,
	sideId: string
): Promise<SideChatDetail> => {
	return echoRequestJson<SideChatDetail>(
		`/side-chat/${encodeURIComponent(chatId)}/${encodeURIComponent(sideId)}`,
		token,
		{ method: 'GET' },
		get(i18n).t('echo.side_chat.request_error')
	);
};

export const streamSideChatTurn = async (
	token: string,
	chatId: string,
	sideId: string,
	message: string,
	onEvent: (evt: SideChatSseEvent) => void,
	signal?: AbortSignal
): Promise<void> => {
	const headers: Record<string, string> = {
		Accept: 'text/event-stream',
		'Content-Type': 'application/json'
	};
	const acceptLang = getEchoAcceptLanguage();
	if (acceptLang) {
		headers['Accept-Language'] = acceptLang;
	}
	if (token) {
		headers.authorization = `Bearer ${token}`;
	}

	const res = await fetch(
		`${ECHO_API_BASE_URL}/side-chat/${encodeURIComponent(chatId)}/${encodeURIComponent(sideId)}/stream`,
		{
			method: 'POST',
			credentials: 'include',
			headers,
			body: JSON.stringify({ message }),
			signal
		}
	);

	if (!res.ok) {
		throw new Error(
			await extractEchoErrorMessage(res, get(i18n).t('echo.side_chat.request_error'))
		);
	}

	if (!res.body) {
		throw new Error(get(i18n).t('echo.side_chat.request_error'));
	}

	const reader = res.body.getReader();
	const decoder = new TextDecoder('utf-8');
	let buffer = '';

	try {
		while (true) {
			const { value, done } = await reader.read();
			if (done) break;
			if (value) {
				buffer += decoder.decode(value, { stream: true });
				const { events, rest } = parseSideChatSseBuffer(buffer);
				buffer = rest;
				for (const evt of events) {
					onEvent(evt);
				}
			}
		}

		buffer += decoder.decode();
		if (buffer.trim()) {
			const { events } = parseSideChatSseBuffer(`${buffer}\n\n`);
			for (const evt of events) {
				onEvent(evt);
			}
		}
	} finally {
		reader.releaseLock();
	}
};

export const summarizeSideChat = async (
	token: string,
	chatId: string,
	sideId: string,
	stepIndices?: number[]
): Promise<{ summary: string }> => {
	return echoRequestJson<{ summary: string }>(
		`/side-chat/${encodeURIComponent(chatId)}/${encodeURIComponent(sideId)}/summarize`,
		token,
		{
			method: 'POST',
			body: JSON.stringify(stepIndices !== undefined ? { step_indices: stepIndices } : {})
		},
		get(i18n).t('echo.side_chat.request_error')
	);
};

export const mergeSideChat = async (
	token: string,
	chatId: string,
	sideId: string,
	content: string,
	mode: 'verbatim' | 'summary',
	title?: string
): Promise<SideChatMergeResult> => {
	return echoRequestJson<SideChatMergeResult>(
		`/side-chat/${encodeURIComponent(chatId)}/${encodeURIComponent(sideId)}/merge`,
		token,
		{
			method: 'POST',
			body: JSON.stringify({
				content,
				mode,
				...(title !== undefined ? { title } : {})
			})
		},
		get(i18n).t('echo.side_chat.request_error')
	);
};

export const deleteSideChat = async (
	token: string,
	chatId: string,
	sideId: string
): Promise<{ status: string; side_id: string; deleted: boolean }> => {
	return echoRequestJson<{ status: string; side_id: string; deleted: boolean }>(
		`/side-chat/${encodeURIComponent(chatId)}/${encodeURIComponent(sideId)}`,
		token,
		{ method: 'DELETE' },
		get(i18n).t('echo.side_chat.request_error')
	);
};

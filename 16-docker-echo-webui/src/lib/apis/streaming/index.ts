// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { EventSourceParserStream } from 'eventsource-parser/stream';
import type { ParsedEvent } from 'eventsource-parser';
import { WEBUI_BASE_URL } from '$lib/constants';
import { apiRequest, buildAuthHeaders } from '../http';

export interface ResponseUsage {
	prompt_tokens: number;
	completion_tokens: number;
	total_tokens: number;
	[other: string]: unknown;
}

export interface TextStreamUpdate {
	done: boolean;
	value: string;
	sources?: unknown;
	selectedModelId?: unknown;
	error?: unknown;
	usage?: ResponseUsage;
}

async function* openAIStreamToIterator(
	reader: ReadableStreamDefaultReader<ParsedEvent>
): AsyncGenerator<TextStreamUpdate> {
	while (true) {
		const { value, done } = await reader.read();
		if (done) {
			yield { done: true, value: '' };
			break;
		}
		if (!value) continue;
		const data = value.data;
		if (data.startsWith('[DONE]')) {
			yield { done: true, value: '' };
			break;
		}
		try {
			const parsed = JSON.parse(data) as Record<string, any>;
			if (parsed.error) {
				yield { done: true, value: '', error: parsed.error };
				break;
			}
			if (parsed.sources) {
				yield { done: false, value: '', sources: parsed.sources };
				continue;
			}
			if (parsed.selected_model_id) {
				yield { done: false, value: '', selectedModelId: parsed.selected_model_id };
				continue;
			}
			if (parsed.usage) {
				yield { done: false, value: '', usage: parsed.usage as ResponseUsage };
				continue;
			}
			yield {
				done: false,
				value: String(parsed.choices?.[0]?.delta?.content ?? '')
			};
		} catch {
			// Skip malformed SSE payloads without breaking the stream.
		}
	}
}

async function* splitLargeChunksIterator(
	iterator: AsyncGenerator<TextStreamUpdate>
): AsyncGenerator<TextStreamUpdate> {
	for await (const update of iterator) {
		if (update.done || update.error || update.sources || update.selectedModelId || update.usage) {
			yield update;
			if (update.done) return;
			continue;
		}
		const text = update.value;
		if (text.length <= 5) {
			yield update;
			continue;
		}
		let cursor = 0;
		while (cursor < text.length) {
			const size = Math.min(text.length - cursor, 1 + Math.floor(Math.random() * 3));
			yield { done: false, value: text.slice(cursor, cursor + size) };
			cursor += size;
		}
	}
}

export async function createOpenAITextStream(
	responseBody: ReadableStream<Uint8Array>,
	splitLargeChunks = false
): Promise<AsyncGenerator<TextStreamUpdate>> {
	const reader = responseBody
		.pipeThrough(new TextDecoderStream() as unknown as TransformStream<Uint8Array, string>)
		.pipeThrough(new EventSourceParserStream())
		.getReader();
	const base = openAIStreamToIterator(reader);
	return splitLargeChunks ? splitLargeChunksIterator(base) : base;
}

export async function chatCompletionRequest(
	token: string,
	body: Record<string, unknown>,
	signal?: AbortSignal
): Promise<Response> {
	return fetch(`${WEBUI_BASE_URL}/api/chat/completions`, {
		method: 'POST',
		credentials: 'include',
		headers: buildAuthHeaders(token, { Accept: 'text/event-stream' }, true),
		body: JSON.stringify(body),
		signal
	});
}

export async function chatCompletedRequest(
	token: string,
	body: Record<string, unknown>
): Promise<Record<string, unknown>> {
	return apiRequest<Record<string, unknown>>(`${WEBUI_BASE_URL}/api/chat/completed`, {
		method: 'POST',
		token,
		json: body
	});
}

export async function stopChatTasks(
	token: string,
	chatId: string
): Promise<Record<string, unknown>> {
	return apiRequest<Record<string, unknown>>(
		`${WEBUI_BASE_URL}/api/tasks/chat/${encodeURIComponent(chatId)}/stop`,
		{ method: 'POST', token }
	);
}

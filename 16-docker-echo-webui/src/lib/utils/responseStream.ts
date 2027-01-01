// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

export type OutputContentPart = {
	type?: string;
	text?: unknown;
	[key: string]: unknown;
};

export type OutputItem = {
	type?: string;
	id?: string;
	call_id?: string;
	name?: string;
	display_label?: string;
	display_labels?: { running?: string; completed?: string };
	status?: string;
	hidden?: boolean;
	arguments?: unknown;
	content?: OutputContentPart[];
	summary?: OutputContentPart[] | string;
	output?: OutputContentPart[];
	files?: unknown;
	embeds?: unknown;
	code?: string;
	lang?: string;
	duration?: number | string | null;
	[key: string]: unknown;
};

export type ResponseStreamEvent = {
	type?: string;
	item_id?: string;
	output_index?: number;
	content_index?: number;
	summary_index?: number;
	item?: OutputItem;
	part?: OutputContentPart;
	delta?: unknown;
	text?: unknown;
	arguments?: unknown;
	response?: { output?: OutputItem[]; [key: string]: unknown };
	[key: string]: unknown;
};

export function normalizeOutputParts(raw: unknown, defaultType = 'output_text'): OutputContentPart[] {
	if (Array.isArray(raw)) return raw as OutputContentPart[];
	if (typeof raw === 'string' && raw.length > 0) return [{ type: defaultType, text: raw }];
	return [];
}

function getTextFromParts(parts: unknown): string {
	return normalizeOutputParts(parts)
		.map((p) => (p?.text === undefined || p?.text === null ? '' : String(p.text)))
		.join('');
}

export function getOutputText(output?: OutputItem[] | null): string {
	return (output ?? [])
		.filter((item) => item?.type === 'message')
		.map((item) => getTextFromParts(normalizeOutputParts(item.content, 'output_text')))
		.filter((text) => text.trim())
		.join('\n');
}

function appendDelta(current: unknown, delta: unknown): unknown {
	if (typeof current === 'string' || typeof delta === 'string') {
		return `${current ?? ''}${delta ?? ''}`;
	}
	if (
		current &&
		delta &&
		typeof current === 'object' &&
		typeof delta === 'object' &&
		!Array.isArray(current) &&
		!Array.isArray(delta)
	) {
		return { ...(current as Record<string, unknown>), ...(delta as Record<string, unknown>) };
	}
	return delta ?? current ?? '';
}

function ensureOutputItem(output: OutputItem[], index: number, fallback?: OutputItem): OutputItem {
	while (output.length <= index) {
		output.push(
			output.length === index && fallback
				? { ...fallback }
				: { type: 'message', status: 'in_progress', role: 'assistant', content: [] }
		);
	}
	output[index] = { ...output[index] };
	return output[index];
}

function ensurePart(parts: OutputContentPart[], index: number, fallback?: OutputContentPart): OutputContentPart {
	while (parts.length <= index) {
		parts.push(fallback ? { ...fallback } : { type: 'output_text', text: '' });
	}
	parts[index] = { ...parts[index] };
	return parts[index];
}

function findOutputItemIndex(output: OutputItem[], item: OutputItem): number {
	return output.findIndex(
		(existing) =>
			(Boolean(item.id) && existing?.id === item.id) ||
			(Boolean(item.call_id) && existing?.type === item.type && existing?.call_id === item.call_id)
	);
}

function updatesOutputItem(eventType: string): boolean {
	return (
		eventType === 'response.content_part.added' ||
		eventType === 'response.reasoning_summary_part.added' ||
		eventType.endsWith('.delta') ||
		eventType.endsWith('.done')
	);
}

export function applyResponseStreamEvent(
	output: OutputItem[] = [],
	event: ResponseStreamEvent
): OutputItem[] {
	const eventType = event?.type ?? '';
	if (!eventType.startsWith('response.')) return output;

	if (eventType === 'response.completed') {
		if (!event.response?.output?.length) return output;
		const next = [...output];
		for (const item of event.response.output) {
			const idx = findOutputItemIndex(next, item);
			if (idx >= 0) next[idx] = item;
			else next.push(item);
		}
		return next;
	}

	const next = [...output];
	const byIdIdx = event.item_id
		? next.findIndex((item) => item?.id === event.item_id || item?.call_id === event.item_id)
		: -1;
	const outputIndex = byIdIdx >= 0 ? byIdIdx : (event.output_index ?? Math.max(output.length - 1, 0));

	if (eventType === 'response.output_item.added' || eventType === 'response.output_item.done') {
		if (!event.item) return output;
		const item = { ...event.item };
		const existingIdx = findOutputItemIndex(next, item);
		if (existingIdx >= 0) next[existingIdx] = item;
		else if (eventType === 'response.output_item.added' && outputIndex < next.length) next.splice(outputIndex, 0, item);
		else if (outputIndex < next.length) next[outputIndex] = item;
		else next.push(item);
		return next;
	}

	if (!updatesOutputItem(eventType)) return output;

	const item = ensureOutputItem(next, outputIndex, {
		id: event.item_id,
		type: eventType.includes('reasoning')
			? 'reasoning'
			: eventType.includes('function_call')
				? 'function_call'
				: 'message',
		status: 'in_progress',
		role: 'assistant',
		content: []
	});

	if (eventType === 'response.content_part.added') {
		if (item.type === 'reasoning' || !event.part) return next;
		item.content = [...(item.content ?? [])];
		const idx = event.content_index ?? item.content.length;
		ensurePart(item.content, idx);
		item.content[idx] = { ...event.part };
		return next;
	}

	if (eventType === 'response.reasoning_summary_part.added') {
		if (!event.part) return next;
		item.summary = Array.isArray(item.summary) ? [...item.summary] : [];
		const idx = event.summary_index ?? item.summary.length;
		ensurePart(item.summary, idx, { type: 'summary_text', text: '' });
		item.summary[idx] = { ...event.part };
		return next;
	}

	if (eventType.endsWith('.delta')) {
		const deltaKind = eventType.split('.')[1];
		if (deltaKind === 'function_call_arguments') {
			item.arguments = appendDelta(item.arguments ?? '', event.delta);
			return next;
		}
		if (deltaKind === 'reasoning_summary_text') {
			const idx = event.summary_index ?? 0;
			item.summary = Array.isArray(item.summary) ? [...item.summary] : [];
			const part = ensurePart(item.summary, idx, { type: 'summary_text', text: '' });
			part.text = appendDelta(part.text ?? '', event.delta);
			return next;
		}
		const key = deltaKind === 'output_text' || deltaKind === 'reasoning_text' ? 'text' : deltaKind;
		item.content = [...(item.content ?? [])];
		const part = ensurePart(item.content, event.content_index ?? 0);
		part[key] = appendDelta(part[key], event.delta);
		return next;
	}

	if (eventType.endsWith('.done')) {
		const kind = eventType.split('.')[1];
		if (kind === 'content_part' && event.part) {
			item.content = [...(item.content ?? [])];
			const idx = event.content_index ?? Math.max(item.content.length - 1, 0);
			ensurePart(item.content, idx);
			item.content[idx] = { ...event.part };
		} else if (kind === 'function_call_arguments' && event.arguments !== undefined) {
			item.arguments = event.arguments;
		} else if (
			(kind === 'output_text' || kind === 'text' || kind === 'reasoning_text') &&
			event.text !== undefined
		) {
			item.content = [...(item.content ?? [])];
			const part = ensurePart(item.content, event.content_index ?? 0);
			part.text = event.text;
		}
	}

	return next;
}

export function setOutputText(output: OutputItem[], text: string): OutputItem[] {
	if (text === getOutputText(output)) return output;
	const lastMessage = output.filter((item) => item?.type === 'message').at(-1);
	if (!lastMessage) {
		return [...output, { type: 'message', role: 'assistant', content: [{ type: 'output_text', text }] }];
	}
	return output.map((item) =>
		item?.type === 'message'
			? { ...item, content: item === lastMessage ? [{ type: 'output_text', text }] : [] }
			: item
	);
}

export function replaceOutputMessageText(output: OutputItem[] = [], oldText: string, newText: string): OutputItem[] {
	if (!oldText) return output;
	let replaced = false;
	const next = output.map((item) => {
		if (replaced || item?.type !== 'message' || !Array.isArray(item.content)) return item;
		const idx = item.content.findIndex((p) => typeof p?.text === 'string' && p.text.includes(oldText));
		if (idx === -1) return item;
		replaced = true;
		const nextContent = [...item.content];
		nextContent[idx] = { ...nextContent[idx], text: String(nextContent[idx].text).replace(oldText, () => newText) };
		return { ...item, content: nextContent };
	});
	return replaced ? next : output;
}

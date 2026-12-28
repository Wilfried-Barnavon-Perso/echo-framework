// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 6.69.11.1

export interface ExportableMessage {
	role?: string;
	content?: string | null;
	output?: unknown[] | null;
}

export const BLOB_PLACEHOLDER = '[blob omitted]';

const FULL_BASE64_DATA_URI_RE = /^data:[^;,\s]+;base64,/i;
const INLINE_BASE64_DATA_URI_RE = /data:[^;,\s]+;base64,[A-Za-z0-9+/=_-]+/gi;
const BINARY_JSON_KEYS = new Set(['b64_json', 'image_base64', 'audio_base64']);
const BINARY_VALUE_MIN_LENGTH = 64;
const MAX_JSON_UNWRAP_DEPTH = 5;
const HIDDEN_EXEMPT_STATUSES = new Set(['pending', 'queued', 'requires_approval']);

const DETAILS_TAG_RE = /<details\b([^>]*)>([\s\S]*?)<\/details>/gi;
const SUMMARY_TAG_RE = /<summary\b[^>]*>[\s\S]*?<\/summary>/gi;
const HTML_ATTR_RE = /([a-zA-Z_:][\w:.-]*)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+))/g;
const HTML_ENTITY_RE = /&(#x[0-9a-fA-F]+|#\d+|quot|apos|lt|gt|amp);/g;

// Replaces full or inline base64 data-URIs with a fixed placeholder.
function sanitizeTextBlobs(text: string): string {
	if (!text) {
		return '';
	}
	if (FULL_BASE64_DATA_URI_RE.test(text.trim())) {
		return BLOB_PLACEHOLDER;
	}
	return text.replace(INLINE_BASE64_DATA_URI_RE, BLOB_PLACEHOLDER);
}

// Recursively redacts binary blobs and guards against circular references.
export function sanitizeJsonForExport(value: unknown): unknown {
	const ancestors = new WeakSet<object>();

	const walk = (current: unknown): unknown => {
		if (typeof current === 'string') {
			return sanitizeTextBlobs(current);
		}
		if (current === null || typeof current !== 'object') {
			return current;
		}
		if (ancestors.has(current)) {
			return '[circular]';
		}

		ancestors.add(current);
		try {
			if (Array.isArray(current)) {
				return current.map((entry) => walk(entry));
			}

			const out: Record<string, unknown> = {};
			for (const [key, entry] of Object.entries(current as Record<string, unknown>)) {
				if (
					BINARY_JSON_KEYS.has(key) &&
					typeof entry === 'string' &&
					entry.length >= BINARY_VALUE_MIN_LENGTH
				) {
					out[key] = BLOB_PLACEHOLDER;
				} else {
					out[key] = walk(entry);
				}
			}
			return out;
		} finally {
			ancestors.delete(current);
		}
	};

	return walk(value);
}

// Wraps body in a backtick fence strictly longer than any run inside body.
export function formatCodeBlock(lang: string, body: string): string {
	let maxRun = 0;
	const runs = body.match(/`+/g);
	if (runs) {
		for (const run of runs) {
			if (run.length > maxRun) {
				maxRun = run.length;
			}
		}
	}
	const fence = '`'.repeat(Math.max(3, maxRun + 1));
	return `${fence}${lang}\n${body}\n${fence}`;
}

// Formats an arbitrary tool input/output payload as a fenced Markdown block.
export function formatStructuredPayload(value: unknown, preferJson = true): string {
	if (value === undefined || value === null) {
		return '';
	}

	if (typeof value === 'string') {
		const trimmed = value.trim();
		if (!trimmed) {
			return '';
		}

		if (preferJson) {
			let parsed: unknown = trimmed;
			for (let i = 0; i < MAX_JSON_UNWRAP_DEPTH; i += 1) {
				if (typeof parsed !== 'string') {
					break;
				}
				const candidate = parsed.trim();
				if (
					!candidate.startsWith('{') &&
					!candidate.startsWith('[') &&
					!candidate.startsWith('"')
				) {
					break;
				}
				try {
					parsed = JSON.parse(candidate);
				} catch {
					break;
				}
				if (parsed !== null && typeof parsed === 'object') {
					return formatCodeBlock(
						'json',
						JSON.stringify(sanitizeJsonForExport(parsed), null, 2)
					);
				}
			}
		}

		return formatCodeBlock('text', sanitizeTextBlobs(trimmed));
	}

	if (typeof value === 'object') {
		return formatCodeBlock('json', JSON.stringify(sanitizeJsonForExport(value), null, 2));
	}

	return formatCodeBlock('text', String(value));
}

function isRecord(value: unknown): value is Record<string, unknown> {
	return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function getCallId(item: Record<string, unknown>): string {
	if (typeof item.call_id === 'string' && item.call_id.length > 0) {
		return item.call_id;
	}
	if (typeof item.id === 'string' && item.id.length > 0) {
		return item.id;
	}
	return '';
}

function isHiddenToolCall(item: Record<string, unknown>): boolean {
	return (
		item.type === 'function_call' &&
		item.hidden === true &&
		!HIDDEN_EXEMPT_STATUSES.has(String(item.status ?? ''))
	);
}

function extractContentPartsText(content: unknown): string {
	if (!Array.isArray(content)) {
		return '';
	}
	const parts: string[] = [];
	for (const part of content) {
		if (isRecord(part) && typeof part.text === 'string' && part.text.length > 0) {
			parts.push(part.text);
		}
	}
	const joined = parts.join('');
	if (!joined.trim()) {
		return '';
	}
	return sanitizeTextBlobs(joined);
}

function summarizeNonBinaryFiles(files: unknown[]): Record<string, unknown>[] {
	const summaries: Record<string, unknown>[] = [];
	for (const file of files) {
		if (!isRecord(file)) {
			continue;
		}
		const summary: Record<string, unknown> = {};
		if (typeof file.name === 'string' && file.name.trim()) {
			summary.name = file.name;
		}
		if (typeof file.type === 'string' && file.type.trim()) {
			summary.type = file.type;
		}
		if (
			typeof file.url === 'string' &&
			file.url.trim() &&
			!/^data:/i.test(file.url.trim())
		) {
			summary.url = file.url;
		}
		if (Object.keys(summary).length > 0) {
			summaries.push(summary);
		}
	}
	return summaries;
}

function formatToolResultSections(resultItem: Record<string, unknown>): string[] {
	const sections: string[] = [];
	let hasBlob = false;
	const rawOutput = resultItem.output;

	if (Array.isArray(rawOutput)) {
		const textParts: string[] = [];
		for (const part of rawOutput) {
			if (!isRecord(part)) {
				continue;
			}
			if (
				part.type === 'input_image' ||
				part.type === 'input_file' ||
				(typeof part.file_data === 'string' &&
					(FULL_BASE64_DATA_URI_RE.test(part.file_data.trim()) ||
						part.file_data.trim().length >= BINARY_VALUE_MIN_LENGTH))
			) {
				hasBlob = true;
				continue;
			}
			if (typeof part.text === 'string' && part.text.length > 0) {
				textParts.push(part.text);
			}
		}

		if (textParts.length > 0) {
			const joined = textParts.join('\n').trim();
			if (joined) {
				const formatted = formatStructuredPayload(joined, true);
				if (formatted) {
					sections.push(formatted);
				}
			}
		} else if (!hasBlob && rawOutput.length > 0) {
			const formatted = formatStructuredPayload(rawOutput, true);
			if (formatted) {
				sections.push(formatted);
			}
		}
	} else if (rawOutput !== undefined && rawOutput !== null) {
		const formatted = formatStructuredPayload(rawOutput, true);
		if (formatted) {
			sections.push(formatted);
		}
	}

	if (hasBlob) {
		sections.push(BLOB_PLACEHOLDER);
	}

	if (Array.isArray(resultItem.files) && resultItem.files.length > 0) {
		const fileSummaries = summarizeNonBinaryFiles(resultItem.files);
		if (fileSummaries.length > 0) {
			sections.push(formatStructuredPayload(fileSummaries, true));
		}
	}

	return sections;
}

function formatStructuredOutput(output: unknown[]): string {
	const toolOutputByCallId = new Map<string, Record<string, unknown>>();
	const toolCallByCallId = new Map<string, Record<string, unknown>>();

	for (const rawItem of output) {
		if (!isRecord(rawItem)) {
			continue;
		}
		if (
			rawItem.type === 'function_call_output' &&
			typeof rawItem.call_id === 'string' &&
			rawItem.call_id.length > 0
		) {
			toolOutputByCallId.set(rawItem.call_id, rawItem);
		} else if (rawItem.type === 'function_call') {
			const callId = getCallId(rawItem);
			if (callId) {
				toolCallByCallId.set(callId, rawItem);
			}
		}
	}

	const blocks: string[] = [];

	for (const rawItem of output) {
		if (!isRecord(rawItem)) {
			continue;
		}
		const itemType = rawItem.type;

		if (itemType === 'reasoning') {
			continue;
		}

		if (itemType === 'function_call') {
			if (isHiddenToolCall(rawItem)) {
				continue;
			}
			const callId = getCallId(rawItem);
			const resultItem = callId ? toolOutputByCallId.get(callId) : undefined;
			const name =
				typeof rawItem.name === 'string' && rawItem.name.trim()
					? rawItem.name.trim()
					: 'unknown_tool';

			const lines: string[] = [`#### Tool: ${name}`];
			const inputBlock = formatStructuredPayload(rawItem.arguments, true);
			if (inputBlock) {
				lines.push(`**Input:**\n${inputBlock}`);
			}

			if (resultItem) {
				const outputSections = formatToolResultSections(resultItem);
				if (outputSections.length > 0) {
					lines.push(`**Output:**\n${outputSections.join('\n')}`);
				}
				if (resultItem.status === 'failed') {
					lines.push('**Status:** failed');
				}
			} else {
				const status = typeof rawItem.status === 'string' ? rawItem.status.trim() : '';
				if (status && status !== 'completed') {
					lines.push(`**Status:** ${status}`);
				}
			}

			blocks.push(lines.join('\n\n'));
			continue;
		}

		if (itemType === 'function_call_output') {
			const callId = typeof rawItem.call_id === 'string' ? rawItem.call_id : '';
			if (callId && toolCallByCallId.has(callId)) {
				continue;
			}
			const lines: string[] = ['#### Tool Output'];
			const outputSections = formatToolResultSections(rawItem);
			if (outputSections.length > 0) {
				lines.push(`**Output:**\n${outputSections.join('\n')}`);
			}
			if (rawItem.status === 'failed') {
				lines.push('**Status:** failed');
			}
			if (lines.length > 1) {
				blocks.push(lines.join('\n\n'));
			}
			continue;
		}

		if (itemType === 'open_webui:code_interpreter') {
			const lines: string[] = ['#### Tool: code_interpreter'];
			if (typeof rawItem.code === 'string' && rawItem.code.trim()) {
				lines.push(`**Input:**\n${formatCodeBlock('python', sanitizeTextBlobs(rawItem.code))}`);
			}
			const rawResult = rawItem.outputs !== undefined ? rawItem.outputs : rawItem.result;
			const outputBlock = formatStructuredPayload(rawResult, true);
			if (outputBlock) {
				lines.push(`**Output:**\n${outputBlock}`);
			}
			blocks.push(lines.join('\n\n'));
			continue;
		}

		if (itemType === 'web_search_call' || itemType === 'file_search_call') {
			const lines: string[] = [`#### Tool: ${itemType}`];
			const rawInput = rawItem.action !== undefined ? rawItem.action : rawItem.queries;
			const inputBlock = formatStructuredPayload(rawInput, true);
			if (inputBlock) {
				lines.push(`**Input:**\n${inputBlock}`);
			}
			const outputBlock = formatStructuredPayload(rawItem.results, true);
			if (outputBlock) {
				lines.push(`**Output:**\n${outputBlock}`);
			}
			blocks.push(lines.join('\n\n'));
			continue;
		}

		if (itemType === 'image_generation_call') {
			blocks.push(BLOB_PLACEHOLDER);
			continue;
		}

		if (itemType === 'message') {
			const text = extractContentPartsText(rawItem.content);
			if (text) {
				blocks.push(text);
			}
			continue;
		}

		// Fallback: emit text content only when the unknown item exposes a content array.
		const fallbackText = extractContentPartsText(rawItem.content);
		if (fallbackText) {
			blocks.push(fallbackText);
		}
	}

	return blocks.join('\n\n').trim();
}

function decodeHtmlEntities(input: string): string {
	return input.replace(HTML_ENTITY_RE, (full, entity: string) => {
		switch (entity) {
			case 'quot':
				return '"';
			case 'apos':
				return "'";
			case 'lt':
				return '<';
			case 'gt':
				return '>';
			case 'amp':
				return '&';
			default: {
				const isHex = entity.startsWith('#x') || entity.startsWith('#X');
				const codePoint = Number.parseInt(
					entity.slice(isHex ? 2 : 1),
					isHex ? 16 : 10
				);
				if (Number.isInteger(codePoint) && codePoint >= 0 && codePoint <= 0x10ffff) {
					return String.fromCodePoint(codePoint);
				}
				return full;
			}
		}
	});
}

function parseHtmlAttributes(attrString: string): Record<string, string> {
	const attrs: Record<string, string> = {};
	HTML_ATTR_RE.lastIndex = 0;
	let match: RegExpExecArray | null;
	while ((match = HTML_ATTR_RE.exec(attrString)) !== null) {
		const key = match[1].toLowerCase();
		const rawValue = match[2] ?? match[3] ?? match[4] ?? '';
		attrs[key] = decodeHtmlEntities(rawValue);
	}
	return attrs;
}

function formatLegacyContent(content: string): string {
	if (!content) {
		return '';
	}

	const segments: string[] = [];
	let lastIndex = 0;
	DETAILS_TAG_RE.lastIndex = 0;
	let match: RegExpExecArray | null;

	while ((match = DETAILS_TAG_RE.exec(content)) !== null) {
		const before = content.slice(lastIndex, match.index);
		if (before) {
			segments.push(sanitizeTextBlobs(before));
		}

		const attrs = parseHtmlAttributes(match[1] ?? '');
		const detailType = (attrs.type ?? '').toLowerCase();

		if (detailType === 'reasoning' || detailType === 'thought') {
			// Skip hidden reasoning blocks in exported text.
		} else if (detailType === 'tool_calls') {
			const name = attrs.name && attrs.name.trim() ? attrs.name.trim() : 'unknown_tool';
			const lines: string[] = [`#### Tool: ${name}`];
			const inputBlock = formatStructuredPayload(attrs.arguments, true);
			if (inputBlock) {
				lines.push(`**Input:**\n${inputBlock}`);
			}

			const innerBody = (match[2] ?? '').replace(SUMMARY_TAG_RE, '').trim();
			const rawResult =
				attrs.result !== undefined && attrs.result.trim().length > 0
					? attrs.result
					: innerBody;
			const outputBlock = formatStructuredPayload(rawResult, true);
			if (outputBlock) {
				lines.push(`**Output:**\n${outputBlock}`);
			}

			segments.push(lines.join('\n\n'));
		} else {
			segments.push(sanitizeTextBlobs(match[0]));
		}

		lastIndex = DETAILS_TAG_RE.lastIndex;
	}

	const tail = content.slice(lastIndex);
	if (tail) {
		segments.push(sanitizeTextBlobs(tail));
	}

	return segments.join('').replace(/\n{3,}/g, '\n\n').trim();
}

export function formatMessageAsText(message: ExportableMessage): string {
	if (!message) {
		return '';
	}
	if (Array.isArray(message.output) && message.output.length > 0) {
		return formatStructuredOutput(message.output);
	}
	if (typeof message.content === 'string') {
		return formatLegacyContent(message.content);
	}
	return '';
}

export function formatMessagesAsText(messages: ExportableMessage[]): string {
	if (!Array.isArray(messages)) {
		return '';
	}
	const sections: string[] = [];
	for (const message of messages) {
		const body = formatMessageAsText(message);
		if (!body) {
			continue;
		}
		const role = (message.role ?? 'assistant').toUpperCase();
		sections.push(`### ${role}\n${body}`);
	}
	return sections.join('\n\n').trim();
}

export function computeMenuWidthWithMargin(
	naturalWidth: number,
	viewportWidth: number,
	marginRatio = 1.1
): number {
	if (!Number.isFinite(naturalWidth) || naturalWidth <= 0) {
		return 0;
	}
	const target = Math.ceil(naturalWidth * marginRatio);
	if (Number.isFinite(viewportWidth) && viewportWidth > 0) {
		return Math.min(target, Math.max(120, Math.floor(viewportWidth - 32)));
	}
	return target;
}

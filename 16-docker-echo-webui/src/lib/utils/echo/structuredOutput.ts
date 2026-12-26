// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 6.68.22.1

export type OutputSummaryPart = { type: 'summary_text'; text: string };
export type OutputContentPart = { type: 'output_text' | string; text?: string };

export type OutputItem =
	| {
			type: 'reasoning';
			id: string;
			status?: 'in_progress' | 'completed' | string;
			summary?: OutputSummaryPart[];
			duration?: number;
	  }
	| {
			type: 'function_call';
			id: string;
			call_id: string;
			name: string;
			arguments: Record<string, unknown> | string;
			status?: 'in_progress' | 'completed' | 'failed' | string;
	  }
	| {
			type: 'function_call_output';
			id: string;
			call_id: string;
			output: OutputContentPart[] | string;
	  }
	| {
			type: 'message';
			id: string;
			role?: 'assistant' | 'user' | string;
			status?: 'in_progress' | 'completed' | string;
			content: OutputContentPart[];
	  };

// Extracts concatenated text from structured output message blocks.
export function getOutputText(output: unknown): string {
	if (!Array.isArray(output)) {
		return '';
	}

	const messageTexts: string[] = [];
	for (const item of output) {
		if (!item || typeof item !== 'object') {
			continue;
		}
		const candidate = item as { type?: unknown; content?: unknown };
		if (candidate.type !== 'message' && !Array.isArray(candidate.content)) {
			continue;
		}
		if (!Array.isArray(candidate.content)) {
			continue;
		}

		const parts: string[] = [];
		for (const part of candidate.content) {
			if (part && typeof part === 'object') {
				const text = (part as { text?: unknown }).text;
				if (typeof text === 'string' && text.length > 0) {
					parts.push(text);
				}
			}
		}

		if (parts.length > 0) {
			messageTexts.push(parts.join(''));
		}
	}

	return messageTexts.join('\n\n');
}

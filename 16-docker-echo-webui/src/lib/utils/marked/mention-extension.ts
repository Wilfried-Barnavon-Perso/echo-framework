// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import type { MarkedExtension, TokenizerThis, Tokens } from 'marked';

export interface MentionExtensionOptions {
	triggerChar: string;
	idPrefix: string;
}

export interface MentionToken extends Tokens.Generic {
	type: 'mention';
	raw: string;
	triggerChar: string;
	idPrefix: string;
	kind: string;
	id: string;
	label: string;
}

function escapeRegExp(value: string): string {
	return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

export function mentionExtension(options: MentionExtensionOptions) {
	const { triggerChar, idPrefix } = options;
	const escapedTrigger = escapeRegExp(triggerChar);
	const escapedPrefix = escapeRegExp(idPrefix);
	const pattern = new RegExp(`^<${escapedTrigger}(${escapedPrefix})([^|>\\n]+)\\|([^>\\n]+)>`);
	const safeName = `mention_${triggerChar.replace(/[^a-zA-Z0-9]/g, 'x')}_${idPrefix.replace(/[^a-zA-Z0-9]/g, 'x')}`;

	return {
		name: safeName,
		level: 'inline' as const,
		start(src: string) {
			const idx = src.indexOf(`<${triggerChar}${idPrefix}`);
			return idx >= 0 ? idx : undefined;
		},
		tokenizer(this: TokenizerThis, src: string): MentionToken | undefined {
			const match = pattern.exec(src);
			if (!match) return undefined;
			const kind = match[1].replace(/:$/, '');
			return {
				type: 'mention',
				raw: match[0],
				triggerChar,
				idPrefix,
				kind,
				id: match[2].trim(),
				label: match[3].trim()
			};
		},
		renderer(token: Tokens.Generic) {
			const mention = token as MentionToken;
			return `<span data-mention-id="${mention.id}">${mention.triggerChar}${mention.label}</span>`;
		}
	};
}

export function createMentionExtensions(): MarkedExtension {
	return {
		extensions: [
			mentionExtension({ triggerChar: '@', idPrefix: 'U:' }),
			mentionExtension({ triggerChar: '@', idPrefix: 'M:' }),
			mentionExtension({ triggerChar: '#', idPrefix: 'C:' }),
			mentionExtension({ triggerChar: '/', idPrefix: 'CMD:' })
		]
	};
}

// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import type { MarkedExtension, TokenizerThis, Tokens } from 'marked';

const DOUBLE_TILDE_RE = /^~~(?=\S)([\s\S]*?\S)~~/;

// Autorise uniquement ~~texte~~ et laisse les tildes simples (~100) en texte littéral.
export function disableSingleTilde(this: TokenizerThis, src: string): Tokens.Del | undefined {
	const match = DOUBLE_TILDE_RE.exec(src);
	if (!match) return undefined;
	return {
		type: 'del',
		raw: match[0],
		text: match[1],
		tokens: this.lexer.inlineTokens(match[1])
	};
}

export function createStrikethroughExtension(): MarkedExtension {
	return {
		tokenizer: {
			del: disableSingleTilde
		}
	};
}

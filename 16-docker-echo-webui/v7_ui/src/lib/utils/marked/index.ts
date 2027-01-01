// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { Marked, type Token } from 'marked';
import { createDetailsAndUnderlineExtension, type DetailsToken, type UnderlineToken } from './extension';
import { createKatexExtension, type KatexToken } from './katex-extension';
import { createCitationExtension, type CitationToken } from './citation-extension';
import { createFootnoteExtension, type FootnoteToken } from './footnote-extension';
import { createColonFenceExtension, type ColonFenceToken } from './colon-fence-extension';
import { createStrikethroughExtension } from './strikethrough-extension';
import { createMentionExtensions, type MentionToken } from './mention-extension';

export type {
	CitationToken,
	ColonFenceToken,
	DetailsToken,
	FootnoteToken,
	KatexToken,
	MentionToken,
	UnderlineToken
};

export type EchoMarkdownToken =
	| Token
	| CitationToken
	| ColonFenceToken
	| DetailsToken
	| FootnoteToken
	| KatexToken
	| MentionToken
	| UnderlineToken;

export function createEchoMarked(): Marked {
	const instance = new Marked({ breaks: true, gfm: true });
	instance.use(
		createDetailsAndUnderlineExtension(),
		createKatexExtension(),
		createCitationExtension(),
		createFootnoteExtension(),
		createColonFenceExtension(),
		createStrikethroughExtension(),
		createMentionExtensions()
	);
	return instance;
}

export const echoMarked = createEchoMarked();

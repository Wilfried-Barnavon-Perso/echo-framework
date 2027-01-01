// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { describe, expect, it } from 'vitest';
import {
	createEchoMarked,
	type CitationToken,
	type ColonFenceToken,
	type DetailsToken,
	type FootnoteToken,
	type KatexToken,
	type MentionToken,
	type UnderlineToken
} from '$lib/utils/marked';
import { findMatchingClosingTag } from '$lib/utils/marked/extension';

describe('ECHO marked extensions', () => {
	const marked = createEchoMarked();

	it('parses nested <details> with tracked attributes and skips lexing tool_calls', () => {
		const input = [
			'<details type="reasoning" id="d1" display_label="Thinking" done="true" duration="12">',
			'<summary>Outer</summary>',
			'<details type="sub" name="inner"><summary>Inner</summary>Hello **world**</details>',
			'</details>'
		].join('\n');

		const tokens = marked.lexer(input);
		const detail = tokens.find((t) => t.type === 'details') as DetailsToken | undefined;
		expect(detail).toBeDefined();
		expect(detail?.attributes.type).toBe('reasoning');
		expect(detail?.attributes.display_label).toBe('Thinking');
		expect(detail?.attributes.duration).toBe('12');
		expect(detail?.tokens.some((t) => t.type === 'details')).toBe(true);

		const toolInput = '<details type="tool_calls" name="run" arguments="{}" result="ok">raw</details>';
		const toolToken = marked.lexer(toolInput).find((t) => t.type === 'details') as DetailsToken;
		expect(toolToken.tokens).toEqual([]);
		expect(findMatchingClosingTag('<details><details></details></details>', '<details', '</details>')).toBe(28);
	});

	it('prevents <details> under a line from creating a Setext heading', () => {
		const tokens = marked.lexer('Title line\n<details><summary>S</summary>Body</details>');
		expect(tokens.some((t) => t.type === 'heading')).toBe(false);
		expect(tokens.some((t) => t.type === 'details')).toBe(true);
	});

	it('parses <u> underline inline tokens', () => {
		const tokens = marked.lexer('Hello <u>world</u>!') as Array<{ tokens?: UnderlineToken[] }>;
		const underline = tokens[0]?.tokens?.find((t) => t.type === 'underline');
		expect(underline?.text).toBe('world');
	});

	it('disables single-tilde strikethrough while keeping double-tilde', () => {
		const singleTokens = marked.lexer('Price is ~100 euros and ~200 dollars');
		const singleInline = (singleTokens[0] as { tokens?: Array<{ type: string }> }).tokens ?? [];
		expect(singleInline.some((t) => t.type === 'del')).toBe(false);

		const doubleTokens = marked.lexer('This is ~~deleted~~ text');
		const doubleInline = (doubleTokens[0] as { tokens?: Array<{ type: string; text?: string }> }).tokens ?? [];
		const del = doubleInline.find((t) => t.type === 'del');
		expect(del?.text).toBe('deleted');
	});

	it('distinguishes citations [1], [1,2], [1#foo], [1][2,3] from footnotes [^id]', () => {
		const tokens = marked.lexer('See [1], [1,2], [3#sec], and [4][5,6] plus [^note_1].');
		const inline = (tokens[0] as { tokens?: Array<CitationToken | FootnoteToken> }).tokens ?? [];
		const citations = inline.filter((t): t is CitationToken => t.type === 'citation');
		const footnotes = inline.filter((t): t is FootnoteToken => t.type === 'footnote');

		expect(citations.length).toBe(4);
		expect(citations[0].ids).toEqual([1]);
		expect(citations[1].ids).toEqual([1, 2]);
		expect(citations[2].citationIdentifiers).toEqual(['3#sec']);
		expect(citations[3].ids).toEqual([4, 5, 6]);
		expect(footnotes.length).toBe(1);
		expect(footnotes[0].id).toBe('note_1');
	});

	it('parses colon fences with attributes', () => {
		const input = ':::callout{title="Info" tone="blue"}\nHello **fence**\n:::\n';
		const token = marked.lexer(input).find((t) => t.type === 'colonFence') as ColonFenceToken | undefined;
		expect(token).toBeDefined();
		expect(token?.fenceType).toBe('callout');
		expect(token?.attrs).toEqual({ title: 'Info', tone: 'blue' });
		expect(token?.content).toBe('Hello **fence**');
	});

	it('parses @U, @M, #C and /CMD mentions', () => {
		const input = 'Ping <@U:u1|Alice> <@M:m1|Athena> <#C:c1|General> </CMD:p1|plan>';
		const inline = (marked.lexer(input)[0] as { tokens?: MentionToken[] }).tokens ?? [];
		const mentions = inline.filter((t) => t.type === 'mention');
		expect(mentions.map((m) => [m.kind, m.id, m.label])).toEqual([
			['U', 'u1', 'Alice'],
			['M', 'm1', 'Athena'],
			['C', 'c1', 'General'],
			['CMD', 'p1', 'plan']
		]);
	});

	it('parses block and inline KaTeX delimiters including mhchem', () => {
		const blockTokens = marked.lexer('$$\nE = mc^2\n$$\n');
		const blockMath = blockTokens.find((t) => t.type === 'blockKatex') as KatexToken | undefined;
		expect(blockMath?.text).toBe('E = mc^2');

		const eqTokens = marked.lexer('\\begin{equation}x^2 + y^2 = z^2\\end{equation}');
		const eqMath = eqTokens.find((t) => t.type === 'blockKatex') as KatexToken | undefined;
		expect(eqMath?.text).toBe('x^2 + y^2 = z^2');

		const inlineInput = 'Inline $a+b$, \\(c+d\\), \\ce{H2O}, \\pu{10 m/s}.';
		const inlineTokens = (marked.lexer(inlineInput)[0] as { tokens?: KatexToken[] }).tokens ?? [];
		const maths = inlineTokens.filter((t) => t.type === 'inlineKatex');
		expect(maths.map((m) => m.text)).toEqual(['a+b', 'c+d', '\\ce{H2O}', '\\pu{10 m/s}']);
	});
});

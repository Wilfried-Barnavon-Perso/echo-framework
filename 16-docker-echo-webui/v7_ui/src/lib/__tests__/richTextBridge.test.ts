// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { beforeAll, describe, expect, it } from 'vitest';
import { DOMParser as XmlDomParser } from '@xmldom/xmldom';
import {
	TOOL_PERMISSION_MODES,
	getToolPermissionLabelKey,
	normalizeToolPermissionMode
} from '$lib/utils/toolPermissions';
import { htmlToEchoMarkdown, isHeicImage } from '$lib/utils/editorJson';

beforeAll(() => {
	// Turndown requires a minimal DOMParser/document in Node test environment.
	if (typeof globalThis.DOMParser === 'undefined') {
		class ShimDOMParser {
			parseFromString(str: string, mime: string) {
				const doc = new XmlDomParser().parseFromString(str, mime as 'text/html');
				const patchElement = (node: Node) => {
					const el = node as unknown as HTMLElement & {
						nodeName: string;
						childNodes?: ArrayLike<Node>;
					};
					if (el.nodeType === 1 && el.nodeName) {
						Object.defineProperty(el, 'nodeName', {
							value: el.nodeName.toUpperCase(),
							configurable: true
						});
					}
					if (el.childNodes) {
						for (let i = 0; i < el.childNodes.length; i++) {
							patchElement(el.childNodes[i]);
						}
					}
				};
				patchElement(doc as unknown as Node);
				return doc as unknown as Document;
			}
		}
		globalThis.DOMParser = ShimDOMParser as unknown as typeof DOMParser;
	}
	if (typeof globalThis.document === 'undefined') {
		globalThis.document = {
			implementation: {
				createHTMLDocument: () =>
					new globalThis.DOMParser().parseFromString('<html><body></body></html>', 'text/html')
			}
		} as unknown as Document;
	}
});

describe('editorJson & toolPermissions', () => {
	it('serializes ECHO mentions for CMD, user and model', () => {
		const html =
			'<p>' +
			'<span data-type="mention" data-mention-suggestion-char="/" data-id="CMD:plan|plan">/plan</span> ' +
			'<span data-type="mention" data-mention-suggestion-char="@" data-id="U:u-1|Alice">@Alice</span> ' +
			'<span data-type="mention" data-mention-suggestion-char="@" data-id="M:echo_orchestrator|Écho #0">@Écho #0</span>' +
			'</p>';
		const md = htmlToEchoMarkdown(html);
		expect(md).toContain('</CMD:plan|plan>');
		expect(md).toContain('<@U:u-1|Alice>');
		expect(md).toContain('<@M:echo_orchestrator|Écho #0>');
	});

	it('preserves underline tags in markdown output', () => {
		const md = htmlToEchoMarkdown('<p>Hello <u>world</u></p>');
		expect(md).toBe('Hello <u>world</u>');
	});

	it('detects HEIC/HEIF images by extension or MIME type', () => {
		expect(isHeicImage('photo.HEIC')).toBe(true);
		expect(isHeicImage('scan.heif')).toBe(true);
		expect(isHeicImage('picture.png')).toBe(false);
		expect(isHeicImage(new File([''], 'raw.bin', { type: 'image/heic' }))).toBe(true);
	});

	it('normalizes tool permission modes and resolves i18n label keys', () => {
		expect([...TOOL_PERMISSION_MODES]).toEqual(['full', 'ask', 'auto']);
		expect(normalizeToolPermissionMode('FULL')).toBe('full');
		expect(normalizeToolPermissionMode('ask')).toBe('ask');
		expect(normalizeToolPermissionMode('invalid')).toBe('auto');
		expect(getToolPermissionLabelKey('full')).toBe('echo.composer.tool_permission_full');
		expect(getToolPermissionLabelKey('ask')).toBe('echo.composer.tool_permission_ask');
		expect(getToolPermissionLabelKey('auto')).toBe('echo.composer.tool_permission_auto');
	});
});

// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import JSZip from 'jszip';

export interface PptxSlide {
	index: number;
	title: string;
	paragraphs: string[];
	images: string[];
	notes: string;
	html: string;
}

export interface DomParserLike {
	parseFromString(input: string, mimeType: string): Document;
}

export interface PptxParseOptions {
	domParser?: DomParserLike;
}

const SLIDE_FILE_RE = /^ppt\/slides\/slide(\d+)\.xml$/i;

function escapeHtml(text: string): string {
	return text
		.replace(/&/g, '&amp;')
		.replace(/</g, '&lt;')
		.replace(/>/g, '&gt;')
		.replace(/"/g, '&quot;')
		.replace(/'/g, '&#39;');
}

function getElementsByLocalName(root: Element | Document, localName: string): Element[] {
	const results: Element[] = [];
	const all = root.getElementsByTagName('*');
	for (let i = 0; i < all.length; i += 1) {
		const el = all.item(i);
		if (!el) continue;
		const name = el.localName || el.nodeName.split(':').pop() || '';
		if (name === localName) {
			results.push(el);
		}
	}
	return results;
}

function extractParagraphsFromXml(doc: Document): string[] {
	const paragraphs: string[] = [];
	for (const p of getElementsByLocalName(doc, 'p')) {
		const chunks: string[] = [];
		for (const t of getElementsByLocalName(p, 't')) {
			if (t.textContent) chunks.push(t.textContent);
		}
		const line = chunks.join('').trim();
		if (line) paragraphs.push(line);
	}
	return paragraphs;
}

function resolveMediaMime(path: string): string {
	const ext = path.split('.').pop()?.toLowerCase() ?? '';
	if (ext === 'jpg' || ext === 'jpeg') return 'image/jpeg';
	if (ext === 'gif') return 'image/gif';
	if (ext === 'webp') return 'image/webp';
	if (ext === 'svg') return 'image/svg+xml';
	return 'image/png';
}

function normalizeZipTarget(baseDir: string, target: string): string {
	const cleaned = target.replace(/^\/+/, '');
	const stack = target.startsWith('/') ? [] : baseDir.split('/').filter(Boolean);
	for (const part of cleaned.split('/')) {
		if (!part || part === '.') continue;
		if (part === '..') stack.pop();
		else stack.push(part);
	}
	return stack.join('/');
}

function getParser(options?: PptxParseOptions): DomParserLike {
	if (options?.domParser) return options.domParser;
	if (typeof globalThis.DOMParser === 'function') {
		return new globalThis.DOMParser();
	}
	throw new Error('DOMParser is unavailable in this environment');
}

function buildSlideHtml(title: string, paragraphs: string[], images: string[]): string {
	const parts: string[] = [];
	if (title) parts.push(`<h3>${escapeHtml(title)}</h3>`);
	for (const p of paragraphs) {
		if (p === title && parts.length === 1) continue;
		parts.push(`<p>${escapeHtml(p)}</p>`);
	}
	for (const src of images) {
		parts.push(`<img src="${escapeHtml(src)}" alt="" />`);
	}
	return parts.join('\n');
}

export async function pptxToSlides(
	input: ArrayBuffer | Uint8Array,
	options?: PptxParseOptions
): Promise<PptxSlide[]> {
	const parser = getParser(options);
	const zip = await JSZip.loadAsync(input);

	const slideEntries: Array<{ index: number; path: string }> = [];
	zip.forEach((relativePath) => {
		const match = SLIDE_FILE_RE.exec(relativePath);
		if (match) {
			slideEntries.push({ index: Number.parseInt(match[1], 10), path: relativePath });
		}
	});
	slideEntries.sort((a, b) => a.index - b.index);

	const slides: PptxSlide[] = [];
	for (const entry of slideEntries) {
		const xml = await zip.file(entry.path)?.async('text');
		if (!xml) continue;
		const doc = parser.parseFromString(xml, 'application/xml');
		const paragraphs = extractParagraphsFromXml(doc);
		const title = paragraphs[0] ?? `Slide ${entry.index}`;

		const relsPath = `ppt/slides/_rels/slide${entry.index}.xml.rels`;
		const relsXml = await zip.file(relsPath)?.async('text');
		const images: string[] = [];
		if (relsXml) {
			const relsDoc = parser.parseFromString(relsXml, 'application/xml');
			for (const rel of getElementsByLocalName(relsDoc, 'Relationship')) {
				const typeAttr = rel.getAttribute('Type') || '';
				const target = rel.getAttribute('Target') || '';
				if (!typeAttr.endsWith('/image') || !target) continue;
				const mediaPath = normalizeZipTarget('ppt/slides', target);
				const mediaFile = zip.file(mediaPath);
				if (!mediaFile) continue;
				const base64 = await mediaFile.async('base64');
				images.push(`data:${resolveMediaMime(mediaPath)};base64,${base64}`);
			}
		}

		let notes = '';
		const notesXml = await zip.file(`ppt/notesSlides/notesSlide${entry.index}.xml`)?.async('text');
		if (notesXml) {
			const notesDoc = parser.parseFromString(notesXml, 'application/xml');
			notes = extractParagraphsFromXml(notesDoc).join('\n');
		}

		slides.push({
			index: entry.index,
			title,
			paragraphs,
			images,
			notes,
			html: buildSlideHtml(title, paragraphs, images)
		});
	}

	return slides;
}

export async function pptxToImages(
	input: ArrayBuffer | Uint8Array,
	options?: PptxParseOptions
): Promise<string[]> {
	const slides = await pptxToSlides(input, options);
	return slides.flatMap((slide) => slide.images);
}

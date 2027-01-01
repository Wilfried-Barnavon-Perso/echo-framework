// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

// @ts-expect-error turndown ships without bundled TypeScript declarations
import TurndownService from 'turndown';
// @ts-expect-error @joplin/turndown-plugin-gfm ships without bundled TypeScript declarations
import { gfm } from '@joplin/turndown-plugin-gfm';

interface TurndownServiceLike {
	escape: (str: string) => string;
	use: (plugin: unknown) => void;
	addRule: (
		key: string,
		rule: {
			filter: string | ((node: HTMLElement) => boolean);
			replacement: (content: string, node: HTMLElement) => string;
		}
	) => void;
	turndown: (html: string) => string;
}

let cachedTurndown: TurndownServiceLike | null = null;

function buildTurndownService(): TurndownServiceLike {
	const service = new TurndownService({
		codeBlockStyle: 'fenced',
		headingStyle: 'atx'
	}) as TurndownServiceLike;
	service.escape = (str: string) => str;

	service.addRule('singleNewlineParagraphs', {
		filter: 'p',
		replacement: (content: string) => `\n${content}\n`
	});

	service.use(gfm);

	service.addRule('tableHeaders', {
		filter: 'th',
		replacement: (content: string) => content
	});

	service.addRule('tables', {
		filter: 'table',
		replacement: (content: string, node: HTMLElement) => {
			const table = node as HTMLTableElement;
			const rows = Array.from(table.rows ?? []);
			if (rows.length === 0) return content;
			let markdown = '\n';
			rows.forEach((row, rowIndex) => {
				const cells = Array.from(row.cells ?? []);
				const cellContents = cells.map((cell) =>
					service
						.turndown(cell.innerHTML)
						.trim()
						.replace(/^\n+|\n+$/g, '')
						.replace(/\n/g, '<br>')
				);
				markdown += `| ${cellContents.join(' | ')} |\n`;
				if (rowIndex === 0) {
					markdown += `| ${cells.map(() => '---').join(' | ')} |\n`;
				}
			});
			return `${markdown}\n`;
		}
	});

	service.addRule('taskItemCheckbox', {
		filter: (node: HTMLElement) =>
			node.nodeName === 'INPUT' && node.getAttribute('type') === 'checkbox',
		replacement: () => ''
	});

	service.addRule('taskListItems', {
		filter: (node: HTMLElement) =>
			node.nodeName === 'LI' &&
			(node.getAttribute('data-checked') === 'true' ||
				node.getAttribute('data-checked') === 'false'),
		replacement: (content: string, node: HTMLElement) => {
			const checked = node.getAttribute('data-checked') === 'true';
			const normalized = content.trim().replace(/\n(?=.)/g, '\n    ');
			return `- [${checked ? 'x' : ' '}] ${normalized}\n`;
		}
	});

	service.addRule('mentions', {
		filter: (node: HTMLElement) =>
			node.nodeName === 'SPAN' && node.getAttribute('data-type') === 'mention',
		replacement: (_content: string, node: HTMLElement) => {
			const id = node.getAttribute('data-id') || '';
			const label = node.getAttribute('data-label') || '';
			const rawChar = node.getAttribute('data-mention-suggestion-char') || '';
			const ch = rawChar || (id.startsWith('CMD:') ? '/' : id.startsWith('C:') ? '#' : '@');
			const formattedId = label && !id.includes('|') ? `${id}|${label}` : id;
			return `<${ch}${formattedId}>`;
		}
	});

	service.addRule('underline', {
		filter: 'u',
		replacement: (content: string) => `<u>${content}</u>`
	});

	return service;
}

export function htmlToEchoMarkdown(html: string): string {
	if (!html) return '';
	if (!cachedTurndown) {
		cachedTurndown = buildTurndownService();
	}
	return cachedTurndown.turndown(html).trim();
}

export function equalEditorJSON(a: unknown, b: unknown): boolean {
	if (a === b) return true;
	if (!a || !b || typeof a !== 'object' || typeof b !== 'object') return false;
	try {
		return JSON.stringify(a) === JSON.stringify(b);
	} catch {
		return false;
	}
}

export function isHeicImage(fileOrName: File | string): boolean {
	if (typeof fileOrName === 'string') {
		return /\.(heic|heif)$/i.test(fileOrName.trim());
	}
	const type = (fileOrName.type || '').toLowerCase();
	if (type === 'image/heic' || type === 'image/heif') return true;
	return /\.(heic|heif)$/i.test(fileOrName.name || '');
}

export async function convertHeicToJpeg(file: File, quality = 0.9): Promise<File> {
	const mod = await import('heic2any');
	const heic2any = (mod.default ?? mod) as unknown as (opts: {
		blob: Blob;
		toType: string;
		quality: number;
	}) => Promise<Blob | Blob[]>;
	const converted = await heic2any({
		blob: file,
		toType: 'image/jpeg',
		quality
	});
	const blob = Array.isArray(converted) ? converted[0] : converted;
	const newName = (file.name || 'image.heic').replace(/\.(heic|heif)$/i, '.jpg');
	return new File([blob], newName, { type: 'image/jpeg', lastModified: Date.now() });
}

export async function compressImage(
	file: File,
	options: { maxWidth?: number; maxHeight?: number; quality?: number } = {}
): Promise<File> {
	const { maxWidth = 1920, maxHeight = 1920, quality = 0.85 } = options;
	if (typeof document === 'undefined' || !file.type.startsWith('image/')) {
		return file;
	}
	const source = isHeicImage(file) ? await convertHeicToJpeg(file, quality) : file;
	if (source.type === 'image/svg+xml' || source.type === 'image/gif') {
		return source;
	}

	const url = URL.createObjectURL(source);
	try {
		const img = await new Promise<HTMLImageElement>((resolve, reject) => {
			const el = new Image();
			el.onload = () => resolve(el);
			el.onerror = () => reject(new Error('Failed to decode image'));
			el.src = url;
		});

		const ratio = Math.min(1, maxWidth / img.width, maxHeight / img.height);
		const targetW = Math.max(1, Math.round(img.width * ratio));
		const targetH = Math.max(1, Math.round(img.height * ratio));
		if (ratio === 1 && source.size < 512_000) return source;

		const canvas = document.createElement('canvas');
		canvas.width = targetW;
		canvas.height = targetH;
		const ctx = canvas.getContext('2d');
		if (!ctx) return source;
		ctx.drawImage(img, 0, 0, targetW, targetH);

		const outputType = source.type === 'image/png' ? 'image/png' : 'image/jpeg';
		const blob = await new Promise<Blob | null>((resolve) =>
			canvas.toBlob(resolve, outputType, quality)
		);
		if (!blob || blob.size >= source.size) return source;
		return new File([blob], source.name, { type: outputType, lastModified: Date.now() });
	} finally {
		URL.revokeObjectURL(url);
	}
}

// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

export type FilePreviewKind =
	| 'pdf'
	| 'image'
	| 'docx'
	| 'pptx'
	| 'office'
	| 'markdown'
	| 'html'
	| 'svg'
	| 'json'
	| 'notebook'
	| 'text'
	| 'audio'
	| 'video'
	| 'binary';

function getExtension(filename?: string): string {
	if (!filename) return '';
	const clean = filename.split(/[?#]/, 1)[0];
	const idx = clean.lastIndexOf('.');
	return idx >= 0 ? clean.slice(idx + 1).toLowerCase() : '';
}

export function normalizeDocumentTargetPage(page: unknown): number | null {
	if (typeof page === 'number' && Number.isFinite(page)) {
		const rounded = Math.trunc(page);
		return rounded >= 1 ? rounded : null;
	}
	if (typeof page === 'string' && /^\s*\d+\s*$/.test(page)) {
		const parsed = Number.parseInt(page, 10);
		return parsed >= 1 ? parsed : null;
	}
	return null;
}

export function clampDocumentTargetPage(page: unknown, totalPages: number): number {
	const safeTotal = Number.isFinite(totalPages) && totalPages >= 1 ? Math.trunc(totalPages) : 1;
	const normalized = normalizeDocumentTargetPage(page);
	if (normalized === null) return 1;
	return Math.min(Math.max(1, normalized), safeTotal);
}

export function resolveFilePreviewKind(filename?: string, contentType?: string): FilePreviewKind {
	const ext = getExtension(filename);
	const mime = (contentType || '').toLowerCase();

	if (mime === 'application/pdf' || ext === 'pdf') return 'pdf';
	if (mime === 'image/svg+xml' || ext === 'svg') return 'svg';
	if (mime.startsWith('image/') || ['png', 'jpg', 'jpeg', 'gif', 'webp', 'avif', 'bmp', 'ico'].includes(ext)) {
		return 'image';
	}
	if (mime.startsWith('audio/') || ['mp3', 'wav', 'ogg', 'm4a', 'flac', 'aac'].includes(ext)) {
		return 'audio';
	}
	if (mime.startsWith('video/') || ['mp4', 'webm', 'ogv', 'mov', 'm4v'].includes(ext)) {
		return 'video';
	}
	if (
		ext === 'docx' ||
		mime === 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
	) {
		return 'docx';
	}
	if (
		ext === 'pptx' ||
		mime === 'application/vnd.openxmlformats-officedocument.presentationml.presentation'
	) {
		return 'pptx';
	}
	if (['doc', 'ppt', 'xls', 'xlsx', 'odt', 'ods', 'odp', 'rtf'].includes(ext)) return 'office';
	if (ext === 'ipynb') return 'notebook';
	if (ext === 'json' || mime === 'application/json') return 'json';
	if (['md', 'markdown', 'mkd'].includes(ext) || mime === 'text/markdown') return 'markdown';
	if (['html', 'htm'].includes(ext) || mime === 'text/html') return 'html';
	if (
		mime.startsWith('text/') ||
		['txt', 'csv', 'tsv', 'xml', 'yaml', 'yml', 'toml', 'ini', 'log', 'py', 'ts', 'js', 'css', 'sql', 'sh', 'ps1', 'rs', 'go', 'java', 'c', 'cpp', 'h', 'svelte', 'vue'].includes(ext)
	) {
		return 'text';
	}
	return 'binary';
}

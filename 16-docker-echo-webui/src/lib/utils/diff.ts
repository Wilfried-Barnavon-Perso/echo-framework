// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

export type DiffLineKind = 'context' | 'add' | 'delete' | 'meta';

export interface DiffLine {
	kind: DiffLineKind;
	content: string;
	oldLine: number | null;
	newLine: number | null;
}

export interface DiffHunk {
	header: string;
	oldStart: number;
	oldCount: number;
	newStart: number;
	newCount: number;
	lines: DiffLine[];
}

export interface ParsedDiffFile {
	oldPath: string;
	newPath: string;
	additions: number;
	deletions: number;
	hunks: DiffHunk[];
}

const HUNK_HEADER_RE = /^@@\s+-(\d+)(?:,(\d+))?\s+\+(\d+)(?:,(\d+))?\s+@@(.*)$/;

function stripDiffPrefix(raw: string): string {
	const cleaned = raw.trim().replace(/^"(.*)"$/, '$1');
	return cleaned.replace(/^[ab]\//, '');
}

export function parseUnifiedDiff(diffText: string): ParsedDiffFile[] {
	if (!diffText || typeof diffText !== 'string') return [];

	const lines = diffText.replace(/\r\n/g, '\n').split('\n');
	const files: ParsedDiffFile[] = [];
	let currentFile: ParsedDiffFile | null = null;
	let currentHunk: DiffHunk | null = null;
	let oldLine = 0;
	let newLine = 0;

	const ensureFile = (): ParsedDiffFile => {
		if (!currentFile) {
			currentFile = { oldPath: '', newPath: '', additions: 0, deletions: 0, hunks: [] };
			files.push(currentFile);
		}
		return currentFile;
	};

	for (const line of lines) {
		if (line.startsWith('diff --git ')) {
			const parts = line.slice('diff --git '.length).split(' ');
			currentFile = {
				oldPath: stripDiffPrefix(parts[0] || ''),
				newPath: stripDiffPrefix(parts[1] || parts[0] || ''),
				additions: 0,
				deletions: 0,
				hunks: []
			};
			files.push(currentFile);
			currentHunk = null;
			continue;
		}
		if (line.startsWith('--- ')) {
			ensureFile().oldPath = stripDiffPrefix(line.slice(4));
			continue;
		}
		if (line.startsWith('+++ ')) {
			ensureFile().newPath = stripDiffPrefix(line.slice(4));
			continue;
		}
		const hunkMatch = HUNK_HEADER_RE.exec(line);
		if (hunkMatch) {
			oldLine = Number.parseInt(hunkMatch[1], 10);
			const oldCount = hunkMatch[2] ? Number.parseInt(hunkMatch[2], 10) : 1;
			newLine = Number.parseInt(hunkMatch[3], 10);
			const newCount = hunkMatch[4] ? Number.parseInt(hunkMatch[4], 10) : 1;
			currentHunk = {
				header: line,
				oldStart: oldLine,
				oldCount,
				newStart: newLine,
				newCount,
				lines: []
			};
			ensureFile().hunks.push(currentHunk);
			continue;
		}
		if (!currentHunk) continue;

		if (line.startsWith('+')) {
			ensureFile().additions += 1;
			currentHunk.lines.push({
				kind: 'add',
				content: line.slice(1),
				oldLine: null,
				newLine: newLine++
			});
		} else if (line.startsWith('-')) {
			ensureFile().deletions += 1;
			currentHunk.lines.push({
				kind: 'delete',
				content: line.slice(1),
				oldLine: oldLine++,
				newLine: null
			});
		} else if (line.startsWith('\\')) {
			currentHunk.lines.push({ kind: 'meta', content: line, oldLine: null, newLine: null });
		} else if (line.startsWith(' ') || line === '') {
			currentHunk.lines.push({
				kind: 'context',
				content: line.startsWith(' ') ? line.slice(1) : line,
				oldLine: oldLine++,
				newLine: newLine++
			});
		}
	}

	return files;
}

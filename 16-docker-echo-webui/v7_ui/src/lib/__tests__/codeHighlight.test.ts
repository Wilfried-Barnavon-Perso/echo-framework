// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { describe, expect, it } from 'vitest';
import {
	CODEX_LANG_DEFAULT_FILE,
	normalizeCodeLang,
	resolveCodexFilePath,
	sanitizeCodexFilename
} from '$lib/utils/codeHighlight';

describe('codeHighlight helpers', () => {
	it('sanitizes unsafe filenames', () => {
		expect(sanitizeCodexFilename('../../etc/passwd')).toBe('passwd');
		expect(sanitizeCodexFilename('src\\app\\my file?.ts')).toBe('my_file_.ts');
		expect(sanitizeCodexFilename('...')).toBe('snippet.txt');
		expect(sanitizeCodexFilename('', 'fallback.py')).toBe('fallback.py');
	});

	it('normalizes common language aliases', () => {
		expect(normalizeCodeLang('PY')).toBe('python');
		expect(normalizeCodeLang('ts title="a.ts"')).toBe('typescript');
		expect(normalizeCodeLang('')).toBe('text');
	});

	it('resolves Codex file path with 3 priorities', () => {
		// Priorité 1 : attribut filename/title
		expect(
			resolveCodexFilePath('typescript', '// file: ignored.ts\nconst x = 1;', {
				filename: 'src/explicit.ts'
			})
		).toBe('explicit.ts');
		expect(resolveCodexFilePath('python', '# path: ignored.py', { title: 'report.py' })).toBe(
			'report.py'
		);

		// Priorité 2 : commentaire de 1re ligne
		expect(resolveCodexFilePath('python', '# file: worker.py\nprint(1)')).toBe('worker.py');
		expect(resolveCodexFilePath('html', '<!-- dashboard.html -->\n<div/>')).toBe('dashboard.html');

		// Priorité 3 : table CODEX_LANG_DEFAULT_FILE puis snippet.<lang>
		expect(resolveCodexFilePath('python', 'print(1)')).toBe(CODEX_LANG_DEFAULT_FILE.python);
		expect(resolveCodexFilePath('svelte', '<script></script>')).toBe('Component.svelte');
		expect(resolveCodexFilePath('zig', 'pub fn main() void {}')).toBe('snippet.zig');
		expect(resolveCodexFilePath('', 'plain text')).toBe('snippet.txt');
	});
});

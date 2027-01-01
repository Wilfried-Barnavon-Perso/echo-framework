// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

export const CODEX_LANG_DEFAULT_FILE: Readonly<Record<string, string>> = {
	html: 'index.html',
	htm: 'index.html',
	css: 'style.css',
	scss: 'style.scss',
	sass: 'style.sass',
	less: 'style.less',
	javascript: 'script.js',
	js: 'script.js',
	mjs: 'script.mjs',
	jsx: 'Component.jsx',
	typescript: 'script.ts',
	ts: 'script.ts',
	tsx: 'Component.tsx',
	svelte: 'Component.svelte',
	vue: 'Component.vue',
	python: 'main.py',
	py: 'main.py',
	json: 'data.json',
	yaml: 'config.yaml',
	yml: 'config.yaml',
	toml: 'config.toml',
	xml: 'data.xml',
	svg: 'image.svg',
	markdown: 'README.md',
	md: 'README.md',
	sql: 'query.sql',
	bash: 'script.sh',
	sh: 'script.sh',
	shell: 'script.sh',
	powershell: 'script.ps1',
	ps1: 'script.ps1',
	rust: 'main.rs',
	rs: 'main.rs',
	go: 'main.go',
	java: 'Main.java',
	c: 'main.c',
	cpp: 'main.cpp',
	csharp: 'Program.cs',
	cs: 'Program.cs',
	php: 'index.php',
	ruby: 'main.rb',
	rb: 'main.rb',
	dockerfile: 'Dockerfile',
	csv: 'data.csv',
	txt: 'note.txt'
};

const LANG_ALIASES: Readonly<Record<string, string>> = {
	js: 'javascript',
	ts: 'typescript',
	py: 'python',
	rb: 'ruby',
	rs: 'rust',
	sh: 'bash',
	shell: 'bash',
	yml: 'yaml',
	md: 'markdown',
	cs: 'csharp',
	htm: 'html',
	ps1: 'powershell',
	plaintext: 'text',
	txt: 'text'
};

const FIRST_LINE_PATH_RE =
	/^\s*(?:\/\/|#|<!--|\/\*|;|--)\s*(?:file|path|filename)\s*[:=]\s*([^\s*<>]+?)(?:\s*\*\/|\s*-->)?\s*$/i;
const SIMPLE_COMMENT_PATH_RE =
	/^\s*(?:\/\/|#|<!--|\/\*|--)\s*([a-zA-Z0-9_.-]+(?:\/[a-zA-Z0-9_.-]+)*\.[a-zA-Z0-9]{1,10})(?:\s*\*\/|\s*-->)?\s*$/;

function escapeHtml(text: string): string {
	return text
		.replace(/&/g, '&amp;')
		.replace(/</g, '&lt;')
		.replace(/>/g, '&gt;')
		.replace(/"/g, '&quot;')
		.replace(/'/g, '&#39;');
}

export function normalizeCodeLang(lang?: string): string {
	const clean = (lang || '').trim().toLowerCase().split(/\s+/)[0];
	if (!clean) return 'text';
	return LANG_ALIASES[clean] ?? clean;
}

export function sanitizeCodexFilename(raw: string, fallback = 'snippet.txt'): string {
	if (!raw || typeof raw !== 'string') return fallback;
	const base = raw
		.trim()
		.replace(/\\/g, '/')
		.split('/')
		.pop() ?? '';
	const cleaned = base
		.replace(/[\u0000-\u001f\u007f]/g, '')
		.replace(/[^a-zA-Z0-9._-]/g, '_')
		.replace(/\.{2,}/g, '.')
		.replace(/^[._-]+/, '')
		.slice(0, 120);
	return cleaned || fallback;
}

export function resolveCodexFilePath(
	lang?: string,
	code = '',
	meta?: { filename?: string; title?: string } | null
): string {
	const normLang = normalizeCodeLang(lang);
	const rawLang = (lang || '').trim().toLowerCase().split(/\s+/)[0];
	const fallbackFile =
		CODEX_LANG_DEFAULT_FILE[rawLang] ??
		CODEX_LANG_DEFAULT_FILE[normLang] ??
		(rawLang && /^[a-z0-9]{1,12}$/.test(rawLang) ? `snippet.${rawLang}` : 'snippet.txt');

	// Priorité 1 : attribut filename ou title explicite
	const explicit = meta?.filename || meta?.title;
	if (explicit && explicit.trim()) {
		return sanitizeCodexFilename(explicit, fallbackFile);
	}

	// Priorité 2 : commentaire de première ligne indiquant le chemin/fichier
	const firstLine = code.split(/\r?\n/, 1)[0] ?? '';
	const match = FIRST_LINE_PATH_RE.exec(firstLine) ?? SIMPLE_COMMENT_PATH_RE.exec(firstLine);
	if (match?.[1]) {
		return sanitizeCodexFilename(match[1], fallbackFile);
	}

	// Priorité 3 : table de fichiers par défaut ou snippet.<lang>
	return fallbackFile;
}

export interface HighlightOptions {
	lang?: string;
	theme?: 'light' | 'dark';
}

export async function highlightCodeBlock(
	code: string,
	options: HighlightOptions = {}
): Promise<string> {
	const normalized = normalizeCodeLang(options.lang);
	const shikiTheme = options.theme === 'dark' ? 'github-dark' : 'github-light';
	if (!code) return '';
	if (normalized === 'text') {
		return `<pre class="shiki"><code>${escapeHtml(code)}</code></pre>`;
	}

	try {
		const { codeToHtml } = await import('shiki');
		return await codeToHtml(code, {
			lang: normalized,
			theme: shikiTheme
		});
	} catch {
		// Repli sur highlight.js si Shiki ne supporte pas ce langage ou échoue au chargement
	}

	try {
		const hljsModule = await import('highlight.js');
		const hljs = hljsModule.default;
		const html = hljs.getLanguage(normalized)
			? hljs.highlight(code, { language: normalized, ignoreIllegals: true }).value
			: escapeHtml(code);
		return `<pre class="hljs"><code>${html}</code></pre>`;
	} catch {
		return `<pre><code>${escapeHtml(code)}</code></pre>`;
	}
}

export const highlightCode = highlightCodeBlock;

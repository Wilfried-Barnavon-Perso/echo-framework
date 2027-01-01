// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { LanguageDescription } from '@codemirror/language';
import { languages } from '@codemirror/language-data';

const octaveLang = languages.find((lang) => lang.name === 'Octave');
if (octaveLang && !octaveLang.alias.includes('matlab')) {
	(octaveLang.alias as string[]).push('matlab');
}

languages.push(
	LanguageDescription.of({
		name: 'HCL',
		extensions: ['hcl', 'tf'],
		load: () => import('codemirror-lang-hcl').then((m) => m.hcl())
	}),
	LanguageDescription.of({
		name: 'Elixir',
		extensions: ['ex', 'exs'],
		load: () => import('codemirror-lang-elixir').then((m) => m.elixir())
	}),
	LanguageDescription.of({
		name: 'Svelte',
		extensions: ['svelte'],
		load: () => import('@codemirror/lang-html').then((m) => m.html())
	})
);

const shellLanguage = languages.find((lang) => lang.name === 'Shell');
if (shellLanguage) {
	if (!shellLanguage.extensions.includes('zsh')) {
		(shellLanguage.extensions as string[]).push('zsh');
	}
	for (const alias of ['bash', 'zsh']) {
		if (!shellLanguage.alias.includes(alias)) {
			(shellLanguage.alias as string[]).push(alias);
		}
	}
}

const dockerLanguage = languages.find((lang) => lang.name === 'Dockerfile');
if (dockerLanguage) {
	if (!dockerLanguage.extensions.includes('dockerfile')) {
		(dockerLanguage.extensions as string[]).push('dockerfile');
	}
	languages.push(
		LanguageDescription.of({
			name: 'Containerfile',
			filename: /^(?:Dockerfile|Containerfile)(?:\..+)?$/i,
			load: () => dockerLanguage.load()
		})
	);
}

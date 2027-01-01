// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import adapter from '@sveltejs/adapter-static';
import { vitePreprocess } from '@sveltejs/vite-plugin-svelte';
import { resolveBuildInfo, resolveUiVersion } from './scripts/build-info.js';

/** @type {import('@sveltejs/kit').Config} */
const config = {
	preprocess: vitePreprocess(),
	kit: {
		adapter: adapter({
			pages: 'build',
			assets: 'build',
			fallback: 'index.html'
		}),
		version: {
			name: (() => {
				const { hash } = resolveBuildInfo();
				const uiVersion = resolveUiVersion();
				if (uiVersion) {
					return hash ? `${uiVersion}+${hash.slice(0, 8)}` : uiVersion;
				}
				return hash || Date.now().toString();
			})(),
			pollInterval: 60000
		},
		serviceWorker: {
			register: false
		}
	},
	onwarn: (warning, handler) => {
		if (warning.code === 'css-unused-selector') return;
		handler(warning);
	}
};

export default config;

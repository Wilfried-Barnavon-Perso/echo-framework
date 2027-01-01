// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.2

import path from 'node:path';
import adapter from '@sveltejs/adapter-static';
import { vitePreprocess } from '@sveltejs/vite-plugin-svelte';
import { resolveBuildInfo, resolveUiVersion } from '../scripts/build-info.js';

const zoneALibRoot = path.resolve('..', 'src', 'lib');

/** @type {import('@sveltejs/kit').Config} */
const config = {
	preprocess: vitePreprocess(),
	kit: {
		adapter: adapter({
			pages: 'build',
			assets: 'build',
			fallback: 'index.html'
		}),
		files: {
			assets: '../static'
		},
		alias: {
			'$lib/apis/echo': path.join(zoneALibRoot, 'apis', 'echo'),
			'$lib/components/echo': path.join(zoneALibRoot, 'components', 'echo'),
			'$lib/utils/echo': path.join(zoneALibRoot, 'utils', 'echo'),
			'$lib/utils/echoPrint': path.join(zoneALibRoot, 'utils', 'echoPrint.ts'),
			'$lib/utils/remoteKeyboard': path.join(zoneALibRoot, 'utils', 'remoteKeyboard.ts'),
			'$lib/components/chat/Settings/LlmAuth.svelte': path.join(zoneALibRoot, 'components', 'chat', 'Settings', 'LlmAuth.svelte'),
			'$lib/components/chat/Settings/llm_auth': path.join(zoneALibRoot, 'components', 'chat', 'Settings', 'llm_auth'),
			'$lib/components/admin/Settings/EchoAdminModels.svelte': path.join(zoneALibRoot, 'components', 'admin', 'Settings', 'EchoAdminModels.svelte'),
			'$lib/components/chat/Messages/EchoCompactionBoundary.svelte': path.join(zoneALibRoot, 'components', 'chat', 'Messages', 'EchoCompactionBoundary.svelte')
		},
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

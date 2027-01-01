// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.3

import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { sveltekit } from '@sveltejs/kit/vite';
import { defineConfig, type Plugin } from 'vite';
import { viteStaticCopy } from 'vite-plugin-static-copy';
import { resolveBuildInfo, resolveUiVersion } from '../scripts/build-info.js';

const rootDir = path.dirname(fileURLToPath(import.meta.url));
const zoneALibRoot = path.resolve(rootDir, '..', 'src', 'lib');
const backendTarget = process.env.WEBUI_BACKEND_URL || 'http://localhost:8080';
const buildInfo = resolveBuildInfo();
const uiVersion = resolveUiVersion() || '7.0.0-pre.11';

const ZONE_A_PREFIXES: Array<{ prefix: string; target: string }> = [
	{ prefix: '$lib/utils/echoPrint', target: path.join(zoneALibRoot, 'utils', 'echoPrint.ts') },
	{ prefix: '$lib/utils/remoteKeyboard', target: path.join(zoneALibRoot, 'utils', 'remoteKeyboard.ts') },
	{ prefix: '$lib/apis/echo', target: path.join(zoneALibRoot, 'apis', 'echo') },
	{ prefix: '$lib/components/echo', target: path.join(zoneALibRoot, 'components', 'echo') },
	{ prefix: '$lib/utils/echo', target: path.join(zoneALibRoot, 'utils', 'echo') },
	{ prefix: '$lib/components/chat/Settings/LlmAuth.svelte', target: path.join(zoneALibRoot, 'components', 'chat', 'Settings', 'LlmAuth.svelte') },
	{ prefix: '$lib/components/chat/Settings/llm_auth', target: path.join(zoneALibRoot, 'components', 'chat', 'Settings', 'llm_auth') },
	{ prefix: '$lib/components/admin/Settings/EchoAdminModels.svelte', target: path.join(zoneALibRoot, 'components', 'admin', 'Settings', 'EchoAdminModels.svelte') },
	{ prefix: '$lib/components/chat/Messages/EchoCompactionBoundary.svelte', target: path.join(zoneALibRoot, 'components', 'chat', 'Messages', 'EchoCompactionBoundary.svelte') }
];

function resolveNodeModuleFile(relPath: string): string | null {
	for (const base of [path.resolve(rootDir, 'node_modules'), path.resolve(rootDir, '..', 'node_modules')]) {
		const candidate = path.join(base, relPath);
		if (fs.existsSync(candidate)) {
			return candidate.replace(/\\/g, '/');
		}
	}
	return null;
}

const CHARTJS_UMD_SPEC = 'chart.js/dist/chart.umd.min.js';

function echoZoneAAliasPlugin(): Plugin {
	const v7UiLibPrefix = path.resolve(rootDir, 'src', 'lib').replace(/\\/g, '/');
	return {
		name: 'echo-zone-a-alias',
		enforce: 'pre',
		async resolveId(source, importer, options) {
			if (source === CHARTJS_UMD_SPEC || source === `${CHARTJS_UMD_SPEC}?raw`) {
				const resolved = resolveNodeModuleFile(CHARTJS_UMD_SPEC);
				if (resolved) {
					return source.endsWith('?raw') ? `${resolved}?raw` : resolved;
				}
			}
			const normalized = source.replace(/\\/g, '/');
			for (const { prefix, target } of ZONE_A_PREFIXES) {
				const rewrittenPrefix = `${v7UiLibPrefix}${prefix.slice('$lib'.length)}`;
				const matchedPrefix =
					normalized === prefix || normalized.startsWith(`${prefix}/`)
						? prefix
						: normalized === rewrittenPrefix || normalized.startsWith(`${rewrittenPrefix}/`)
							? rewrittenPrefix
							: null;
				if (matchedPrefix) {
					const suffix = normalized.slice(matchedPrefix.length);
					const resolvedTarget = (suffix ? path.join(target, suffix) : target).replace(/\\/g, '/');
					return this.resolve(resolvedTarget, importer, { ...options, skipSelf: true });
				}
			}
			return null;
		}
	};
}

export default defineConfig({
	resolve: {
		conditions: ['onnxruntime-web-use-extern-wasm']
	},
	plugins: [
		echoZoneAAliasPlugin(),
		sveltekit(),
		viteStaticCopy({
			targets: [
				{
					src: '../node_modules/onnxruntime-web/dist/*.jsep.*',
					dest: 'wasm'
				},
				{
					src: '../node_modules/pdfjs-dist/wasm/*',
					dest: 'wasm'
				}
			]
		})
	],
	define: {
		APP_VERSION: JSON.stringify(uiVersion),
		APP_BUILD_HASH: JSON.stringify(buildInfo.hash),
		APP_BUILD_CHANNEL: JSON.stringify(buildInfo.channel)
	},
	build: {
		target: 'es2022',
		sourcemap: false
	},
	optimizeDeps: {
		esbuildOptions: { target: 'es2022' }
	},
	server: {
		fs: {
			allow: ['..']
		},
		proxy: {
			'/api': {
				target: backendTarget,
				changeOrigin: true,
				ws: true
			},
			'/ws': {
				target: backendTarget,
				changeOrigin: true,
				ws: true
			},
			'/echo': {
				target: backendTarget,
				changeOrigin: true,
				ws: true
			},
			'/oauth': {
				target: backendTarget,
				changeOrigin: true
			}
		}
	},
	worker: {
		format: 'es'
	},
	esbuild: {
		pure: process.env.ENV === 'dev' ? [] : ['console.log', 'console.debug', 'console.error']
	}
});

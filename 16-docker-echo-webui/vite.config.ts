// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { sveltekit } from '@sveltejs/kit/vite';
import { defineConfig, type Plugin } from 'vite';
import { viteStaticCopy } from 'vite-plugin-static-copy';
import { resolveBuildInfo, resolveUiVersion } from './scripts/build-info.js';

const rootDir = path.dirname(fileURLToPath(import.meta.url));
const backendTarget = process.env.WEBUI_BACKEND_URL || 'http://localhost:8080';
const buildInfo = resolveBuildInfo();
const uiVersion = resolveUiVersion() || '7.0.0.1';

const CHARTJS_UMD_SPEC = 'chart.js/dist/chart.umd.min.js';

function echoChartJsShimPlugin(): Plugin {
	const candidate = path.join(rootDir, 'node_modules', CHARTJS_UMD_SPEC).replace(/\\/g, '/');
	return {
		name: 'echo-chartjs-umd-shim',
		enforce: 'pre',
		resolveId(source) {
			if (
				(source === CHARTJS_UMD_SPEC || source === `${CHARTJS_UMD_SPEC}?raw`) &&
				fs.existsSync(candidate)
			) {
				return source.endsWith('?raw') ? `${candidate}?raw` : candidate;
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
		echoChartJsShimPlugin(),
		sveltekit(),
		viteStaticCopy({
			targets: [
				{
					src: 'node_modules/onnxruntime-web/dist/*.jsep.*',
					dest: 'wasm'
				},
				{
					src: 'node_modules/pdfjs-dist/wasm/*',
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

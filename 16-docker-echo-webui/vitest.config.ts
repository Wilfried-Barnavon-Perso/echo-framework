// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { defineConfig } from 'vitest/config';

const rootDir = path.dirname(fileURLToPath(import.meta.url));

export default defineConfig({
	resolve: {
		alias: [{ find: '$lib', replacement: path.resolve(rootDir, 'src', 'lib') }]
	},
	define: {
		APP_VERSION: JSON.stringify('7.0.0.1'),
		APP_BUILD_HASH: JSON.stringify('dev'),
		APP_BUILD_CHANNEL: JSON.stringify('dev')
	},
	test: {
		environment: 'node',
		include: ['src/**/*.test.ts']
	}
});

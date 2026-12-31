// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { defineConfig } from 'vitest/config';

const rootDir = path.dirname(fileURLToPath(import.meta.url));
const zoneALibRoot = path.resolve(rootDir, '..', 'src', 'lib');

export default defineConfig({
	resolve: {
		alias: [
			{ find: '$lib/apis/echo', replacement: path.join(zoneALibRoot, 'apis', 'echo') },
			{ find: '$lib/components/echo', replacement: path.join(zoneALibRoot, 'components', 'echo') },
			{ find: '$lib/utils/echoPrint', replacement: path.join(zoneALibRoot, 'utils', 'echoPrint.ts') },
			{
				find: '$lib/utils/remoteKeyboard',
				replacement: path.join(zoneALibRoot, 'utils', 'remoteKeyboard.ts')
			},
			{ find: '$lib/utils/echo', replacement: path.join(zoneALibRoot, 'utils', 'echo') },
			{ find: '$lib', replacement: path.resolve(rootDir, 'src', 'lib') }
		]
	},
	define: {
		APP_VERSION: JSON.stringify('7.0.0-pre.11'),
		APP_BUILD_HASH: JSON.stringify('dev'),
		APP_BUILD_CHANNEL: JSON.stringify('dev')
	},
	test: {
		environment: 'node',
		include: ['src/**/*.test.ts']
	}
});

import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const webuiRoot = path.resolve(__dirname, '../../16-docker-echo-webui');
const ciTestsGlob = path.relative(webuiRoot, path.join(__dirname, '*.test.ts')).replace(/\\/g, '/');

export default {
	root: webuiRoot,
	define: {
		APP_VERSION: JSON.stringify('test'),
		APP_BUILD_HASH: JSON.stringify('test'),
		APP_BUILD_CHANNEL: JSON.stringify('test')
	},
	resolve: {
		alias: {
			$lib: path.join(webuiRoot, 'src/lib'),
			'$app/environment': path.join(
				webuiRoot,
				'node_modules/@sveltejs/kit/src/runtime/app/environment/index.js'
			),
			'svelte-sonner': path.join(__dirname, '_svelte_sonner_stub.mjs')
		}
	},
	test: {
		include: [ciTestsGlob, 'src/**/*.test.ts'],
		environment: 'node'
	}
};

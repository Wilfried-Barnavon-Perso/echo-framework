// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

declare global {
	interface Window {
		__echoCleanupSplashAudio?: () => void;
		__echoSplashShownAt?: number;
		echoOpenCodex?: (target?: string) => void;
		applyTheme?: () => void;
		[key: string]: unknown;
	}

	class AudioWorkletProcessor {
		readonly port: MessagePort;
	}
	function registerProcessor(name: string, processor: typeof AudioWorkletProcessor): void;

	const APP_VERSION: string;
	const APP_BUILD_HASH: string;
	const APP_BUILD_CHANNEL: 'main' | 'dev' | 'unknown';

	namespace App {
		interface PageState {
			inbox?: boolean;
			inboxUserId?: string;
		}
	}
}

export {};

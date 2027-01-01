// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

let activeSentinel: WakeLockSentinel | null = null;

export async function acquireWakeLock(): Promise<WakeLockSentinel | null> {
	if (typeof navigator === 'undefined' || !('wakeLock' in navigator)) {
		return null;
	}
	if (activeSentinel && !activeSentinel.released) {
		return activeSentinel;
	}
	try {
		const sentinel = await navigator.wakeLock.request('screen');
		activeSentinel = sentinel;
		sentinel.addEventListener('release', () => {
			if (activeSentinel === sentinel) {
				activeSentinel = null;
			}
		});
		return sentinel;
	} catch {
		return null;
	}
}

export async function releaseWakeLock(): Promise<void> {
	const sentinel = activeSentinel;
	activeSentinel = null;
	if (!sentinel || sentinel.released) return;
	try {
		await sentinel.release();
	} catch {
		// Ignore wake lock release errors when document is already inactive.
	}
}

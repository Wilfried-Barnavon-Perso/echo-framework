// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

export type RemoteKeyPayload = {
	type: 'key';
	code: string;
	key: string;
	down: boolean;
	ctrl: boolean;
	alt: boolean;
	shift: boolean;
	meta: boolean;
	altGraph: boolean;
};

export const buildRemoteKeyPayload = (event: KeyboardEvent, down: boolean): RemoteKeyPayload => ({
	type: 'key',
	code: event.code,
	key: event.key,
	down,
	ctrl: event.ctrlKey,
	alt: event.altKey,
	shift: event.shiftKey,
	meta: event.metaKey,
	altGraph: Boolean(event.getModifierState?.('AltGraph'))
});

export const isPasteShortcut = (event: KeyboardEvent): boolean =>
	(event.ctrlKey || event.metaKey) && !event.altKey && event.key.toLowerCase() === 'v';

export const isCopyOrCutShortcut = (event: KeyboardEvent): boolean =>
	(event.ctrlKey || event.metaKey) && !event.altKey && ['c', 'x'].includes(event.key.toLowerCase());

export const readBrowserClipboardText = async (): Promise<string> => {
	try {
		if (typeof navigator === 'undefined' || !navigator.clipboard?.readText) {
			return '';
		}
		const text = await navigator.clipboard.readText();
		return typeof text === 'string' ? text : '';
	} catch {
		return '';
	}
};

export const writeBrowserClipboardText = async (text: string): Promise<boolean> => {
	try {
		if (typeof navigator === 'undefined' || !navigator.clipboard?.writeText) {
			return false;
		}
		await navigator.clipboard.writeText(text);
		return true;
	} catch {
		return false;
	}
};

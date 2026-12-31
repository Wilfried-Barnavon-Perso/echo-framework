// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import type { Component, ComponentType, SvelteComponent } from 'svelte';
import { get, writable } from 'svelte/store';

export type EchoHostComponent<P extends Record<string, any> = Record<string, any>> =
	| Component<P, any, any>
	| ComponentType<SvelteComponent<P>>;

export interface EchoHostDesktopHandle {
	supportsH264(): boolean;
	draw(packet: ArrayBuffer): Promise<void>;
	zoomBy(delta: number): void;
	resetZoom(): void;
	openTouchKeyboard(): void;
}

export interface EchoHostRichTextInputHandle {
	setText(text: string): void;
	focus(options?: FocusOptions): void;
}

export interface EchoHostComponentsRegistry {
	Markdown: EchoHostComponent | null;
	Messages: EchoHostComponent | null;
	NativeDesktop: EchoHostComponent | null;
	AutomationModal: EchoHostComponent | null;
	RichTextInput: EchoHostComponent | null;
}

// Sovereign DIP registry decoupling Zone A ECHO modules from Svelte 5 Runes host components.
export const echoHostComponents = writable<EchoHostComponentsRegistry>({
	Markdown: null,
	Messages: null,
	NativeDesktop: null,
	AutomationModal: null,
	RichTextInput: null
});

export function registerEchoHostComponents(partial: Partial<EchoHostComponentsRegistry>): void {
	echoHostComponents.update((curr) => ({ ...curr, ...partial }));
}

export function getEchoHostComponents(): EchoHostComponentsRegistry {
	return get(echoHostComponents);
}

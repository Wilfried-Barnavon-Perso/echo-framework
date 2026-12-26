// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 6.68.22.2

import type { ComponentType, SvelteComponent } from 'svelte';
import { get, writable } from 'svelte/store';

export interface EchoHostDesktopHandle {
	supportsH264(): boolean;
	draw(packet: ArrayBuffer): Promise<void>;
	zoomBy(delta: number): void;
	resetZoom(): void;
	openTouchKeyboard(): void;
}

export interface EchoHostComponentsRegistry {
	Markdown: ComponentType<SvelteComponent<any>> | null;
	Messages: ComponentType<SvelteComponent<any>> | null;
	NativeDesktop: ComponentType<SvelteComponent<any> & EchoHostDesktopHandle> | null;
	AutomationModal: ComponentType<SvelteComponent<any>> | null;
}

// Sovereign DIP registry decoupling ECHO modules from host UI components.
export const echoHostComponents = writable<EchoHostComponentsRegistry>({
	Markdown: null,
	Messages: null,
	NativeDesktop: null,
	AutomationModal: null
});

export function registerEchoHostComponents(partial: Partial<EchoHostComponentsRegistry>): void {
	echoHostComponents.update((curr) => ({ ...curr, ...partial }));
}

export function getEchoHostComponents(): EchoHostComponentsRegistry {
	return get(echoHostComponents);
}

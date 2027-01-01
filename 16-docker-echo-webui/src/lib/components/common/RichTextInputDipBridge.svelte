<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { createEventDispatcher } from 'svelte';
	import RichTextInput from './RichTextInput.svelte';

	const dispatch = createEventDispatcher<{ keydown: { event: KeyboardEvent } }>();

	export let onKeydown: ((event: KeyboardEvent) => void) | undefined = undefined;

	let inner: { setText?: (text: string) => void; focus?: (options?: FocusOptions) => void } | null = null;

	export const setText = (text: string): void => {
		inner?.setText?.(text);
	};

	export const focus = (options?: FocusOptions): void => {
		inner?.focus?.(options);
	};
</script>

<RichTextInput
	bind:this={inner}
	{...$$restProps}
	onKeydown={(e) => {
		onKeydown?.(e);
		dispatch('keydown', { event: e });
	}}
/>

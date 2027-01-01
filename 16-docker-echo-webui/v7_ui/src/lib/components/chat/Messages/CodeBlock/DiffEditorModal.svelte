<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { onDestroy } from 'svelte';
	import { EditorState } from '@codemirror/state';
	import { EditorView, basicSetup } from 'codemirror';
	import { MergeView } from '@codemirror/merge';
	import { oneDark } from '@codemirror/theme-one-dark';
	import Icon from '$lib/components/icons/Icon.svelte';

	let {
		open = $bindable(false),
		original = '',
		modified = '',
		title = 'Diff',
		dark = false,
		onClose
	}: {
		open?: boolean;
		original?: string;
		modified?: string;
		title?: string;
		dark?: boolean;
		onClose?: () => void;
	} = $props();

	let containerEl: HTMLDivElement | null = $state(null);
	let mergeView: MergeView | null = null;

	$effect(() => {
		if (!open || !containerEl) {
			mergeView?.destroy();
			mergeView = null;
			return;
		}
		mergeView?.destroy();
		const sharedExtensions = [
			basicSetup,
			EditorState.readOnly.of(true),
			EditorView.editable.of(false),
			...(dark ? [oneDark] : [])
		];
		mergeView = new MergeView({
			a: { doc: original, extensions: sharedExtensions },
			b: { doc: modified, extensions: sharedExtensions },
			parent: containerEl
		});
		return () => {
			mergeView?.destroy();
			mergeView = null;
		};
	});

	function close(): void {
		open = false;
		onClose?.();
	}

	onDestroy(() => {
		mergeView?.destroy();
		mergeView = null;
	});
</script>

{#if open}
	<div
		class="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4 backdrop-blur-xs"
		role="dialog"
		aria-modal="true"
		aria-label={title}
	>
		<div class="flex max-h-[85vh] w-full max-w-5xl flex-col overflow-hidden rounded-xl border border-gray-200 bg-white shadow-xl dark:border-gray-800 dark:bg-gray-900">
			<div class="flex items-center justify-between border-b border-gray-200 px-4 py-2.5 dark:border-gray-800">
				<h3 class="truncate text-sm font-semibold text-gray-900 dark:text-gray-100">{title}</h3>
				<button
					type="button"
					class="rounded-md p-1 text-gray-500 hover:bg-gray-100 hover:text-gray-800 dark:hover:bg-gray-800 dark:hover:text-gray-100"
					onclick={close}
					aria-label="Close"
				>
					<Icon name="x" className="size-4" />
				</button>
			</div>
			<div bind:this={containerEl} class="min-h-0 flex-1 overflow-auto text-xs"></div>
		</div>
	</div>
{/if}

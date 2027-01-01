<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import i18n from '$lib/i18n';
	import Icon from '$lib/components/icons/Icon.svelte';

	let {
		prompt = $bindable(''),
		disabled = false,
		generating = false,
		placeholder,
		onSubmit,
		onStop
	}: {
		prompt?: string;
		disabled?: boolean;
		generating?: boolean;
		placeholder?: string;
		onSubmit: (text: string) => void | Promise<void>;
		onStop?: () => void;
	} = $props();

	let textareaEl = $state<HTMLTextAreaElement | null>(null);

	function resize() {
		if (!textareaEl) return;
		textareaEl.style.height = 'auto';
		textareaEl.style.height = `${Math.min(textareaEl.scrollHeight, 200)}px`;
	}

	async function submit() {
		const trimmed = prompt.trim();
		if (!trimmed || disabled) return;
		await onSubmit(trimmed);
		prompt = '';
		if (textareaEl) textareaEl.style.height = 'auto';
	}

	function handleKeydown(event: KeyboardEvent) {
		if (event.key === 'Enter' && !event.shiftKey) {
			event.preventDefault();
			void submit();
		}
	}
</script>

<form
	class="mx-auto flex w-full max-w-3xl items-end gap-2 rounded-3xl border border-gray-200 bg-white px-3 py-2 shadow-sm focus-within:border-gray-400 dark:border-gray-800 dark:bg-gray-900 dark:focus-within:border-gray-600"
	onsubmit={(e) => {
		e.preventDefault();
		void submit();
	}}
>
	<textarea
		id="echo-lib-components-chat-simplecomposer-1"
		name="echo-lib-components-chat-simplecomposer-1"
		bind:this={textareaEl}
		bind:value={prompt}
		rows="1"
		{disabled}
		placeholder={placeholder ?? $i18n.t('echo.chat.composer_placeholder', { defaultValue: 'Send a message…' })}
		class="max-h-48 min-h-[1.75rem] flex-1 resize-none bg-transparent px-1 py-1 text-sm text-gray-900 outline-hidden placeholder:text-gray-400 dark:text-gray-100"
		oninput={resize}
		onkeydown={handleKeydown}
	></textarea>

	{#if generating && onStop}
		<button
			type="button"
			aria-label={$i18n.t('echo.side_chat.stop')}
			class="flex size-8 shrink-0 items-center justify-center rounded-full bg-gray-900 text-white hover:bg-black dark:bg-gray-100 dark:text-gray-900"
			onclick={onStop}
		>
			<span class="block size-2.5 rounded-[2px] bg-current"></span>
		</button>
	{:else}
		<button
			type="submit"
			disabled={disabled || !prompt.trim()}
			aria-label={$i18n.t('echo.side_chat.send')}
			class="flex size-8 shrink-0 items-center justify-center rounded-full bg-gray-900 text-white transition hover:bg-black disabled:opacity-40 dark:bg-gray-100 dark:text-gray-900"
		>
			<Icon name="arrow-right" className="size-4 -rotate-90" />
		</button>
	{/if}
</form>

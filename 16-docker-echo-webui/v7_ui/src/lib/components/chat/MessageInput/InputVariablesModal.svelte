<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import i18n from '$lib/i18n';
	import Icon from '$lib/components/icons/Icon.svelte';

	let {
		show = $bindable(false),
		variables = [],
		onSave,
		onClose
	}: {
		show?: boolean;
		variables?: string[];
		onSave?: (values: Record<string, string>) => void;
		onClose?: () => void;
	} = $props();

	let values = $state<Record<string, string>>({});

	$effect(() => {
		if (show) {
			const next: Record<string, string> = {};
			for (const name of variables) {
				next[name] = values[name] ?? '';
			}
			values = next;
		}
	});

	function submit(e: SubmitEvent) {
		e.preventDefault();
		onSave?.({ ...values });
		show = false;
		onClose?.();
	}
</script>

{#if show}
	<div class="fixed inset-0 z-[140] flex items-center justify-center bg-black/50 p-4">
		<div
			role="dialog"
			aria-modal="true"
			class="w-full max-w-md rounded-2xl border border-gray-200 bg-white p-5 shadow-2xl dark:border-gray-800 dark:bg-gray-900"
		>
			<div class="mb-4 flex items-center justify-between">
				<h2 class="text-sm font-semibold text-gray-900 dark:text-gray-100">
					{$i18n.t('echo.composer.input_variables', { defaultValue: 'Prompt variables' })}
				</h2>
				<button
					type="button"
					aria-label={$i18n.t('echo.common.close', { defaultValue: 'Close' })}
					onclick={() => {
						show = false;
						onClose?.();
					}}
					class="rounded-lg p-1 text-gray-500 hover:bg-gray-100 dark:hover:bg-gray-800"
				>
					<Icon name="x" className="size-4" />
				</button>
			</div>

			<form onsubmit={submit} class="flex flex-col gap-3">
				{#each variables as variable (variable)}
					{@const fieldId = `prompt-var-${variable}`}
					<div class="flex flex-col gap-1">
						<label for={fieldId} class="text-xs font-medium text-gray-700 dark:text-gray-300">
							{variable}
						</label>
						<input
							id={fieldId}
							name={variable}
							type="text"
							bind:value={values[variable]}
							class="w-full rounded-lg border border-gray-200 bg-white px-3 py-1.5 text-xs text-gray-900 outline-hidden focus:border-gray-400 dark:border-gray-700 dark:bg-gray-950 dark:text-gray-100"
						/>
					</div>
				{/each}

				<div class="mt-2 flex justify-end gap-2">
					<button
						type="button"
						onclick={() => {
							show = false;
							onClose?.();
						}}
						class="rounded-xl border border-gray-200 px-3 py-1.5 text-xs font-medium text-gray-700 hover:bg-gray-50 dark:border-gray-700 dark:text-gray-200 dark:hover:bg-gray-800"
					>
						{$i18n.t('echo.common.cancel', { defaultValue: 'Cancel' })}
					</button>
					<button
						type="submit"
						class="rounded-xl bg-gray-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-black dark:bg-gray-100 dark:text-gray-900"
					>
						{$i18n.t('echo.common.save', { defaultValue: 'Save' })}
					</button>
				</div>
			</form>
		</div>
	</div>
{/if}

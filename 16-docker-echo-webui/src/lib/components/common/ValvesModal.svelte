<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import i18n from '$lib/i18n';
	import { toast } from 'svelte-sonner';
	import Icon from '$lib/components/icons/Icon.svelte';
	import Valves from './Valves.svelte';
	import {
		getToolUserValves,
		getToolUserValvesSpec,
		updateToolUserValves,
		type ValvesSpec,
		type ValvesValues
	} from '$lib/apis/tools';
	import {
		getFunctionValves,
		getFunctionValvesSpec,
		getUserValvesById,
		getUserValvesSpecById,
		updateFunctionValves,
		updateUserValvesById
	} from '$lib/apis/functions';

	let {
		show = $bindable(false),
		token = '',
		type = 'function',
		id = '',
		userValves = false,
		onSave,
		onClose
	}: {
		show?: boolean;
		token?: string;
		type?: 'tool' | 'function';
		id?: string;
		userValves?: boolean;
		onSave?: (values: ValvesValues) => void;
		onClose?: () => void;
	} = $props();

	let loading = $state(false);
	let saving = $state(false);
	let valvesSpec = $state<ValvesSpec | null>(null);
	let valves = $state<ValvesValues>({});

	$effect(() => {
		if (show && id) {
			void load();
		}
	});

	async function load() {
		loading = true;
		try {
			if (type === 'tool') {
				const [spec, values] = await Promise.all([
					getToolUserValvesSpec(token, id),
					getToolUserValves(token, id)
				]);
				valvesSpec = spec;
				valves = values ?? {};
			} else if (userValves) {
				const [spec, values] = await Promise.all([
					getUserValvesSpecById(token, id),
					getUserValvesById(token, id)
				]);
				valvesSpec = spec;
				valves = values ?? {};
			} else {
				const [spec, values] = await Promise.all([
					getFunctionValvesSpec(token, id),
					getFunctionValves(token, id)
				]);
				valvesSpec = spec;
				valves = values ?? {};
			}
		} catch (err) {
			toast.error(err instanceof Error ? err.message : String(err));
		} finally {
			loading = false;
		}
	}

	async function save(e: SubmitEvent) {
		e.preventDefault();
		saving = true;
		try {
			const updated =
				type === 'tool'
					? await updateToolUserValves(token, id, valves)
					: userValves
						? await updateUserValvesById(token, id, valves)
						: await updateFunctionValves(token, id, valves);
			onSave?.(updated ?? valves);
			toast.success($i18n.t('echo.valves.saved', { defaultValue: 'Saved' }));
			show = false;
			onClose?.();
		} catch (err) {
			toast.error(err instanceof Error ? err.message : String(err));
		} finally {
			saving = false;
		}
	}
</script>

{#if show}
	<div class="fixed inset-0 z-[140] flex items-center justify-center bg-black/50 p-4">
		<div
			role="dialog"
			aria-modal="true"
			class="w-full max-w-lg rounded-2xl border border-gray-200 bg-white p-5 shadow-2xl dark:border-gray-800 dark:bg-gray-900"
		>
			<div class="mb-4 flex items-center justify-between">
				<h2 class="text-sm font-semibold text-gray-900 dark:text-gray-100">
					{$i18n.t('echo.valves.title', { defaultValue: 'Valves' })}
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

			{#if loading}
				<p class="py-6 text-center text-xs text-gray-500">
					{$i18n.t('echo.common.loading', { defaultValue: 'Loading…' })}
				</p>
			{:else}
				<form onsubmit={save} class="flex flex-col gap-4">
					<div class="max-h-[60vh] overflow-y-auto pr-1">
						<Valves {valvesSpec} bind:valves />
					</div>
					<div class="flex justify-end gap-2">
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
							disabled={saving}
							class="rounded-xl bg-gray-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-black disabled:opacity-50 dark:bg-gray-100 dark:text-gray-900"
						>
							{$i18n.t('echo.common.save', { defaultValue: 'Save' })}
						</button>
					</div>
				</form>
			{/if}
		</div>
	</div>
{/if}

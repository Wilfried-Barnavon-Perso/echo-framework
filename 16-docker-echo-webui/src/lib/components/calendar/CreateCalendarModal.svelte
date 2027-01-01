<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { toast } from 'svelte-sonner';
	import {
		createCalendar,
		updateCalendar,
		type CalendarModel
	} from '$lib/apis/calendar';
	import Icon from '$lib/components/icons/Icon.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');
	const COLORS = ['#3b82f6', '#8b5cf6', '#10b981', '#f59e0b', '#ef4444', '#ec4899', '#06b6d4'];

	let {
		show = $bindable(false),
		calendar = null,
		onsave
	}: {
		show?: boolean;
		calendar?: CalendarModel | null;
		onsave?: (saved: CalendarModel) => void;
	} = $props();

	let name = $state('');
	let color = $state(COLORS[0]);
	let saving = $state(false);
	let errorMsg = $state('');

	const getToken = () =>
		typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '';

	$effect(() => {
		if (!show) return;
		name = calendar?.name ?? '';
		color = calendar?.color || COLORS[0];
		errorMsg = '';
	});

	const submit = async () => {
		const trimmed = name.trim();
		if (!trimmed) {
			errorMsg = $i18n.t('echo.calendar.name_required', { defaultValue: 'Calendar name is required.' });
			return;
		}
		saving = true;
		errorMsg = '';
		try {
			const token = getToken();
			const saved = calendar
				? await updateCalendar(token, calendar.id, { name: trimmed, color })
				: await createCalendar(token, { name: trimmed, color });
			toast.success(
				calendar
					? $i18n.t('echo.calendar.updated', { defaultValue: 'Calendar updated.' })
					: $i18n.t('echo.calendar.created', { defaultValue: 'Calendar created.' })
			);
			show = false;
			onsave?.(saved);
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : $i18n.t('echo.common.error');
		} finally {
			saving = false;
		}
	};
</script>

{#if show}
	<div class="fixed inset-0 z-[160] flex items-center justify-center bg-black/50 p-4">
		<div
			role="dialog"
			aria-modal="true"
			aria-label={calendar
				? $i18n.t('echo.calendar.edit_calendar', { defaultValue: 'Edit calendar' })
				: $i18n.t('echo.calendar.new_calendar', { defaultValue: 'New calendar' })}
			class="w-full max-w-sm rounded-2xl border border-gray-200 bg-white p-4 shadow-xl dark:border-gray-800 dark:bg-gray-900"
		>
			<div class="mb-3 flex items-center justify-between">
				<h2 class="text-sm font-semibold text-gray-900 dark:text-gray-100">
					{calendar
						? $i18n.t('echo.calendar.edit_calendar', { defaultValue: 'Edit calendar' })
						: $i18n.t('echo.calendar.new_calendar', { defaultValue: 'New calendar' })}
				</h2>
				<button
					type="button"
					aria-label={$i18n.t('echo.common.close')}
					onclick={() => (show = false)}
					class="rounded-lg p-1 text-gray-500 hover:bg-gray-100 dark:hover:bg-gray-800"
				>
					<Icon name="x" className="size-4" />
				</button>
			</div>

			<form
				class="flex flex-col gap-3"
				onsubmit={(e) => {
					e.preventDefault();
					void submit();
				}}
			>
				<label for="calendar-name" class="flex flex-col gap-1 text-xs">
					<span class="font-medium text-gray-700 dark:text-gray-300">
						{$i18n.t('echo.calendar.name_label', { defaultValue: 'Name' })}
					</span>
					<input
						id="calendar-name"
						name="calendar_name"
						type="text"
						bind:value={name}
						required
						class="rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-sm outline-none focus:border-gray-400 dark:border-gray-700 dark:bg-gray-950"
					/>
				</label>

				<div class="flex flex-col gap-1 text-xs">
					<span class="font-medium text-gray-700 dark:text-gray-300">
						{$i18n.t('echo.calendar.color_label', { defaultValue: 'Color' })}
					</span>
					<div class="flex items-center gap-2">
						{#each COLORS as swatch (swatch)}
							<button
								type="button"
								aria-label={swatch}
								onclick={() => (color = swatch)}
								style="background-color: {swatch};"
								class="size-6 rounded-full ring-offset-2 transition {color === swatch ? 'ring-2 ring-gray-900 dark:ring-white' : ''}"
							></button>
						{/each}
						<input
							id="calendar-color"
							name="calendar_color"
							type="color"
							bind:value={color}
							class="h-6 w-8 cursor-pointer rounded border border-gray-200 bg-transparent dark:border-gray-700"
						/>
					</div>
				</div>

				{#if errorMsg}
					<p class="text-xs text-red-600 dark:text-red-400">{errorMsg}</p>
				{/if}

				<div class="flex justify-end gap-2 pt-1">
					<button
						type="button"
						onclick={() => (show = false)}
						class="rounded-lg border border-gray-200 px-3 py-1.5 text-xs hover:bg-gray-50 dark:border-gray-700 dark:hover:bg-gray-800"
					>
						{$i18n.t('echo.common.cancel')}
					</button>
					<button
						type="submit"
						disabled={saving}
						class="rounded-lg bg-gray-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-black disabled:opacity-50 dark:bg-gray-100 dark:text-gray-900"
					>
						{$i18n.t('echo.common.save')}
					</button>
				</div>
			</form>
		</div>
	</div>
{/if}

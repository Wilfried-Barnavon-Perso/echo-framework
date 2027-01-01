<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import {
		SCHEDULED_TASKS_CALENDAR_ID,
		type CalendarModel
	} from '$lib/apis/calendar';
	import Icon from '$lib/components/icons/Icon.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let {
		calendars = [],
		hiddenIds = $bindable<string[]>([]),
		onCreateCalendar,
		onEditCalendar,
		onDeleteCalendar
	}: {
		calendars?: CalendarModel[];
		hiddenIds?: string[];
		onCreateCalendar?: () => void;
		onEditCalendar?: (cal: CalendarModel) => void;
		onDeleteCalendar?: (cal: CalendarModel) => void;
	} = $props();

	const toggleVisibility = (id: string) => {
		hiddenIds = hiddenIds.includes(id) ? hiddenIds.filter((x) => x !== id) : [...hiddenIds, id];
	};
</script>

<aside class="flex w-full shrink-0 flex-col gap-3 rounded-2xl border border-gray-200 bg-white p-3 lg:w-60 dark:border-gray-800 dark:bg-gray-900">
	<div class="flex items-center justify-between">
		<h2 class="text-xs font-semibold text-gray-700 dark:text-gray-300">
			{$i18n.t('echo.calendar.my_calendars', { defaultValue: 'Calendars' })}
		</h2>
		<button
			type="button"
			aria-label={$i18n.t('echo.calendar.new_calendar', { defaultValue: 'New calendar' })}
			onclick={() => onCreateCalendar?.()}
			class="rounded-md p-1 text-gray-500 hover:bg-gray-100 hover:text-gray-900 dark:hover:bg-gray-800 dark:hover:text-gray-100"
		>
			<Icon name="plus" className="size-3.5" />
		</button>
	</div>

	<ul class="flex flex-col gap-1">
		{#each calendars as cal (cal.id)}
			{@const isSystem = cal.is_system || cal.id === SCHEDULED_TASKS_CALENDAR_ID}
			{@const visible = !hiddenIds.includes(cal.id)}
			<li class="flex items-center justify-between gap-1 rounded-lg px-2 py-1.5 text-xs hover:bg-gray-50 dark:hover:bg-gray-800/60">
				<label for="cal-toggle-{cal.id}" class="flex min-w-0 flex-1 cursor-pointer items-center gap-2">
					<input
						id="cal-toggle-{cal.id}"
						name="cal_toggle_{cal.id}"
						type="checkbox"
						checked={visible}
						onchange={() => toggleVisibility(cal.id)}
						style="accent-color: {cal.color || (isSystem ? '#8b5cf6' : '#3b82f6')};"
						class="size-3.5 rounded"
					/>
					<span class="truncate text-gray-800 dark:text-gray-200">{cal.name}</span>
				</label>

				{#if !isSystem}
					<div class="flex shrink-0 items-center gap-0.5">
						<button
							type="button"
							aria-label={$i18n.t('echo.calendar.edit_calendar', { defaultValue: 'Edit calendar' })}
							onclick={() => onEditCalendar?.(cal)}
							class="rounded p-1 text-gray-400 hover:text-gray-800 dark:hover:text-gray-200"
						>
							<Icon name="edit" className="size-3" />
						</button>
						{#if !cal.is_default}
							<button
								type="button"
								aria-label={$i18n.t('echo.common.delete')}
								onclick={() => onDeleteCalendar?.(cal)}
								class="rounded p-1 text-gray-400 hover:text-red-600"
							>
								<Icon name="trash" className="size-3" />
							</button>
						{/if}
					</div>
				{/if}
			</li>
		{/each}
	</ul>
</aside>

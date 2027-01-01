<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import {
		SCHEDULE_FREQUENCIES,
		WEEKDAYS,
		buildRrule,
		humanizeRrule,
		isFutureOnceDate,
		parseRrule,
		type ScheduleConfig,
		type ScheduleFrequency
	} from '$lib/utils/schedule';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let {
		rrule = $bindable('RRULE:FREQ=DAILY;BYHOUR=9;BYMINUTE=0'),
		idPrefix = 'schedule'
	}: {
		rrule?: string;
		idPrefix?: string;
	} = $props();

	let cfg = $state<ScheduleConfig>(parseRrule(rrule));
	let lastEmitted = $state(rrule);

	$effect(() => {
		if (rrule !== lastEmitted) {
			cfg = parseRrule(rrule);
			lastEmitted = rrule;
		}
	});

	const emit = () => {
		const next = buildRrule(cfg);
		lastEmitted = next;
		rrule = next;
	};

	const onceInvalid = $derived(cfg.frequency === 'ONCE' && !isFutureOnceDate(cfg.onceDateTime));
	const summary = $derived(humanizeRrule(rrule));

	const toggleDay = (day: string) => {
		cfg.byDay = cfg.byDay.includes(day)
			? cfg.byDay.filter((d) => d !== day)
			: [...cfg.byDay, day];
		if (cfg.byDay.length === 0) cfg.byDay = ['MO'];
		emit();
	};

	const setFrequency = (freq: ScheduleFrequency) => {
		cfg.frequency = freq;
		if (freq === 'CUSTOM' && !cfg.rawRule) cfg.rawRule = rrule;
		emit();
	};
</script>

<div class="flex flex-col gap-2.5 rounded-xl border border-gray-200 bg-gray-50/50 p-3 text-xs dark:border-gray-800 dark:bg-gray-900/50">
	<div class="flex flex-wrap items-center justify-between gap-2">
		<label for="{idPrefix}-frequency" class="font-medium text-gray-700 dark:text-gray-300">
			{$i18n.t('echo.automations.schedule_label', { defaultValue: 'Schedule' })}
		</label>
		<span class="rounded bg-gray-200/70 px-2 py-0.5 text-[11px] text-gray-700 dark:bg-gray-800 dark:text-gray-300">
			{summary}
		</span>
	</div>

	<div class="grid gap-2 sm:grid-cols-2">
		<select
			id="{idPrefix}-frequency"
			name="{idPrefix}_frequency"
			value={cfg.frequency}
			onchange={(e) => setFrequency((e.currentTarget as HTMLSelectElement).value as ScheduleFrequency)}
			class="rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs dark:border-gray-700 dark:bg-gray-950"
		>
			{#each SCHEDULE_FREQUENCIES as freq (freq)}
				<option value={freq}>{freq}</option>
			{/each}
		</select>

		{#if cfg.frequency === 'ONCE'}
			<input
				id="{idPrefix}-once-dt"
				name="{idPrefix}_once_datetime"
				type="datetime-local"
				bind:value={cfg.onceDateTime}
				oninput={emit}
				class="rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs dark:border-gray-700 dark:bg-gray-950"
			/>
		{:else if cfg.frequency !== 'CUSTOM'}
			<label for="{idPrefix}-interval" class="flex items-center gap-1.5">
				<span class="text-gray-500">{$i18n.t('echo.automations.every', { defaultValue: 'Every' })}</span>
				<input
					id="{idPrefix}-interval"
					name="{idPrefix}_interval"
					type="number"
					min="1"
					bind:value={cfg.interval}
					oninput={emit}
					class="w-20 rounded-lg border border-gray-200 bg-white px-2 py-1.5 text-xs dark:border-gray-700 dark:bg-gray-950"
				/>
			</label>
		{/if}
	</div>

	{#if cfg.frequency === 'WEEKLY'}
		<div class="flex flex-wrap gap-1">
			{#each WEEKDAYS as day (day)}
				{@const selected = cfg.byDay.includes(day)}
				<button
					type="button"
					onclick={() => toggleDay(day)}
					class="rounded-md border px-2 py-1 text-[11px] font-medium {selected
						? 'border-gray-900 bg-gray-900 text-white dark:border-gray-100 dark:bg-gray-100 dark:text-gray-900'
						: 'border-gray-200 bg-white text-gray-600 dark:border-gray-700 dark:bg-gray-950 dark:text-gray-300'}"
				>
					{day}
				</button>
			{/each}
		</div>
	{/if}

	{#if cfg.frequency === 'YEARLY'}
		<label for="{idPrefix}-month" class="flex items-center gap-2">
			<span class="text-gray-500">{$i18n.t('echo.automations.month', { defaultValue: 'Month' })}</span>
			<input
				id="{idPrefix}-month"
				name="{idPrefix}_month"
				type="number"
				min="1"
				max="12"
				bind:value={cfg.byMonth}
				oninput={emit}
				class="w-20 rounded-lg border border-gray-200 bg-white px-2 py-1 text-xs dark:border-gray-700 dark:bg-gray-950"
			/>
		</label>
	{/if}

	{#if cfg.frequency === 'MONTHLY' || cfg.frequency === 'YEARLY'}
		<label for="{idPrefix}-monthday" class="flex items-center gap-2">
			<span class="text-gray-500">{$i18n.t('echo.automations.day_of_month', { defaultValue: 'Day' })}</span>
			<input
				id="{idPrefix}-monthday"
				name="{idPrefix}_monthday"
				type="number"
				min="1"
				max="31"
				bind:value={cfg.byMonthDay}
				oninput={emit}
				class="w-20 rounded-lg border border-gray-200 bg-white px-2 py-1 text-xs dark:border-gray-700 dark:bg-gray-950"
			/>
		</label>
	{/if}

	{#if cfg.frequency === 'DAILY' || cfg.frequency === 'WEEKLY' || cfg.frequency === 'MONTHLY' || cfg.frequency === 'YEARLY' || cfg.frequency === 'HOURLY'}
		<div class="flex items-center gap-2">
			{#if cfg.frequency !== 'HOURLY'}
				<label for="{idPrefix}-hour" class="flex items-center gap-1">
					<span class="text-gray-500">{$i18n.t('echo.automations.hour', { defaultValue: 'H' })}</span>
					<input
						id="{idPrefix}-hour"
						name="{idPrefix}_hour"
						type="number"
						min="0"
						max="23"
						bind:value={cfg.hour}
						oninput={emit}
						class="w-16 rounded-lg border border-gray-200 bg-white px-2 py-1 text-xs dark:border-gray-700 dark:bg-gray-950"
					/>
				</label>
			{/if}
			<label for="{idPrefix}-minute" class="flex items-center gap-1">
				<span class="text-gray-500">{$i18n.t('echo.automations.minute', { defaultValue: 'Min' })}</span>
				<input
					id="{idPrefix}-minute"
					name="{idPrefix}_minute"
					type="number"
					min="0"
					max="59"
					bind:value={cfg.minute}
					oninput={emit}
					class="w-16 rounded-lg border border-gray-200 bg-white px-2 py-1 text-xs dark:border-gray-700 dark:bg-gray-950"
				/>
			</label>
		</div>
	{/if}

	{#if cfg.frequency === 'CUSTOM'}
		<input
			id="{idPrefix}-raw"
			name="{idPrefix}_raw_rrule"
			type="text"
			bind:value={cfg.rawRule}
			oninput={emit}
			placeholder="RRULE:FREQ=DAILY;BYHOUR=9;BYMINUTE=0"
			class="rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 font-mono text-xs dark:border-gray-700 dark:bg-gray-950"
		/>
	{/if}

	{#if onceInvalid}
		<p class="text-[11px] text-red-600 dark:text-red-400">
			{$i18n.t('echo.automations.once_must_be_future', { defaultValue: 'Date must be in the future.' })}
		</p>
	{/if}
</div>

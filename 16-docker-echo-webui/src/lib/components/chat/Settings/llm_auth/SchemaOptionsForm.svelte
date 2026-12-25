<!-- Copyright (c) 2025-2026 Wilfried BARNAVON -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- version: 6.62.5.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';

	import type { EngineOptionPublicSpec } from '$lib/apis/echo/llm_auth';

	const i18n: Writable<i18nType> = getContext('i18n');

	export let options: EngineOptionPublicSpec[] = [];
	export let scope: 'engine' | 'model';
	export let values: Record<string, any> = {};
	export let onChange: (key: string, value: any) => void = () => {};
	export let disabled = false;
	export let slotRole: string = '';
	export let isChatRole = false;
	export let recommendedMinContext = 32768;
	export let idPrefix = 'schema-opt';
	export let inputClass =
		'h-7 w-full rounded-lg border border-gray-200/70 bg-white px-2.5 text-xs text-gray-900 outline-none transition focus:border-blue-500 disabled:cursor-not-allowed disabled:opacity-60 dark:border-white/[0.08] dark:bg-black/30 dark:text-gray-100';

	$: effectiveRole = slotRole || (isChatRole ? 'chat' : '');
	$: filteredOptions = (options ?? []).filter((opt) => (opt.scope ?? 'engine') === scope);

	const getOptionValue = (opt: EngineOptionPublicSpec, currentValues: Record<string, any>) => {
		if (currentValues && Object.prototype.hasOwnProperty.call(currentValues, opt.key)) {
			const v = currentValues[opt.key];
			if (v !== undefined) return v;
		}
		return opt.default;
	};

	const getLowValueThreshold = (opt: EngineOptionPublicSpec, fallbackMin: number): number | null => {
		if (!opt.low_value_warning_i18n) return null;
		const t = opt.low_value_threshold ?? fallbackMin;
		return typeof t === 'number' && Number.isFinite(t) && t > 0 ? t : null;
	};

	const isLowValueWarning = (
		opt: EngineOptionPublicSpec,
		val: any,
		role: string,
		fallbackMin: number
	): boolean => {
		const threshold = getLowValueThreshold(opt, fallbackMin);
		if (threshold === null) return false;
		const targetRoles = opt.low_value_warning_roles ?? [];
		if (targetRoles.length > 0 && (!role || !targetRoles.includes(role))) return false;
		const num = Number(val);
		return Number.isFinite(num) && num > 0 && num < threshold;
	};
</script>

{#if filteredOptions.length > 0}
	<div class="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
		{#each filteredOptions as opt (opt.key)}
			{@const fieldId = `${idPrefix}-${opt.key}`}
			{@const val = getOptionValue(opt, values)}
			{@const label = opt.label_i18n ? $i18n.t(opt.label_i18n) : opt.key}
			<div class="flex flex-col gap-1">
				{#if opt.kind === 'bool'}
					<label
						for={fieldId}
						class="flex items-center justify-between gap-2 rounded-lg border border-gray-200/70 bg-white/70 px-2.5 py-1.5 text-xs dark:border-white/[0.08] dark:bg-black/20 {disabled
							? 'cursor-not-allowed opacity-60'
							: 'cursor-pointer'}"
					>
						<span class="font-medium text-gray-800 dark:text-gray-200">{label}</span>
						<input
							id={fieldId}
							type="checkbox"
							class="size-3.5 rounded border-gray-300 text-blue-600 focus:ring-blue-500 dark:border-white/20 dark:bg-black/40"
							checked={Boolean(val)}
							{disabled}
							on:change={(e) => onChange(opt.key, e.currentTarget.checked)}
						/>
					</label>
				{:else}
					<label for={fieldId} class="text-[11px] font-medium text-gray-700 dark:text-gray-300">
						{label}
					</label>
					{#if opt.kind === 'enum'}
						<select
							id={fieldId}
							class={inputClass}
							value={String(val ?? opt.default ?? '')}
							{disabled}
							on:change={(e) => onChange(opt.key, e.currentTarget.value)}
						>
							{#each opt.choices ?? [] as choice (choice)}
								<option value={choice}>{opt.choice_labels?.[choice] ?? choice}</option>
							{/each}
						</select>
					{:else if opt.kind === 'int'}
						<input
							id={fieldId}
							type="number"
							class={inputClass}
							value={val ?? opt.default ?? 0}
							min={opt.min}
							max={opt.max}
							step={opt.step ?? 1}
							placeholder={opt.placeholder ?? undefined}
							{disabled}
							on:change={(e) => {
								const raw = e.currentTarget.value;
								const parsed = raw === '' ? Number(opt.default ?? 0) : parseInt(raw, 10);
								onChange(opt.key, Number.isNaN(parsed) ? Number(opt.default ?? 0) : parsed);
							}}
						/>
					{:else}
						<input
							id={fieldId}
							type="text"
							class={inputClass}
							value={String(val ?? opt.default ?? '')}
							placeholder={opt.placeholder ?? undefined}
							{disabled}
							on:input={(e) => onChange(opt.key, e.currentTarget.value)}
						/>
					{/if}
				{/if}

				{#if opt.description_i18n}
					<div class="text-[10px] text-gray-500 dark:text-gray-400">
						{$i18n.t(opt.description_i18n)}
					</div>
				{:else if opt.description}
					<div class="text-[10px] text-gray-500 dark:text-gray-400">
						{opt.description}
					</div>
				{/if}

				{#if isLowValueWarning(opt, val, effectiveRole, recommendedMinContext) && opt.low_value_warning_i18n}
					<div
						class="rounded-md border border-amber-500/30 bg-amber-500/10 px-2 py-1 text-[10px] text-amber-700 dark:text-amber-300"
					>
						{$i18n.t(opt.low_value_warning_i18n, {
							min: getLowValueThreshold(opt, recommendedMinContext)
						})}
					</div>
				{/if}
			</div>
		{/each}
	</div>
{/if}

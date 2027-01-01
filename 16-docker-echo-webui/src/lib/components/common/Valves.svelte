<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import i18n from '$lib/i18n';
	import MultiSelect from './MultiSelect.svelte';
	import NativeSelect from './NativeSelect.svelte';
	import { resolveLocalizedString } from '$lib/utils/localizedContent';
	import type { ValvePropertySpec, ValvesSpec, ValvesValues } from '$lib/apis/tools';

	let {
		valvesSpec = null,
		valves = $bindable<ValvesValues>({}),
		onChange
	}: {
		valvesSpec?: ValvesSpec | null;
		valves?: ValvesValues;
		onChange?: (next: ValvesValues) => void;
	} = $props();

	const visibleProperties = $derived(
		Object.entries(valvesSpec?.properties ?? {}).filter(([, spec]) => spec?.hidden !== true)
	);

	function resolveType(spec: ValvePropertySpec): string {
		if (spec.type) return spec.type;
		const first = spec.anyOf?.find((item) => item.type && item.type !== 'null');
		return first?.type ?? 'string';
	}

	function resolveOptions(spec: ValvePropertySpec): Array<{ value: string; label: string }> {
		const raw = spec.input?.options ?? spec.enum ?? spec.items?.enum ?? [];
		return raw.map((entry) =>
			typeof entry === 'string'
				? { value: entry, label: entry }
				: { value: entry.value, label: entry.label ?? entry.value }
		);
	}

	function readCsvOrArray(value: unknown): string[] {
		if (Array.isArray(value)) return value.map(String);
		if (typeof value === 'string' && value.trim()) {
			return value
				.split(',')
				.map((s) => s.trim())
				.filter(Boolean);
		}
		return [];
	}

	function updateField(key: string, nextValue: unknown) {
		valves = { ...valves, [key]: nextValue };
		onChange?.(valves);
	}

	function fieldTitle(key: string, spec: ValvePropertySpec): string {
		const i18nMap = (spec as Record<string, unknown>).i18n as Record<string, Record<string, string>> | undefined;
		return resolveLocalizedString(spec.title ?? key, i18nMap, $i18n.language, 'title');
	}

	function fieldDescription(spec: ValvePropertySpec): string {
		const i18nMap = (spec as Record<string, unknown>).i18n as Record<string, Record<string, string>> | undefined;
		return resolveLocalizedString(spec.description ?? '', i18nMap, $i18n.language, 'description');
	}
</script>

{#if visibleProperties.length === 0}
	<p class="text-xs text-gray-500 dark:text-gray-400">
		{$i18n.t('echo.valves.empty', { defaultValue: 'No configurable parameters.' })}
	</p>
{:else}
	<div class="flex flex-col gap-3">
		{#each visibleProperties as [key, spec] (key)}
			{@const fieldType = resolveType(spec)}
			{@const options = resolveOptions(spec)}
			{@const isRequired = Boolean(valvesSpec?.required?.includes(key))}
			{@const inputId = `valve-field-${key}`}
			{@const desc = fieldDescription(spec)}
			<div class="flex flex-col gap-1">
				<label for={inputId} class="text-xs font-medium text-gray-800 dark:text-gray-200">
					{fieldTitle(key, spec)}
					{#if isRequired}<span class="text-red-500">*</span>{/if}
				</label>

				{#if fieldType === 'boolean'}
					<label class="inline-flex items-center gap-2 text-xs text-gray-700 dark:text-gray-300">
						<input
							id={inputId}
							name={key}
							type="checkbox"
							checked={Boolean(valves[key] ?? spec.default ?? false)}
							onchange={(e) => updateField(key, (e.currentTarget as HTMLInputElement).checked)}
							class="size-4 rounded border-gray-300 dark:border-gray-700"
						/>
						<span>{desc || $i18n.t('echo.valves.enabled', { defaultValue: 'Enabled' })}</span>
					</label>
				{:else if spec.input?.type === 'multiselect' || (fieldType === 'array' && options.length > 0)}
					<MultiSelect
						{options}
						selected={readCsvOrArray(valves[key] ?? spec.default)}
						placeholder={spec.input?.placeholder ?? ''}
						onchange={(next) => updateField(key, spec.input?.type === 'multiselect' && spec.type === 'string' ? next.join(',') : next)}
					/>
				{:else if options.length > 0}
					<NativeSelect
						value={String(valves[key] ?? spec.default ?? '')}
						{options}
						ariaLabel={fieldTitle(key, spec)}
						className="w-full"
						onchange={(next) => updateField(key, next)}
					/>
				{:else if fieldType === 'integer' || fieldType === 'number'}
					<input
						id={inputId}
						name={key}
						type="number"
						step={fieldType === 'integer' ? '1' : 'any'}
						value={valves[key] ?? spec.default ?? ''}
						oninput={(e) => {
							const raw = (e.currentTarget as HTMLInputElement).value;
							updateField(key, raw === '' ? undefined : fieldType === 'integer' ? parseInt(raw, 10) : parseFloat(raw));
						}}
						class="w-full rounded-lg border border-gray-200 bg-white px-3 py-1.5 text-xs text-gray-900 outline-hidden focus:border-gray-400 dark:border-gray-700 dark:bg-gray-900 dark:text-gray-100"
					/>
				{:else if fieldType === 'array'}
					<input
						id={inputId}
						name={key}
						type="text"
						value={readCsvOrArray(valves[key] ?? spec.default).join(', ')}
						placeholder={spec.input?.placeholder ?? 'a, b, c'}
						oninput={(e) => updateField(key, readCsvOrArray((e.currentTarget as HTMLInputElement).value))}
						class="w-full rounded-lg border border-gray-200 bg-white px-3 py-1.5 text-xs text-gray-900 outline-hidden focus:border-gray-400 dark:border-gray-700 dark:bg-gray-900 dark:text-gray-100"
					/>
				{:else if spec.input?.type === 'password'}
					<input
						id={inputId}
						name={key}
						type="password"
						value={String(valves[key] ?? spec.default ?? '')}
						placeholder={spec.input?.placeholder ?? ''}
						oninput={(e) => updateField(key, (e.currentTarget as HTMLInputElement).value)}
						class="w-full rounded-lg border border-gray-200 bg-white px-3 py-1.5 text-xs text-gray-900 outline-hidden focus:border-gray-400 dark:border-gray-700 dark:bg-gray-900 dark:text-gray-100"
					/>
				{:else}
					<textarea
						id={inputId}
						name={key}
						rows="2"
						value={String(valves[key] ?? spec.default ?? '')}
						placeholder={spec.input?.placeholder ?? ''}
						oninput={(e) => updateField(key, (e.currentTarget as HTMLTextAreaElement).value)}
						class="w-full rounded-lg border border-gray-200 bg-white px-3 py-1.5 text-xs text-gray-900 outline-hidden focus:border-gray-400 dark:border-gray-700 dark:bg-gray-900 dark:text-gray-100"
					></textarea>
				{/if}

				{#if desc && fieldType !== 'boolean'}
					<p class="text-[11px] text-gray-500 dark:text-gray-400">{desc}</p>
				{/if}
			</div>
		{/each}
	</div>
{/if}

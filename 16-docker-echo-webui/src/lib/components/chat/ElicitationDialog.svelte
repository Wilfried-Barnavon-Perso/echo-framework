<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import i18n from '$lib/i18n';
	import Icon from '$lib/components/icons/Icon.svelte';
	import {
		buildDefaultElicitationValues,
		normalizeElicitationSchema,
		validateElicitationValues
	} from '$lib/utils/elicitationSchema';

	let {
		data,
		onResponse
	}: {
		data: {
			server_name?: string;
			message?: string;
			mode?: 'url' | 'form' | string;
			url?: string;
			requestedSchema?: Record<string, any>;
		};
		onResponse: (value: { action: 'accept' | 'decline' | 'cancel'; content?: Record<string, unknown> }) => void;
	} = $props();

	let normalized = $derived(normalizeElicitationSchema(data?.requestedSchema));
	let values = $state<Record<string, unknown>>({});
	let error = $state('');

	$effect(() => {
		values = buildDefaultElicitationValues(normalized.fields);
		error = '';
	});

	function handleSubmit(event: SubmitEvent) {
		event.preventDefault();
		const validationError = validateElicitationValues(normalized.fields, values);
		if (validationError) {
			error = validationError;
			return;
		}
		const content = Object.fromEntries(
			Object.entries(values).filter(([, value]) => value !== undefined && value !== '')
		);
		onResponse({ action: 'accept', content });
	}
</script>

<div class="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4" role="presentation">
	<div
		role="dialog"
		aria-modal="true"
		aria-label={data?.server_name || 'Elicitation'}
		class="w-full max-w-md rounded-2xl border border-gray-200 bg-white p-4 shadow-xl dark:border-gray-800 dark:bg-gray-900"
	>
		<div class="mb-2 flex items-center justify-between gap-2">
			<h2 class="text-sm font-medium text-gray-900 dark:text-gray-100">
				{data?.server_name || $i18n.t('echo.elicitation.title', { defaultValue: 'Input requested' })}
			</h2>
			<button
				type="button"
				aria-label={$i18n.t('echo.common.close')}
				class="rounded p-1 text-gray-400 hover:text-gray-700 dark:hover:text-gray-200"
				onclick={() => onResponse({ action: 'cancel' })}
			>
				<Icon name="x" className="size-4" />
			</button>
		</div>

		<form class="flex flex-col gap-3" onsubmit={handleSubmit}>
			{#if data?.message}
				<p class="whitespace-pre-wrap break-words text-sm text-gray-700 dark:text-gray-200">
					{data.message}
				</p>
			{/if}

			{#if data?.mode === 'url'}
				<p class="text-xs text-gray-500">
					{$i18n.t('echo.elicitation.open_url', { defaultValue: 'Open this link to continue:' })}
				</p>
				{#if data.url}
					<a
						href={data.url}
						target="_blank"
						rel="noopener noreferrer"
						class="break-all text-sm text-sky-600 underline dark:text-sky-400"
						onclick={() => onResponse({ action: 'accept' })}
					>
						{data.url}
					</a>
				{/if}
			{:else if normalized.supported}
				{#each normalized.fields as field, idx (field.name)}
					{@const id = `elicitation-${idx}`}
					<div class="flex flex-col gap-1">
						<label for={id} class="text-xs font-medium text-gray-700 dark:text-gray-200">
							{field.title ?? field.name}
							{#if field.required}<span class="ml-1 text-red-500">*</span>{/if}
						</label>
						{#if field.description}
							<p class="text-[11px] text-gray-500">{field.description}</p>
						{/if}
						{#if field.type === 'array'}
							<select
		name="echo-lib-components-chat-elicitationdialog-1"
								{id}
								multiple
								required={field.required}
								class="w-full rounded-lg border border-gray-200 bg-white px-3 py-1.5 text-sm dark:border-gray-700 dark:bg-gray-850 dark:text-gray-100"
								value={(values[field.name] as string[]) ?? []}
								onchange={(e) => {
									const selected = Array.from((e.currentTarget as HTMLSelectElement).selectedOptions).map(
										(o) => o.value
									);
									values = { ...values, [field.name]: selected };
								}}
							>
								{#each field.options as opt (opt.const)}
									<option value={opt.const}>{opt.title ?? opt.const}</option>
								{/each}
							</select>
						{:else if field.type === 'boolean'}
							<select
		name="echo-lib-components-chat-elicitationdialog-2"
								{id}
								required={field.required}
								class="w-full rounded-lg border border-gray-200 bg-white px-3 py-1.5 text-sm dark:border-gray-700 dark:bg-gray-850 dark:text-gray-100"
								value={values[field.name] === undefined ? '' : String(values[field.name])}
								onchange={(e) => {
									const v = (e.currentTarget as HTMLSelectElement).value;
									values = { ...values, [field.name]: v === '' ? undefined : v === 'true' };
								}}
							>
								<option value="">{$i18n.t('echo.elicitation.select', { defaultValue: 'Select…' })}</option>
								<option value="true">{$i18n.t('echo.common.yes', { defaultValue: 'Yes' })}</option>
								<option value="false">{$i18n.t('echo.common.no')}</option>
							</select>
						{:else if field.options.length > 0}
							<select
		name="echo-lib-components-chat-elicitationdialog-3"
								{id}
								required={field.required}
								class="w-full rounded-lg border border-gray-200 bg-white px-3 py-1.5 text-sm dark:border-gray-700 dark:bg-gray-850 dark:text-gray-100"
								value={String(values[field.name] ?? '')}
								onchange={(e) => {
									const v = (e.currentTarget as HTMLSelectElement).value;
									values = { ...values, [field.name]: v || undefined };
								}}
							>
								<option value="">{$i18n.t('echo.elicitation.select', { defaultValue: 'Select…' })}</option>
								{#each field.options as opt (opt.const)}
									<option value={opt.const}>{opt.title ?? opt.const}</option>
								{/each}
							</select>
						{:else if field.type === 'number' || field.type === 'integer'}
							<input
		name="echo-lib-components-chat-elicitationdialog-4"
								{id}
								type="number"
								required={field.required}
								min={field.minimum}
								max={field.maximum}
								step={field.type === 'integer' ? 1 : 'any'}
								class="w-full rounded-lg border border-gray-200 bg-white px-3 py-1.5 text-sm dark:border-gray-700 dark:bg-gray-850 dark:text-gray-100"
								value={values[field.name] ?? ''}
								oninput={(e) => {
									const raw = (e.currentTarget as HTMLInputElement).value;
									values = { ...values, [field.name]: raw === '' ? undefined : Number(raw) };
								}}
							/>
						{:else}
							<input
		name="echo-lib-components-chat-elicitationdialog-5"
								{id}
								type={field.format === 'email' || field.format === 'date'
									? field.format
									: field.format === 'uri'
										? 'url'
										: 'text'}
								required={field.required}
								minlength={field.minLength}
								maxlength={field.maxLength}
								class="w-full rounded-lg border border-gray-200 bg-white px-3 py-1.5 text-sm dark:border-gray-700 dark:bg-gray-850 dark:text-gray-100"
								value={String(values[field.name] ?? '')}
								oninput={(e) => {
									values = { ...values, [field.name]: (e.currentTarget as HTMLInputElement).value };
								}}
							/>
						{/if}
					</div>
				{/each}
			{:else}
				<p role="alert" class="text-xs text-amber-600">
					{$i18n.t('echo.elicitation.unsupported', { defaultValue: 'Unsupported input format' })}
				</p>
			{/if}

			{#if error}
				<p role="alert" class="text-xs text-red-500">{error}</p>
			{/if}

			<div class="flex justify-end gap-1.5 pt-2">
				<button
					type="button"
					class="h-7 rounded-lg px-2.5 text-xs text-gray-600 hover:bg-gray-100 dark:text-gray-300 dark:hover:bg-gray-800"
					onclick={() => onResponse({ action: 'cancel' })}
				>
					{$i18n.t('echo.common.cancel')}
				</button>
				<button
					type="button"
					class="h-7 rounded-lg bg-gray-100 px-2.5 text-xs text-gray-800 hover:bg-gray-200 dark:bg-gray-800 dark:text-gray-100"
					onclick={() => onResponse({ action: 'decline' })}
				>
					{$i18n.t('echo.elicitation.decline', { defaultValue: 'Decline' })}
				</button>
				{#if data?.mode !== 'url' && normalized.supported}
					<button
						type="submit"
						class="h-7 rounded-lg bg-gray-900 px-2.5 text-xs text-white hover:bg-black dark:bg-gray-100 dark:text-gray-900"
					>
						{$i18n.t('echo.elicitation.submit', { defaultValue: 'Submit' })}
					</button>
				{/if}
			</div>
		</form>
	</div>
</div>

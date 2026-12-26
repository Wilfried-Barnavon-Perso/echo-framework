<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 6.68.22.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';

	import type { EngineStatusItem } from '$lib/apis/echo/llm_auth';
	import EchoSpinner from '$lib/components/echo/ui/EchoSpinner.svelte';

	const i18n: Writable<i18nType> = getContext('i18n');

	export let engine: EngineStatusItem;
	export let credentialInputs: Record<string, string>;
	export let savingFieldKey: string | null;
	export let deletingFieldKey: string | null;
	export let inputClass: string;
	export let primaryBtnClass: string;
	export let secondaryBtnClass: string;
	export let onInputChange: (inputKey: string, value: string) => void;
	export let onSaveField: (engine: EngineStatusItem, fieldKey: string, pattern: string | null) => void;
	export let onSaveAllFields: ((engine: EngineStatusItem) => void) | undefined = undefined;
	export let onDeleteField: (engineId: string, fieldKey: string) => void;

	$: isGroupedMode =
		(engine.auth_schema?.mode === 'endpoint_bearer' ||
			engine.auth_schema?.mode === 'pkce_ssh' ||
			engine.auth_schema?.mode === 'oauth2_pkce') &&
		Boolean(onSaveAllFields);
	$: isGroupSaving = Boolean(savingFieldKey?.startsWith(`${engine.engine_id}:`));
	$: hasAnyGroupInput = Boolean(
		engine.auth_schema?.fields?.some(
			(f) => (credentialInputs[`${engine.engine_id}:${f.key}`] ?? '').trim().length > 0
		)
	);

	const getFieldAuthState = (targetEngine: EngineStatusItem, fieldKey: string) => {
		const auth = targetEngine.auth ?? { configured: false, auth_required: false };
		const entry = auth.fields?.[fieldKey];
		const prefix = fieldKey.replace(/_api_key$/, '');
		const configured = Boolean(
			entry?.configured ??
				auth[`${fieldKey}_configured`] ??
				auth[`${prefix}_configured`] ??
				((targetEngine.auth_schema?.fields?.length ?? 0) === 1 ? auth.configured : false)
		);
		const masked = String(
			entry?.masked ?? auth[`${fieldKey}_masked`] ?? auth[`${prefix}_masked`] ?? ''
		);
		return { configured, masked };
	};
</script>

{#if engine.auth_schema?.fields?.length}
	<div class="flex flex-col gap-1.5">
		{#each engine.auth_schema.fields as field (field.key)}
			{@const fieldState = getFieldAuthState(engine, field.key)}
			{@const inputKey = `${engine.engine_id}:${field.key}`}
			{@const inputVal = credentialInputs[inputKey] ?? ''}
			{@const description = fieldState.configured
				? `${$i18n.t('echo.llm_auth.configured')}${fieldState.masked ? `: ${fieldState.masked}` : ''}`
				: $i18n.t('Not configured')}
			<div>
				<label
					class="text-xs text-gray-600 dark:text-gray-400"
					for={`cred-${engine.engine_id}-${field.key}`}
				>
					{$i18n.t(field.label_i18n)}{#if field.required}<span
							class="text-red-500 ml-0.5"
							title={$i18n.t('echo.llm_auth.field_required')}
							aria-label={$i18n.t('echo.llm_auth.field_required')}>*</span
						>{:else}<span class="ml-1 text-[0.6875rem] text-gray-400 dark:text-gray-500"
							>({$i18n.t('echo.llm_auth.field_optional')})</span
						>{/if}
				</label>

				<div class="mt-1 flex items-center gap-2">
					<input
						id={`cred-${engine.engine_id}-${field.key}`}
						type="text"
						style={field.secret ? '-webkit-text-security: disc;' : undefined}
						name={`echo-cred-${engine.engine_id}-${field.key}`}
						class={inputClass}
						value={inputVal}
						placeholder={field.placeholder ?? undefined}
						aria-required={field.required ? 'true' : undefined}
						on:input={(e) => onInputChange(inputKey, e.currentTarget.value)}
						autocomplete="off"
						spellcheck="false"
						data-lpignore="true"
						data-1p-ignore="true"
						data-form-type="other"
					/>
					{#if !isGroupedMode}
						<button
							type="button"
							class={primaryBtnClass}
							disabled={savingFieldKey === inputKey || !inputVal.trim()}
							on:click={() => onSaveField(engine, field.key, field.pattern)}
						>
							{#if savingFieldKey === inputKey}<EchoSpinner className="size-3.5" />{/if}
							<span>{$i18n.t('Save')}</span>
						</button>
					{/if}
					{#if fieldState.configured}
						<button
							type="button"
							class={secondaryBtnClass}
							disabled={deletingFieldKey === inputKey}
							on:click={() => onDeleteField(engine.engine_id, field.key)}
						>
							{$i18n.t('Delete')}
						</button>
					{/if}
				</div>

				{#if description}
					<p class="mt-0.5 text-[0.6875rem] text-gray-400 dark:text-gray-600">
						{description}
					</p>
				{/if}
			</div>
		{/each}
		{#if isGroupedMode && onSaveAllFields}
			<div class="pt-1 flex justify-end">
				<button
					type="button"
					class={primaryBtnClass}
					disabled={isGroupSaving || !hasAnyGroupInput}
					on:click={() => onSaveAllFields?.(engine)}
				>
					{#if isGroupSaving}<EchoSpinner className="size-3.5" />{/if}
					<span>{$i18n.t('Save')}</span>
				</button>
			</div>
		{/if}
	</div>
{/if}

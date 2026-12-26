<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 6.68.22.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';

	import type { EngineStatusItem, PkceFlowState } from '$lib/apis/echo/llm_auth';
	import EchoSpinner from '$lib/components/echo/ui/EchoSpinner.svelte';
	import SecretFieldsAuth from './SecretFieldsAuth.svelte';

	const i18n: Writable<i18nType> = getContext('i18n');

	export let engine: EngineStatusItem;
	export let pkceFlow: PkceFlowState | null;
	export let localExpiresIn: number;
	export let starting: boolean;
	export let cancelling: boolean;
	export let disconnecting: boolean;
	export let credentialInputs: Record<string, string> = {};
	export let savingFieldKey: string | null = null;
	export let deletingFieldKey: string | null = null;
	export let inputClass: string = '';
	export let primaryBtnClass: string;
	export let secondaryBtnClass: string;
	export let onInputChange: ((inputKey: string, value: string) => void) | undefined = undefined;
	export let onSaveField:
		| ((engine: EngineStatusItem, fieldKey: string, pattern: string | null) => void)
		| undefined = undefined;
	export let onSaveAllFields: ((engine: EngineStatusItem) => void) | undefined = undefined;
	export let onDeleteField: ((engineId: string, fieldKey: string) => void) | undefined = undefined;
	export let onStartOAuth: (engineId: string) => void;
	export let onCancelOAuth: (engineId: string) => void;
	export let onDisconnect: (engineId: string) => void;
	export let onCopyText: (text: string, successLabel: string) => void;

	const formatCountdown = (seconds: number): string => {
		const s = Math.max(0, Math.floor(seconds));
		const min = Math.floor(s / 60);
		const rem = s % 60;
		return `${min}:${rem.toString().padStart(2, '0')}`;
	};

	$: auth = engine.auth ?? { configured: false, auth_required: false };
	$: isConnected = Boolean(auth.configured || auth.oauth_connected);
	$: provider = engine.auth_schema?.provider_name?.trim() ?? '';
	$: authFields = engine.auth_schema?.fields ?? [];
	$: hasAuthFields = authFields.length > 0;
	$: showSecretFields = Boolean(hasAuthFields && onInputChange && onSaveField && onDeleteField);
	$: requiredFieldsReady = authFields
		.filter((f) => f.required)
		.every((f) => Boolean(auth.fields?.[f.key]?.configured));
	$: lastResult = auth.pkce_flow?.last_result ?? null;
	$: safeActionUrl =
		typeof lastResult?.action_url === 'string' && lastResult.action_url.startsWith('https://')
			? lastResult.action_url
			: null;
</script>

{#if showSecretFields && onInputChange && onSaveField && onDeleteField}
	<SecretFieldsAuth
		{engine}
		{credentialInputs}
		{savingFieldKey}
		{deletingFieldKey}
		{inputClass}
		{primaryBtnClass}
		{secondaryBtnClass}
		{onInputChange}
		{onSaveField}
		{onSaveAllFields}
		{onDeleteField}
	/>
{/if}

<div
	class="flex flex-wrap items-center justify-between gap-2 {showSecretFields
		? 'border-t border-gray-100 pt-3 dark:border-gray-800'
		: ''}"
>
	<div class="text-[11px] text-gray-500 dark:text-gray-400">
		{#if auth.user_email}
			<span class="font-medium text-gray-800 dark:text-gray-200">
				{auth.user_email}
			</span>
		{:else}
			<span>
				{provider
					? $i18n.t('echo.llm_auth.oauth_no_account_provider', { provider })
					: $i18n.t('echo.llm_auth.oauth_no_account_generic')}
			</span>
		{/if}
		{#if auth.user_tier}
			<span
				class="ml-1.5 rounded-md bg-blue-500/10 px-1.5 py-0.5 text-[10px] font-medium text-blue-600 dark:text-blue-400"
			>
				{auth.user_tier}
			</span>
		{/if}
		{#if auth.project_id}
			· {$i18n.t('echo.llm_auth.project')}: {auth.project_id}
		{/if}
	</div>

	<div class="flex items-center gap-2">
		<button
			type="button"
			class={primaryBtnClass}
			disabled={starting || !requiredFieldsReady}
			on:click={() => onStartOAuth(engine.engine_id)}
		>
			{#if starting}
				<EchoSpinner className="size-3.5" />
			{/if}
			<span>
				{#if isConnected}
					{provider
						? $i18n.t('echo.llm_auth.oauth_reconnect_provider', { provider })
						: $i18n.t('echo.llm_auth.oauth_reconnect_generic')}
				{:else}
					{provider
						? $i18n.t('echo.llm_auth.oauth_connect_provider', { provider })
						: $i18n.t('echo.llm_auth.oauth_connect_generic')}
				{/if}
			</span>
		</button>

		{#if isConnected}
			<button
				type="button"
				class={secondaryBtnClass}
				disabled={disconnecting}
				on:click={() => onDisconnect(engine.engine_id)}
			>
				{$i18n.t('echo.llm_auth.disconnect_button')}
			</button>
		{/if}
	</div>
</div>

{#if hasAuthFields && !requiredFieldsReady}
	<div class="text-[11px] text-amber-600 dark:text-amber-400">
		{$i18n.t('echo.llm_auth.oauth_fields_required')}
	</div>
{/if}

{#if pkceFlow}
	<div class="flex flex-col gap-3 rounded-xl border border-blue-500/25 bg-blue-500/[0.04] p-3">
		<div class="flex flex-wrap items-center justify-between gap-2">
			<div class="flex items-center gap-2 text-xs font-medium text-gray-900 dark:text-gray-100">
				<span
					class="inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 text-[11px] {pkceFlow.ssh_tunnel_connected
						? 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-400'
						: 'bg-amber-500/15 text-amber-700 dark:text-amber-400'}"
				>
					<span
						class="size-1.5 rounded-full {pkceFlow.ssh_tunnel_connected
							? 'bg-emerald-500'
							: 'bg-amber-500 animate-pulse'}"
					></span>
					{pkceFlow.ssh_tunnel_connected
						? $i18n.t('echo.llm_auth.ssh_tunnel_connected')
						: $i18n.t('echo.llm_auth.ssh_tunnel_waiting')}
				</span>
				<span class="text-[11px] tabular-nums text-gray-500 dark:text-gray-400">
					{$i18n.t('echo.llm_auth.expires_in')}
					{formatCountdown(localExpiresIn)}
				</span>
			</div>

			<button
				type="button"
				class={secondaryBtnClass}
				disabled={cancelling}
				on:click={() => onCancelOAuth(engine.engine_id)}
			>
				{$i18n.t('Cancel')}
			</button>
		</div>

		<div class="flex flex-col gap-1.5">
			<div class="text-xs font-medium text-gray-800 dark:text-gray-200">
				1. {$i18n.t('echo.llm_auth.run_ssh_command')}
			</div>
			<div class="flex items-center gap-2">
				<code
					class="flex-1 overflow-x-auto rounded-lg border border-gray-200/70 bg-white px-2.5 py-1.5 font-mono text-[11px] text-gray-800 dark:border-white/[0.08] dark:bg-black/30 dark:text-gray-200"
				>
					{pkceFlow.ssh_command}
				</code>
				<button
					type="button"
					class={secondaryBtnClass}
					on:click={() =>
						onCopyText(pkceFlow.ssh_command, $i18n.t('echo.llm_auth.ssh_command_copied'))}
				>
					{$i18n.t('Copy')}
				</button>
			</div>
			<div class="flex items-center gap-2 text-xs text-gray-600 dark:text-gray-300">
				<span>{$i18n.t('echo.llm_auth.temp_password')}:</span>
				<code class="rounded bg-gray-200/70 px-1.5 py-0.5 font-mono text-[11px] dark:bg-white/10">
					{pkceFlow.temp_password}
				</code>
				<button
					type="button"
					class={secondaryBtnClass}
					on:click={() =>
						onCopyText(pkceFlow.temp_password, $i18n.t('echo.llm_auth.password_copied'))}
				>
					{$i18n.t('Copy')}
				</button>
			</div>
		</div>

		<div class="flex flex-col gap-1.5">
			<div class="text-xs font-medium text-gray-800 dark:text-gray-200">
				2. {provider
					? $i18n.t('echo.llm_auth.oauth_authorize_provider', { provider })
					: $i18n.t('echo.llm_auth.oauth_authorize_generic')}
			</div>
			<div>
				<a
					href={pkceFlow.auth_url}
					target="_blank"
					rel="noopener noreferrer"
					class="inline-flex h-7 items-center gap-1.5 rounded-lg bg-blue-600 px-3 text-xs font-medium text-white transition hover:bg-blue-700"
				>
					{provider
						? $i18n.t('echo.llm_auth.oauth_open_provider', { provider })
						: $i18n.t('echo.llm_auth.oauth_open_generic')}
				</a>
			</div>
		</div>
	</div>
{:else if !isConnected && lastResult && !lastResult.success}
	<div
		class="flex flex-col gap-2 rounded-xl border border-red-500/25 bg-red-500/[0.06] px-3 py-2 text-[11px] text-red-700 dark:text-red-300"
	>
		<div class="break-words">{lastResult.message}</div>
		{#if safeActionUrl}
			<div>
				<a
					href={safeActionUrl}
					target="_blank"
					rel="noopener noreferrer"
					class="inline-flex h-7 items-center gap-1.5 rounded-lg border border-red-500/30 bg-white/80 px-2.5 text-[11px] font-medium text-red-700 transition hover:bg-white dark:border-red-400/30 dark:bg-red-950/40 dark:text-red-200 dark:hover:bg-red-950/70"
				>
					{lastResult.action_label || $i18n.t('echo.llm_auth.oauth_action_open')}
				</a>
			</div>
		{/if}
	</div>
{/if}
